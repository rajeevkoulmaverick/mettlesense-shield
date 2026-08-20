<img src="docs/img/wordmark.png" alt="MettleSense Shield" width="300">

# Shield — ECG screening for the place with no cardiologist

**Nine conditions from a wearable strip. Twelve leads from a photograph of paper. One doctrine: abstain when the signal is not there, over-refer when the call is close, and never be confidently wrong.**

![status](https://img.shields.io/badge/status-research%20beta%20v2.0-00e5ff?style=flat-square)
![regression](https://img.shields.io/badge/rhythm%20regression-12%2F12-00e676?style=flat-square)
![acceptance](https://img.shields.io/badge/phase--0%20acceptance-3%2F3-00e676?style=flat-square)
![lanes](https://img.shields.io/badge/lanes-1--lead%20%C2%B7%2012--lead-9d7bff?style=flat-square)
![device](https://img.shields.io/badge/not%20a%20medical%20device-ff2d6f?style=flat-square)

An ECG machine costs less than a motorcycle. A cardiologist who can read its output does not exist within a day's travel of most of the people using one. That asymmetry is the whole product.

The two failure modes are not symmetric, and every design decision below follows from refusing to pretend they are:

| Failure | Cost |
|---|---|
| A missed STEMI, complete AV block or VT | A death a referral would have prevented |
| A referral that turns out to be nothing | A bus fare a family could not spare, and a day's lost wages |

---

## What it did, on real files

Eight recordings through the single-lead dashboard. No tuning between runs. Every figure below is what the tool printed.

| Input | Verdict | ICD-10 | HR | CV(RR) | RMSSD | SampEn | Confidence | Recovery |
|---|---|---|---:|---:|---:|---:|---|---|
| `ecg_vtach_clean.csv` <sup>†</sup> | VTach — suspect | I47.2 | 200 | 0.029 | 11.5 | 2.708 | high | suppressed |
| `c_vfib.csv` <sup>†</sup> | VFib — suspect | I49.01 | 88 | 1.356 | 1487.8 | 0.844 | high | suppressed |
| **`blind_vtach.csv`** | VTach — suspect | I47.2 | 200 | 0.029 | 11.5 | 2.708 | **low** | suppressed |
| **`blind_vfib.csv`** | VFib — suspect | I49.01 | 88 | 1.356 | 1487.8 | 0.844 | **medium** | suppressed |
| `c_asys.csv` | Asystole — suspect | I46.9 | 15 | 0.000 | 0 | 0.693 | high | suppressed |
| `sample_afib_ecg.csv` | AFib — suspect | I48.91 | 78 | 0.235 | 236.5 | 2.741 | **low** | suppressed |
| `ecg_afib_1lead.pdf` <sup>‡</sup> | AFib — suspect | I48.91 | 75 | 0.092 | 116.9 | — | medium | suppressed |
| `ECG-AFib-Polar-H10-Test.pdf` | AFib — suspect | I48.91 | 136 | 0.212 | 131.9 | — | medium | suppressed |

<sup>†</sup> carries a ground-truth `annotation` column, so the device-override path answers and the classifier never runs — **these two are not blind tests.**
<sup>‡</sup> a synthetic teaching PDF whose own footer reads *"for educational/research use only"*, containing the printed string `DIAGNOSIS: Atrial Fibrillation`.

**The two rows in bold are the number worth quoting.** They are the same two files with the `annotation` column deleted, so nothing tells the tool the answer. VT is still caught on *HR 200, CV(RR) 0.029*; VF on *minRR 104 ms, CV 1.356, CVclean 1.560*. Same verdicts, honestly downgraded confidence. The label was not doing the work.

Two more things in that table matter as much as the verdicts.

**Confidence tracks corroboration, not certainty.** A raw CSV with no annotation gets `low`. The same arrhythmia arriving with a device classification gets `high`. The system distinguishes *"my arithmetic says irregular"* from *"my arithmetic says irregular and so does the device that recorded it"*, and does not launder one into the other.

**Every row says `suppressed`.** Recovery score and workout guidance are computed and then withheld the instant any arrhythmia flag fires. There is no configuration in which a green 93/100 appears beside a red alert.

---

## Architecture

![Screening architecture](docs/img/architecture.png)

---

## The failures worth writing down

Four defects. Each was found by a real file rather than a unit test, and each was settled by measurement rather than argument.

### 1 · The annotation that came from a footer

`ECG-AFib-Polar-H10-Test.pdf` returned **"Device/annotation confirmed: Atrial Fibrillation detected"** at high confidence. There is no annotation in that file. All six pages contain only a header, `Heart Rate`, `RMSSD`, `SDNN`, and the footer:

```
Test file — ECG-AFib dashboard validation. Not a medical record.
```

None of the eight full-phrase rhythm patterns matched. What matched was the abbreviation fallback, `/\bAFib\b/i`, against **`ECG-AFib`** in that footer — a hyphen is a non-word character, so the word boundary sits immediately before `AFib` and the pattern matches inside the token.

That branch returns immediately with `deviceOverride: true`, so the entire nine-condition classifier is skipped. The Polar RMSSD rules that should have answered never ran.

**Why it mattered beyond one file.** Any PDF whose text contains `AFib`, `VFib`, `VTach` or `SVT` anywhere — a report title, a filename printed into a header, a clinic letterhead reading "AFib Clinic" — produced a device-confirmed verdict at high confidence with the classifier bypassed. `VFib` and `VTach` both route to `critical`.

**Fix.** Abbreviations are now only honoured when the source is a device that actually prints classifications, only when a rhythm keyword appears within ±90 characters of the match, and never inside a hyphenated or underscored token:

```js
const rxAbbr = [{rx: /(?<![-_\/\w])AFib\b/ig, label: 'Atrial Fibrillation'}, /* … */];
const CTXRX  = /rhythm|classification|classified|interpretation|diagnos|finding|result/i;
```

**Verification.** All eight files re-run before and after. Exactly one row moved: this file, from `high` to `medium`, now answering through the real rule — *"Irregular rhythm: RMSSD 121 ms at HR 141 bpm."* Every other verdict, metric and confidence value is byte-identical, so the change is surgical rather than merely plausible.

**Lesson.** A regex over free text is an assertion about a document format you do not control. `\b` is not the boundary you think it is. And a fallback path that can `return` a critical verdict deserves the same scrutiny as the primary one — it had authority nobody had audited.

### 2 · Two rhythm readers on one screen

A borderline bradycardia rendered as *"undetermined — 3 beats"*, honest and correct, with a red **"Atrial Fibrillation (suspect)"** chip beneath it and a "polymorphic VT" note over a 36 ms QRS.

**Cause.** Two readers were live at once. The gated engine abstained properly. A legacy `assess_rhythm` path was ungated — `if cv > 0.20 → AF suspect` — and on a few-beat image the panel-stitch joins inflate CV to ~0.36. The UI suppressed the legacy chip only when the vision reader was present; the vision key was unfunded, so it leaked through.

**Fix.** The legacy chip is suppressed whenever *either* reader is present, so one verdict reaches the screen and never two that contradict. The legacy engine is itself beat-gated: under four clean beats it returns "undetermined", never AF. VT stays exempt.

**Lesson.** Two code paths that can write to the same UI slot are one bug waiting for a specific failure. The bug was not the CV threshold — it was a fallback with unaudited authority. (The same shape as defect 1, found six weeks apart.)

### 3 · The library that was worse, and got rejected

NeuroKit2 was brought in to replace hand-rolled QRS delineation. It was tested rather than adopted, and it lost: on image-digitised signals it over-estimated QRS width to ~200 ms, producing false VT on AF, bradycardia and normal traces, and its P-wave delineation missed the complete-block case's fast atrial rate, reading ~62 bpm where the truth was ~126.

The proven core stayed — derivative QRS width (VT 124 ms against a normal 59) and dual-rate AV-dissociation detection. NeuroKit2 *was* adopted for what it is actually good at: measured PR and QT on a clean rhythm lead, which unlocked first-degree AV block (PR > 210 ms at 1:1) and a long-QT flag the previous engine could not produce at all.

**Lesson.** "Use the well-known library" is a hypothesis, not a decision. Benchmark it against the thing it replaces, on your data, and keep the boring code when the boring code wins.

### 4 · The feature that already existed

A rhythm-strip localiser and a narrow acceptance cap were built from scratch across a session, then found already present under `_locate_rhythm_strip`, `_rhythm_strip_read` and the `ECG_STRIP_RESCUE` flag, written by an earlier session.

**Lesson.** Grep before you build. Recorded because a lesson only counts once it is somewhere the next person will read it.

---

## Lane A · single lead, in the browser

Open the HTML file. Nothing is uploaded, no account exists, and the recording never leaves the machine.

**Nine conditions, evaluated in a fixed order.** The order is the safety argument: a condition is only cleared once every more dangerous condition above it has been ruled out.

| # | Condition | ICD-10 | Rule as implemented |
|---|---|---|---|
| 1 | Ventricular tachycardia | I47.2 | HR > 150 with CV(RR) < 0.05, or HR > 200 with CV < 0.15 |
| 2 | Ventricular fibrillation | I49.01 | minRR < 250 ms · or RMSSD > 200 ms at HR > 100 · or CV > 0.40 with CV<sub>clean</sub> > 0.20 · or Polar reporting `"??? ms"` |
| 3 | Asystole | I46.9 | HR < 26 bpm, or a flatline gate: signal SD < 15 µV across the record |
| 4 | Atrial flutter | I48.3 | HR 250–350 with CV < 0.03, or HR 120–160 with CV < 0.02 |
| 5 | SVT | I47.1 | HR > 150 with CV < 0.10, having excluded VT and flutter |
| 6 | Atrial fibrillation | I48.91 | CV(RR) > 0.15 **and** SampEn > 0.5 **and** ≥ 10 RR intervals |
| 7 | Long QT | I45.81 | QTc > 500 ms (Bazett), flagged with ±30–40 ms single-lead uncertainty |
| 8 | Bradycardia / tachycardia | R00.1 | Profile-dependent — see below |
| 9 | Sinus rhythm | Z03.89 | Reached only when all eight above are clear |

**Five HRV metrics, not one.** Most wearables surface RMSSD alone. RMSSD cannot separate *irregular* from *merely slow*, which is the distinction the whole classifier turns on.

| Metric | What it carries |
|---|---|
| RMSSD | Beat-to-beat parasympathetic tone |
| SDNN | Total autonomic load |
| pNN50 | Proportion of successive intervals differing by > 50 ms |
| CV(RR) | Rhythm irregularity — the AF and flutter discriminator |
| SampEn | Non-linear irregularity, m = 2, r = 0.2 × SD |

**Population profile.** A resting 38 bpm in an endurance athlete is physiology. The athlete and general profiles carry different bradycardia thresholds and the UI switches between them live. *See "Known defects" — the athlete threshold currently disagrees with the guideline it cites.*

<table>
<tr>
<td width="50%"><img src="docs/img/lane-a-vt-blind.png" width="100%"></td>
<td width="50%"><img src="docs/img/lane-a-afib-csv.png" width="100%"></td>
</tr>
<tr>
<td><b>Blind VT.</b> Annotation column removed. HR 200, CV(RR) 0.029 → critical, ICD-10 I47.2, recovery suppressed and workout guidance withdrawn.</td>
<td><b>AFib from raw CSV.</b> CV(RR) 0.235, SampEn 2.741 → flagged, but at <b>low</b> confidence, because nothing corroborates the arithmetic.</td>
</tr>
</table>

---

## Lane B · twelve leads, from a photograph

A clinic with an ECG machine and no one to read it. Phone photo, flatbed scan or cart printout.

**From paper to a waveform.** Pure OpenCV and NumPy — no model of any kind runs in this stage.

1. **Rasterise** — PDF or photo to grayscale, auto-crop the paper frame.
2. **Deskew** — rotate to the angle maximising horizontal-projection sharpness; a guard (≥ 0.8° tilt, margin 0.15) leaves level images untouched.
3. **Quality gate** — below threshold the answer is "re-shoot", not a guess.
4. **Trace extraction** — a darkness-weighted centroid, weight = *paper − gray*, so trace ink outvotes the printed grid. The previous mean-of-Otsu-mask estimate counted a faint grid pixel the same as trace ink and swamped small deflections.
5. **Rhythm-strip localiser** — Otsu, then segment rows by whitespace gaps rather than an ink threshold, and take the bottom-most single-trace band. Panel rows are rejected by their column-seam baseline jumps.

**Digitisation benchmark.** PTB-XL ground-truth leads re-rendered as 25 mm/s strips, degraded, then traced with the real pipeline. Pearson *r* against truth, N = 40, lead II.

| Degradation | Before | After | What changed it |
|---|---:|---:|---|
| Clean | 0.938 | 0.938 | — no regression |
| Pink grid | 0.938 | 0.938 | — no regression |
| Low amplitude | 0.870 | **0.939** | darkness-weighted centroid |
| JPEG artefact | 0.880 | **0.939** | darkness-weighted centroid |
| Two-degree skew | 0.440 | **0.926** | projection-variance deskew |
| All combined | 0.130 | **0.800** | both — still the hard case |

Skew was the dominant failure by a wide margin, and pink grid alone turned out not to be a problem at all — which corrected a standing assumption. A continuity clamp was tried first, flattened QRS spikes as "outliers", regressed everything, and was removed; the win only appeared once it was gone.

**Four readers, allowed to disagree.**

| Reader | Sees | Good at | Cannot do |
|---|---|---|---|
| Timing | The reconstructed waveform | QRS width, AV dissociation, CV(RR), PR and QT | Anything about the ST segment |
| Morphology | The same waveform as a tensor | 23 diagnostic labels, PTB-XL 1-D CNN, macro-AUROC 0.902 | Generalise to traces recovered from dirty paper |
| Printed | The cart's measurement block, via OCR | Rate and intervals the machine measured directly | Be trusted on interpretation |
| Holistic | All twelve leads as an image | Reading the page the way an eye does | Be the only voice |

**Precedence** — VT → AV block → flutter → SVT → AFib → bradycardia → sinus. First rule that fires wins.

**Arbitration** — the most urgent verdict on the table is the verdict. A rescued rhythm strip may add a measured rate; it can never calm an ECG another reader has flagged.

> **On trusting the printed read.** The cart's own interpretation is used as an independent source, and the literature is clear that it is a fallible one. Machine misinterpretation of STEMI has been reported between 0% and 42% across studies ([Schläpfer & Wellens 2017](https://doi.org/10.1016/j.jacc.2017.07.723)); roughly 10% of 2,072 ECGs were machine-misinterpreted in one series ([Guglin & Thatai 2006](https://doi.org/10.1016/j.ijcard.2005.02.007)). Shield therefore trusts the printed **numbers** — rate, PR, QT, which carts measure well — considerably further than the printed **sentence**.

### A worked case, with known ground truth

The image below is rendered from **PTB-XL record 959** by [`tools/render12.py`](tools/render12.py) — 4×3 panels plus a lead-II rhythm strip, pink grid, 25 mm/s · 10 mm/mV, calibration pulses. PTB-XL is CC BY 4.0, so this figure is publishable and the answer is in the database:

> *"sinus rhythm, 98/min, with complete heart block and ventricular escape rate of 40/min"* — SCP codes `3AVB` 100, `IRBBB` 100, `ASMI` 15.

<img src="docs/img/ptbxl-3avb.png" width="100%">

What the readers said:

| Reader | Output | Against truth |
|---|---|---|
| Signal engine | "Bradycardia — assess for AV block", ventricular ~38, atrial ~98 | **Rates near-exact** (truth 40 / 98) — but it under-triaged to REFER |
| Holistic, direct call | "Third-degree AV block", URGENT, high confidence | **Diagnosis correct**, ventricular 36, atrial 50 (atrial rate wrong) |
| Holistic, through the pipeline, same image | "Second-degree AV block (2:1)", 33 / 66, URGENT | **Label wrong, triage right** |

The holistic reader gave two different diagnoses on one record across two runs, and the correct urgency both times. That is the entire argument for it being one voice of four, and for arbitrating on **urgency** rather than on **diagnosis**. The system did exactly that:

<img src="docs/img/lane-b-block.png" width="100%">

*"⚑ Readers differ — signal cross-check flagged REFER, vision URGENT. Took the more urgent (safety)."*

### Golden regression suite — 12 / 12

`tests/rhythm_regression.py` runs the rhythm engine over a fixed library of digitised ECGs with known ground truth and asserts a contract that is deliberately **not** "name every rhythm":

> VT and complete heart block always flag URGENT. A rhythm with enough beats is named confidently. A rhythm with too few beats is *never confidently wrong* — it is low-confidence REFER, and specifically never a false "AF" and never cleared as benign.

| Fixture | Beats | Read | Triage | Conf |
|---|---:|---|---|---|
| VT | 6 | Wide-complex tachycardia — treat as VT | **URGENT** | medium |
| Complete heart block | 6 | Complete (3rd-degree) AV block — suspect | **URGENT** | high |
| AF (20 beats) | 18 | Atrial fibrillation — suspect | REFER | high |
| AF with RVR (21 beats) | 19 | Atrial fibrillation — suspect | REFER | high |
| Bradycardia | 7 | Sinus bradycardia (likely — few beats) | REFER | low |
| Bradycardia | 8 | Sinus bradycardia | ROUTINE | medium |
| Normal | 4 | Sinus rhythm, normal rate (likely — few beats) | REFER | low |
| Atrial flutter | 6 | Sinus tachycardia (likely) — confirm vs SVT | REFER | low |
| SVT | 5 | Sinus tachycardia (likely) — confirm vs SVT | REFER | low |
| `ecbd3` — *was a false AF* | 3 | Rhythm undetermined — only 3 clean beats | REFER | low |
| `afib_std` — *was a false sinus* | 6 | Regular narrow tachycardia — sinus vs SVT | REFER | low |
| `afib_flutter` — *was cleared as NORMAL* | 4 | Sinus rhythm, normal rate (likely — few beats) | REFER | low |

Read the failures in that table honestly:

- **Flutter and SVT are not identified.** Both read as "sinus tachycardia, confirm vs SVT" at low confidence. F-waves and true SVT rates do not survive image digitisation. Neither is *cleared* — but positive flutter and SVT labelling is not claimed and should not be inferred from a passing suite.
- **A normal ECG at four beats reads REFER, not NORMAL.** That is the beat gate working as designed, and it is a real specificity cost: on few-beat images the system refers rather than reassures.
- **The last three rows are regressions that were caught.** Each once produced a confident wrong answer — a false AF, a false sinus, a benign clearance — and each is now pinned.

The Phase-0 acceptance suite (`tests/run_tests.py`) is separate and also passes: AFib coarse, AFib 12-lead, and a blurred image that correctly abstains — 3 / 3.

---

## The gates between a measurement and a sentence

| Gate | Rule |
|---|---|
| **Beat sufficiency** | A twelve-lead prints each panel over ~2.5 s, so the digitiser often recovers three or four beats. Under four clean beats the verdict is "undetermined", never a rhythm. VT and complete block are exempt — they rest on QRS width and AV dissociation, not on count. |
| **Sensitivity-first** | URGENT wins any disagreement between readers. |
| **Never de-escalate** | Final triage is the most urgent of the panel read, the rescued strip and the cross-check. |
| **Rate rescue, sinus only** | The ten-second lead-II strip may be re-read through the same gated engine to recover a real rate — accepting only sinus brady/normal/tachy, only at 30–150 bpm, only with more beats than the panel read. Urgent, VT, flutter, AF and block verdicts from the strip are discarded, so a mislocalised strip can neither raise an emergency nor issue an all-clear. |
| **Recovery is earned** | In Lane A, recovery score and workout guidance appear only when all nine checks clear. |

---

## Running it

```bash
# Lane B — twelve lead
cd ecg12 && bash run_mac.sh                 # → http://127.0.0.1:8012
./.venv/bin/python tests/rhythm_regression.py    # golden suite, 12 cases
./.venv/bin/python tests/run_tests.py            # Phase-0 acceptance, 3 cases
.venv-dl/bin/python tests/bench_digitize.py 40   # digitisation benchmark

# Lane A — single lead
open ecg-dashboard-v4.html                  # drop a PDF or CSV onto the page

# Regenerate the worked-case figure from PTB-XL
.venv-dl/bin/python tools/render12.py 3AVB docs/img/ptbxl-3avb.png
```

The holistic reader is configuration, not code: `VISION_PROVIDER=gemini|openai` in the environment or `ecg12/.env`. With no key it is simply absent and the deterministic engine answers alone.

---

## Known defects, open

Listed because a results page that only reports wins is not a results page.

| # | Defect | Status |
|---|---|---|
| 1 | **The athlete threshold is mislabelled, not miscoded.** The implementation has two levels: below 35 bpm raises a *low-severity* note ("normal for trained athletes, monitor if new or symptomatic") that does **not** suppress recovery, and below 30 bpm raises a warning that does. The 30 bpm level matches [Sharma et al. 2017](https://doi.org/10.1016/j.jacc.2017.01.015) exactly, which lists sinus bradycardia ≥ 30 bpm as a normal athlete finding. What is wrong is the public copy, which presents 35 as "the bradycardia threshold" and cites Sharma for it. | relabel, no code change |
| 2 | **The ESC pacing citation does not support "< 60 bpm".** [Brignole et al. 2013](https://doi.org/10.1093/eurheartj/eht150) states *"there is no defined heart rate below which treatment is indicated"*, and is superseded by the 2021 guideline. | citation to be replaced |
| 3 | ~~Full-phrase rhythm matching is not device-scoped.~~ **Fixed.** A rhythm phrase found in arbitrary document text is now tagged `classSource: 'document'`, reported as *"Document states: … — not a device classification"* at **medium**, and no longer bypasses the classifier. Re-running the eight files moved exactly one row: the synthetic teaching PDF, high → medium. | fixed, verified |
| 4 | **Asystole threshold disagrees with its own documentation.** Code fires below 26 bpm; the published description says "HR > 20 cannot be asystole". | reconcile |
| 5 | **AFib ICD-10 is inconsistent** — the app emits I48.91 (unspecified), the public description says I48.0 (paroxysmal). | pick one |
| 6 | ~~`pdf.js` is loaded from a CDN, so Lane A is not offline-capable as claimed.~~ **Fixed.** `pdfjs-dist` 3.11.174 is vendored beside the HTML; the page now loads with no network at all. | fixed, verified |
| 7 | **`deskew.py` and `trace_extract.py` are benchmarked but not wired into `pipeline.py`.** The table above is real; the shipped read does not yet use it. | next change |
| 8 | **The morphology CNN is held out of the shipped verdict** until voltage calibration lands — it is out-of-distribution on traces recovered from dirty paper. | deliberate |

### What is not measured

- **No prospective clinical study, no regulatory clearance, no labelled ground-truth cohort.**
- **No sensitivity or specificity** for the 1-lead classifier. Eight files is a smoke test, not a validation.
- **Macro-AUROC 0.902 is below the published PTB-XL state of the art** — [Strodthoff et al. 2021](https://doi.org/10.1109/JBHI.2020.3022989) report ~0.925 on the "all" task and ~0.930 on the diagnostic superclass. It is above the classical wavelet baseline (~0.849 / ~0.874). Quoted here with that comparison rather than without it.
- **The holistic reader is not reproducible at the label level** — see the worked case above.

---

## References

**Signal processing**
Pan J, Tompkins WJ. A real-time QRS detection algorithm. *IEEE Trans Biomed Eng.* 1985;BME-32(3):230–236. [doi](https://doi.org/10.1109/TBME.1985.325532) ·
Task Force of the ESC and NASPE. Heart rate variability: standards of measurement, physiological interpretation, and clinical use. *Circulation.* 1996;93(5):1043–1065. [doi](https://doi.org/10.1161/01.CIR.93.5.1043) ·
Richman JS, Moorman JR. Physiological time-series analysis using approximate entropy and sample entropy. *Am J Physiol Heart Circ Physiol.* 2000;278(6):H2039–H2049. [doi](https://doi.org/10.1152/ajpheart.2000.278.6.H2039) ·
Lake DE, Richman JS, Griffin MP, Moorman JR. Sample entropy analysis of neonatal heart rate variability. *Am J Physiol Regul Integr Comp Physiol.* 2002;283(3):R789–R797. [doi](https://doi.org/10.1152/ajpregu.00069.2002) ·
Tateno K, Glass L. Automatic detection of atrial fibrillation using the coefficient of variation and density histograms of RR and ΔRR intervals. *Med Biol Eng Comput.* 2001;39(6):664–671. [doi](https://doi.org/10.1007/BF02345439)

**Clinical thresholds and interpretation**
Sharma S, Drezner JA, Baggish A, et al. International recommendations for electrocardiographic interpretation in athletes. *J Am Coll Cardiol.* 2017;69(8):1057–1075. [doi](https://doi.org/10.1016/j.jacc.2017.01.015) ·
Kligfield P, Gettes LS, Bailey JJ, et al. Recommendations for the standardization and interpretation of the electrocardiogram, Part I. *Circulation.* 2007;115(10):1306–1324. [doi](https://doi.org/10.1161/CIRCULATIONAHA.106.180200) ·
Surawicz B, Childers R, Deal BJ, et al. Part III: Intraventricular conduction disturbances. *Circulation.* 2009;119(10):e235–e240. [doi](https://doi.org/10.1161/CIRCULATIONAHA.108.191095) ·
Rautaharju PM, Surawicz B, Gettes LS, et al. Part IV: The ST segment, T and U waves, and the QT interval. *Circulation.* 2009;119(10):e241–e250. [doi](https://doi.org/10.1161/CIRCULATIONAHA.108.191096) ·
Bazett HC. An analysis of the time-relations of electrocardiograms. *Heart.* 1920;7:353–370 — used with the caveat that it over-corrects at high rates; Vandenberk B, et al. *J Am Heart Assoc.* 2016;5(6):e003264 found Bazett performed worst of five formulae. [doi](https://doi.org/10.1161/JAHA.116.003264)

**Data and models**
Wagner P, Strodthoff N, Bousseljot R-D, et al. PTB-XL, a large publicly available electrocardiography dataset. *Sci Data.* 2020;7:154. [doi](https://doi.org/10.1038/s41597-020-0495-6) — CC BY 4.0 ·
Strodthoff N, Wagner P, Schaeffter T, Samek W. Deep learning for ECG analysis: benchmarks and insights from PTB-XL. *IEEE J Biomed Health Inform.* 2021;25(5):1519–1528. [doi](https://doi.org/10.1109/JBHI.2020.3022989) ·
Goldberger AL, et al. PhysioBank, PhysioToolkit, and PhysioNet. *Circulation.* 2000;101(23):e215–e220. [doi](https://doi.org/10.1161/01.CIR.101.23.e215)

**On automated interpretation, and on wearables**
Schläpfer J, Wellens HJ. Computer-interpreted electrocardiograms: benefits and limitations. *J Am Coll Cardiol.* 2017;70(9):1183–1192. [doi](https://doi.org/10.1016/j.jacc.2017.07.723) ·
Guglin ME, Thatai D. Common errors in computer electrocardiogram interpretation. *Int J Cardiol.* 2006;106(2):232–237. [doi](https://doi.org/10.1016/j.ijcard.2005.02.007) ·
Mannhart D, et al. Clinical validation of 5 direct-to-consumer wearable smart devices to detect atrial fibrillation: BASEL Wearable Study. *JACC Clin Electrophysiol.* 2023;9(2):232–242 — Apple Watch 6 sensitivity 85%, specificity 75%, 18% inconclusive. [doi](https://doi.org/10.1016/j.jacep.2022.09.011) ·
Perez MV, et al. Large-scale assessment of a smartwatch to identify atrial fibrillation. *N Engl J Med.* 2019;381(20):1909–1917. [doi](https://doi.org/10.1056/NEJMoa1901183) ·
Skála T, et al. Feasibility of evaluation of Polar H10 chest-belt ECG in patients with a broad range of heart conditions. *Cor et Vasa.* 2022;64(4):411–422. [doi](https://doi.org/10.33678/cor.2022.083)

**A note on Polar.** The H10 ships no atrial-fibrillation classifier — it provides RR intervals and a raw single-lead trace, and no sensitivity or specificity for automated AF detection on that device exists. Shield's Polar path is its own: the `"??? ms"` fingerprint, which is the device declining to report an interval, and RMSSD-versus-rate rules that are labelled `medium` because they are inference, not confirmation.

---

## Licence and disclaimer

Code released under the MIT Licence. Figures derived from PTB-XL are CC BY 4.0 (Wagner et al. 2020). No patient data is included in this repository, and none ever will be.

> **MettleSense Shield is a screening and decision-support tool under active cardiologist review. It is not a diagnostic medical device, has not been cleared by any regulator, and has not been validated for clinical use. Every finding requires confirmation by a clinician with a diagnostic 12-lead ECG. If you have chest pain, syncope or severe symptoms, contact emergency services.**
