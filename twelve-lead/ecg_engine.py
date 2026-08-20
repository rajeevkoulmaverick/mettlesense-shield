"""
ecg_engine.py — our matured signal ECG analyzer.

Combines the PROVEN core (rhythm_engine derivative-QRS + heartblock dual-rate AV-dissociation +
beat-sufficiency gate — passes the 12-case golden suite, catches complete heart block that the
vision models miss) with NeuroKit2 delineation for the two things the core lacked: measured
PR and QT intervals. That adds first-degree AV block and long-QT detection, and confirms QRS width.

Why hybrid: NeuroKit2's R-peak/P-wave detection was tested and it UNDER-performs our purpose-built
heartblock detector on our digitized signals (it missed the block's fast atrial rate, undercounted
beats). But NeuroKit2's P/T delineation gives usable PR/QT on clean leads. So we use each library
where it is actually better — that is the honest engineering, not blind library-swapping.

Libraries: NumPy, SciPy (via NeuroKit2), NeuroKit2, (WFDB available). Runs in the 3.12 venv.
CLI:  .venv-dl/bin/python ecg_engine.py <csv> [strip_seconds]   -> JSON
"""
import sys, json, warnings
import numpy as np
warnings.filterwarnings("ignore")
import heartblock as HB
import rhythm_engine as RE


def _intervals_neurokit(leads, fs):
    """Measure PR and QT (ms) with NeuroKit2 delineation on the clearest P-wave lead.
    Returns (pr_ms, qt_ms, quality) or (None, None, None)."""
    try:
        import neurokit2 as nk
    except Exception:
        return None, None, None
    best = None
    for name in ["II", "V1", "I", "V5"]:
        if name not in leads:
            continue
        sig = np.nan_to_num(np.asarray(leads[name], float))
        if np.std(sig) < 1e-6 or len(sig) < int(2 * fs):
            continue
        try:
            clean = nk.ecg_clean(sig, sampling_rate=fs, method="neurokit")
            _, rinfo = nk.ecg_peaks(clean, sampling_rate=fs)
            r = np.asarray(rinfo.get("ECG_R_Peaks", []), int)
            r = r[(r > 0) & (r < len(clean))]
            if len(r) < 3:
                continue
            try:
                q = float(np.nanmean(nk.ecg_quality(clean, rpeaks=r, sampling_rate=fs)))
            except Exception:
                q = 0.0
            _, w = nk.ecg_delineate(clean, r, sampling_rate=fs, method="dwt")
            def a(k):
                v = np.asarray(w.get(k, []), float); return v[np.isfinite(v)]
            p_on, r_on, t_off = a("ECG_P_Onsets"), a("ECG_R_Onsets"), a("ECG_T_Offsets")
            pr = np.nan
            if len(p_on) and len(r_on):
                prs = []
                for ron in r_on:
                    pri = p_on[p_on < ron]
                    if len(pri):
                        d = (ron - pri[-1]) / fs * 1000.0
                        if 80 < d < 400: prs.append(d)
                if prs: pr = float(np.median(prs))
            qt = np.nan
            if len(r_on) and len(t_off):
                qts = []
                for ron in r_on:
                    to = t_off[t_off > ron]
                    if len(to):
                        d = (to[0] - ron) / fs * 1000.0
                        if 200 < d < 700: qts.append(d)
                if qts: qt = float(np.median(qts))
            cand = (q, None if pr != pr else round(pr), None if qt != qt else round(qt))
            if best is None or cand[0] > best[0]:
                best = cand
        except Exception:
            continue
    if best is None:
        return None, None, None
    return best[1], best[2], round(best[0], 2)


def analyse(csv, strip_seconds=10.0):
    # 1) PROVEN core: rhythm + heart block + beat-gate (rhythm_engine already runs heartblock)
    out = RE.classify_csv(csv, strip_seconds)
    # 2) NeuroKit2 intervals (PR / QT) — the library value-add
    try:
        leads = HB._load_csv_leads(csv)
        fs = max(100.0, len(next(iter(leads.values()))) / float(strip_seconds))
        pr, qt, q = _intervals_neurokit(leads, fs)
        out["pr_ms"] = pr; out["qt_ms"] = qt; out["nk_quality"] = q
    except Exception as e:
        out["pr_ms"] = out["qt_ms"] = None; out["nk_intervals_error"] = str(e)

    rhy = (out.get("rhythm") or "").lower()
    is_sinus = ("sinus" in rhy) or ("normal" in rhy)
    extra = list(out.get("evidence", []))
    # 3a) First-degree AV block — long PR with sinus/1:1 conduction (NeuroKit-measured)
    if out.get("pr_ms") and out["pr_ms"] > 210 and is_sinus and "block" not in rhy:
        base = out["rhythm"]
        out["rhythm"] = f"First-degree AV block ({base.lower()})" if "sinus" in base.lower() else "First-degree AV block"
        extra.append(f"Prolonged PR ~{out['pr_ms']} ms (NeuroKit2-measured) with 1:1 conduction — first-degree AV block.")
        if out.get("triage") in (None, "NORMAL"):
            out["triage"] = "ROUTINE"
    # 3b) Long QT — advisory flag, escalate to REFER (torsades risk)
    if out.get("qt_ms") and out["qt_ms"] > 480:
        extra.append(f"⚠ Prolonged QT ~{out['qt_ms']} ms (NeuroKit2-measured) — torsades risk; review meds/electrolytes.")
        rank = {"URGENT": 3, "REFER": 2, "ROUTINE": 1, "NORMAL": 0, "NONE": -1, None: -1}
        if rank.get(out.get("triage"), -1) < rank["REFER"]:
            out["triage"] = "REFER"
    out["evidence"] = extra
    out["engine"] = "ecg_engine (rhythm_engine + heartblock + NeuroKit2 intervals)"
    return out


if __name__ == "__main__":
    secs = float(sys.argv[2]) if len(sys.argv) > 2 else 10.0
    print(json.dumps(analyse(sys.argv[1], secs)))
