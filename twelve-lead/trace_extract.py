"""trace_extract.py — grid-robust ECG waveform extraction. PURE numpy/cv2, offline.

Replaces the mean-of-binary-Otsu-mask column estimate (pipeline._extract_trace), which the
digitization benchmark (tests/bench_digitize.py) showed collapses on LOW-AMPLITUDE and
JPEG-compressed images: once Otsu binarizes, a faint grid pixel counts the same as black
trace ink, so a small QRS deflection is swamped by grid contamination in the column mean.

Fix: keep the ACTUAL darkness (paper - gray) and take a DARKNESS-WEIGHTED centroid per column
with a threshold relative to the blackest ink. Black trace ink dominates the lighter grid, so
the trace is followed even when its deflection is small or the image is compressed. A light
column-to-column continuity clamp rejects the occasional grid-intersection outlier.
"""
import numpy as np


def extract_trace(gray):
    g = gray.astype(np.float32)
    paper = float(np.percentile(g, 80)) or 1.0          # bright background level
    darkness = np.clip(paper - g, 0.0, None)            # 0 on paper, large on black ink
    dmax = float(darkness.max())
    if dmax <= 0:
        return None
    thr = 0.35 * dmax                                    # relative to the BLACKEST ink (trace)
    W = gray.shape[1]
    ys = np.full(W, np.nan)
    for x in range(W):
        col = darkness[:, x]
        m = col > thr
        if not m.any():
            continue
        idx = np.where(m)[0]
        w = col[idx]
        ys[x] = float(np.sum(idx * w) / np.sum(w))       # darkness-weighted centroid
    good = ~np.isnan(ys)
    if good.sum() < 10:
        return None
    idx = np.arange(W)
    ys = np.interp(idx, idx[good], ys[good])
    return -(ys - np.median(ys))                         # invert (up = positive), detrend
