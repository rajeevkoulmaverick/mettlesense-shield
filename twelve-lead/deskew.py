"""deskew.py — auto-level a skewed ECG image before tracing. PURE cv2/numpy, offline.

Why: the digitization benchmark (tests/bench_digitize.py, 2026-07-16) showed a 2-degree tilt
collapses trace-recovery correlation from 0.94 to 0.44 — by far the biggest single failure
mode. The tracer reads the darkest pixel per column, so on a tilted strip the baseline slopes
across columns and picks up gridlines/neighbours. Correcting the tilt first fixes that.

Method: projection-variance. A correctly-levelled ECG has its ink concentrated in a few sharp
horizontal bands (baselines + gridlines), so the row-wise dark-pixel projection has HIGH
variance. Skew smears the bands, lowering the variance. We search rotation angles and keep the
one that maximises the projection variance (coarse 1-degree scan, then fine 0.1-degree). No
grid/Hough assumptions, so it works on a bare rhythm strip too.
"""
import numpy as np
import cv2


def _proj_var(binv, angle):
    h, w = binv.shape
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    rot = cv2.warpAffine(binv, M, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
    proj = rot.sum(axis=1).astype(np.float64)
    return float(np.var(proj))


def deskew_angle(gray, rng=6.0):
    """Estimate the tilt (degrees) that best levels the ECG. Positive = image rotated CCW."""
    _, binv = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # coarse 1-degree scan
    coarse = np.arange(-rng, rng + 1e-9, 1.0)
    scores = [(_proj_var(binv, a), a) for a in coarse]
    best_a = max(scores)[1]
    # fine 0.1-degree scan around the coarse best
    fine = np.arange(best_a - 1.0, best_a + 1.0 + 1e-9, 0.1)
    best_a = max((_proj_var(binv, a), a) for a in fine)[1]
    return float(best_a)


def deskew(gray, min_angle=0.8, margin=0.15):
    """Return the auto-levelled grayscale image (and the applied angle). Only rotates when the
    correction is BOTH meaningful (|angle| >= min_angle) AND clearly better than leaving the
    image as-is (projection variance rises by >margin over the 0-degree baseline). This stops
    it from spuriously rotating already-level images (which just adds resampling blur)."""
    _, binv = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    base = _proj_var(binv, 0.0)
    a = deskew_angle(gray)
    best = _proj_var(binv, a)
    if abs(a) < min_angle or base <= 0 or best < base * (1.0 + margin):
        return gray, 0.0
    h, w = gray.shape
    M = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
    out = cv2.warpAffine(gray, M, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
    return out, a


if __name__ == "__main__":
    import sys
    g = cv2.imread(sys.argv[1], cv2.IMREAD_GRAYSCALE)
    _, a = deskew(g)
    print(f"estimated skew: {a:+.2f} deg")
