#!/usr/bin/env python3
"""
Athlete ECG Analysis Engine v3 — PDF-compliant
Implements every rule from Ecg.pdf (1-Lead ECG Cardiac Screening System, Beta v2.0).

Mandatory classifier evaluation order (Table IV):
  1 VTach   -> 2 VFib -> 3 Asystole -> 4 A-Flutter -> 5 SVT
  6 AFib    -> 7 Long QT -> 8 Brady/Tachy -> 9 Sinus

Rule: chaos before rate, rate before rhythm, rhythm before recovery.
Rule: once a CRITICAL fires, all lower-priority classifiers are suppressed.
Rule: recovery score is N/A while any cardiac alert is active.
"""
import sys, json, math

# ── Population-stratified thresholds (PDF §III, §VI, §Table II) ───────────
PROFILES = {
    'athlete': {
        'brady_normal': 35, 'brady_concern': 30,
        'tachy_threshold': 100, 'extreme_tachy': 200,
        'rmssd_low': 30, 'rmssd_good': 60, 'rmssd_excellent': 100,
        'label': 'Athlete',
    },
    'general': {
        'brady_normal': 60, 'brady_concern': 40,
        'tachy_threshold': 100, 'extreme_tachy': 180,
        'rmssd_low': 20, 'rmssd_good': 40, 'rmssd_excellent': 80,
        'label': 'General Population',
    },
}

# ── ICD-10 mapping (PDF §VI) ──────────────────────────────────────────────
ICD10 = {
    'VFib':      'I49.01',
    'VTach':     'I47.2',
    'Asystole':  'I46.9',
    'AFlutter':  'I48.92',
    'SVT':       'I47.1',
    'AFib':      'I48.91',
    'LongQT':    'I45.81',
    'Brady':     'R00.1',
    'Tachy':     'R00.0',
}


# ── HRV metrics ───────────────────────────────────────────────────────────
def compute_hrv(rr):
    if len(rr) < 5:
        return None
    n = len(rr)
    mean_rr = sum(rr) / n
    var = sum((x - mean_rr) ** 2 for x in rr) / (n - 1)
    sdnn = math.sqrt(var)
    diffs = [rr[i+1] - rr[i] for i in range(n-1)]
    rmssd = math.sqrt(sum(d*d for d in diffs) / len(diffs))
    nn50 = sum(1 for d in diffs if abs(d) > 50)
    pnn50 = (nn50 / len(diffs)) * 100
    cv = sdnn / mean_rr if mean_rr else 0
    # Clean CV: variability after removing largest 5% outliers
    sorted_diffs = sorted([abs(d) for d in diffs])
    cutoff = int(len(sorted_diffs) * 0.95)
    clean = sorted_diffs[:cutoff] if cutoff > 0 else sorted_diffs
    mean_clean = sum(clean) / len(clean) if clean else 0
    var_clean = sum((d - mean_clean) ** 2 for d in clean) / max(1, len(clean)-1)
    sdnn_clean = math.sqrt(var_clean)
    cv_clean = sdnn_clean / mean_rr if mean_rr else 0
    return {
        'rmssd_ms': round(rmssd, 1),
        'sdnn_ms': round(sdnn, 1),
        'pnn50_pct': round(pnn50, 1),
        'mean_rr_ms': round(mean_rr, 1),
        'cv_rr': round(cv, 4),
        'cv_clean': round(cv_clean, 4),
        'sampen': sample_entropy(rr, m=2, r=0.2 * sdnn),
    }


def sample_entropy(series, m=2, r=None):
    """Richman-Moorman SampEn (m=2, r=0.2*SDNN per PDF)."""
    N = len(series)
    if N < m + 2:
        return None
    if r is None:
        mean = sum(series) / N
        sd = math.sqrt(sum((x - mean) ** 2 for x in series) / (N - 1))
        r = 0.2 * sd

    def _phi(k):
        templates = [series[i:i+k] for i in range(N - k + 1)]
        count = 0
        for i in range(len(templates)):
            for j in range(i+1, len(templates)):
                if max(abs(a - b) for a, b in zip(templates[i], templates[j])) <= r:
                    count += 1
        return count

    B = _phi(m)
    A = _phi(m + 1)
    if B == 0 or A == 0:
        return None
    return round(-math.log(A / B), 4)


def compute_hr(rr):
    if not rr:
        return None
    mean_rr = sum(rr) / len(rr)
    return {
        'mean_hr_bpm': round(60000.0 / mean_rr, 1) if mean_rr else 0,
        'min_hr_bpm': round(60000.0 / max(rr), 1),
        'max_hr_bpm': round(60000.0 / min(rr), 1),
        'min_rr_ms': min(rr),
        'max_rr_ms': max(rr),
        'total_beats': len(rr),
    }


