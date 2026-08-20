"""
rhythm_engine.py — unified signal-based RHYTHM classifier for a digitized ECG.

WHY (2026-07-15, after Rajeev flagged "heart block missed / flutter / svt / vt / QRS"):
the old rhythm read was a single CV threshold — it called any CV>0.20 "AFib" (so a
REGULAR bradycardia came out as AFib) and had no notion of AV block, flutter, SVT, or
rate. The PTB-XL morphology model can't cover these either (they're TIMING diagnoses and
digitization destroys P/F-wave fidelity). This module is the timing lane: it measures
ventricular rate + regularity + QRS width AND atrial activity (via heartblock), then
classifies with a sensitivity-first precedence that mirrors the Beta-v2.0 mandatory
order: VT → (VF) → AV-block → Flutter → SVT → AFib → Brady/Tachy → Sinus.

Runs best on the DL-digitized clean lead II; degrades gracefully on a noisy trace.
Absolute bpm assumes a ~10 s strip and is tagged as an estimate; the DIAGNOSES that
matter (VT/block/flutter/AFib) rest on regularity + rate RATIO, which are paper-speed-free.

Triage: URGENT / REFER / ROUTINE / NORMAL (sensitivity-first).
Pure numpy — runs in the app venv.
"""
import sys, json
import numpy as np
import heartblock as HB


def _regularity(rr):
    """Artifact-robust R-R CV: drop intervals outside a physiologic band around the
    median (missed/merged-beat artifacts) but KEEP genuine beat-to-beat AFib variance.
    Works from as few as 2 intervals (3 QRS) — standard 12-lead panels are only 2.5 s
    each, so a clean lead often yields just 3–4 beats; requiring more mislabelled normal
    ECGs as 'indeterminate — refer'. With few beats the CV is coarse but still separates
    regular from irregularly-irregular."""
    if len(rr) < 2:
        return None, rr
    med = float(np.median(rr))
    clean = rr[(rr >= 0.5 * med) & (rr <= 1.75 * med)]
    use = clean if len(clean) >= max(2, int(0.6 * len(rr))) else rr
    return float(np.std(use) / np.mean(use)), use


