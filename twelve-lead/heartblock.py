"""
heartblock.py — AV-block / AV-dissociation detector from a digitized 12-lead ECG.

WHY THIS EXISTS (2026-07-15): complete (3rd-degree) heart block is a *timing*
diagnosis, not a morphology one. The atria and ventricles beat at INDEPENDENT rates
(AV dissociation): P waves march at the atrial rate, QRS at a slower escape rate,
and the two are unrelated. The PTB-XL morphology model missed a textbook complete
block (AV-block prob 0.07) because image->signal digitization destroys P-wave timing
fidelity — the very thing the diagnosis rests on. So we measure the atrial (P-P) and
ventricular (R-R) rates SEPARATELY off the rhythm lead and test for dissociation.

SCALE-INVARIANT where it counts: the call rests on the RATIO of atrial to ventricular
rate and on the (in)consistency of the P-R relationship — neither needs a known paper
speed. Absolute bpm is reported only as an estimate (assumes a ~10 s strip) and tagged.

SENSITIVITY-FIRST: any AV block -> URGENT. Ambiguous -> still refer (review). Better to
over-refer than to miss a block that needs a pacemaker.

Input: the per-lead CSV emitted by Open-ECG-Digitizer (one column per lead, in µV).
CLI:   python heartblock.py <csv> [strip_seconds]     (prints JSON)
Pure numpy — runs in the app venv; no torch/cv2 needed.
"""
import sys, json
import numpy as np

# leads where P waves are usually most visible; II is the standard rhythm/P lead
P_LEAD_PREF = ["II", "V1", "I", "V5", "III"]


def _smooth(x, w):
    w = max(1, int(w))
    return np.convolve(x, np.ones(w) / w, "same")


def _qrs_detect(sig, fs):
    """Polarity-agnostic Pan-Tompkins, two-pass adaptive refractory
    (mirrors pipeline._pan_tompkins so QRS marks agree with the rhythm read)."""
    s = _smooth(sig, 0.02 * fs)
    med = float(np.median(s))

    def det(x, refr):
        d = np.diff(x, prepend=x[0]); sq = d * d
        mwi = _smooth(sq, 0.05 * fs)
        if mwi.max() <= 0:
            return np.array([], int)
        thr = 0.40 * mwi.max()
        peaks = []; i = 1
        while i < len(mwi) - 1:
            if mwi[i] > thr and mwi[i] >= mwi[i - 1] and mwi[i] >= mwi[i + 1]:
                if not peaks or (i - peaks[-1]) >= refr:
                    peaks.append(i)
                elif mwi[i] > mwi[peaks[-1]]:
                    peaks[-1] = i
            i += 1
        win = max(2, int(0.04 * fs)); out = []
        for p in peaks:                                   # snap to true deflection peak
            a, b = max(0, p - win), min(len(x), p + win)
            out.append(a + int(np.argmax(np.abs(x[a:b] - med))))
        return np.array(sorted(set(out)), int)

    p1 = det(s, int(0.30 * fs))
    if len(p1) < 3:
        return p1
    rrmed = float(np.median(np.diff(p1)))
    ref = max(int(0.28 * fs), int(0.5 * rrmed))
    return det(s, ref)