# ── Bazett QTc (PDF §VI, Long QT) ─────────────────────────────────────────
def estimate_qtc(hr_bpm):
    """Estimate QTc using Bazett with QT from Boudoulas regression.
       QT_est (ms) = 656 / (1 + HR/100)  [Boudoulas-like]
       QTc = QT / sqrt(RR_sec)
    """
    if not hr_bpm or hr_bpm <= 0:
        return None
    rr_sec = 60.0 / hr_bpm
    qt_est = 656.0 / (1 + hr_bpm / 100.0)
    qtc = qt_est / math.sqrt(rr_sec)
    return round(qtc, 1)


# ── Mandatory 9-condition classifier (Table IV) ──────────────────────────
def classify(rr, hr, hrv, profile='athlete',
             device_name=None, device_class=None,
             polar_question_marks=False, apple_hr_zero=False):
    """
    Returns: list of alerts (each with condition, severity, icd10, confidence,
             evidence) ordered by the Table IV priority.  The first CRITICAL
             alert suppresses lower classifiers.
    """
    P = PROFILES[profile]
    alerts = []
    if not hrv or not hr:
        return alerts

    hr_bpm = hr['mean_hr_bpm']
    cv = hrv.get('cv_rr', 0)
    cv_clean = hrv.get('cv_clean', 0)
    rmssd = hrv.get('rmssd_ms', 0)
    sampen = hrv.get('sampen') or 0
    min_rr = hr.get('min_rr_ms', 9999)

    # ── Apple Watch HR=0 correction (PDF §VI Asystole note) ──────────
    if apple_hr_zero:
        if device_class and 'asystole' in device_class.lower():
            alerts.append(_alert('Asystole', 'critical', 'high',
                'Apple Watch reports HR=0 and device classification = Asystole.',
                'Call emergency services immediately.', {'device_override': True}))
            return alerts
        if device_class and 'sinus' in device_class.lower():
            hr_bpm = 60  # corrected
            hr['mean_hr_bpm'] = 60

    # ── Polar H10 "??? ms" fingerprint = definitive VFib (PDF §III.B) ─
    if polar_question_marks:
        alerts.append(_alert('VFib', 'critical', 'high',
            'Polar H10 device reports "??? ms" RR pattern — device declaration of chaotic rhythm.',
            'Call emergency services immediately. Initiate CPR if patient unresponsive.',
            {'device_override': True, 'polar_fingerprint': True}))
        return alerts

    # ─── #1 VTACH: HR>150 · CV<0.05 · !Flutter ──────────────────────
    flutter_first = (250 <= hr_bpm <= 350 and cv < 0.03) or (120 <= hr_bpm <= 160 and cv < 0.02)
    if hr_bpm > 150 and cv < 0.05 and not flutter_first:
        alerts.append(_alert('VTach', 'critical', 'low',
            f'Sustained rapid regular rhythm: HR {hr_bpm:.0f} bpm, CV={cv:.3f}. '
            'Pattern consistent with ventricular tachycardia.',
            'Seek immediate medical evaluation. Call emergency if symptomatic.',
            {'hr': hr_bpm, 'cv': cv}))
        return alerts  # CRITICAL fired

    # ─── #2 VFIB: minRR<250 OR RMSSD>200+HR>100 OR CV>0.40+CVclean>0.20 ─
    vfib_reasons = []
    if min_rr < 250:
        vfib_reasons.append(f'minRR={min_rr} ms (<250 ms physiologically impossible)')
    if rmssd > 200 and hr_bpm > 100:
        vfib_reasons.append(f'RMSSD={rmssd} ms with HR={hr_bpm:.0f} bpm')
    if cv > 0.40 and cv_clean > 0.20:
        vfib_reasons.append(f'CV={cv:.3f}, CVclean={cv_clean:.3f}')
    if vfib_reasons:
        alerts.append(_alert('VFib', 'critical', 'medium',
            'Chaotic rhythm detected: ' + '; '.join(vfib_reasons) + '.',
            'Call emergency services. VFib is immediately life-threatening.',
            {'reasons': vfib_reasons}))
        return alerts

    # ─── #3 ASYSTOLE: HR<20 (Golden Rule: HR>20 cannot be asystole) ──
    if hr_bpm < 20:
        alerts.append(_alert('Asystole', 'critical', 'medium',
            f'HR {hr_bpm:.1f} bpm — possible asystole or sensor disconnect.',
            'If patient unresponsive, call emergency services and begin CPR.',
            {'hr': hr_bpm}))
        return alerts

    # ─── #4 A-FLUTTER: HR 250-350·CV<0.03 OR HR 120-160·CV<0.02 ─────
    if flutter_first:
        alerts.append(_alert('AFlutter', 'high', 'medium',
            f'Flutter pattern: HR {hr_bpm:.0f} bpm, CV={cv:.3f}.',
            'Urgent cardiology referral and 12-lead ECG.',
            {'hr': hr_bpm, 'cv': cv}))
        return alerts

    # ─── #5 SVT: HR>150·CV<0.10·!VTach·!Flutter ─────────────────────
    if hr_bpm > 150 and cv < 0.10:
        alerts.append(_alert('SVT', 'high', 'medium',
            f'Supraventricular tachycardia suspect: HR {hr_bpm:.0f} bpm, CV={cv:.3f}.',
            'Seek medical evaluation. Consider vagal manoeuvres if trained.',
            {'hr': hr_bpm, 'cv': cv}))
        return alerts

    # ─── #6 AFIB: CV>0.15·SampEn>0.5·≥10 RR·!VFib ───────────────────
    if cv > 0.15 and sampen and sampen > 0.5 and hr.get('total_beats', 0) >= 10:
        alerts.append(_alert('AFib', 'high', 'low',
            f'Irregularly irregular rhythm: CV={cv:.3f}, SampEn={sampen:.3f}. '
            'Pattern consistent with atrial fibrillation.',
            'Schedule cardiology appointment for 12-lead ECG evaluation.',
            {'cv': cv, 'sampen': sampen}))
        # AFib is HIGH but not CRITICAL → continue checking lower (Long QT can co-exist)

    # ─── #7 LONG QT: QTc > 500 ms (Bazett) ──────────────────────────
    qtc = estimate_qtc(hr_bpm)
    if qtc and qtc > 500:
        alerts.append(_alert('LongQT', 'moderate', 'low',
            f'Estimated QTc = {qtc} ms (>500 ms). '
            '1-lead estimation carries ±30–40 ms uncertainty.',
            'Confirm with 12-lead ECG. Avoid QT-prolonging medications.',
            {'qtc': qtc}))

    # ─── #8 BRADY/TACHY (population-adjusted) ────────────────────────
    if hr_bpm < P['brady_normal'] and hr_bpm >= P['brady_concern']:
        alerts.append(_alert('Brady', 'low', 'medium',
            f'Resting HR {hr_bpm:.0f} bpm — bradycardia for {P["label"]}.',
            'Normal for trained athletes. Monitor if new finding or symptomatic.',
            {'hr': hr_bpm, 'threshold': P['brady_normal']}))
    elif hr_bpm < P['brady_concern']:
        alerts.append(_alert('Brady', 'warning', 'high',
            f'Resting HR {hr_bpm:.0f} bpm — below concern threshold '
            f'{P["brady_concern"]} for {P["label"]}.',
            'Consult a sports cardiologist.',
            {'hr': hr_bpm}))
    elif hr_bpm > P['extreme_tachy']:
        alerts.append(_alert('Tachy', 'critical', 'high',
            f'HR {hr_bpm:.0f} bpm exceeds safe limit.',
            'Seek immediate medical evaluation if at rest.',
            {'hr': hr_bpm}))
    elif hr_bpm > P['tachy_threshold']:
        alerts.append(_alert('Tachy', 'low', 'high',
            f'HR {hr_bpm:.0f} bpm — tachycardia for {P["label"]}.',
            'Consider rest, hydration status, and recent activity.',
            {'hr': hr_bpm}))

    return alerts