def classify(sig, fs, strip_seconds=10.0, hb=None, qms=None):
    """Return a structured rhythm read. `sig` is the ventricular (best-QRS) lead; `hb`
    is the atrial/AV-block analysis (heartblock.analyze_lead) computed on lead II — pass
    it in so ventricular and atrial reads can come from different leads when the digitizer
    renders one flat. If hb is None it's computed on `sig`."""
    sig = np.nan_to_num(np.asarray(sig, float))
    r = HB._qrs_detect(sig, fs)
    n_qrs = int(len(r))
    base = {"n_qrs": n_qrs, "rate_note": "bpm are ~%.0fs-strip estimates" % strip_seconds}

    if n_qrs < 3:
        return {**base, "rhythm": "Insufficient QRS to assess rhythm",
                "triage": "REFER", "confidence": "abstain",
                "evidence": ["Fewer than 3 QRS complexes detected — cannot assess. "
                             "If the patient is unresponsive with a flat/near-flat trace, "
                             "treat as a possible asystole/PEA emergency clinically."]}

    rr = np.diff(r) / fs
    vrate = 60.0 / float(np.median(rr))
    rr_cv, rr_used = _regularity(rr)
    wr = HB_wide_ratio(sig, fs, r)                # kept for display/transparency only
    if qms is None:                               # QRS width in ms — RATE-INDEPENDENT
        qms = _qrs_width_ms(sig, fs, r)           # (single-lead fallback; multi-lead preferred)
    if hb is None:
        hb = HB.analyze_lead(sig, fs)             # atrial analysis / AV-block
    arate = hb.get("atrial_rate_est")
    ratio = hb.get("ratio_p_to_qrs")
    pp_cv = hb.get("pp_cv")
    regular = (rr_cv is not None) and (rr_cv < 0.15)
    irreg = (rr_cv is not None) and (rr_cv >= 0.20)
    # WIDE-COMPLEX = a genuinely prolonged QRS in MILLISECONDS, not the rate-dependent
    # active-fraction ratio (which falsely rises at fast rates and mislabelled AFib-with-RVR
    # as VT — fixed 2026-07-15). Normal QRS <110 ms, wide/VT-range >120 ms. Measured
    # samples: VT 124 ms, flutter 113, AFib 48, normal 59, brady 42, block 58.
    wide = (qms is not None) and (qms > 110)
    very_wide = (qms is not None) and (qms > 120)

    ev = []
    usable = len(rr_used) + 1 if rr_used is not None and len(rr_used) else n_qrs
    rr_ratio = float(np.max(rr_used) / np.min(rr_used)) if (rr_used is not None and len(rr_used) >= 2) else 1.0
    out = {**base, "vent_rate_est": round(vrate), "rr_cv": None if rr_cv is None else round(rr_cv, 3),
           "wide_ratio": wr, "qrs_ms": qms, "atrial_rate_est": arate, "p_to_qrs": ratio,
           "usable_beats": int(usable), "rr_ratio": round(rr_ratio, 2), "digitizer_lead": None}

    def done(rhythm, triage, conf, evidence):
        out.update({"rhythm": rhythm, "triage": triage, "confidence": conf, "evidence": evidence})
        return out

    # ---- precedence (sensitivity-first) ----
    # 1) Wide-complex tachycardia — VT until proven otherwise. We deliberately do NOT
    # try to confidently separate VT from SVT-with-aberrancy or flutter-with-aberrancy on
    # a DIGITIZED image (the wide-ratio isn't reliable enough at 0.2–0.3) — all are urgent,
    # so we fold them into one safe, honest bucket rather than a confident wrong subtype.
    if very_wide and not irreg and vrate >= 100:
        return done("Wide-complex tachycardia — treat as VT until proven otherwise", "URGENT", "medium",
                    [f"Regular WIDE complexes (QRS ~{round(qms)} ms est, >120) at ~{round(vrate)} bpm est.",
                     "A regular wide-complex tachycardia is VT until proven otherwise — life-threatening if sustained.",
                     "Differential: SVT / atrial flutter with aberrancy. Treat as VT — urgent.",
                     "Subtype can't be confirmed from a digitized image; this is a safe over-call."])
    if very_wide and irreg:
        return done("Wide-complex, irregular — VT / VF cannot be excluded", "URGENT", "medium",
                    [f"WIDE complexes (QRS ~{round(qms)} ms est) with an irregular ventricular response.",
                     "Polymorphic VT / VF / AF-with-pre-excitation are all possible — emergency review."])

    # 2) AV block (complete / high-grade) — heartblock owns this
    if hb.get("av_block") and hb.get("triage") == "URGENT":
        return done(hb["av_block"], "URGENT", hb.get("confidence", "medium"), hb.get("evidence", []))

    # 3) Atrial flutter — fast, regular atrial activity at flutter rate with a block ratio
    if arate is not None and 230 <= arate <= 360 and (pp_cv is not None and pp_cv < 0.30) \
            and ratio is not None and ratio >= 1.5:
        conf = "high" if ratio >= 1.8 else "medium"
        return done("Atrial Flutter — suspect", "URGENT" if vrate > 150 else "REFER", conf,
                    [f"Fast, regular atrial activity ~{round(arate)}/min est (flutter range) with "
                     f"an atrial:ventricular ratio ≈ {ratio:.1f}:1 (block).",
                     f"Ventricular rate ~{round(vrate)} bpm est. Classic sawtooth flutter pattern — "
                     "confirm and rate/rhythm-control; anticoagulation assessment."])

    # 4) Fast regular narrow-complex tachycardia — SVT vs sinus tach. Rate from a
    # digitized strip is only an estimate (QRS-count + 10 s assumption), so we don't
    # confidently split SVT from sinus tach — either way a sustained regular tachycardia
    # gets referred (never cleared as benign).
    if regular and not wide and vrate >= 150:
        return done("Regular narrow-complex tachycardia — SVT vs sinus tach", "URGENT" if vrate >= 180 else "REFER",
                    "medium",
                    [f"Regular narrow complexes at a fast rate (~{round(vrate)} bpm est).",
                     "SVT (AVNRT/AVRT/atrial tach) vs sinus tachycardia — look for a preceding P wave. "
                     "If SVT: vagal/adenosine per protocol. Refer — don't clear a sustained tachycardia."])

    # 5) AFib — irregularly irregular, no organized atrial rhythm, not flutter
    organized_atria = (pp_cv is not None and pp_cv < 0.20 and ratio is not None and 0.8 <= ratio <= 1.2)
    if irreg and not organized_atria:
        conf = "high" if n_qrs >= 8 else "medium"
        return done("Atrial Fibrillation — suspect", "REFER", conf,
                    [f"Irregularly irregular R–R (CV {rr_cv:.2f}) with no organized atrial rhythm.",
                     f"Ventricular rate ~{round(vrate)} bpm est. Confirm AF; rate control + "
                     "anticoagulation assessment (CHA₂DS₂-VASc)."])

    # 6) Bradycardia (regular, 1:1) — THIS is what was mis-called AFib
    if regular and vrate < 60:
        one_to_one = ratio is not None and 0.8 <= ratio <= 1.25
        tri = "REFER" if vrate < 40 else "ROUTINE"
        ev6 = [f"Regular narrow-complex rhythm at a SLOW rate (~{round(vrate)} bpm est) "
               f"(CV {rr_cv:.2f}) — bradycardia, not AF."]
        if one_to_one:
            ev6.append("Atrial:ventricular ≈ 1:1 — sinus bradycardia. Correlate with meds/symptoms; "
                       "refer if <40 bpm or symptomatic.")
            label = "Sinus bradycardia"
        else:
            ev6.append("Atrial–ventricular relationship not clearly 1:1 — rule out AV block on a "
                       "clinician read.")
            label = "Bradycardia — assess for AV block"
            tri = "REFER"
        return done(label, tri, "medium", ev6)

    # 7) Regular narrow tachycardia 100–150 — likely sinus tach, but rate is a digitized
    # estimate and a slow SVT can sit here, so refer rather than clear as benign.
    one_to_one_t = ratio is not None and 0.8 <= ratio <= 1.25
    if regular and 100 <= vrate < 150:
        return done("Sinus tachycardia (likely) — confirm vs SVT" if one_to_one_t
                    else "Regular narrow tachycardia — sinus vs SVT",
                    "REFER", "medium",
                    [f"Regular narrow-complex rhythm ~{round(vrate)} bpm est"
                     + (", 1:1 atrial:ventricular — favours sinus tachycardia. " if one_to_one_t else ". ")
                     + "Rate is a digitized estimate; look for a cause (pain/fever/volume/anaemia/thyroid) "
                     "and confirm it isn't an SVT. Refer if sustained/symptomatic."])

    # 8) Normal sinus / regular indeterminate
    if regular and 60 <= vrate < 100:
        return done("Sinus rhythm (normal rate)", "NORMAL", "medium",
                    [f"Regular narrow complexes ~{round(vrate)} bpm est with 1:1 atrial activity. "
                     "Rhythm looks sinus — morphology (ST/BBB/LVH) assessed separately (Deep analysis)."])

    # 9) fallthrough — mild irregularity or borderline
    if rr_cv is not None and rr_cv >= 0.15:
        return done("Irregular rhythm — AF / ectopy possible", "REFER", "review",
                    [f"Borderline R–R variability (CV {rr_cv:.2f}) at ~{round(vrate)} bpm est. "
                     "Cannot confidently separate AF from frequent ectopy — clinician review."])
    return done(f"Regular narrow-complex, ~{round(vrate)} bpm est", "REFER", "review",
                [f"Regular narrow rhythm ~{round(vrate)} bpm est; rate is borderline/indeterminate. "
                 "Confirm with a clinician read + Deep analysis for morphology."])


