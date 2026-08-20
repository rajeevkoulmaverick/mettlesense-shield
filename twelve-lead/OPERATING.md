# MettleSense Shield — 12-Lead ECG Module · Phase 0

Reads a **12-lead ECG image or PDF** and returns a **rhythm-grade first read** — and
honestly **abstains** when it can't read the image. Reuses the existing Shield
9-condition engine; runs entirely on your Mac (localhost). Screening only, not a diagnosis.

## Run it (macOS)

```bash
cd ecg12
bash run_mac.sh          # creates venv, installs deps, launches
# then open http://127.0.0.1:8012
```

Drop a PDF/JPG/PNG/photo of a 12-lead ECG. Data never leaves your machine.

## What it does in Phase 0

- **Quality gate** — blur/ink checks; abstains on unreadable images ("re-shoot").
- **Classical digitizer** (pure OpenCV, no ML) — isolates a rhythm strip, detects QRS
  (Pan-Tompkins-style), builds R–R.
- **Rhythm read from CV(R–R)** — *scale-invariant*, so it's reliable even without
  trustworthy grid calibration. Irregularly-irregular → **Atrial Fibrillation (suspect)**.
- **OCR of the printed measurement block** (if present) — pulls the machine's HR/PR/QT/QTc
  as a calibration **anchor** and a second source. (Needs `tesseract`; degrades gracefully.)
- **Evidence + tri-source panel + disclaimer** on every result.

## What it deliberately does NOT do (yet)

- **No absolute HR / intervals from the image alone.** Grid-FFT calibration was proven
  unreliable on heterogeneous images, so Phase-0 classical **never** fakes a rate — it
  abstains unless an OCR printed-HR anchor exists. This is why you'll see
  "HR — abstained". *(This is the fix for the false-VFib we caught during the build.)*
- **No morphology** — STEMI / ischemia / infarction / BBB / LVH / WPW / hyperK.
  That's **Phase 1** (specialised vision model).
- **No wide-complex (VT) differentiation** — needs QRS-width/morphology (Phase 1).
- **No serial comparison / patient database / auth** — needs a backend (Phase 3).

## Files

| File | Role |
|---|---|
| `app.py` | FastAPI localhost endpoint (`GET /`, `POST /interpret`) |
| `pipeline.py` | quality → digitize → OCR → rhythm → fuse (the brain) |
| `engine/analyze_ecg_v3.py` | **vendored, unmodified** copy of the Shield 9-condition engine |
| `shield-12lead.html` | cloned Shield UI (brand shell + upload + result) |
| `tests/run_tests.py` | acceptance tests (AFib images, no false VFib, bad-image abstain) |
| `setup_dl_mac.sh` | OPTIONAL Phase-1 DL digitizer (ECG-Digitiser) install |

## The DL digitizer (Open-ECG-Digitizer)

`digitize_dl()` uses **Open-ECG-Digitizer** (Ahus-AIM, Apache-2.0) — a U-Net + perspective
correction + lead-layout matching model that extracts clean per-lead signals from an ECG
image. Install locally with `bash setup_openecg_mac.sh` (no Homebrew — uses `uv` for Python
3.12 + a git-lfs binary for the ~114 MB weights). `run_mac.sh` auto-enables it when present.

Key implementation notes (learned the hard way):
- **Invoke it via `Open-ECG-Digitizer/run_direct.py`** (direct model call), NOT `python -m
  src.digitize` (the CLI drags in ray + full config and was ~9× slower on CPU: ~60 s vs
  never-finishing). This mirrors the fast Kaggle reference notebook.
- Configs ship as CUDA; `setup_openecg_mac.sh`/`fix_cpu` patch them to `cpu`.
- **CPU is slow** — one full-res page ≈ 60 s. A GPU is the real home for this.
- **Absolute HR is NOT taken from the DL time-axis.** The strip *duration* / paper speed
  (25 vs 50 mm/s) is unknown from pixels, so `digitize_dl` marks `calibration_trusted=False`
  and provides only the *scale-invariant rhythm* (CV) + the clean 12 leads (morphology-ready).
  **Absolute HR comes from the OCR printed rate** (`Rate`/`HR`/`HF`…) — the tri-source anchor.

## Deep analysis — all findings + triage (PTB-XL model)

Tick **"Deep analysis"** in the UI (or `POST /interpret?engine=full`) to run the comprehensive
read: DL-digitize → a **multi-label classifier trained on PTB-XL** (23 diagnostic subclasses) →
**every finding with a probability** + a **triage call** (URGENT / REFER / ROUTINE / NORMAL,
sensitivity-first). ~60 s on CPU.

- Train/retrain: `ptbxl/download_records.sh` (S3 mirror, parallel) then
  `.venv-dl/bin/python ptbxl/train_ptbxl.py --root ptbxl --epochs 18` → `ptbxl/model_ptbxl.pt`.
- The classifier uses **per-record normalization + digitization-style augmentation** so it
  transfers from clean PTB-XL to image-digitized signals. **Test mAUROC 0.902** (23 subclasses;
  CLBBB 0.997, AV block 0.951, AMI 0.953).
- **Honest limits (see project.md §12):** image→signal digitization still degrades *positive*
  morphology detection (on the LBBB test image the model doesn't confidently surface CLBBB). But
  after the v2 retrain it no longer *confidently over-calls* MI on that image — it stays uncertain
  and returns **REFER** ("no confident finding, recommend clinician review"), the safe outcome. The
  tri-source design (deep model + OCR printed read + classical rhythm) independently catches the
  printed LBBB. **NOT validated for clinical use** — validate on local (Indian) ECGs, calibrate
  red-flag thresholds for over-referral, and address CDSCO regulatory before any patient triage.
  Screening/decision-support only.

## Acceptance criteria — status

- ✅ Both AFib test images → "Atrial Fibrillation (suspect)" from real digitization.
- ✅ No false VFib (calibration-dependent gates suppressed unless anchored).
- ✅ Blurred/cropped image → abstains, does not diagnose.
- ✅ HTML passes script-block syntax check; no edits to the existing dashboard or engine.
- ⏳ OCR/tri-source anchor: wired; validate on a real machine printout (Rajeev to provide).

*Screening tool under cardiologist review (Phase 0, rhythm only). Not a diagnostic device.
All findings require 12-lead confirmation.*