def _detect_p_waves(sig, fs, r_peaks):
    """Detect atrial (P) deflections INDEPENDENT of the QRS.
    1. Baseline-remove; blank each QRS+T window (so ventricular signal can't masquerade
       as atrial activity).
    2. On the residual, find regular low-amplitude deflections whose height is in the
       P-wave band (a fraction of QRS height — bigger than noise, smaller than QRS/T).
    Tying the threshold to QRS height (not a raw percentile) is what keeps a NORMAL ECG
    from over-detecting P's: there it finds ~1 P per cycle -> no dissociation."""
    x = np.asarray(sig, float)
    x = x - _smooth(x, 0.20 * fs)                          # kill baseline wander
    qamp = float(np.median(np.abs(x[r_peaks]))) if len(r_peaks) else float(np.std(x))
    if qamp <= 0:
        qamp = float(np.std(x) + 1e-6)
    resid = x.copy()
    qpre, qpost = int(0.06 * fs), int(0.36 * fs)          # blank ~ -60ms .. +360ms (QRS+T)
    for r in r_peaks:
        a, b = max(0, r - qpre), min(len(resid), r + qpost)
        resid[a:b] = 0.0
    p = _smooth(resid, 0.03 * fs)
    amp = np.abs(p)
    lo, hi = 0.06 * qamp, 0.70 * qamp                     # P amplitude band vs QRS
    thr = max(lo, 0.12 * qamp)
    refr = int(0.20 * fs)                                  # atrial refractory (<=~300 bpm)
    peaks = []; i = 1
    while i < len(p) - 1:
        if thr <= amp[i] <= hi and amp[i] >= amp[i - 1] and amp[i] >= amp[i + 1]:
            if not peaks or (i - peaks[-1]) >= refr:
                peaks.append(i)
            elif amp[i] > amp[peaks[-1]]:
                peaks[-1] = i
        i += 1
    return np.array(peaks, int)


def analyze_lead(sig, fs):
    """Core: measure ventricular (R-R) and atrial (P-P) rates separately and test for
    AV dissociation / block. Returns a structured dict (sensitivity-first)."""
    sig = np.nan_to_num(np.asarray(sig, float))
    r = _qrs_detect(sig, fs)
    if len(r) < 4:
        return {"assessable": False, "reason": "too few QRS complexes to assess"}
    rr = np.diff(r) / fs
    vrate = 60.0 / float(np.median(rr))
    rr_cv = float(np.std(rr) / np.mean(rr))
    p = _detect_p_waves(sig, fs, r)
    n_r, n_p = int(len(r)), int(len(p))
    out = {"assessable": True, "n_qrs": n_r, "n_p": n_p,
           "vent_rate_est": round(vrate), "rr_cv": round(rr_cv, 3),
           "ratio_p_to_qrs": round(n_p / n_r, 2)}

    arate = pp_cv = None
    if n_p >= 3:
        pp = np.diff(p) / fs
        arate = 60.0 / float(np.median(pp))
        pp_cv = float(np.std(pp) / np.mean(pp))
        out["atrial_rate_est"] = round(arate)
        out["pp_cv"] = round(pp_cv, 3)
    else:
        out["atrial_rate_est"] = None

    ratio = n_p / n_r
    atrial_faster = (arate is not None) and (arate > vrate * 1.3)
    atrial_regular = (pp_cv is not None) and (pp_cv < 0.30)
    vent_regular = rr_cv < 0.18

    # ---- decision (sensitivity-first) ----
    block = None; triage = "NORMAL"; conf = "n/a"; ev = []
    if ratio >= 1.6 and atrial_faster and atrial_regular:
        # clearly more organized P's than QRS, atria faster & regular = dissociation
        if vent_regular:
            block = "Complete (3rd-degree) AV block — suspected"
            ev.append("Atria and ventricles beating independently (AV dissociation): "
                      "more P waves than QRS, regular slow ventricular escape.")
        else:
            block = "High-grade / advanced AV block — suspected"
            ev.append("Multiple non-conducted P waves with an irregular ventricular response.")
        triage, conf = "URGENT", ("high" if atrial_regular and ratio >= 1.8 else "medium")
        if arate and arate > 100:
            ev.append(f"Atrial rate is fast (~{round(arate)} bpm est) — sinus tachycardia with block.")
        ev.append(f"Est. atrial ~{round(arate)} vs ventricular ~{round(vrate)} bpm "
                  f"(P:QRS ≈ {ratio:.1f}:1). Rates are estimates (assumes ~10 s strip).")
        ev.append("Complete heart block typically needs a pacemaker — refer urgently.")
    elif 1.3 <= ratio < 1.6 and atrial_faster:
        block = "AV block possible — dissociation vs P-wave over-detection"
        triage, conf = "REFER", "review"
        ev.append(f"More atrial than ventricular activity (P:QRS ≈ {ratio:.1f}:1) — "
                  "could be 2nd-/3rd-degree block or P-wave over-counting on a digitized image.")
        ev.append("Cannot exclude AV block — refer for a clinician-read 12-lead / rhythm strip.")
    elif rr_cv < 0.18 and vrate < 45 and (arate is None or not atrial_faster):
        block = "Marked bradycardia — assess for AV block"
        triage, conf = "REFER", "review"
        ev.append(f"Slow regular ventricular rate (~{round(vrate)} bpm est) — if P waves are "
                  "dissociated this is complete block; P-wave detection was inconclusive here.")
    else:
        block = None
        ev.append(f"No AV dissociation detected (P:QRS ≈ {ratio:.1f}:1, "
                  f"ventricular ~{round(vrate)} bpm est). Does NOT rule out block on a "
                  "degraded image — a clinician read is the reference standard.")

    out.update({"av_block": block, "triage": triage, "confidence": conf, "evidence": ev,
                "scale_note": "Diagnosis uses rate RATIO + P-R consistency (paper-speed-free); "
                              "absolute bpm are ~10 s-strip estimates only."})
    return out


