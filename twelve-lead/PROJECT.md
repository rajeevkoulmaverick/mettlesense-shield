# MettleSense Shield — 12-Lead ECG Interpreter · PROJECT HANDOFF

**Purpose of this file:** single source of truth so *any* agent (or human) can continue
this work cold — the mission, what's built, every locked decision, every rollback/lesson,
the known limits, and the go-forward plan. Read this fully before touching the code.

**Owner:** Rajeev Koul · **Folder:** `~/Desktop/Skills_Apps/ecg12/` · **Last updated:** 2026-07-15

---

## 0. MISSION (this defines "good")

This product is **NOT** MettleSense Shield (the personal HRV/recovery tool). It is a
**12-lead ECG interpretation + triage tool for remote clinics in India** — places that
**have an ECG machine but no competent cardiologist**. The failure modes are lethal or
costly: a missed STEMI / high-grade block kills a patient; a needless referral sends a
poor family on an unaffordable trip to a city. There are no choppers.

**Therefore the product must:**
- Read a 12-lead ECG **image/PDF** (phone photo, scan, printout).
- Report **all standard findings** (present or absent), not just rhythm.
- Give a clear **triage call: REFER-URGENT / refer-routine / likely-benign**.
- **Over-refer when uncertain** (favor sensitivity on the killers), and **say when it can't read**.

Rajeev's directive: **stop bolting per-condition heuristics onto the signal engine.** The
right path is a digitize → validated multi-label DL classifier → triage pipeline. He chose
**(b) write the architecture+safety+validation plan, then (a) wire an open model.** This
file's §8 is that plan.

---

## 1. CURRENT STATUS (what works today, 2026-07-15)

