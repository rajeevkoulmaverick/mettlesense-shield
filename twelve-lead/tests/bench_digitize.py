"""Digitization benchmark (step 1 of the morphology program, 2026-07-16).

Measures how faithfully our tracer recovers a waveform from an ECG *image*, using PTB-XL
ground-truth signals: render a known lead to a standard 25 mm/s · 10 mm/mV strip image,
run the REAL pipeline tracer (_extract_trace), then score recovered-vs-true.

Metrics per lead: Pearson r (shape), normalized RMSE, heart-rate error (bpm). Run under
several render conditions (clean grid, pink grid, low-res, noise) so we see WHERE it breaks
— that is the target list for the digitization fix. Pure measurement; changes nothing.

Run: .venv-dl/bin/python tests/bench_digitize.py [N]
"""
import sys, os, glob
import numpy as np, wfdb, cv2
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import pipeline as P
import deskew as D
import trace_extract as T

PXMM = 8                         # pixels per mm
MMs, MMmV = 25.0, 10.0           # standard paper speed / gain


COND = {  # amp scale, grid colour, gridlw, jpeg quality (0=off), rotate deg, noise sd, downscale
    "clean":  (1.0,  "0.75",           0.6, 0,   0,   0.0,  1),
    "pink":   (1.0,  (1.0, 0.7, 0.7),  0.6, 0,   0,   0.0,  1),
    "lowamp": (0.35, (1.0, 0.6, 0.6),  0.6, 0,   0,   0.0,  1),   # faint QRS vs grid (ecbd3-like)
    "jpeg":   (1.0,  (1.0, 0.65, 0.65),0.8, 30,  0,   0.0,  1),   # phone-photo JPEG
    "skew":   (1.0,  (1.0, 0.65, 0.65),0.8, 0,   2.0, 0.0,  1),   # slight rotation
    "hard":   (0.4,  (1.0, 0.55, 0.55),0.9, 35,  1.5, 0.04, 3),   # everything at once (realistic photo)
}


def render_strip(sig_mv, fs, condition="clean"):
    """Render a single lead (mV vs time) as a standard ECG strip image (grayscale ndarray)."""
    amp, grid_c, glw, jpegq, rot, nsd, down = COND[condition]
    n = len(sig_mv); secs = n / fs
    w = int(secs * MMs * PXMM); h = int(40 * PXMM)
    dpi = 100
    fig = plt.figure(figsize=(w / dpi, h / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, secs); ax.set_ylim(-2, 2); ax.axis("off")
    for gx in np.arange(0, secs, 0.2):
        ax.axvline(gx, color=grid_c, lw=glw, zorder=0)
    for gy in np.arange(-2, 2, 0.5):
        ax.axhline(gy, color=grid_c, lw=glw, zorder=0)
    t = np.arange(n) / fs
    s = sig_mv * amp + (np.random.normal(0, nsd, n) if nsd else 0.0)
    ax.plot(t, s, color="black", lw=1.0, zorder=3)
    fig.canvas.draw()
    buf = np.frombuffer(fig.canvas.buffer_rgba(), dtype=np.uint8)
    img = buf.reshape(fig.canvas.get_width_height()[::-1] + (4,))[:, :, :3]
    plt.close(fig)
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    if rot:
        M = cv2.getRotationMatrix2D((gray.shape[1] / 2, gray.shape[0] / 2), rot, 1.0)
        gray = cv2.warpAffine(gray, M, (gray.shape[1], gray.shape[0]), borderValue=255)
    if jpegq:
        ok, enc = cv2.imencode(".jpg", gray, [cv2.IMWRITE_JPEG_QUALITY, jpegq])
        if ok:
            gray = cv2.imdecode(enc, cv2.IMREAD_GRAYSCALE)
    if down > 1:
        gray = cv2.resize(gray, (gray.shape[1] // down, gray.shape[0] // down))
        gray = cv2.resize(gray, (gray.shape[1] * down, gray.shape[0] * down))
    return gray


def score(true_mv, fs_true, recovered, condition):
    """Shape + rate agreement between true lead and recovered trace."""
    if recovered is None or len(recovered) < 50:
        return None
    n = len(true_mv)
    rec = np.interp(np.linspace(0, 1, n), np.linspace(0, 1, len(recovered)), recovered)
    a = (true_mv - true_mv.mean()) / (true_mv.std() + 1e-9)
    b = (rec - rec.mean()) / (rec.std() + 1e-9)
    r = float(np.corrcoef(a, b)[0, 1])
    nrmse = float(np.sqrt(np.mean((a - b) ** 2)) / (a.std() + 1e-9))
    # rate: R-peaks on each
    rt = P._pan_tompkins(true_mv, fs_true)
    fs_rec = len(recovered) / (n / fs_true)
    rr = P._pan_tompkins(rec, fs_true)                       # rec resampled to n at fs_true
    def bpm(pk, fs):
        return 60.0 / (np.median(np.diff(pk)) / fs) if len(pk) >= 3 else None
    bt, br = bpm(rt, fs_true), bpm(rr, fs_true)
    rate_err = abs(bt - br) if (bt and br) else None
    return {"r": r, "nrmse": nrmse, "rate_err": rate_err, "bpm_true": bt, "bpm_rec": br}


def main():
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    recs = sorted(glob.glob(os.path.join(HERE, "ptbxl/records100/*/*_lr.hea")))[:N]
    conditions = list(COND.keys())
    lead_idx = 1  # lead II
    # three stages: baseline (current tracer), +deskew, +deskew+new extractor
    agg = {c: {"base": [], "dsk": [], "full": []} for c in conditions}
    for hp in recs:
        rec = wfdb.rdrecord(hp[:-4])
        sig = np.nan_to_num(rec.p_signal[:, lead_idx].astype(float))
        for c in conditions:
            gray = render_strip(sig, rec.fs, c)
            desk, _ = D.deskew(gray)
            for key, img, extractor in [("base", gray, P._extract_trace),
                                        ("dsk", desk, P._extract_trace),
                                        ("full", desk, T.extract_trace)]:
                sc = score(sig, rec.fs, extractor(img), c)
                if sc:
                    agg[c][key].append(sc)
    print(f"Digitization benchmark — lead II, N={len(recs)}   median r  (r>0.9 %)\n")
    print(f"{'condition':10s} {'base':>14s} {'+deskew':>14s} {'+deskew+extract':>16s}")
    for c in conditions:
        cells = []
        for key in ("base", "dsk", "full"):
            rows = agg[c][key]
            if not rows:
                cells.append("   n/a"); continue
            rs = np.array([x["r"] for x in rows])
            cells.append(f"{np.median(rs):.3f} ({100*np.mean(rs>0.9):.0f}%)")
        print(f"{c:10s} {cells[0]:>14s} {cells[1]:>14s} {cells[2]:>16s}")


if __name__ == "__main__":
    main()