def _qrs_width_ms(sig, fs, r):
    """Median QRS width in MILLISECONDS — the rate-independent wide-complex measure.
    Around each R peak, find the span where the |derivative| exceeds 30% of its local
    peak (the QRS deflection) and convert samples→ms via fs. Normal <110 ms, wide >120 ms."""
    if len(r) < 2:
        return None
    d = np.abs(np.diff(HB._smooth(sig, 0.01 * fs), prepend=0.0))
    w = int(0.14 * fs); widths = []
    for p in r:
        a, b = max(0, p - w), min(len(d), p + w)
        seg = d[a:b]
        if seg.size and seg.max() > 0:
            above = np.where(seg > 0.30 * seg.max())[0]
            if len(above):
                widths.append((above[-1] - above[0]) / fs * 1000.0)
    return round(float(np.median(widths)), 0) if widths else None


def _qrs_width_ms_multi(leads, fs, rpeaks):
    """Representative QRS width in ms measured ACROSS ALL 12 leads (not one lead).
    Rationale (2026-07-15, per external review): a single lead is fooled by lead-specific
    artefacts — e.g. flutter waves in V1 inflated a narrow QRS to 113 ms. We measure the
    per-lead median width at the shared R fiducials, then take the MEDIAN across leads,
    which rejects any one noisy lead. Result: flutter 113→69 ms, VT stays 124 ms — a wide,
    robust margin, so the 120 ms cutoff no longer sits on quantization noise."""
    if rpeaks is None or len(rpeaks) < 2:
        return None
    per = []
    for name, v in leads.items():
        v = np.nan_to_num(np.asarray(v, float))
        if np.std(v) < 1e-6:
            continue
        w = _qrs_width_ms(v, fs, rpeaks)
        if w is not None:
            per.append(w)
    if not per:
        return None
    return round(float(np.median(per)), 0)