A working **Phase-0** local app (`run_mac.sh` → http://127.0.0.1:8012). Drop an ECG image/PDF:

- ✅ **Quality gate** — abstains ("re-shoot") on unreadable images.
- ✅ **Classical digitizer** (default, ~1 s) — extracts a rhythm strip, detects QRS.
- ✅ **Rhythm read (scale-invariant):** AFib (CV>0.20), VT (wide-ratio>0.45 → "Ventricular
  Tachycardia — probable"), wide-complex (>0.25 → "cannot exclude VT"), else regular.
- ✅ **OCR of the printed block** (RapidOCR, no Homebrew) → HR + intervals + the cart's
  **printed interpretation parsed into structured findings** (AFib/VT/STEMI/LVH/LBBB/…).
- ✅ **Tri-source cross-check** — if signal rhythm conflicts with the printed read, defer to
  the printed read and flag "sources disagree · review" (never headline a wrong signal call).
- ✅ **Zoomable ECG viewer** in the dashboard (opens 25%, slider to 100%, pan).
- ✅ **DL digitizer installed** (Open-ECG-Digitizer) — OPT-IN only (`engine=dl`).

**What it CANNOT do (capability boundary, see §7):** AV blocks, poor R-wave progression,
ST/ischemia, LVH/BBB, axis, intervals-from-signal. Those need P-wave/morphology analysis
that a rhythm engine can't do. This is the whole reason for the §8 pivot.

---

## 2. REPOSITORY MAP

| Path | Role |
|---|---|
| `app.py` | FastAPI localhost endpoint (`GET /`, `POST /interpret?engine=auto|dl`) |
| `pipeline.py` | The brain: rasterize → quality → digitize → OCR → rhythm → fuse |
| `shield-12lead.html` | Dashboard UI (upload, findings, machine-read list, zoom viewer) |
| `engine/analyze_ecg_v3.py` | Vendored (unmodified) copy of the original 9-condition rhythm engine |
| `requirements.txt` | fastapi, uvicorn, opencv-headless, numpy, pypdf, Pillow, rapidocr-onnxruntime, pytesseract(opt), wfdb |
| `run_mac.sh` | Launcher (venv + deps + serve). Auto-detects DL, exports OPENECG_* |
| `setup_openecg_mac.sh` | Installs Open-ECG-Digitizer locally (uv + git-lfs binary, no Homebrew) |
| `Open-ECG-Digitizer/` | The DL digitizer (Ahus-AIM, Apache-2.0) + `run_direct.py` (lean invocation) |
| `tests/run_tests.py` + `tests/fixtures/` | Acceptance tests (AFib images, no-false-VFib, abstain) |
| `README.md` | Operator readme |
| `DL-digitiser-plan.md`, `12lead-phase0-plan.md` | Earlier plans (superseded by §8 here) |
| `.venv/` (app, py3.9) · `.venv-dl/` (py3.12, torch stack) | Virtual envs |

---

## 3. HOW TO RUN

```bash
cd ~/Desktop/Skills_Apps/ecg12 && bash run_mac.sh      # → http://127.0.0.1:8012
python3 tests/run_tests.py                             # acceptance tests (from repo root)
```
DL digitizer (optional, slow ~60 s/img on CPU): `bash setup_openecg_mac.sh`, then it's
opt-in via `POST /interpret?engine=dl`. Default (`engine=auto`) uses classical (fast).

**Mac-driving note for agents:** this was built/debugged by driving the user's Mac via the
`Control_your_Mac` osascript connector. Gotchas: `do shell script` **raises on non-zero exit**
→ always append `|| true`; **`&` breaks AppleScript string parsing** → run long jobs via
`tell application "Terminal" to do script "..."` and poll a log file.

---

## 4. ARCHITECTURE / PIPELINE (`pipeline.py`)

```
image/PDF → rasterize → quality_gate ─(abstain)→ "re-shoot"
                          │
                          ├─ digitize (classical DEFAULT | DL opt-in) → per-lead signal, RR, CV, wide_ratio
                          ├─ ocr_printed_block → HR, intervals, interpretation, machine_findings[]
                          └─ assess_rhythm(digi, ocr) → rhythm label + confidence + cross-check
                          → fuse() → report {findings, machine_findings, intervals, tri_source, preview, disclaimer}
```
Key functions: `digitize_classical`, `digitize_dl`, `_pan_tompkins`/`_detect` (QRS),
`_wide_complex_ratio` (VT), `ocr_printed_block` + `parse_machine_findings`, `assess_rhythm`,
`fuse`, `interpret`, `_preview_b64`.

---

## 5. LOCKED DESIGN DECISIONS (and WHY — do not silently reverse)

1. **Classical is the DEFAULT rhythm read; DL is opt-in.** DL (Open-ECG-Digitizer) is slow
   (~60 s/img on CPU) and fragile on out-of-distribution/journal images. Classical reads the
   rhythm strip fast and reliably. *Running DL by default regressed accuracy AND speed.*
2. **Absolute HR is NOT taken from the digitized time-axis.** Strip duration / paper speed
   (25 vs 50 mm/s) is unknowable from pixels. HR comes from the **OCR printed rate**; else it
   **abstains** ("no false rate"). Rhythm (CV) and VT (wide-ratio) are **scale-invariant**, so
   they're trusted without calibration.
3. **Rhythm = CV(RR):** >0.20 → AFib; QRS-fill **wide-ratio** >0.45 → probable VT, >0.25 →
   "cannot exclude VT"; else regular. All scale-invariant.
4. **Tri-source cross-check:** if the signal rhythm contradicts the printed machine read
   (e.g. signal "regular" but print says AFib), **defer to the printed read** and flag
   "sources disagree · review." Never headline a wrong signal call.
5. **Honesty cap:** a signal-only, uncalibrated read is capped at **medium** confidence
   (never "high") unless a printed anchor corroborates it.
6. **Machine-read parsing is the fastest broad coverage** — the cart already prints its full
   interpretation; `parse_machine_findings` structures it (works only when a printed block exists).
7. **Abstain, don't guess** — bad image → say so.

---

## 6. ROLLBACKS & INCIDENTS (so agents don't repeat them)

- **QRS detector regression (reverted):** an adaptive SPKI/NPKI threshold detector *broke the
  classical rhythm read* (called AFib "regular, CV 0.05"). **Reverted** to the two-pass
  `0.40*mwi.max()` + median-refractory detector. Keep that; the adaptive variant over/under-detects.
- **DL was 9-min-never-finishing:** caused by invoking `python -m src.digitize` (drags in ray +
  full config). **Fixed** by `Open-ECG-Digitizer/run_direct.py` — a lean direct model call
  (mirrors the fast Kaggle notebook `sunnynguyensanjoseca/physionet-ecg-digitizer`). ~60 s now.
- **CUDA-on-CPU crash:** Open-ECG-Digitizer configs hard-code `device: 'cuda:0'`. Patched to
  `cpu` (setup + `fix_cpu`). Its `torch.load` uses `map_location=self.device`, so cpu suffices.
- **macOS Gatekeeper SIGKILL:** curl-downloaded `git-lfs`/`uv` binaries get quarantined & killed
  (signal 9). Fix: `xattr -c <binary>`.
- **Abandoned tool:** first tried `felixkrones/ECG-Digitiser` (nnU-Net) — its **GitHub LFS budget
  is exhausted**, weights un-downloadable. Switched to **Open-ECG-Digitizer** (Ahus-AIM, weights
  fine, ~114 MB, Apache-2.0).
- **DL absolute-HR was false** (assumed 10 s strip → half-rate on a 50 mm/s half-page). Now DL is
  `calibration_trusted=False`; HR comes from OCR. See decision #2.
- **False "Regular rhythm" on AFib/VT:** fixed by the tri-source cross-check (#4) + the wide-ratio
  VT flag (#3).

---

## 7. KNOWN LIMITATIONS / CAPABILITY BOUNDARY

The engine is a **rhythm engine**. It does QRS-based rhythm (AFib, VT, rate). It does **NOT**:
- Detect **P-waves** → so **no AV blocks** (1°/2°/3°, AV dissociation), no PR analysis.
- Do **morphology** → no ST-elevation/STEMI, ischemia, LVH/RVH, BBB, poor R-wave progression, axis.
- Measure **intervals in ms** without calibration (PR/QT/QTc come only from the OCR'd printed block).
- Reliably digitize **journal/watermarked/low-res** images (out-of-distribution).
Broad coverage today only comes from **OCR'ing the machine's printed interpretation** — absent on
many images. **This boundary is why §8 exists.**

---

## 8. GO-FORWARD PLAN (deliverable "b": architecture + safety + validation)

**Goal:** comprehensive, cardiologist-grade findings + a triage call, from an ECG image, safe
enough for remote-clinic use.

### 8.1 Target architecture
```
ECG image/PDF
   → digitize (Open-ECG-Digitizer → 12-lead signals)          [HAVE IT]
   → multi-label DL classifier (PTB-XL 71 findings)            [THE PIECE TO ADD]
   → rule/triage layer (map findings → REFER-URGENT / routine / benign; red-flags forced urgent)
   → full report: every standard finding (present/absent/prob) + intervals + triage call
   → (parallel) OCR printed interpretation as an independent corroborating source
```
Runs on a **server with a GPU**; the clinic uploads a photo. (CPU works for a demo but is too
slow for throughput.)

### 8.2 The classifier (open building blocks — researched 2026-07-15)
- **PTB-XL** dataset: 21,837 clinical 12-lead ECGs, **71 labels** = 44 diagnostic + 19 form + 12
  rhythm — includes **AV/conduction blocks, poor R-wave progression, infarcts, ischemia, LVH**, etc.
  This is the comprehensive label set the mission needs.
- **ProtoECGNet** (arXiv 2504.08713) — interpretable (case-based) model over **all 71 PTB-XL labels**;
  interpretability matters for clinical trust.
- Dedicated **heart-block** models exist (Bergamaschi 2024, medRxiv) for the AV-block gap.
- Multiple open benchmarked multi-label 12-lead architectures (see §11).

### 8.3 SAFETY DESIGN (non-negotiable — lives at stake)
- **Sensitivity-first triage on the killers.** A false "normal" on STEMI / complete heart block
  / VT is a dead patient. Calibrate thresholds to **over-refer when uncertain**.
- **Validate on real Indian ECGs before ANY clinical use.** PTB-XL is German — models drift on
  different populations/machines/paper. Un-validated triage is dangerous. Measure per-condition
  **sensitivity/specificity + calibration** on a local held-out set; publish the numbers.
- **Human-in-the-loop + conservative defaults.** Decision-support, not autonomous diagnosis.
  Abstain honestly on unreadable images (already done).
- **Digitization quality gate** feeds classifier confidence — poor digitization → lower trust / refer.
- **Regulatory:** patient triage = Software-as-a-Medical-Device. India = **CDSCO**. Plan for it;
  don't deploy clinically without it.
- **Framing/disclaimer** on every output: screening/triage aid, requires clinician confirmation.

### 8.4 Validation plan (before clinical pilot)
1. Retrospective: run on a labelled local ECG set; report per-condition sens/spec, AUROC, calibration.
2. Red-flag recall target (STEMI, high-grade block, VT) ≥ agreed threshold (favor recall).
3. Digitization-robustness test on real phone photos (the actual input in the field).
4. Silent shadow-mode alongside clinicians before any live triage.

---

## 9. IMMEDIATE NEXT STEP (deliverable "a", after b is agreed)

Wire a specific **open pre-trained PTB-XL multi-label model** into `digitize_dl`'s output
(12-lead signals) → produce the full-findings report + triage, end-to-end prototype. Candidates:
ProtoECGNet or a benchmarked PTB-XL multi-label net (§11). Needs a GPU box for real speed.
Keep the classical rhythm engine + OCR as fast/independent corroboration.

---

## 10. OPEN QUESTIONS FOR RAJEEV
- GPU/hosting target for the classifier (Colab/Kaggle for prototype; a GPU VPS/cloud for pilot)?
- Access to a **labelled Indian ECG set** for validation?
- Regulatory intent (research-use vs clinical) — sets the validation bar.

## 11. REFERENCES
- PTB-XL 71-label set: https://www.mdpi.com/2079-9292/14/16/3211
- ProtoECGNet (interpretable, all 71 labels): https://arxiv.org/html/2504.08713v1
- Heart-block from 12-lead (Bergamaschi 2024): https://www.medrxiv.org/content/10.1101/2024.10.15.24315546v1.full.pdf
- Open-ECG-Digitizer: https://github.com/Ahus-AIM/Open-ECG-Digitizer · paper arXiv 2510.19590
- Fast invocation reference (Kaggle): kaggle.com/code/sunnynguyensanjoseca/physionet-ecg-digitizer
- Automated ECG interpretation error rate (~39%, why we don't trust printed reads blindly): Kraik 2025, Frontiers Physiol.

---

## 12. DEEP CLASSIFIER PROTOTYPE (deliverable "a" — v2 retrained, 2026-07-15)

**Decision:** no clean downloadable 71-label model exists → we **train our own** compact
multi-label classifier on PTB-XL (reproducible, ours, validatable — the right call for the mission).

**Files (all under `ptbxl/`):**
- `download_records.sh` — parallel-downloads PTB-XL 100 Hz records from the **AWS S3 open
  mirror** (`physionet-open.s3.amazonaws.com/ptb-xl/1.0.3`, no auth — the PhysioNet zip was
  ~30 KB/s / 16 h; S3 + 40-way parallel is far faster). Writes `records100/`, `ptbxl_database.csv`,
  `scp_statements.csv`.
- `train_ptbxl.py` — compact 1D-CNN (`ECGNet`, 5 conv blocks → global-pool → linear), multi-label
  BCE over PTB-XL `diagnostic_subclass` (23 labels; `--level superdiagnostic` for the 5 superclasses).
  Caches signals to `ptbxl_X100.npz`, trains with per-epoch val-AUROC checkpointing → **`model_ptbxl.pt`**
  (state_dict + labels + norm stats + config). Robust to partial downloads (skips missing records).
  Run: `.venv-dl/bin/python train_ptbxl.py --root . --epochs 20`.
- `ptbxl_infer.py` — self-contained: reads a digitized 12-lead CSV (Open-ECG-Digitizer output,
  µV → mV), resamples to model input, → per-label probabilities JSON. Runs in `.venv-dl` (torch).

**Pipeline integration (`pipeline.py`):**
- `PTBXL_LABELS` — label → (human name, triage). Triage: **URGENT / REFER / ROUTINE / NORMAL**,
  sensitivity-first (MI, ischemia, AV block, new LBBB = URGENT).
- `deep_classify(bgr)` — DL-digitize (`run_direct.py`) → `ptbxl_infer.py` → map → findings + a
  triage call. Requires DL digitizer configured + `ptbxl/model_ptbxl.pt`.
- `interpret(..., engine="full")` runs it and adds `report["deep"]`.
- UI: **"Deep analysis" checkbox** in `shield-12lead.html` → sends `engine=full`; renders a triage
  banner + all findings with probability bars.

**STATUS: WORKING PROTOTYPE — retrained with digitization-robustness (2026-07-15, v2).**

**v2 retrain (current `model_ptbxl.pt`):** trained on the **full 12,168 PTB-XL 100 Hz records**
(vs 8,617 in v1) with two changes aimed at the image-digitization gap:
1. **Per-record z-normalization** (train + infer) — scale-invariant, so a digitized signal of
   any amplitude is normalized like training data.
2. **Digitization-style augmentation** — per-batch amplitude scaling (0.6–1.4×), Gaussian noise,
   sinusoidal baseline wander, and random lead dropout, to simulate image→signal artifacts.

- **Test mAUROC 0.902** (v1 was 0.899). Per-label test AUROC: CLBBB 0.997, CRBBB 0.996,
  ILBBB 0.990, LAFB/LPFB 0.963, IRBBB 0.962, ISC_ 0.955, **AMI 0.953**, **_AVB (AV block) 0.951**,
  SEHYP 0.943, RVH 0.935, WPW 0.931, NORM 0.916, ISCA 0.901, IMI 0.892, STTC 0.876, LVH 0.871,
  ISCI 0.864, LMI 0.861, NST_ 0.851, RAO/RAE 0.821; weakest: IVCD 0.739, LAO/LAE 0.680,
  PMI n/a (too few test positives).
- `model_ptbxl.pt` is in place; the app (`run_mac.sh`) reads the model fresh per request
  (ptbxl_infer subprocess), so it auto-picked up v2 with **no app restart**. Default is still the
  fast classical read; Deep analysis is the ~60 s comprehensive mode.

**DIGITIZATION GAP — measurably improved (2026-07-15 v2 re-test on 10_1.png, known CLBBB):**
- **v1 behavior:** confidently over-called **Anterior MI ~85%**, CLBBB 0% — a *confident wrong
  diagnosis* on a degraded digitized signal.
- **v2 behavior:** no finding crosses the "present" threshold. Top probabilities: Inferior MI 0.36,
  Fascicular block 0.24, Anterior MI 0.19, LVH 0.11. Triage → **REFER — "no confident finding,
  recommend clinician review."**
- **Interpretation:** augmentation killed the confident MI over-call. On a hard digitized image the
  model is now **appropriately uncertain and refers** rather than confidently mislabeling — exactly
  the sensitivity-first, over-refer-when-uncertain behavior the village mission requires (§0). The
  model still does not *positively* surface CLBBB from the digitized signal (that's the residual
  digitization gap), but the **OCR machine-read independently catches the printed LBBB / QRS 154 ms**,
  and triage is safe (REFER, not a false clear). Tri-source design (deep + OCR + classical) holds.

**Highest-value next steps to close the residual gap (unchanged priority order):**
1. Train on **actually digitized** signals — run PTB-XL images through Open-ECG-Digitizer and fit on
   those (augmentation approximates this; real digitized training data would close more of the gap).
2. §8.4 validation on **Indian ECGs** (real device printouts from the target machines).
3. Calibrate red-flag / "present" thresholds for deliberate over-referral.
4. CDSCO regulatory before any clinical use. **Screening / decision-support only — NOT validated.**

---

## 13. SIGNAL RHYTHM ENGINE — AV block / brady / VT / AFib (2026-07-15, autonomous session)

**Trigger:** Rajeev tested a complete heart block and the tool showed "Regular rhythm
(narrow-complex)" (lethal false-reassurance); separately, regular bradycardias were being
called "Atrial Fibrillation". Root cause: the rhythm read was a single CV(RR) threshold —
no atrial analysis, no rate context, no block/flutter/SVT logic — and the PTB-XL morphology
model can't cover these (they're TIMING diagnoses; digitization destroys P/F-wave fidelity).

**New modules:**
- `heartblock.py` — AV-dissociation detector. Measures ventricular (R–R) and atrial (P–P)
  rates SEPARATELY off lead II; flags complete/high-grade AV block when P:QRS ratio ≥1.6 with
  a faster, regular atrial rhythm. Scale-invariant (rate RATIO, not absolute bpm). On the
  known heart block: atrial ~126 / ventricular ~41, P:QRS 3.2:1 → **Complete 3rd-degree AV
  block, URGENT** (matches the LearnTheHeart truth: sinus tach + complete block).
- `rhythm_engine.py` — unified signal rhythm classifier, sensitivity-first precedence
  (VT → AV-block → flutter → SVT → AFib → brady → sinus). Uses the best-QRS lead for
  ventricular measures and lead II for atrial analysis (fixes cases where the digitizer
  renders II flat, e.g. VT). Wide-complex threshold calibrated on DL signals (VT≈0.28,
  AFib≈0.12, sinus/brady≈0.03–0.06).

**Wiring:** `pipeline.interpret(engine="full")` now runs the rhythm engine on the SAME
DL-digitized CSV as the deep model (no second 60 s digitize — `deep_classify` returns `_csv`).
Triage is COMBINED (URGENT wins). `shield-12lead.html` renders a dedicated Rhythm block +
combined triage. JS script-block syntax check passed. App restarted to load new code.

**Validation battery (DL-digitized, this session):**
- Complete heart block → Complete 3rd-degree AV block — URGENT ✓
- Bradycardia ×2 → Sinus bradycardia — ROUTINE ✓ (was "AFib" — FIXED)
- AFib → Atrial Fibrillation — REFER ✓
- VT → Wide-complex tachycardia (treat as VT) — URGENT ✓
- Atrial flutter 2:1 → Wide-complex tachycardia (treat as VT) — URGENT (safe over-call)
- Atrial flutter 4:1 → Regular narrow ~59 bpm — REFER (flutter missed, not cleared)
- SVT (AVNRT) → Sinus tach likely, confirm vs SVT — REFER (rate under-est, not cleared)

**HONEST LIMITS (do not oversell):** flutter F-waves and true SVT rate do NOT survive image
digitization reliably. We deliberately DON'T confidently subtype tachycardias from a digitized
image — wide-complex tachy → "treat as VT" (URGENT); regular narrow tachy → "SVT vs sinus,
refer". Nothing life-threatening is cleared as benign, but positive flutter/SVT labelling is
NOT reliable yet. Closing it needs training/measuring on real digitized signals (§8.3) and
Indian device printouts (§8.4). Absolute bpm are ~10 s-strip estimates. Screening /
decision-support only — NOT validated for clinical use.

**Files:** `heartblock.py`, `rhythm_engine.py`, `pipeline.py` (deep_classify `_csv` + interpret
wiring), `shield-12lead.html` (Rhythm block). Dev harnesses: `dev_rhythm_battery.py`,
`dev_leadprobe.py`, `dev_e2e.py`.

**Follow-up fixes (2026-07-15, same session):**
- **Deep analysis is now ALWAYS ON** — removed the checkbox; every upload sends `engine=full`.
  UI shows a big blocking "Analysing…" state that dims + locks the upload while it runs.
- **Authoritative-rhythm override** — the classical fast-trace read was still the page HEADLINE
  and fired a FALSE "Atrial Fibrillation" on a regular bradycardia (CV inflated to 0.27), sitting
  above the correct rhythm-engine "Sinus bradycardia". Fix: when the rhythm engine is assessable
  it REPLACES `report["findings"]` rhythm/evidence/confidence/HR (classical kept as
  `classical_rhythm` for debug). Verified via live app on ecgbdc: headline now "Sinus bradycardia
  / ROUTINE", was "Atrial Fibrillation". UI chip colours by `rhythm_triage`; removed the duplicate
  rhythm block + the stale "Not assessed in Phase 0" line (morphology IS assessed now).
- **Few-beats normal ECG fix** — a standard 12-lead image prints each lead panel over only
  ~2.5 s (4 cols × 2.5 s = 10 s), so the DL digitizer extracts just 3–4 beats per lead. A
  clean NORMAL ECG with 3 QRS was hitting the "indeterminate — refer" fallback because
  `_regularity` required ≥3 R-R intervals (≥4 QRS). Lowered to ≥2 intervals (3 QRS). Verified:
  a LITFL normal-sinus 12-lead now reads "Sinus rhythm (normal rate) — NORMAL" (was a vague
  REFER). Battery unchanged (block/brady/AFib/VT all still correct). NOTE: rhythm reads rest on
  the 3–4 panel beats, not the 10 s rhythm strip (the digitizer doesn't isolate it) — AFib from
  very few beats remains a known weak spot; the full 10 s rhythm-strip extraction is the next
  robustness step. Combined triage on a normal ECG may still show REFER because the MORPHOLOGY
  model can't confirm "normal" from a digitized image (documented digitization limit) — that's
  the morphology lane being cautious, not a rhythm error.
- **RHYTHM-LED TRIAGE — normal ECGs must read NORMAL (locked 2026-07-15).** A clean normal ECG
  was showing combined triage REFER. Root cause: `deep_classify` returned REFER whenever no
  morphology finding crossed 0.5 ("no confident finding → refer"). On a digitized image the model
  FLOORS ~0.25–0.30 on MI for EVERY signal (a normal ECG's top was Inferior MI 0.277 — pure
  noise), so nothing crossed 0.5 and every normal got referred. Fix: morphology now returns
  `triage="NONE", morphology_flagged=False` when nothing is ≥0.5; the RHYTHM lane leads triage and
  morphology only ESCALATES when confident (a present finding ≥0.5). Verified live: normal LITFL
  12-lead → COMBINED **NORMAL** ("Likely benign"); heart block still → **URGENT**. Do NOT revert to
  "refer on no-confident-finding" — it refers every normal ECG (demo-breaking). The honest residual:
  image-based STEMI/ischemia morphology is unreliable (ST detail lost in digitization) — it won't
  false-alarm normals and escalates when confident, but subtle STEMI-from-photo is the real frontier
  (needs the 10 s rhythm-strip + cleaner signal path). Rhythm lane is demo-solid.
- **BEAT-SUFFICIENCY GATE — honest confidence, never confidently wrong (locked 2026-07-15, agreed
  with the external review in the ChatGPT thread).** Proven root cause of the AF↔sinus↔brady flips:
  a 12-lead IMAGE often yields only the 2.5 s panel (3–7 beats). With too few beats, one missed/extra
  beat fakes irregularity (ecbd3: 3 beats, RR [0.33,1.07] → false AF CV 0.53) or the AF irregularity
  isn't sampled (afib_flutter: 4 regular beats → false NORMAL). Signal-quality/template-correlation is
  HIGH on these (the few beats are individually clean), so a quality gate alone doesn't catch it — the
  discriminator is BEAT COUNT. New `signal_quality.py` (SQS + best-lead-by-quality, instrumentation)
  and `rhythm_engine._apply_beat_confidence()`: VT + complete heart block are EXEMPT (rest on QRS
  width / AV dissociation, not beat count) and stay confident; for everything else — usable_beats <4
  (or <6 with RR-ratio >2.2) → "Rhythm undetermined — N clean beats", REFER; <8 → low confidence, never
  a confident AF and never cleared as NORMAL, "confirm on full tracing". AF is named confidently only
  with ≥8 beats (real-AF fixtures had 18–21). Cost: normal/brady with few beats now read "likely — few
  beats, REFER" not confident green — the honest price of not being confidently wrong. Golden suite
  `tests/rhythm_regression.py` expanded to 12 cases incl. the three Rajeev caught failing; ALL PASS
  (green = the failing ones are now honest/undetermined, not confidently wrong). Run before every
  rhythm change. Files: signal_quality.py, rhythm_engine.py, tests/fixtures/fail_*.csv.
- **VISION-MODEL PIVOT — read the image like a doctor (2026-07-15).** The decisive lesson:
  Rajeev uploaded the same ECG to ChatGPT, which (a vision model) read it correctly by LOOKING at
  the image; my digitize→beats→classify pipeline failed because it recovered only 3 beats. The
  digitization architecture was the wrong core bet for image-based reading. New `vision_reader.py`
  sends the ECG image to a vision model (Google Gemini, `gemini-3.5-flash`; OpenAI GPT-4o supported
  too) with a structured cardiology prompt → JSON {rhythm, rate, p_waves, qrs_width, morphology,
  red_flags, triage, confidence, readable}. Sensitivity-first. Wired as the PRIMARY read in
  `pipeline.interpret`; the signal engine (heartblock AV-dissociation + VT width) is the CROSS-CHECK.
  Triage is combined sensitivity-first (URGENT wins); reader disagreement is surfaced. Verified live:
  VT→VT URGENT, atrial flutter→sawtooth flutter REFER (pipeline couldn't), ecbd3→2:1 AV block URGENT.
  **Key finding — NOT a magic bullet:** gemini-3.5-flash is strong on VT/flutter/AF/rate but can MISS
  complete heart block (reads it as sinus + over-reads STEMI) and can hallucinate ST findings — which
  is exactly why the signal heartblock detector (AV dissociation) stays as the complementary
  cross-check. Do NOT silently fall back to weaker models (2.5-flash missed heart block); strong
  models only. Key in gitignored `.env` (OPENAI_API_KEY / GEMINI_API_KEY). Files: vision_reader.py,
  pipeline.py (vision wiring), shield-12lead.html (vision headline + cross-check section).
- **UI redesign — "Option A" clinical workstation (2026-07-15).** `shield-12lead.html` rebuilt:
  persistent top toolbar (brand + `12-LEAD` + **＋ New ECG** button, always available); two-pane
  workstation — ECG on the left (drop zone → becomes the image, auto-fit to pane width + zoom),
  interpretation on the right (triage banner → rhythm chip → evidence → rates/HR → machine OCR →
  morphology). Morphology is COLLAPSED: shows confident findings, else one line "✓ No morphology
  finding above threshold", with a "Show model detail ▸" toggle for the full 23-row list (no more
  probability dump). Big blocking "Analysing…" state in the left pane; whole page accepts drop.
  Verified in-browser: normal → green "Likely benign", heart block → red "REFER — URGENT". JS
  script-block check passes.
- **VT FALSE-POSITIVE FIX — QRS width in ms, not active-fraction (locked 2026-07-15).** Regression:
  fast AFib-with-RVR (157 bpm) and other fast rhythms were mislabelled "VT". Root cause: the
  wide-complex trigger used `wide_ratio` (fraction of the R-R cycle that is actively deflecting),
  which RISES at fast rates purely because the cycle is shorter — narrow QRS looks "wide". The 0.20
  threshold (overfit to a VT sample at 0.28) then fired VT on any tachycardia. Fix: `rhythm_engine.
  _qrs_width_ms()` measures the QRS deflection width in MILLISECONDS (rate-independent); `wide` = >110,
  `very_wide` = >120. Measured separation: VT 124 ms, flutter 113, AFib 46–48, normal 59, brady 42,
  block 58. Verified live: ecg3af (AFib 142 bpm) → "Atrial Fibrillation — REFER" (QRS 46 ms), was VT.
  Battery: VT still URGENT (124 ms), flutter/AFib/brady/SVT no longer false-VT. `wide_ratio` kept for
  display only. DO NOT gate VT on wide_ratio again — it is rate-dependent.
- **MULTI-LEAD QRS width + REGRESSION SUITE (locked 2026-07-15, after external review).** Two
  robustness upgrades:
  1. **QRS width is now measured across ALL 12 leads** (`_qrs_width_ms_multi` → median of per-lead
     medians at the shared R fiducials), not one lead. A single lead was fooled by lead-specific
     artefacts — flutter waves in V1 inflated a narrow QRS to 113 ms (near the 120 threshold). Across
     leads the median is 69–70 ms (correctly narrow), while VT stays 124 ms → a ~55 ms margin, so the
     120 ms cutoff no longer sits on quantization noise. Derivative threshold is adaptive
     (30% of each beat's peak slope), width is the median across beats — both already noise-robust.
  2. **Regression suite** `tests/rhythm_regression.py` + `tests/fixtures/*.csv` (10 digitized cases:
     heart block, brady ×2, AFib, AFib-RVR, VT, flutter 2:1/4:1, SVT, normal). Asserts rhythm +
     triage + no-false-VT. **ALL 10 PASS.** Run before every rhythm change:
     `.venv/bin/python tests/rhythm_regression.py` (exit 1 = regression). This is the structural guard
     so "fix VT, break AFib" cannot happen silently again. Add a case = digitize to fixtures + one row.
  - VT confirmation morphology (Vereckei/Brugada/concordance/AV-dissociation) intentionally NOT built
     — needs reliable morphology digitization lacks; tool stops at "treat as VT until proven otherwise".
- **RHYTHM-STRIP DIGITIZATION — the real unsolved blocker (investigated 2026-07-15).** AF/sinus/brady
  flip on some images because rhythm is read from 4–7 panel beats (2.5 s lead panels), not the 10 s
  rhythm strip. PROVEN via instrumentation (dev_strip_debug.py / dev_strip_proof.py), following the
  external review's "prove the strip digitizer produces clean RR before changing the classifier" gate:
  1. Classifier uses 4–7 beats; strip has 18–32. (confirmed root cause)
  2. **DL digitizer CANNOT digitize an isolated strip** — thin crop → kernel-size crash; padded taller
     → it forces a 12-lead layout and splits the single strip into 12 columns → 4–6 beats. Dead end.
  3. **Classical strip extraction gets 18+ beats but counts T-waves as R-peaks** — normal ECG R–R
     = 0.29..1.26 s on a steady ~0.72 s rhythm → CV 0.30–0.48 (useless). An improved detector
     (fixed 300 ms refractory + amplitude gate) still gave normal CV 0.30. Trace from the thin strip
     is too dirty.
  CONCLUSION: the bottleneck is the STRIP DIGITIZER, not the classifier — so the classifier was NOT
  changed (per the review's gate). REAL FIX (scoped, not a patch): build a dedicated rhythm-strip beat
  extractor — robust single-lead trace isolation + QRS detector with T-wave rejection — validated to
  hit normal<0.05 / AF>0.20 / brady<0.05 on the corpus BEFORE wiring into the rhythm engine. Demo-solid
  today: VT + complete heart block. AF/brady/flutter await the strip extractor.

## 14. VISION PIVOT + MODEL BAKE-OFF (2026-07-15) — GPT primary, Gemini dropped, signal engine reliable

Rajeev proved the point by uploading an ECG to ChatGPT: a vision model READS the image like a doctor,
where our digitize→beats pipeline fails on hard-to-digitize images. Built `vision_reader.py` (sends the
ECG image to a vision model → structured JSON: rhythm/rate/P-waves/QRS/morphology/red_flags/triage).

**Browser bake-off (ChatGPT GPT vision vs Gemini vs our engine):**
- Bradycardia (ecbd3): GPT ✓ (sinus brady, not urgent) · Gemini ✗ (hallucinated STEMI + 2:1 block +
  hyperkalaemia) · engine = undetermined (few beats, honest).
- Complete heart block (ecghb): GPT ✗ MISSED (called sinus 1:1) · Gemini ✗ missed · **engine ✓ CAUGHT**
  (dual-rate AV dissociation).
- VT (ecgvt): GPT ✓ emergent · Gemini ✓ · engine ✓.
- AF (ecgaf33): GPT ✓ AF-RVR · Gemini ✓ · engine ✓.

**Decisions:** GPT-4o = the accurate vision model (conservative, no hallucination). Gemini = DROPPED as
default (over-reads — dangerous). Both vision models MISS complete heart block → our signal heartblock
detector stays as the mandatory cross-check. `vision_reader.read_ecg` default provider = `openai`.

**Live architecture (`pipeline.interpret` engine=full):**
1. Try GPT-4o vision (primary when a funded OpenAI key is present).
2. Full SIGNAL ENGINE (DL digitize → `rhythm_engine.classify_csv`, beat-gated, honest, catches heart
   block) = the reliable read when no vision API is available, AND the always-on heart-block cross-check.
3. Fast classical cross-check (AV-dissociation only) as a lightweight extra net.
4. Headline = vision if available else signal engine. Triage = sensitivity-first (URGENT wins);
   heart-block from the signal engine always escalates.

**Verified live with the UNFUNDED OpenAI key** (429): app falls to the signal engine → heart block reads
"URGENT — Complete 3rd-degree AV block", bradycardia reads "undetermined (few beats) — REFER" (honest,
never confidently wrong). UI shows "Vision read unavailable — add a funded OpenAI key".

**TO ENABLE GPT:** add billing to the OpenAI account (platform.openai.com → Billing). App then uses
GPT-4o automatically, no code change — paste the funded key into `.env`. Do NOT re-enable Gemini default.
Rollback path (Rajeev's instruction) is satisfied: the own signal engine is the working default today,
matured + beat-gated + golden-suite-guarded (`tests/rhythm_regression.py`, 12 cases). Files:
vision_reader.py, pipeline.py, shield-12lead.html, .env (gitignored).

## 15. MATURED OWN ENGINE — `ecg_engine.py` (NumPy/SciPy/NeuroKit2, 2026-07-15, Rajeev's directive)

"Fine-tune our engine with NumPy/SciPy/NeuroKit2/WFDB; if GPT fails, mature our own." Done, and
HONESTLY — used each library where it actually helps, not blind swapping:
- **NeuroKit2 QRS delineation was WORSE on our digitized signals** (over-estimated QRS width to ~200 ms
  → false VT on AF/brady/normal; and its P-wave delineation MISSED the block's fast atrial rate ~126,
  getting ~62). Proven by test — did NOT ship it for those.
- **KEPT the proven core**: `rhythm_engine` derivative-QRS width (VT 124 / normal 59) + `heartblock`
  dual-rate AV-dissociation (correctly gets atrial 126 on the block) + beat-sufficiency gate.
- **ADDED NeuroKit2 for what it IS good at**: measured **PR and QT intervals** (P/T delineation on the
  clean rhythm lead) → unlocks **first-degree AV block** (PR>210 with 1:1) and **long-QT** flag, which
  the old engine lacked. Installed in the 3.12 venv (`uv pip`, NeuroKit2 0.2.13 + SciPy 1.18.0).
- `ecg_engine.analyse(csv)` = `rhythm_engine.classify_csv` (core) + NeuroKit2 PR/QT enrichment. Runs in
  `.venv-dl` (py3.12); `pipeline._run_ecg_engine()` calls it via subprocess (OPENECG_PYTHON), falls back
  to in-process rhythm_engine if the subprocess fails.
- Verified live end-to-end (vision 429 → signal engine): complete heart block → **URGENT** with
  PR 146 / QT 274 / QRS 95 ms shown; bradycardia → honest "undetermined, 3 beats". Golden suite still
  **12/12**. UI reader label: "signal engine (NumPy/SciPy/NeuroKit2)".
- Honest limit unchanged: rhythm from few panel beats stays beat-gated (undetermined) — NeuroKit doesn't
  create beats that digitization didn't capture. The engine detects VT, complete/high-grade AV block,
  1st-degree AV block, AFib, flutter, SVT, sinus brady/normal/tachy, long-QT — from measured features,
  never confidently wrong. Files: ecg_engine.py, pipeline.py, shield-12lead.html.

## 16. FALSE "AF SUSPECT" FIX + RHYTHM-STRIP RATE-RESCUE (2026-07-16, Rajeev-reviewed)

Triggered by Rajeev: a borderline-brady 12-lead came out headlined "undetermined — 3 beats" but with a
red **"Atrial Fibrillation (suspect)"** chip under it (and a bogus "polymorphic VT" note over a 36 ms QRS).

**16.1 Root cause — two rhythm readers on screen.** The gated engine (`ecg_engine`/`rhythm_engine`) was
honest ("undetermined, 3 beats"), but the LEGACY `assess_rhythm` (pipeline.py) was UNGATED — `if cv>0.20 →
"AF (suspect)"`. On a few-beat image the panel-stitch joins inflate CV to ~0.36 → fabricated AF. The UI hid
that legacy chip only when GPT VISION was present; GPT was 429 (unfunded), so it leaked through.

**16.2 Two fixes (both shipped, approved):**
- **UI** (`shield-12lead.html`): the legacy `fd.rhythm` chip is now suppressed when EITHER vision OR the
  gated `signal_rhythm` is present — one rhythm verdict on screen, never two contradicting.
- **Engine** (`assess_rhythm`): beat-gated — `<4 clean beats → "undetermined"`, never AF. VT exempt.
- Also: added a **BETA build badge** to the header + **no-cache headers** on `/` (index) so a stale cached
  page can never show a wrong result again (that was the first-reported symptom).

**16.3 Rhythm-strip RATE-RESCUE (per GPT ground-truth review of the brady).** GPT read the brady as sinus
~52 bpm because it counted the ~10-beat bottom **lead-II rhythm strip**; our engine only saw the DL
digitizer's 2.5 s panels (~3 beats) → abstained. Our engine already HAS the rate/threshold/1:1 logic — it
was starved of beats. Fix = feed the 10 s strip into the SAME gated engine.
- **`_locate_rhythm_strip`** rebuilt as a PURE-CV gap-based localizer: auto-crop frame → Otsu-binarize →
  segment rows by whitespace GAPS (not an ink threshold, which merged rows → whole-frame → false VT) → pick
  the bottom-most SINGLE-trace band (reject 4-lead panel rows by their ~3 column-seam baseline jumps).
- **SINUS-ONLY cap** (`_rhythm_strip_read`, finalized with Rajeev): accept ONLY sinus brady/normal/tach
  (incl. "Bradycardia — assess for AV block" at REFER); DISCARD URGENT, VT/wide family, flutter, AF,
  complete/3rd/high-grade block. (Fixed the old bare-"block" reject that wrongly killed plain brady — a real
  block is caught by its URGENT triage.) Accept also requires physiologic rate 30–150 and MORE beats than
  the panel read.
- **NEVER DE-ESCALATE** (`interpret` no-vision branch): `triage_final` = most urgent of panel / strip /
  cross-check. The strip can add a measured rate but can never calm a flagged ECG.
- **ON by default** (kill-switch `ECG_STRIP_RESCUE=0`). Safe by construction: a mislocalized/noisy strip
  yields a wide/irregular verdict the cap discards; it can never raise an emergency nor an all-clear.
- VERIFIED: golden **12/12**; across 9 test ECGs the ONLY read that changes is the brady (→ 43 bpm REFER) —
  normal/AF×2/VT/block/flutter/ecbd3/complete-block all safely discarded; live: brady→bradycardia,
  normal→normal sinus (strip garbage discarded, NO false VT, triage REFER).

**16.4 LESSON (rule 7 — root-cause / don't repeat).** A PRIOR session had already built a flag-gated
localizer + narrow cap (this same feature) and I rebuilt it from scratch before noticing. **GREP THE
CODEBASE for existing functions before building** — `_locate_rhythm_strip`, `_rhythm_strip_read`,
`ECG_STRIP_RESCUE` all pre-existed. Also: NO LLM/vision model at RUNTIME (locked with Rajeev 2026-07-16) —
the localizer is pure classical CV; vision (`vision_reader`) is the funded-online path only.

Files: pipeline.py (`_locate_rhythm_strip`, `_rhythm_strip_read`, `_STRIP_ACCEPT`/`_STRIP_REJECT`,
`assess_rhythm` beat-gate, `interpret` never-de-escalate), shield-12lead.html (chip suppression, BETA badge),
app.py (no-cache headers).

## 17. DIGITIZATION QUALITY PROGRAM — deskew + darkness-weighted extraction (2026-07-16, IN PROGRESS)

**Why this exists.** Rajeev ran a real MI ECG through the engine; it read "Refer — Sinus rhythm (normal
rate)" and MISSED the MI. Correct-by-design: our engine is the TIMING lane (rhythm/rate/AV block/PR/QT) and
has **zero ST-segment / morphology analysis**, so it cannot see MI, ischaemia, hypertrophy, BBB. Rajeev wants
the full clinical list (all arrhythmias, blocks, ischaemia, hypertrophy, LGL, long-QT, hyperK/hypoK, PE).

**Architecture agreed.** Two lanes: TIMING (rules, mostly built) + MORPHOLOGY. The morphology route is the
**PTB-XL 1-D signal CNN** we already trained (`ptbxl/model_ptbxl.pt`, `ptbxl/ptbxl_infer.py`) — a waveform
classifier, NOT a vision/LLM model (offline, deterministic, few MB). Rajeev accepts this is different from the
banned vision path *in principle*; final yes deferred ("explain the difference first" — explained). **LOCKED:
NO LLM/vision model at runtime, ever** (Rajeev, emphatic).

**Gating dependency = digitization quality.** Every morphology finding (CNN or hand-rules) needs a clean,
calibrated per-lead waveform; the CNN is out-of-distribution on dirty image-digitized signals; LVH etc. need
trusted mm voltage. So Rajeev chose **fix digitization FIRST**.

**17.1 Benchmark (DONE) — `tests/bench_digitize.py`.** Renders PTB-XL ground-truth leads to standard
25mm/s·10mm/mV strip images under degradation conditions, runs the real tracer, scores recovered-vs-true
(Pearson r, r>0.9%, rate error). Run: `.venv-dl/bin/python tests/bench_digitize.py [N]`. **Key finding:** the
tracer is fine on clean/pink (r≈0.94) — the real-world failures are specific degradations. Ranked culprits:
**SKEW is dominant** (2° tilt → r 0.44), then low-amplitude (0.87) and JPEG (0.88); pink grid alone is NOT a
problem (corrected an earlier wrong assumption). "hard" (all combined) = r 0.13, rate err 33 bpm — reproduces
the ecbd3-class real failure in a measurable way.

**17.2 Fix 1 (DONE, PROVEN, NOT WIRED) — `deskew.py`.** Projection-variance auto-level: rotates the angle
that maximises horizontal-projection sharpness; a guard (min_angle 0.8°, margin 0.15) leaves already-level
images alone. Benchmark: **skew r 0.44 → 0.92**, negligible effect on clean/pink (median unchanged).

**17.3 Fix 2 (DONE, PROVEN, NOT WIRED) — `trace_extract.py`.** Replaces the mean-of-binary-Otsu-mask column
estimate with a **darkness-weighted centroid** (weight = paper−gray) so black trace ink dominates the lighter
grid. Root cause of the low-amp/JPEG failure: once Otsu binarizes, a faint grid pixel counts the same as trace
ink and swamps a small deflection. Benchmark: **low-amp 0.87 → 0.94, JPEG 0.88 → 0.94, zero regression on
clean/pink**. (Debugging note: a continuity clamp first flattened QRS spikes as "outliers" and regressed
everything — REMOVED; the win appeared once removed.)

**Combined (deskew + new extractor), N=40 lead II:** clean 0.938 · pink 0.938 · low-amp **0.939** · JPEG
**0.939** · skew **0.926** · hard **0.13→0.80**. Every single failure mode now ≥0.93 except the extreme
stacked "hard" (0.80, was 0.13). Both fixes pure cv2/numpy, offline.

**17.4 NEXT (resume here).** Wire BOTH fixes into `pipeline.py` together (Rajeev's plan — prove the set, wire
once):
  1. `deskew` → in `rasterize()` (or on `gray` at the top of `interpret`) so every read works on a levelled image.
  2. `trace_extract.extract_trace` → replace the body of `pipeline._extract_trace` (used by the strip
     localizer, classical digitize, and fast cross-check — so re-verify all three).
  3. VERIFY after wiring: golden suite 12/12; app end-to-end on the test ECGs (no regression); **re-test the
     real ecbd3 pink-grid brady** — its profile is low-amp/JPEG, so this is the true test of whether Rajeev's
     own file now reads a clean bradycardia offline.
Then continue the digitization list (calibration/mm for voltage; harder "hard"-case robustness) and only after
that revisit the morphology lane (ST screen / PTB-XL CNN) per §16-motivation.

Data/tooling already local: `ptbxl/records100/` (12,177 ground-truth records), `ptbxl_X100.npz`,
`ptbxl_database.csv`, `scp_statements.csv`, trained `model_ptbxl.pt` + `ptbxl_infer.py`. `.venv-dl` has
cv2+wfdb+matplotlib+scipy+torch. Files added this session: `deskew.py`, `trace_extract.py`,
`tests/bench_digitize.py`. **Nothing wired into the running pipeline yet — the app is unchanged/safe.**
