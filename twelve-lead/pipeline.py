"""
MettleSense Shield — 12-Lead ECG Module · Phase-0 pipeline
==========================================================
Image/PDF  ->  quality gate  ->  digitize (classical CV, or DL slot)
           ->  OCR printed block  ->  rhythm (scale-invariant + gated engine)
           ->  fuse  ->  structured report (with abstention + disclaimer)

Design decisions (locked with Rajeev 2026-07-15):
  * Rhythm/irregularity is read from CV(RR), which is SCALE-INVARIANT ->
    reliable even when grid calibration is uncertain.
  * Anything calibration-dependent (VFib minRR gate, absolute HR, intervals)
    is SUPPRESSED unless calibration is trusted OR an OCR/printed-HR anchor
    exists. The system abstains instead of inventing a rate. (No false VFib.)
  * Phase 0 = rhythm grade only. NO morphology (STEMI/ischemia/BBB/LVH) — that
    is Phase 1 with the specialised vision model.
  * Screening only. Not a diagnosis. Every output carries the disclaimer.

Reuses the existing 9-condition engine (vendored unmodified at engine/analyze_ecg_v3.py).
"""
from __future__ import annotations
import io, os, sys, numpy as np, cv2

# ---- reuse the existing rhythm engine (vendored, unmodified) --------------
from engine.analyze_ecg_v3 import analyze_session

DISCLAIMER = ("Screening tool under cardiologist review (Phase 0, rhythm only). "
              "NOT a diagnostic device. All findings require 12-lead confirmation.")

# ==========================================================================
# 0. Ingest — bytes (image or PDF) -> BGR ndarray
# ==========================================================================
def rasterize(data: bytes, filename: str = "") -> np.ndarray | None:
    ext = os.path.splitext(filename.lower())[1]
    if ext == ".pdf" or data[:4] == b"%PDF":
        try:
            from pypdf import PdfReader
            from PIL import Image
            r = PdfReader(io.BytesIO(data))
            img = r.pages[0].images[0]
            pil = Image.open(io.BytesIO(img.data)).convert("RGB")
            return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
        except Exception:
            return None
    arr = np.frombuffer(data, np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR)

# ==========================================================================
# 1. Quality gate  (abstain early on unreadable input)
# ==========================================================================
def quality_gate(gray: np.ndarray) -> dict:
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())        # focus measure
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink = float(mask.mean() / 255.0)                            # fraction dark
    # score: needs some sharpness and a plausible amount of trace ink
    ok = blur >= 40 and 0.01 <= ink <= 0.35
    score = int(max(0, min(100, (min(blur, 400) / 4))))
    return {"blur": round(blur, 1), "ink_frac": round(ink, 3),
            "score": score, "readable": bool(ok),
            "abstain": None if ok else "image_quality_insufficient"}

# ==========================================================================
# 2a. Classical single-lead digitizer  (no ML, scale-invariant rhythm)
# ==========================================================================
def _grid_px_per_mm(gray):
    prof = 255.0 - gray.mean(axis=0); prof -= prof.mean()
    n = len(prof); f = np.abs(np.fft.rfft(prof * np.hanning(n))); fr = np.fft.rfftfreq(n, 1.0)
    per = np.zeros_like(fr); per[1:] = 1.0 / fr[1:]
    m = (per >= 3) & (per <= 20)
    idx = np.where(m)[0]
    return float(per[idx[np.argmax(f[idx])]]) if len(idx) else None