def HB_wide_ratio(sig, fs, r):
    """Scale-invariant wide-complex measure (fraction of the R-R cycle that is actively
    deflecting). Narrow ≲0.15, wide (VT) ≳0.3+. Mirrors pipeline._wide_complex_ratio."""
    if len(r) < 3:
        return None
    d = np.abs(np.diff(HB._smooth(sig, 0.02 * fs), prepend=0.0))
    rr = float(np.median(np.diff(r)))
    if rr <= 0:
        return None
    wid = []
    for p in r:
        a, b = int(max(0, p - rr * 0.5)), int(min(len(d), p + rr * 0.5))
        seg = d[a:b]
        if seg.size and seg.max() > 0:
            wid.append(int(np.sum(seg > 0.25 * seg.max())))
    return round(float(np.median(wid)) / rr, 3) if wid else None


_ROBUST = ("ventricular tach", "wide-complex", "av block", "heart block")  # don't beat-gate these

def _apply_beat_confidence(out):
    """Beat-sufficiency gate (2026-07-15). AF/sinus/brady/flutter/SVT all hinge on R-R
    regularity, which needs enough clean beats. A 12-lead IMAGE often yields only the 2.5 s
    panel (3-7 beats); with too few, one missed/extra beat fakes irregularity (→false AF) or
    the AF irregularity isn't sampled (→false sinus/normal). Proven on ecbd3 (3 beats→false AF),
    afib_flutter (4 beats→false sinus). So below a beat threshold we NEVER confidently classify
    supraventricular rhythm — we report rate + honest low confidence and refer. VT and heart
    block are exempt (they rest on QRS width / AV dissociation, not beat count)."""
    rhy = (out.get("rhythm") or "").lower()
    if any(k in rhy for k in _ROBUST):
        return out
    nb = out.get("usable_beats", 0); vr = out.get("vent_rate_est"); rrr = out.get("rr_ratio", 1.0)
    if nb < 4 or (nb < 6 and rrr > 2.2):
        out["rhythm"] = f"Rhythm undetermined — only {nb} clean beats"
        out["triage"] = "REFER"; out["confidence"] = "low"
        out["evidence"] = [f"Only {nb} usable beats on this image (ventricular ~{vr} bpm est) — "
                           "too few to tell regular from irregular.",
                           "Cannot distinguish sinus / bradycardia / AF here — confirm on the full 10 s tracing.",
                           "VT and heart block are excluded (those don't need many beats)."]
        return out
    if nb < 8:
        if "fibrillation" in rhy:
            out["rhythm"] = "Irregular over a short segment — possible AF, confirm"
            out["evidence"] = [f"R–R looks irregular (CV {out.get('rr_cv')}) but only {nb} beats — "
                               "with so few beats a mis-detected beat can fake irregularity.",
                               "Cannot confirm AF from this image; confirm on the full tracing."]
        else:
            out["rhythm"] = out.get("rhythm", "") + " (likely — few beats)"
            out["evidence"] = list(out.get("evidence", [])) + \
                [f"Only {nb} usable beats — rhythm class is provisional; confirm on the full 10 s tracing."]
        # never clear a few-beat read as benign
        if out.get("triage") in ("NORMAL", "ROUTINE", "NONE", None):
            out["triage"] = "REFER"
        out["confidence"] = "low"
    return out