def _alert(cond, sev, conf, msg, rec, evidence):
    return {
        'condition': cond,
        'severity': sev,
        'confidence': conf,
        'icd10': ICD10.get(cond, ''),
        'message': msg,
        'recommendation': rec,
        'evidence': evidence,
    }


# ── Classification label (for the dashboard header) ─────────────────────
def primary_classification(alerts, hr, hrv, profile='athlete'):
    """Returns (label, severity) for the prominent badge."""
    if not alerts:
        hr_bpm = hr['mean_hr_bpm']
        cv = hrv.get('cv_rr', 0)
        P = PROFILES[profile]
        if hr_bpm < P['brady_normal']:
            return ('Sinus Bradycardia', 'ok')
        if hr_bpm > P['tachy_threshold']:
            return ('Sinus Tachycardia', 'ok')
        if cv > 0.15:
            return ('Irregular Rhythm', 'low')
        return ('Normal Sinus Rhythm', 'ok')
    critical = [a for a in alerts if a['severity'] == 'critical']
    if critical:
        return (critical[0]['condition'] + '-Suspect', 'critical')
    return (alerts[0]['condition'] + '-Suspect', alerts[0]['severity'])


# ── Recovery score (athlete only, suppressed on any alert) ───────────────
def recovery_score(current, historical, profile='athlete', alerts=None):
    if profile != 'athlete':
        return {'score': None, 'zone': 'N/A', 'reason': 'not applicable (General profile)'}
    if alerts:
        return {'score': None, 'zone': 'N/A',
                'reason': f'suppressed — active cardiac alert ({alerts[0]["condition"]})'}

    c_rmssd = (current.get('hrv_metrics') or {}).get('rmssd_ms', 0)
    c_hr = (current.get('hr_metrics') or {}).get('mean_hr_bpm', 70)
    hist = [(h.get('hrv_metrics') or {}).get('rmssd_ms', 0) for h in (historical or [])[-7:]]
    baseline = sum(hist) / len(hist) if hist else 45
    ratio = c_rmssd / baseline if baseline else 0

    rmssd_pts = min(62, max(5, ratio * 50))
    if c_hr < 58: hr_pts = 22
    elif c_hr < 63: hr_pts = 19
    elif c_hr < 68: hr_pts = 15
    elif c_hr < 73: hr_pts = 11
    elif c_hr < 80: hr_pts = 7
    else: hr_pts = 4
    if ratio >= 1: trend_pts = 18
    elif ratio >= 0.8: trend_pts = 14
    elif ratio >= 0.6: trend_pts = 9
    else: trend_pts = 4

    score = max(8, min(98, round(rmssd_pts + hr_pts + trend_pts)))
    if score >= 80: zone = 'Peak'
    elif score >= 65: zone = 'Good'
    elif score >= 45: zone = 'Moderate'
    elif score >= 30: zone = 'Poor'
    else: zone = 'Rest'
    return {'score': score, 'zone': zone, 'baseline': round(baseline, 1),
            'ratio': round(ratio, 2)}