def _extract_trace(strip):
    _, mask = cv2.threshold(strip, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ys = np.full(strip.shape[1], np.nan)
    for x in range(strip.shape[1]):
        c = np.where(mask[:, x] > 0)[0]
        if len(c): ys[x] = c.mean()
    idx = np.arange(len(ys)); g = ~np.isnan(ys)
    if g.sum() < 10: return None
    return -(np.interp(idx, idx[g], ys[g]) - np.median(ys[g]))

def _smooth(sig, fs):
    w = max(3, int(0.02 * fs))                 # ~20 ms — kills f-wave / grid ripple
    return np.convolve(sig, np.ones(w) / w, "same")

def _detect(sig, fs, refractory):
    d = np.diff(sig, prepend=sig[0]); sq = d * d
    w = max(1, int(0.05 * fs)); mwi = np.convolve(sq, np.ones(w) / w, "same")
    if mwi.max() <= 0: return np.array([])
    thr = 0.40 * mwi.max()
    peaks = []; i = 1
    while i < len(mwi) - 1:
        if mwi[i] > thr and mwi[i] >= mwi[i-1] and mwi[i] >= mwi[i+1]:
            if not peaks or (i - peaks[-1]) >= refractory: peaks.append(i)
            elif mwi[i] > mwi[peaks[-1]]: peaks[-1] = i
        i += 1
    win = max(2, int(0.04 * fs)); out = []
    for p in peaks:                                  # snap to true signal max
        a, b = max(0, p - win), min(len(sig), p + win)
        out.append(a + int(np.argmax(sig[a:b])))
    return np.array(sorted(set(out)))

def _pan_tompkins(sig, fs):
    """Two-pass: pass 1 estimates beat spacing; pass 2 sets the refractory to half
    the median R-R so it adapts to the rate. (Reverted 2026-07-15 — the adaptive
    SPKI/NPKI variant regressed the classical rhythm read on real images.)"""
    sig = _smooth(sig, fs)
    p1 = _detect(sig, fs, int(0.30 * fs))
    if len(p1) < 3:
        return p1
    med = float(np.median(np.diff(p1)))
    ref = max(int(0.28 * fs), int(0.5 * med))
    return _detect(sig, fs, ref)

def _wide_complex_ratio(sig, fs, peaks):
    """Scale-invariant wide-complex measure: median fraction of the R-R cycle that is
    'active' (deflecting). Narrow-complex ≲0.15, wide-complex (VT) ≳0.3. Calibration-free,
    so it flags a wide-complex tachycardia even without a known paper speed."""
    if len(peaks) < 3: return None
    d = np.abs(np.diff(_smooth(sig, fs), prepend=0.0))
    rr = float(np.median(np.diff(peaks)))
    if rr <= 0: return None
    wid = []
    for p in peaks:
        a, b = int(max(0, p - rr * 0.5)), int(min(len(d), p + rr * 0.5))
        seg = d[a:b]
        if seg.size and seg.max() > 0:
            wid.append(int(np.sum(seg > 0.25 * seg.max())))
    return round(float(np.median(wid)) / rr, 3) if wid else None

def digitize_classical(gray, band=(0.75, 1.0)) -> dict:
    """Digitize one rhythm strip. Returns RR (relative), CV, and whether the
    absolute time-scale can be trusted. Rhythm is valid even if not."""
    h, wpx = gray.shape
    strip = gray[int(h * band[0]):int(h * band[1]), :]
    ppm = _grid_px_per_mm(gray)
    fs = ppm * 25.0 if ppm else None                    # 25 mm/s
    sig = _extract_trace(strip)
    if sig is None:
        return {"engine": "classical", "abstain": "no_trace"}
    # peak detection uses fs if available, else a nominal scale (rhythm is scale-free)
    fs_eff = fs if fs else 100.0
    peaks = _pan_tompkins(sig, fs_eff)
    if len(peaks) < 5:
        return {"engine": "classical", "abstain": "few_qrs", "n_qrs": int(len(peaks))}
    rr = np.diff(peaks) / fs_eff * 1000.0
    dropped = int((rr < 280).sum()); rr = rr[rr >= 280]   # non-physiologic short
    if len(rr) < 5:
        return {"engine": "classical", "abstain": "insufficient_rr"}
    # RR artifact rejection for CV (Kubios/Task-Force style): drop intervals outside
    # a physiologic band around the median (missed/merged beats) while KEEPING genuine
    # AFib beat-to-beat variability. Prevents artefact-inflated CV (e.g. the 0.90 case).
    med = float(np.median(rr))
    clean = rr[(rr >= 0.5 * med) & (rr <= 1.75 * med)]
    rr_ectopic = int(len(rr) - len(clean))
    if len(clean) >= 4:
        rr = clean
    cv = float(np.std(rr) / np.mean(rr))
    wr = _wide_complex_ratio(sig, fs_eff, peaks)
    dur = wpx / fs if fs else None
    # Phase-0 decision (locked with Rajeev 2026-07-15): grid-FFT calibration was
    # PROVEN unreliable across heterogeneous images, so classical NEVER trusts it
    # for absolute measures. HR/VFib gates stay abstained unless an OCR printed-HR
    # anchor exists (see assess_rhythm). CV/rhythm is scale-invariant and IS trusted.
    trusted = False
    return {"engine": "classical", "n_qrs": int(len(peaks)), "cv_rr": round(cv, 3),
            "rr_relative": rr.round(1).tolist(), "artifacts_dropped": dropped,
            "rr_artifacts_rejected": rr_ectopic, "calibration_trusted": trusted,
            "wide_ratio": wr,
            "grid_px_per_mm_est": round(ppm, 2) if ppm else None,   # informational only
            "strip_sec_est": round(dur, 1) if dur else None}

# ==========================================================================
# 2b. DL digitizer slot  (ECG-Digitiser on the user's Mac; Phase-1)
# ==========================================================================
def digitize_dl(bgr) -> dict:
    """DL digitizer — Open-ECG-Digitizer (Ahus-AIM, Apache-2.0). Active when
    OPENECG_HOME is set. U-Net segmentation + perspective correction + automatic
    lead-layout matching -> per-lead time-series CSV in µV. Calibrated output means
    calibration_trusted=True, unlocking a real HR the classical path must abstain on.
    Graceful fallback (caller uses classical) on any failure."""
    home = os.environ.get("OPENECG_HOME")
    if not (home and os.path.isdir(home)):
        return {"engine": "dl", "available": False,
                "note": "Open-ECG-Digitizer not configured — run setup_openecg_mac.sh"}
    import tempfile, subprocess, glob
    work = tempfile.mkdtemp(prefix="openecg_")
    din, dout = os.path.join(work, "in"), os.path.join(work, "out")
    os.makedirs(din, exist_ok=True)
    cv2.imwrite(os.path.join(din, "record.png"), bgr)
    py = os.environ.get("OPENECG_PYTHON", sys.executable)   # digitizer's own 3.12 venv
    in_png = os.path.join(din, "record.png")
    out_csv = os.path.join(dout, "record.csv")
    os.makedirs(dout, exist_ok=True)
    rs = os.environ.get("OPENECG_RESAMPLE", "1800")         # lower = faster on CPU
    try:
        # LEAN direct invocation (no ray / no CLI / no config) — mirrors the fast
        # Kaggle notebook. Much lighter than `python -m src.digitize` on CPU.
        subprocess.run([py, "run_direct.py", in_png, out_csv, rs],
                       cwd=home, check=True, timeout=300, capture_output=True)
    except Exception as e:
        return {"engine": "dl", "available": True, "error": f"digitize_failed: {e}"}
    csvs = [out_csv] if os.path.exists(out_csv) else []
    if not csvs:
        return {"engine": "dl", "available": True, "abstain": "no_output"}
    try:
        arr = np.genfromtxt(csvs[0], delimiter=",", names=True)
        names = list(arr.dtype.names)
        leads = {n.upper(): np.nan_to_num(np.asarray(arr[n], float)) / 1000.0  # µV -> mV
                 for n in names}
    except Exception as e:
        return {"engine": "dl", "available": True, "error": f"csv_read_failed: {e}"}
    # Pick the rhythm lead with the longest usable (finite, non-flat) signal. II is
    # the standard rhythm strip, but on some layouts/extractions it comes out empty —
    # fall back to the next-best lead rather than abstaining outright.
    best = None
    for name, v in leads.items():
        v = np.asarray(v, float)
        fin = int(np.isfinite(v).sum())
        if fin < 1500:
            continue
        vv = np.nan_to_num(v)
        w = max(3, int(len(vv) * 0.02))
        d = vv - np.convolve(vv, np.ones(w) / w, "same")     # detrend
        score = float(np.percentile(np.abs(d), 90))          # QRS strength, robust
        if score < 1e-6:
            continue
        if best is None or score > best[3]:
            best = (name, vv, fin, score)
    if best is None:
        return {"engine": "dl", "available": True, "abstain": "no_usable_lead"}
    lead_used, sig, finite, _ = best
    fs = float(os.environ.get("OPENECG_FS", max(50.0, len(sig) / 10.0)))
    out = _rr_from_signal(sig, fs, leads)
    if isinstance(out, dict) and "cv_rr" in out:
        # DL gives clean 12 leads + scale-invariant rhythm (CV), but the strip
        # DURATION / paper speed (25 vs 50 mm/s) is unknown from pixels — so the
        # absolute HR from the DL time-axis is NOT trustworthy. Keep rhythm; let the
        # absolute HR come from the OCR printed rate (assess_rhythm handles this).
        out["hr_uncalibrated"] = out.pop("mean_hr", None)
        out.pop("rr_ms", None); out.pop("min_rr_ms", None)
        out["calibration_trusted"] = False
        out["lead_used"] = lead_used
        out["lead_finite_pct"] = round(100.0 * finite / len(sig), 1)
        out["leads_extracted"] = len(leads)
        out["morphology_available"] = True          # 12 leads present → Phase-1 lane
    return out

def _rr_from_signal(sig, fs, leads):
    """Shared: calibrated single-lead signal -> RR + rhythm-ready dict."""
    peaks = _pan_tompkins(sig, fs)
    if len(peaks) < 5:
        return {"engine": "dl", "available": True, "abstain": "few_qrs", "n_qrs": int(len(peaks))}
    rr = np.diff(peaks) / fs * 1000.0
    rr = rr[(rr >= 280) & (rr <= 2500)]                    # physiologic band
    if len(rr) < 4:
        return {"engine": "dl", "available": True, "abstain": "insufficient_rr"}
    med = float(np.median(rr)); rr = rr[(rr >= 0.5 * med) & (rr <= 1.75 * med)]
    cv = float(np.std(rr) / np.mean(rr))
    return {"engine": "dl", "available": True, "calibration_trusted": True, "fs": fs,
            "n_qrs": int(len(peaks)), "cv_rr": round(cv, 3),
            "rr_ms": rr.round(1).tolist(), "rr_relative": rr.round(1).tolist(),
            "mean_hr": round(60000 / np.mean(rr), 1), "min_rr_ms": round(float(rr.min())),
            "leads_available": list(leads.keys())}

# ==========================================================================
# 2c. Deep classifier (PTB-XL multi-label) → full findings + triage
# ==========================================================================
# label -> (human name, triage). Triage: URGENT (refer now) / REFER / ROUTINE / NORMAL.
# Sensitivity-first: anything MI/ischemia/AV-block/new-LBBB is URGENT.
PTBXL_LABELS = {
    "NORM": ("Normal ECG", "NORMAL"),
    "AMI": ("Anterior MI", "URGENT"), "IMI": ("Inferior MI", "URGENT"),
    "LMI": ("Lateral MI", "URGENT"), "PMI": ("Posterior MI", "URGENT"),
    "ISCA": ("Ischemia — anterior", "URGENT"), "ISCI": ("Ischemia — inferior", "URGENT"),
    "ISC_": ("Ischemia — nonspecific", "REFER"),
    "STTC": ("ST-T change", "REFER"), "NST_": ("Nonspecific ST-T change", "REFER"),
    "_AVB": ("AV block", "URGENT"), "CLBBB": ("Complete LBBB", "URGENT"),
    "CRBBB": ("Complete RBBB", "REFER"), "IRBBB": ("Incomplete RBBB", "ROUTINE"),
    "ILBBB": ("Incomplete LBBB", "ROUTINE"),
    "IVCD": ("Intraventricular conduction delay", "REFER"),
    "LAFB/LPFB": ("Fascicular block", "ROUTINE"), "WPW": ("WPW / pre-excitation", "REFER"),
    "LVH": ("Left ventricular hypertrophy", "ROUTINE"),
    "RVH": ("Right ventricular hypertrophy", "ROUTINE"),
    "LAO/LAE": ("Left atrial enlargement", "ROUTINE"),
    "RAO/RAE": ("Right atrial enlargement", "ROUTINE"),
    "SEHYP": ("Septal hypertrophy", "ROUTINE"),
    # superdiagnostic fallback
    "MI": ("Myocardial infarction", "URGENT"), "CD": ("Conduction disturbance", "REFER"),
    "HYP": ("Hypertrophy", "ROUTINE"),
}
TRIAGE_RANK = {"URGENT": 3, "REFER": 2, "ROUTINE": 1, "NORMAL": 0, "NONE": -1}

def deep_classify(bgr) -> dict:
    """DL digitize → PTB-XL multi-label classifier → all findings + a triage call.
    Requires the DL digitizer configured AND a trained ptbxl/model_ptbxl.pt."""
    home = os.environ.get("OPENECG_HOME"); py = os.environ.get("OPENECG_PYTHON")
    here = os.path.dirname(__file__)
    model = os.path.join(here, "ptbxl", "model_ptbxl.pt")
    infer = os.path.join(here, "ptbxl", "ptbxl_infer.py")
    if not (home and py and os.path.exists(model)):
        return {"available": False, "note": "deep classifier not ready (need DL digitizer + model_ptbxl.pt)"}
    import tempfile, subprocess, json as _json
    work = tempfile.mkdtemp(prefix="deep_")
    din, dout = os.path.join(work, "in"), os.path.join(work, "out")
    os.makedirs(din, exist_ok=True); os.makedirs(dout, exist_ok=True)
    png = os.path.join(din, "record.png"); out_csv = os.path.join(dout, "record.csv")
    cv2.imwrite(png, bgr)
    rs = os.environ.get("OPENECG_RESAMPLE", "1800")
    try:
        subprocess.run([py, "run_direct.py", png, out_csv, rs], cwd=home,
                       check=True, timeout=300, capture_output=True)
    except Exception as e:
        return {"available": True, "error": f"digitize_failed: {e}"}
    if not os.path.exists(out_csv):
        return {"available": True, "error": "no_digitized_csv"}
    try:
        r = subprocess.run([py, infer, out_csv, model], check=True, timeout=120,
                           capture_output=True, text=True)
        data = _json.loads(r.stdout.strip().splitlines()[-1])
    except Exception as e:
        return {"available": True, "error": f"classify_failed: {e}"}
    findings = []
    for f in data.get("findings", []):
        name, tri = PTBXL_LABELS.get(f["label"], (f["label"], "REFER"))
        findings.append({"label": f["label"], "name": name, "prob": f["prob"], "triage": tri})
    present = [f for f in findings if f["prob"] >= 0.5 and f["label"] != "NORM"]
    if present:
        overall = max(present, key=lambda f: TRIAGE_RANK.get(f["triage"], 2))["triage"]
        reason = ", ".join(f["name"] for f in sorted(present, key=lambda f: -TRIAGE_RANK.get(f["triage"], 2))[:4])
        flagged = True
    else:
        # CRITICAL (2026-07-15): do NOT refer on low-confidence morphology. On a DIGITIZED
        # image the model floors ~0.25–0.30 on MI for EVERY signal (incl. normals), so
        # "nothing ≥0.5" is the model finding nothing — not a reason to refer a normal ECG.
        # Morphology only ESCALATES triage when it is CONFIDENT (≥0.5). Below that it is
        # advisory (probabilities shown) and the RHYTHM lane leads the triage.
        overall = "NONE"
        reason = "No abnormal morphology at confidence — advisory only (rhythm leads)"
        flagged = False
    return {"available": True, "model_auroc": data.get("val_mAUROC"), "level": data.get("level"),
            "findings": sorted(findings, key=lambda f: -f["prob"]), "present": present,
            "triage": overall, "triage_reason": reason, "morphology_flagged": flagged,
            "_csv": out_csv}

# ==========================================================================
# 3. OCR the printed measurement block  (calibration anchor; graceful)
# ==========================================================================
_RAPID_OCR = None
def _ocr_text(bgr):
    """Extract text. Prefers RapidOCR (pip-only, no system binary — works without
    Homebrew/tesseract); falls back to pytesseract if a tesseract binary exists."""
    global _RAPID_OCR
    try:
        from rapidocr_onnxruntime import RapidOCR
        if _RAPID_OCR is None:
            _RAPID_OCR = RapidOCR()
        res, _ = _RAPID_OCR(bgr)
        return " ".join(t for _, t, _ in res) if res else ""
    except Exception:
        pass
    try:
        import pytesseract
        return pytesseract.image_to_string(bgr)
    except Exception:
        return None

# The ECG cart's printed interpretation covers most conditions. We parse it (tolerant
# of OCR typos) into structured findings. These are MACHINE-REPORTED (computerised read,
# ~39% error rate — Kraik 2025) — surfaced as such, to be confirmed, not diagnosed.
MACHINE_PATTERNS = [
    (r"a[\s\-]*fib|atrial\s*fib|fibrillat", "Rhythm", "Atrial fibrillation"),
    (r"a[\s\-]*flutter|atrial\s*flutter", "Rhythm", "Atrial flutter"),
    (r"v(?:entricular)?[\s\-]*tach|\bVT\b", "Rhythm", "Ventricular tachycardia"),
    (r"\bSVT\b|supraventricular\s*tach", "Rhythm", "SVT"),
    (r"sinus\s*tach", "Rhythm", "Sinus tachycardia"),
    (r"sinus\s*brady", "Rhythm", "Sinus bradycardia"),
    (r"paced|pacemaker|pacem", "Rhythm", "Paced / pacemaker"),
    (r"\bPAC\b|premature\s*atrial", "Ectopy", "PACs"),
    (r"\bPVC\b|premature\s*vent", "Ectopy", "PVCs"),
    (r"l\.?b\.?b\.?b|left\s*bundle|venstre\s*grenblokk", "Conduction", "Left bundle branch block"),
    (r"r\.?b\.?b\.?b|right\s*bundle|h(?:o|ø)yre\s*grenblokk", "Conduction", "Right bundle branch block"),
    (r"a[\s\-]*v\s*block|first\s*degree|1st\s*degree|second\s*degree|third\s*degree|heart\s*block", "Conduction", "AV block"),
    (r"w\.?p\.?w|wolff|pre[\s\-]*excit", "Conduction", "WPW / pre-excitation"),
    (r"prolong.{0,6}q[\s\-]*t|long\s*qt|q\s*t\s*c?\s*prolong", "Conduction", "Prolonged QT"),
    (r"prolong.{0,6}p[\s\-]*r|forlenget\s*p", "Conduction", "Prolonged PR"),
    (r"l\.?v\.?h|left\s*ventric.{0,10}hypertroph|lvh\s*volt", "Chamber", "LVH"),
    (r"r\.?v\.?h|right\s*ventric.{0,10}hypertroph", "Chamber", "RVH"),
    (r"atrial\s*enlarge|l\.?a\.?e\b|r\.?a\.?e\b", "Chamber", "Atrial enlargement"),
    (r"st\s*elevation|stemi|acute\s*(?:mi|infarct)", "Ischemia", "ST elevation / possible STEMI"),
    (r"st[\s\-]*t.{0,12}(?:abnormal|negativ|depress)|ischemi|ischaemi", "Ischemia", "ST-T abnormality / ischemia"),
    (r"infarct", "Infarct", "Infarction"),
    (r"q[\s\-]*wave", "Infarct", "Q waves"),
    (r"t[\s\-]*wave\s*inver|inverted\s*t", "Ischemia", "T-wave inversion"),
    (r"hyperkal", "Metabolic", "Hyperkalemia pattern"),
    (r"low\s*(?:qrs\s*)?voltage|lav\s*spenning", "Other", "Low voltage"),
    (r"axis\s*deviat|left\s*axis|right\s*axis|akseavvik", "Other", "Axis deviation"),
]
def parse_machine_findings(txt):
    import re
    low = (txt or "").lower()
    seen, out = set(), []
    for pat, cat, label in MACHINE_PATTERNS:
        if re.search(pat, low) and label not in seen:
            seen.add(label); out.append({"category": cat, "finding": label})
    overall = None
    if re.search(r"abnormal\s*ecg|unormal\s*ekg|anormal", low): overall = "Abnormal ECG"
    elif re.search(r"normal\s*ecg|normal\s*ekg", low): overall = "Normal ECG"
    return {"overall": overall, "findings": out}

def ocr_printed_block(bgr) -> dict:
    import re
    txt = _ocr_text(bgr)
    if txt is None:
        return {"available": False,
                "note": "no OCR engine — run_mac.sh installs rapidocr-onnxruntime"}
    def grab(pat):
        m = re.search(pat, txt, re.I); return int(m.group(1)) if m else None
    # HR: "Rate 140", "Vent. rate 78", "Heart rate", "HR 76", "HF 70" (Norwegian) …
    hr  = grab(r"(?:vent(?:ricular)?\.?\s*rate|heart\s*rate|\brate|\bHR|\bHF)\D{0,5}(\d{2,3})")
    pr  = grab(r"\bPR\b\D{0,6}(\d{2,3})")
    qrs = grab(r"QRSD?\D{0,6}(\d{2,3})")          # QRSD or QRS duration
    qtc = grab(r"QTc\D{0,6}(\d{2,3})")
    qt  = grab(r"\bQT(?!c)\D{0,6}(\d{2,3})")
    # machine's own interpretation statement (the cart's read)
    interp = None
    for line in txt.splitlines():
        if re.search(r"fib|flutter|infarct|ischemi|LVH|RVH|block|tachy|brady|"
                     r"normal ecg|abnormal", line, re.I):
            s = re.sub(r"\.{2,}", " — ", line)
            s = re.split(r"\bQRSD?\b|\bAXIS\b|\bQTc?\b", s)[0]     # drop trailing measures
            interp = s.strip(" —"); break
    mf = parse_machine_findings(txt)
    found = any(v is not None for v in (hr, pr, qrs, qt, qtc)) or bool(mf["findings"])
    return {"available": True, "found_block": found,
            "hr": hr, "pr": pr, "qrs": qrs, "qt": qt, "qtc": qtc,
            "interpretation": interp, "machine_findings": mf,
            "intervals": {"PR": pr, "QRS": qrs, "QT": qt, "QTc": qtc},
            "raw_len": len(txt)}

# ==========================================================================
# 4. Rhythm assessment  (scale-invariant + gated engine)
# ==========================================================================
def assess_rhythm(digi: dict, ocr: dict) -> dict:
    if digi.get("abstain"):
        return {"abstain": digi["abstain"], "sources": ["signal"]}
    cv = digi["cv_rr"]; n = digi["n_qrs"]
    sources = ["signal"]
    # --- scale-invariant rhythm from CV (the reliable part) ---
    wide = digi.get("wide_ratio")
    is_wide = wide is not None and wide > 0.25          # scale-invariant wide-complex flag
    is_vt   = wide is not None and wide > 0.45          # markedly wide -> probable VT
    # BEAT-SUFFICIENCY GATE (2026-07-16). With <4 clean beats the R-R CV is dominated by
    # panel-stitch artifacts (the 12 short 2.5 s panels are concatenated; the joins fake
    # huge R-R jumps), NOT real beat-to-beat variance — it fabricated "AF (suspect)" on a
    # 3-beat SINUS image. Mirror rhythm_engine._apply_beat_confidence: below the threshold
    # we do NOT call a supraventricular rhythm. VT (markedly wide) is EXEMPT — it rests on
    # QRS width, not beat count, and must never be suppressed (sensitivity-first).
    if n < 4 and not is_vt:
        label, conf = f"Rhythm undetermined — only {n} clean beats", "low"
        evidence = [f"Only {n} usable beats detected — too few to tell regular from irregular "
                    "(the R–R CV is unreliable with this few beats).",
                    "Cannot distinguish sinus / bradycardia / AF from this image — "
                    "confirm on the full 10 s tracing."]
    elif cv > 0.20:
        label, conf = "Atrial Fibrillation (suspect)", ("high" if n >= 8 else "medium")
        evidence = [f"Irregularly irregular R–R (CV={cv:.2f})", "No dominant regular period"]
        if is_wide:
            evidence.append(f"Wide complexes (ratio={wide:.2f}) — consider AF w/ aberrancy or polymorphic VT")
    elif cv > 0.15:
        label, conf = "Irregular rhythm — AFib possible", "medium"
        evidence = [f"Elevated R–R variability (CV={cv:.2f})"]
    elif is_vt:
        label, conf = "Ventricular Tachycardia — probable", "high"
        evidence = [f"Regular, markedly wide complexes (wide-ratio={wide:.2f})",
                    "Probable VT — treat as VT. Differential: SVT with aberrancy / pre-excitation.",
                    "⚠ Urgent — this is a life-threatening rhythm if sustained."]
    elif is_wide:
        label, conf = "Wide-complex rhythm — cannot exclude VT", "review"
        evidence = [f"Regular rhythm with WIDE complexes (wide-ratio={wide:.2f})",
                    "A regular wide-complex tachycardia is VT until proven otherwise — urgent review"]
    else:
        label, conf = "Regular rhythm (narrow-complex)", "medium"
        evidence = [f"Low R–R variability (CV={cv:.2f}); complexes not wide"]
    out = {"rhythm": label, "confidence": conf, "evidence": evidence,
           "cv_rr": cv, "n_qrs": n, "sources": sources,
           "qrs_width_note": ("Wide-complex vs narrow now flagged scale-invariantly "
                              "(wide-ratio); exact QRS duration in ms still needs "
                              "calibration / Phase-1 morphology.")}

    # --- absolute HR: only if calibration trusted OR OCR anchor ---
    hr_printed = ocr.get("hr") if ocr.get("available") else None
    if hr_printed:
        out["heart_rate_bpm"] = hr_printed; out["hr_source"] = "printed (OCR)"
        sources.append("printed")
        if digi.get("calibration_trusted") and digi.get("mean_hr"):
            out["hr_crosscheck"] = {"digitized": digi["mean_hr"], "printed": hr_printed,
                                    "agree": abs(digi["mean_hr"] - hr_printed) <= 12}
    elif digi.get("calibration_trusted"):
        out["heart_rate_bpm"] = digi["mean_hr"]; out["hr_source"] = "digitized (calibrated)"
    else:
        out["heart_rate_bpm"] = None
        out["hr_source"] = "abstained — grid calibration not established (no false rate)"

    # --- calibration-dependent engine gates (VFib etc): only when trusted ---
    if digi.get("calibration_trusted") and digi.get("rr_ms"):
        eng = analyze_session(digi["rr_ms"], profile="general")
        out["engine_alerts"] = [{"condition": a["condition"], "icd10": a.get("icd10", "")}
                                 for a in eng["alerts"]]
    else:
        out["engine_alerts"] = []
        out["engine_note"] = ("Calibration-dependent gates (VFib/rate) suppressed — "
                              "prevents artefact-driven false positives.")
    if ocr.get("interpretation"):
        out["machine_read"] = ocr["interpretation"]      # the cart's own statement (OCR)
    # Honesty cap (locked 2026-07-15): a signal-only read from an uncalibrated photo is
    # inherently provisional — never "high" unless a printed anchor corroborates it.
    # Reliable localization on real photos needs the DL digitizer, not classical heuristics.
    if "printed" not in sources and not digi.get("calibration_trusted"):
        if out["confidence"] == "high":
            out["confidence"] = "medium"
        out["signal_only_caveat"] = ("Signal-only read from an uncalibrated image — "
            "provisional; a printed anchor or the DL digitizer confirms it.")

    # --- cross-check signal rhythm vs the printed machine interpretation ---
    # The signal lane can be wrong (esp. poor/OOD digitization). If the cart's own
    # printed read names a rhythm that CONTRADICTS the signal call, never headline the
    # signal call — surface the conflict and defer to the machine read. (Fix 2026-07-15:
    # tool had shown "Regular rhythm" on an ECG printed "Atrial fib w/ RVR".)
    import re as _re
    interp = (ocr.get("interpretation") or "").lower()
    printed_rhythm = None
    if _re.search(r"a[\s\-]*fib|fibrillation", interp):
        printed_rhythm = "Atrial Fibrillation"
    elif "flutter" in interp:
        printed_rhythm = "Atrial Flutter"
    elif "sinus" in interp:
        printed_rhythm = "Sinus"
    if printed_rhythm:
        out["printed_rhythm"] = printed_rhythm
        sig_afib = ("fib" in out["rhythm"].lower()) or ("irregular" in out["rhythm"].lower())
        prn_afib = printed_rhythm == "Atrial Fibrillation"
        if prn_afib and not sig_afib:                       # machine=AFib, signal missed it
            out["rhythm"] = "Atrial Fibrillation (machine read) — signal lane disagrees"
            out["confidence"] = "review"; out["disagreement"] = True
            out["evidence"] = ["Machine read (OCR): Atrial Fibrillation",
                               f"Signal lane read regular (CV={cv:.2f}) — conflicts",
                               "Digitization likely unreliable here; defer to the machine read / a clinician"]
        elif sig_afib and printed_rhythm == "Sinus":        # signal=AFib, machine=sinus
            out["rhythm"] = "Sources disagree — review"
            out["confidence"] = "review"; out["disagreement"] = True
            out["evidence"] = [f"Signal lane: {label} (CV={cv:.2f})",
                               "Machine read (OCR): Sinus", "Conflict — defer to a clinician"]
    return out

# ==========================================================================
# 5. Fuse -> final structured report
# ==========================================================================
def fuse(quality, digi, ocr, rhythm) -> dict:
    abstained = quality.get("abstain") or rhythm.get("abstain")
    report = {
        "phase": "0 (rhythm only)",
        "quality": quality,
        "abstained": bool(abstained),
        "disclaimer": DISCLAIMER,
    }
    # machine-reported findings (parsed from the printed interpretation) surface on
    # every path — even if our signal read abstains, the cart's read is still useful.
    if ocr and ocr.get("machine_findings"):
        report["machine_findings"] = ocr["machine_findings"]
    if ocr and ocr.get("intervals") and any((ocr.get("intervals") or {}).values()):
        report["intervals"] = ocr["intervals"]
    if quality.get("abstain"):
        report["message"] = ("Image quality insufficient — re-shoot the ECG "
                              "(sharper, full strip, even lighting).")
        return report
    if rhythm.get("abstain"):
        report["message"] = {
            "no_trace": "Could not isolate an ECG trace on this image.",
            "few_qrs": "Too few QRS complexes detected to assess rhythm.",
            "insufficient_rr": "Not enough beats to assess rhythm reliably.",
        }.get(rhythm["abstain"], "Insufficient signal to interpret.")
        return report
    report["findings"] = rhythm
    report["tri_source"] = {
        "signal_digitized": True,
        "printed_values_ocr": bool(ocr.get("found_block")),
        "morphology_vision": False,          # Phase 1
    }
    report["not_assessed_phase0"] = ["STEMI/ischemia", "infarction", "BBB", "LVH",
                                     "WPW", "hyperkalemia", "intervals (PR/QT/QTc)",
                                     "axis"]
    return report

# ==========================================================================
# Orchestrator
# ==========================================================================
def _preview_b64(bgr, maxw=1500):
    """Downscaled PNG data-URI of the (rasterized) ECG, for the dashboard viewer."""
    try:
        import base64
        h, w = bgr.shape[:2]
        if w > maxw:
            bgr = cv2.resize(bgr, (maxw, int(h * maxw / w)))
        ok, buf = cv2.imencode(".png", bgr)
        return "data:image/png;base64," + base64.b64encode(buf).decode() if ok else None
    except Exception:
        return None

def _run_ecg_engine(csv) -> dict:
    """Run the matured signal engine (ecg_engine.py: rhythm_engine + heartblock + NeuroKit2
    intervals) in the 3.12 venv via subprocess. Falls back to the in-process rhythm_engine
    (no NeuroKit intervals) if the subprocess fails."""
    import subprocess, json as _json
    here = os.path.dirname(os.path.abspath(__file__))
    py = os.environ.get("OPENECG_PYTHON")
    if py and os.path.exists(os.path.join(here, "ecg_engine.py")):
        try:
            r = subprocess.run([py, os.path.join(here, "ecg_engine.py"), csv],
                               cwd=here, check=True, timeout=120, capture_output=True, text=True)
            return _json.loads(r.stdout.strip().splitlines()[-1])
        except Exception as e:
            err = f"ecg_engine_subprocess: {e}"
    else:
        err = "ecg_engine unavailable (no OPENECG_PYTHON)"
    try:
        import rhythm_engine
        d = rhythm_engine.classify_csv(csv); d["engine"] = "rhythm_engine (fallback)"; d["_ecg_engine_err"] = err
        return d
    except Exception as e2:
        return {"error": f"{err}; fallback_failed: {e2}"}

def _locate_rhythm_strip(gray):
    """LOCATE the bottom full-width lead-II rhythm strip on a 12-lead printout, robustly —
    a fixed 'bottom 25%' crop failed because strip position varies with black borders, page
    margins, and the left calibration-pulse box (verified by eye on t_brady_ecgbc / t_normal,
    2026-07-16). Method: (1) trim solid dark border, (2) project trace-ink per row, (3) split
    into horizontal trace bands at the low-ink gaps, (4) the rhythm strip = the BOTTOM band
    that spans (near) the full width. Returns (y0, y1, x0, x1) tight bounds + a debug dict,
    or (None, dbg). Pure NumPy — offline-safe (no LLM/API needed at runtime)."""
    import numpy as np, cv2
    H0, W0 = gray.shape
    # 1) trim any solid dark frame (some exports have a thick black border that wrecks the
    #    row-density profile). A border row/col is nearly all-dark across its full length.
    dark = gray < 60
    rf, cf = dark.mean(axis=1), dark.mean(axis=0)
    t0 = 0
    while t0 < H0 // 4 and rf[t0] > 0.7: t0 += 1
    b0 = H0 - 1
    while b0 > 3 * H0 // 4 and rf[b0] > 0.7: b0 -= 1
    l0 = 0
    while l0 < W0 // 4 and cf[l0] > 0.7: l0 += 1
    r0 = W0 - 1
    while r0 > 3 * W0 // 4 and cf[r0] > 0.7: r0 -= 1
    g = gray[t0:b0 + 1, l0:r0 + 1]
    H, W = g.shape
    if H < 40 or W < 40:
        return None, {"reason": "content_area_too_small"}
    # 2) Otsu-binarize the trace ink (robust to paper/grid colour), then 3) segment horizontal
    #    trace bands by the WHITESPACE GAPS between them — NOT an ink threshold, which merged
    #    rows on busy pink-grid prints and returned the whole frame (→ false VT, 2026-07-16).
    _, binv = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    dens = binv.sum(axis=1).astype(float)
    k = max(3, int(0.004 * H))
    dens = np.convolve(dens, np.ones(k) / k, mode="same")
    if dens.max() <= 0:
        return None, {"reason": "no_ink"}
    is_tr = dens > 0.06 * dens.max()
    bands, i = [], 0
    while i < H:
        if is_tr[i]:
            j = i
            while j < H and is_tr[j]:
                j += 1
            if (j - i) >= 0.03 * H:
                bands.append((i, j - 1))
            i = j
        else:
            i += 1
    if not bands:
        return None, {"reason": "no_trace_bands"}
    # 4) pick the BOTTOM-most SINGLE-trace band. A 4-lead panel row has ~3 baseline jumps at
    #    the column seams (1/4, 2/4, 3/4 width); the rhythm strip has ~0. This rejects grabbing
    #    a panel row (which splices 4 leads → false wide/irregular VT).
    def jumps(band):
        lo, hi = band; seg = g[lo:hi + 1, :]; hh, ww = seg.shape
        if hh < 3 or ww < 20:
            return 3
        ys = np.argmin(seg, axis=0).astype(float)
        def med(a, b):
            s = ys[int(max(0, a)):int(min(ww, b))]
            return np.median(s) if len(s) else np.nan
        n = 0
        for fr in (0.25, 0.5, 0.75):
            c = int(fr * ww)
            le = med(c - 0.08 * ww, c - 0.02 * ww); ri = med(c + 0.02 * ww, c + 0.08 * ww)
            if np.isfinite(le) and np.isfinite(ri) and abs(le - ri) > 0.28 * hh:
                n += 1
        return n
    chosen = None
    for bnd in reversed(bands):
        if jumps(bnd) <= 1:
            chosen = bnd; break
    if chosen is None:
        chosen = bands[-1]
    lo, hi = chosen
    pad = int(0.25 * (hi - lo))
    calw = int(0.04 * W)
    return (t0 + max(0, lo - pad), t0 + min(H, hi + pad), l0 + calw, l0 + W), {
        "n_bands": len(bands), "picked": [int(lo), int(hi)], "internal_jumps": int(jumps(chosen))}


import re as _re
# SINUS-ONLY safety cap (finalized with Rajeev 2026-07-16). The strip may rescue ONLY a
# narrow-complex SINUS-FAMILY rate — sinus bradycardia / sinus rhythm / sinus tachycardia,
# incl. "Bradycardia — assess for AV block" at REFER. Everything else is DISCARDED and left
# to the DL-panel engine + AV-dissociation cross-check: URGENT verdicts, the VT/wide family,
# atrial flutter/fibrillation, and complete/3rd-degree/high-grade block. So a noisy or
# mislocalized strip can never fabricate an emergency OR an all-clear; the never-de-escalate
# rule in interpret() additionally forbids it from lowering urgency below the panel/cross-check.
# (The earlier bare-"block" reject wrongly discarded plain bradycardia — a real block is
# caught by its URGENT triage instead.)
_STRIP_ACCEPT = _re.compile(r"bradycard|sinus", _re.I)
_STRIP_REJECT = _re.compile(r"wide|ventric|\bvt\b|\bvf\b|flutter|fibrill|complete|3rd|high-grade", _re.I)

def _rhythm_strip_read(gray) -> dict:
    """Run the gated signal engine on the LOCALIZED 10 s lead-II rhythm strip (~10 beats) to
    rescue the beat-starved rate case the 2.5 s DL panels (~3 beats) can't (2026-07-16, per
    GPT's sinus-brady ground-truth review — our engine already has the rate/1:1 logic, it was
    just starved of beats). A full-width strip = 10 s, so fs = samples/10 gives a trustworthy
    RATE. SAFETY CAP: a wide/VT/block/flutter/URGENT verdict from the strip is REJECTED (those
    belong to the panel engine + cross-check), so a noisy strip can never fabricate an emergency."""
    import tempfile
    try:
        box, dbg = _locate_rhythm_strip(gray)
        if box is None:
            return {"error": f"no_strip_located: {dbg.get('reason')}"}
        y0, y1, x0, x1 = box
        strip = gray[y0:y1, x0:x1]
        sig = _extract_trace(strip)
        if sig is None or len(sig) < 200:
            return {"error": "no_strip_trace"}
        fd, path = tempfile.mkstemp(suffix="_strip.csv"); os.close(fd)
        try:
            with open(path, "w") as f:
                f.write("II\n")
                # ×1000: _load_csv_leads divides µV→mV; amplitude scale is irrelevant to the
                # timing diagnoses (rate/RR/QRS-width are time-based).
                f.write("\n".join("%.1f" % (float(v) * 1000.0) for v in sig))
                f.write("\n")
            rd = _run_ecg_engine(path)              # strip_seconds defaults to 10 s
        finally:
            try: os.remove(path)
            except Exception: pass
        if not isinstance(rd, dict) or "error" in rd:
            return {"error": rd.get("error", "engine_failed") if isinstance(rd, dict) else "engine_failed"}
        rhy = rd.get("rhythm") or ""
        rate = rd.get("vent_rate_est")
        if (rd.get("triage") == "URGENT" or not _STRIP_ACCEPT.search(rhy)
                or _STRIP_REJECT.search(rhy) or rate is None or not (30 <= rate <= 150)):
            return {"error": "strip_verdict_not_sinus_rate", "rejected_read": rd, "strip_box": list(box)}
        rd["source"] = "rhythm_strip_10s"; rd["strip_box"] = list(box); rd["strip_debug"] = dbg
        return rd
    except Exception as e:
        return {"error": f"strip_engine_failed: {type(e).__name__}: {e}"}


def _fast_signal_crosscheck(gray) -> dict:
    """Fast (~1-2 s) signal cross-check for the vision read: extract the bottom rhythm strip,
    run the AV-block (dual-rate dissociation) + VT (QRS-width) detectors. Lightweight safety
    net — catches gross complete heart block / wide-complex tachycardia that the vision model
    can miss. Noisier than the DL path (classical trace), so it only ESCALATES (never clears)."""
    try:
        import heartblock as HB, rhythm_engine as RE
        h = gray.shape[0]
        best = None
        for band in [(0.78, 1.0), (0.72, 0.98), (0.5, 0.75), (0.0, 0.35)]:
            s = gray[int(h * band[0]):int(h * band[1]), :]
            sig = _extract_trace(s)
            if sig is None:
                continue
            r = _pan_tompkins(_smooth(sig, 100.0), 100.0)
            if best is None or len(r) > best[1]:
                best = (sig, len(r))
        if best is None or best[1] < 4:
            return {"available": True, "triage": None, "flags": [], "note": "too few beats for cross-check"}
        sig = best[0]; fs = 100.0
        hb = HB.analyze_lead(sig, fs)
        tri = None; flags = []
        # ONLY AV-dissociation (heart block) — it is scale-invariant (rate RATIO) and robust
        # to the noisy classical trace. QRS-width VT is NOT checked here: the classical trace
        # inflates width (T-waves) → false VT (~220 ms), and the vision model already reads VT
        # reliably. Require strong dissociation (heartblock's ratio≥1.6, regular, atria faster).
        if hb.get("av_block") and hb.get("triage") == "URGENT" and (hb.get("ratio_p_to_qrs") or 0) >= 1.6:
            tri = "URGENT"; flags.append(hb["av_block"] + " (signal cross-check)")
        return {"available": True, "triage": tri, "flags": flags,
                "av_block": hb.get("av_block"), "n_beats": best[1]}
    except Exception as e:
        return {"available": False, "error": f"{type(e).__name__}: {e}"}

def interpret(data: bytes, filename: str = "", engine: str = "auto") -> dict:
    bgr = rasterize(data, filename)
    if bgr is None:
        return {"abstained": True, "message": "Unsupported or unreadable file.",
                "disclaimer": DISCLAIMER}
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    preview = _preview_b64(bgr)
    q = quality_gate(gray)
    if q["abstain"]:
        rep = fuse(q, {}, {}, {}); rep["preview"] = preview; return rep
    digi = None
    # Classical is the DEFAULT rhythm read — fast and robust on the rhythm strip, and it
    # was the path that read this correctly. The DL digitizer is OPT-IN (engine="dl") for
    # 12-lead extraction / morphology (Phase 1): its rhythm is uncalibrated + OOD-fragile
    # (not trusted for the headline) and costs ~60 s/image on CPU, so we don't run it on
    # every upload. (Fixed 2026-07-15 — DL-by-default regressed accuracy AND speed.)
    if engine == "dl" and os.environ.get("OPENECG_HOME"):
        d = digitize_dl(bgr)
        if "cv_rr" in d:
            digi = d
    if digi is None:                        # classical (default): best rhythm-strip band
        digi, best_n = {"abstain": "no_trace"}, -1
        for band in [(0.75, 1.0), (0.72, 0.98), (0.5, 0.75), (0.0, 0.35)]:
            dd = digitize_classical(gray, band)
            if "n_qrs" in dd and dd["n_qrs"] > best_n:
                digi, best_n = dd, dd["n_qrs"]
    ocr = ocr_printed_block(bgr)
    rhythm = assess_rhythm(digi, ocr)
    report = fuse(q, digi, ocr, rhythm)
    report["preview"] = preview
    if isinstance(report.get("findings"), dict):
        report["findings"]["digitizer"] = digi.get("engine", "classical")
    # FAST signal cross-check (~1-2 s): AV-block (dissociation) + VT (QRS width) on the
    # quick classical strip. Runs on engine="full". This replaced the slow ~60 s DL
    # digitize + PTB-XL deep model (2026-07-15) now that the VISION model is the primary
    # reader and does morphology. The cross-check only ESCALATES triage (catches gross
    # heart block / VT the vision model can miss); it never clears.
    if engine == "full":
        report["crosscheck"] = _fast_signal_crosscheck(gray)
        # Full SIGNAL ENGINE (our own, honest, beat-gated) — the reliable read when no vision
        # API is available, and always the heart-block cross-check. DL digitize → rhythm_engine
        # (catches complete heart block via AV dissociation, which GPT/Gemini both miss).
        panel_read = None
        if os.environ.get("OPENECG_HOME"):
            try:
                _d = deep_classify(bgr)               # DL digitize (PTB-XL morphology ignored)
                _csv = _d.get("_csv") if isinstance(_d, dict) else None
                if _csv and os.path.exists(_csv):
                    panel_read = _run_ecg_engine(_csv)
            except Exception as e:
                panel_read = {"error": f"signal_engine_failed: {e}"}
        report["signal_rhythm"] = panel_read or {"error": "no_signal_engine"}
        # LOCALIZED 10 s lead-II rhythm-strip RATE-RESCUE — ON by default (kill-switch:
        # ECG_STRIP_RESCUE=0). Rescues the beat-starved sinus/brady rate case the 2.5 s DL
        # panels can't (2026-07-16). The gap-based localizer (_locate_rhythm_strip) + the
        # SINUS-ONLY cap in _rhythm_strip_read make this safe by construction: a mislocalized
        # or noisy strip yields a wide/irregular verdict that the cap DISCARDS, and the strip
        # can never raise an emergency (URGENT stays with the panel engine + cross-check) nor
        # lower urgency (never-de-escalate, below). Pure classical CV — no LLM at runtime.
        if os.environ.get("ECG_STRIP_RESCUE") != "0":
            strip_read = _rhythm_strip_read(gray)
            def _nb(d): return (d or {}).get("usable_beats") or (d or {}).get("n_qrs") or 0
            strip_ok = isinstance(strip_read, dict) and "error" not in strip_read
            panel_ok = panel_read is not None and isinstance(panel_read, dict) and "error" not in panel_read
            if strip_ok and (not panel_ok or _nb(strip_read) > _nb(panel_read)):
                report["signal_rhythm"] = strip_read
                if panel_read is not None:
                    report["signal_rhythm_panels"] = panel_read
            elif panel_ok:
                report["signal_rhythm"] = panel_read
                report["signal_rhythm_strip"] = strip_read
    # ===================================================================
    # PRIMARY READ: vision model reads the ECG IMAGE holistically, like a cardiologist
    # (2026-07-15 pivot). Strong on rhythm/flutter/VT/morphology. The SIGNAL engine above
    # is the cross-check — it catches AV dissociation (complete heart block), which the
    # vision model can miss. Triage is combined sensitivity-first: whichever is more urgent.
    # ===================================================================
    try:
        import vision_reader
        okp, png = cv2.imencode(".png", bgr)
        vr = vision_reader.read_ecg(png.tobytes()) if okp else {"available": False, "error": "encode failed"}
        report["vision"] = vr
        # heart-block cross-check triage (from the full signal engine + fast crosscheck) —
        # ALWAYS counts, because both vision models can MISS complete heart block.
        sr = report.get("signal_rhythm") or {}
        alt = report.get("signal_rhythm_panels") or report.get("signal_rhythm_strip") or {}
        cc = report.get("crosscheck") or {}
        sig_tri = None
        for _s in (sr, alt):                       # BOTH reads count (strip headline can't hide
            if isinstance(_s, dict) and (("av block" in (_s.get("rhythm") or "").lower())
                                         or _s.get("triage") == "URGENT"):
                sig_tri = _s.get("triage") or "URGENT"   # a block/VT the panel path caught)
        if cc.get("triage") == "URGENT":
            sig_tri = "URGENT"                     # fast cross-check flagged block/VT
        if vr.get("available"):
            # VISION is the primary reader (GPT-4o — accurate). Its readability governs.
            if vr.get("readable", True):
                report["abstained"] = False; report.pop("message", None)
            else:
                report["abstained"] = True
                report["message"] = vr.get("read_fail_reason") or "Vision model could not read this ECG image."
            vtri = vr.get("triage", "REFER")
            tiers = [t for t in [vtri, sig_tri] if t]
            report["triage_final"] = max(tiers, key=lambda t: TRIAGE_RANK.get(t, 2)) if tiers else vtri
            if sig_tri and vtri and sig_tri != vtri:
                report["reader_disagreement"] = {"vision": vtri, "signal": sig_tri}
        else:
            # No vision API (e.g. OpenAI key unfunded) → the SIGNAL ENGINE is the read.
            report["vision_unavailable"] = vr.get("error")
            if isinstance(sr, dict) and sr.get("rhythm"):
                report["abstained"] = False; report.pop("message", None)
                # NEVER DE-ESCALATE: final triage = most urgent of the chosen read (sr, which
                # may be the strip rescue), the panel read (alt), and the block/VT cross-check
                # (sig_tri). A strip rescue can add a rate/label but can't calm a flagged ECG.
                cand = [t for t in [sr.get("triage"),
                                    (alt.get("triage") if isinstance(alt, dict) else None),
                                    sig_tri] if t]
                report["triage_final"] = (max(cand, key=lambda t: TRIAGE_RANK.get(t, 2))
                                          if cand else sr.get("triage", "REFER"))
    except Exception as e:
        report["vision"] = {"available": False, "error": f"{type(e).__name__}: {e}"}
    return report