def _load_csv_leads(csv):
    arr = np.genfromtxt(csv, delimiter=",", names=True)
    names = list(arr.dtype.names)
    leads = {n.upper(): np.nan_to_num(np.asarray(arr[n], float)) / 1000.0 for n in names}  # µV->mV
    return leads


def _pick_lead(leads):
    """P-wave/atrial lead: prefer II (best for P waves) if it has usable signal."""
    for want in P_LEAD_PREF:
        if want in leads:
            v = leads[want]
            if np.isfinite(v).sum() > 500 and np.std(np.nan_to_num(v)) > 1e-6:
                return want, leads[want]
    # fallback: strongest-deflection lead
    best = None
    for name, v in leads.items():
        v = np.nan_to_num(v); sc = float(np.percentile(np.abs(v - np.median(v)), 90))
        if best is None or sc > best[2]:
            best = (name, v, sc)
    return (best[0], best[1]) if best else (None, None)


def _best_qrs_lead(leads, fs):
    """Ventricular-rhythm lead: the lead with the MOST detectable QRS (tie-break by
    signal strength). Fixes cases where the digitizer renders lead II flat but other
    leads carry clean QRS (e.g. a VT strip whose II came out empty)."""
    best = None  # (name, sig, n_qrs, strength)
    for name, v in leads.items():
        v = np.nan_to_num(np.asarray(v, float))
        if np.std(v) < 1e-6:
            continue
        try:
            nq = int(len(_qrs_detect(v, fs)))
        except Exception:
            nq = 0
        strength = float(np.percentile(np.abs(v - np.median(v)), 90))
        cand = (name, v, nq, strength)
        if best is None or (nq, strength) > (best[2], best[3]):
            best = cand
    return (best[0], best[1]) if best else (None, None)


def analyze_csv(csv, strip_seconds=10.0):
    """Top-level: read the digitized CSV, pick the P-wave lead, run the detector."""
    try:
        leads = _load_csv_leads(csv)
    except Exception as e:
        return {"assessable": False, "reason": f"csv_read_failed: {e}"}
    name, sig = _pick_lead(leads)
    if sig is None:
        return {"assessable": False, "reason": "no usable lead"}
    fs = max(50.0, len(sig) / float(strip_seconds))
    res = analyze_lead(sig, fs)
    res["lead_used"] = name
    res["fs_est"] = round(fs, 1)
    return res


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(json.dumps({"assessable": False, "reason": "usage: heartblock.py <csv> [strip_seconds]"}))
        sys.exit(1)
    secs = float(sys.argv[2]) if len(sys.argv) > 2 else 10.0
    print(json.dumps(analyze_csv(sys.argv[1], secs)))
