"""
signal_quality.py — Signal Quality Score (SQS) for a digitized ECG lead.

Design (agreed with the external review, 2026-07-15): confidence must be computed
BEFORE the rhythm classifier runs. If the digitized signal is poor, every downstream
metric (RR, CV) is meaningless, so we must refuse to classify rather than emit a
confident wrong rhythm. SQS ∈ [0,1] is built from:
  - QRS-template correlation   (are the beats real, consistent QRS complexes?)  ← primary
  - beat-count adequacy        (enough beats to say anything)
  - baseline stability         (low-frequency drift)
  - clipping                   (rail-to-rail saturation)
  - flat/missing trace         (dead segments)
When SQS < GATE, the caller returns "rhythm cannot be reliably determined from this image".

Pure numpy. Reused by rhythm_engine (lead selection + gate).
"""
import numpy as np
import heartblock as HB

GATE = 0.55   # below this, do not attempt a rhythm classification

def _beats_matrix(sig, fs, r):
    """Stack fixed windows around each R peak into a matrix (n_beats x win)."""
    half = int(0.13 * fs)
    beats = []
    for p in r:
        a, b = p - half, p + half
        if a < 0 or b > len(sig):
            continue
        seg = sig[a:b].astype(float)
        seg = seg - seg.mean()
        n = np.linalg.norm(seg)
        if n > 1e-9:
            beats.append(seg / n)
    return np.array(beats) if beats else None

def _template_corr(sig, fs, r):
    """Median correlation of each beat to the median beat template. Clean, consistent
    QRS → high (>0.8). Noise / overlaid traces / T-waves-as-R → low."""
    B = _beats_matrix(sig, fs, r)
    if B is None or len(B) < 2:
        return 0.0
    B = B[np.isfinite(B).all(axis=1)]              # drop any non-finite beat rows
    if len(B) < 2:
        return 0.0
    templ = np.median(B, axis=0); tn = np.linalg.norm(templ)
    if tn < 1e-9:
        return 0.0
    templ = templ / tn
    with np.errstate(all="ignore"):
        corrs = np.nan_to_num(B @ templ)
    return float(np.clip(np.median(corrs), 0, 1))

def _baseline_stability(sig, fs):
    """1 = stable, →0 = heavy wander. Ratio of slow-drift amplitude to signal amplitude."""
    w = max(3, int(0.20 * fs))
    drift = np.convolve(sig, np.ones(w) / w, "same")
    s = np.std(sig) + 1e-9
    return float(np.clip(1.0 - np.std(drift) / s, 0, 1))

def _clipping(sig):
    """Fraction of samples pinned at the rails → clipped. Returns a 1=clean .. 0=clipped."""
    lo, hi = np.percentile(sig, 0.5), np.percentile(sig, 99.5)
    rng = hi - lo
    if rng < 1e-9:
        return 0.0
    at_rail = np.mean((sig <= lo + 0.01 * rng) | (sig >= hi - 0.01 * rng))
    return float(np.clip(1.0 - 4.0 * max(0.0, at_rail - 0.02), 0, 1))

def _flat_fraction(sig, fs):
    """1 = no dead segments, →0 = large flat/missing regions."""
    w = max(3, int(0.10 * fs))
    local_sd = np.array([np.std(sig[i:i+w]) for i in range(0, len(sig)-w, w)])
    if local_sd.size == 0:
        return 0.0
    thr = 0.05 * (np.std(sig) + 1e-9)
    flat = np.mean(local_sd < thr)
    return float(np.clip(1.0 - flat, 0, 1))

def signal_quality(sig, fs):
    """Return (score∈[0,1], breakdown dict). Primary driver is QRS-template correlation."""
    sig = np.nan_to_num(np.asarray(sig, float))
    if np.std(sig) < 1e-9:
        return 0.0, {"reason": "flat signal", "beats": 0}
    sig = (sig - np.median(sig)) / (np.std(sig) + 1e-9)
    r = HB._qrs_detect(sig, fs)
    nb = int(len(r))
    tcorr = _template_corr(sig, fs, r)
    base = _baseline_stability(sig, fs)
    clip = _clipping(sig)
    flat = _flat_fraction(sig, fs)
    beat_adeq = float(np.clip(nb / 6.0, 0, 1))          # ~6+ beats = full credit
    # weighted: template correlation dominates (it's the "are these real QRS" signal)
    score = (0.50 * tcorr + 0.15 * beat_adeq + 0.15 * base + 0.10 * clip + 0.10 * flat)
    return round(float(score), 3), {
        "beats": nb, "qrs_template_corr": round(tcorr, 3),
        "baseline_stability": round(base, 3), "clipping_ok": round(clip, 3),
        "trace_ok": round(flat, 3), "beat_adequacy": round(beat_adeq, 3)}

def best_lead_by_quality(leads, fs):
    """Pick the rhythm lead by SIGNAL QUALITY (highest SQS), not by assuming II."""
    best = None
    for name, v in leads.items():
        v = np.nan_to_num(np.asarray(v, float))
        if np.std(v) < 1e-6:
            continue
        s, _ = signal_quality(v, fs)
        if best is None or s > best[0]:
            best = (s, name, v)
    return (best[1], best[2], best[0]) if best else (None, None, 0.0)