# ── Top-level analyze() — orchestrates one session ──────────────────────
def analyze_session(rr_intervals, profile='athlete',
                    device_name=None, device_class=None,
                    polar_question_marks=False, apple_hr_zero=False):
    hr = compute_hr(rr_intervals)
    hrv = compute_hrv(rr_intervals)
    alerts = classify(rr_intervals, hr, hrv, profile,
                      device_name, device_class,
                      polar_question_marks, apple_hr_zero)
    label, sev = primary_classification(alerts, hr, hrv, profile)
    qtc = estimate_qtc(hr['mean_hr_bpm']) if hr else None
    return {
        'hr_metrics': hr,
        'hrv_metrics': hrv,
        'alerts': alerts,
        'classification': {'label': label, 'severity': sev},
        'qtc_ms': qtc,
        'profile': profile,
        'device': device_name,
        'device_classification': device_class,
    }


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('Usage: analyze_ecg_v3.py <parsed_data.json> [profile]')
        sys.exit(1)
    with open(sys.argv[1]) as f:
        data = json.load(f)
    profile = sys.argv[2] if len(sys.argv) > 2 else 'athlete'
    sessions = data.get('sessions', [])
    sessions.sort(key=lambda s: s.get('timestamp', ''))
    analysed = []
    for s in sessions:
        rr = s.get('rr_intervals') or []
        if not rr and s.get('hr') and s.get('rmssd'):
            # Synthesise RR from reported HR + RMSSD (PDF path)
            mean_rr = 60000.0 / s['hr']
            n = max(30, int(s.get('duration_s', 60)))
            rr = [mean_rr] * n  # naïve reconstruction
        a = analyze_session(rr, profile,
                            s.get('device'), s.get('device_classification'),
                            s.get('polar_question_marks', False),
                            s.get('apple_hr_zero', False))
        a['timestamp'] = s.get('timestamp')
        analysed.append(a)
    current = analysed[-1] if analysed else {}
    historical = analysed[:-1] if len(analysed) > 1 else []
    rec = recovery_score(current, historical, profile,
                         current.get('alerts'))
    current['recovery'] = rec
    out = {
        'athlete_name': data.get('athlete_name', 'Athlete'),
        'profile': profile,
        'current_session': current,
        'historical_sessions': historical,
        'has_critical_alerts': any(
            a['severity'] == 'critical' for a in current.get('alerts', [])
        ),
    }
    print(json.dumps(out, indent=2, default=str))
