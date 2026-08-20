"""Render a PTB-XL record as a standard 12-lead cart printout (4x3 + lead-II rhythm strip).
PTB-XL is CC BY 4.0 (Wagner et al., Sci Data 2020;7:154) so the output is publishable.
Usage: python render12.py <scp_code> <out.png>
"""
import sys, os, ast, glob
import numpy as np, pandas as pd, wfdb
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ptbxl")
if not os.path.isdir(ROOT):
    ROOT = os.path.expanduser("~/Desktop/Skills_Apps/ecg12/ptbxl")
WANT = sys.argv[1] if len(sys.argv) > 1 else "AFIB"
OUT  = sys.argv[2] if len(sys.argv) > 2 else "/tmp/ptbxl12.png"

db = pd.read_csv(os.path.join(ROOT, "ptbxl_database.csv"), index_col="ecg_id")
db.scp_codes = db.scp_codes.apply(ast.literal_eval)
cand = db[db.scp_codes.apply(lambda d: WANT in d and d.get(WANT, 0) >= 80)]
if not len(cand):
    cand = db[db.scp_codes.apply(lambda d: WANT in d)]
if not len(cand):
    print("NO RECORD FOR", WANT); sys.exit(2)
row = cand.iloc[0]; ecg_id = cand.index[0]

rel = row.filename_hr if "filename_hr" in row and isinstance(row.filename_hr, str) else row.filename_lr
path = os.path.join(ROOT, rel)
if not os.path.exists(path + ".dat"):
    path = os.path.join(ROOT, row.filename_lr)
sig, meta = wfdb.rdsamp(path)
fs = meta["fs"]; names = [n.upper() for n in meta["sig_name"]]
print("RECORD", ecg_id, "| fs", fs, "| codes", row.scp_codes, "| report", str(row.report)[:90])

ORDER = [["I","AVR","V1","V4"], ["II","AVL","V2","V5"], ["III","AVF","V3","V6"]]
idx = {n: i for i, n in enumerate(names)}
PANEL = 2.5                       # seconds per panel
MMs, MMmV = 25.0, 10.0
grid = (1.0, 0.62, 0.62)
COLS, ROWS = 4, 3
W_S = COLS * PANEL                # 10 s wide
H_MM = 4 * 40                     # 3 panel rows + rhythm row, 40 mm each
fig_w, fig_h = W_S * MMs / 25.4, H_MM / 25.4      # inches, 1 mm = 1 mm
fig = plt.figure(figsize=(fig_w, fig_h), dpi=150)
ax = fig.add_axes([0, 0, 1, 1]); ax.axis("off")
ax.set_xlim(0, W_S); ax.set_ylim(0, H_MM / MMmV)   # y in mV units
YT = H_MM / MMmV

for gx in np.arange(0, W_S + 1e-9, 0.04):          # 1 mm
    ax.axvline(gx, color=grid, lw=0.25, zorder=0)
for gx in np.arange(0, W_S + 1e-9, 0.2):           # 5 mm
    ax.axvline(gx, color=grid, lw=0.7, zorder=0)
for gy in np.arange(0, YT + 1e-9, 0.1):
    ax.axhline(gy, color=grid, lw=0.25, zorder=0)
for gy in np.arange(0, YT + 1e-9, 0.5):
    ax.axhline(gy, color=grid, lw=0.7, zorder=0)

def draw(lead, t0, base, dur):
    i = idx.get(lead)
    if i is None: return
    n0, n1 = int(t0 * fs), int((t0 + dur) * fs)
    y = sig[n0:n1, i]
    t = np.linspace(t0, t0 + dur, len(y))
    ax.plot(t, base + y, color="#111", lw=0.85, zorder=3)
    ax.plot([t0 + 0.02, t0 + 0.02], [base, base + 1.0], color="#111", lw=0.85, zorder=3)
    ax.text(t0 + 0.09, base + 0.62, lead.replace("AV", "aV"), fontsize=8.5,
            fontweight="bold", color="#111", zorder=4)

rowh = 4.0   # mV units per row (40 mm)
for r, leads in enumerate(ORDER):
    base = YT - rowh * (r + 0.5)
    for c, lead in enumerate(leads):
        draw(lead, c * PANEL, base, PANEL)
        if c: ax.axvline(c * PANEL, color="#111", lw=0.5, ymin=(base - 1.4) / YT,
                         ymax=(base + 1.4) / YT, zorder=2)
draw("II", 0.0, rowh * 0.5, W_S)

ax.text(0.08, 0.18, "25 mm/s    10 mm/mV    0.05–40 Hz", fontsize=7.5, color="#222", zorder=4)
fig.savefig(OUT, dpi=150, facecolor="white")
print("WROTE", OUT, os.path.getsize(OUT), "bytes")