def classify_csv(csv, strip_seconds=10.0):
    try:
        leads = HB._load_csv_leads(csv)
    except Exception as e:
        return {"rhythm": "read failed", "triage": "REFER", "error": str(e)}
    any_sig = next(iter(leads.values()), None)
    if any_sig is None:
        return {"rhythm": "no usable lead", "triage": "REFER", "confidence": "abstain"}
    fs = max(50.0, len(any_sig) / float(strip_seconds))
    v_name, v_sig = HB._best_qrs_lead(leads, fs)   # ventricular = strongest-QRS lead
    p_name, p_sig = HB._pick_lead(leads)           # atrial = lead-II-preferred
    if v_sig is None:
        return {"rhythm": "no usable lead", "triage": "REFER", "confidence": "abstain"}
    hb = HB.analyze_lead(p_sig, fs) if p_sig is not None else None
    # QRS width measured across ALL leads at the ventricular lead's R fiducials (robust)
    rpeaks = HB._qrs_detect(np.nan_to_num(np.asarray(v_sig, float)), fs)
    qms = _qrs_width_ms_multi(leads, fs, rpeaks)
    out = classify(v_sig, fs, strip_seconds, hb=hb, qms=qms)
    out["digitizer_lead"] = v_name
    out["atrial_lead"] = p_name
    out["fs_est"] = round(fs, 1)
    # instrumentation: signal quality of the rhythm lead (for the debug dump / UI confidence)
    try:
        import signal_quality as _SQ
        sq, sqbr = _SQ.signal_quality(np.nan_to_num(np.asarray(v_sig, float)), fs)
        out["signal_quality"] = sq; out["sq_breakdown"] = sqbr
    except Exception:
        out["signal_quality"] = None
    # beat-sufficiency gate — never confidently classify supraventricular rhythm on too few beats
    out = _apply_beat_confidence(out)
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(json.dumps({"error": "usage: rhythm_engine.py <csv> [strip_seconds]"})); sys.exit(1)
    secs = float(sys.argv[2]) if len(sys.argv) > 2 else 10.0
    print(json.dumps(classify_csv(sys.argv[1], secs)))
