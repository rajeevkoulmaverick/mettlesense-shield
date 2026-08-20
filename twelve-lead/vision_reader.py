"""
vision_reader.py — read a 12-lead ECG IMAGE directly with a vision model (GPT-4o),
the way a cardiologist eyeballs the tracing. This is the PRIMARY interpretation path
(2026-07-15 pivot): the digitize→beats→classify pipeline is brittle (fails when the
digitizer recovers few beats); a multimodal model reads all 12 leads + the rhythm strip
holistically and does not depend on signal reconstruction.

Returns a structured JSON dict. Sensitivity-first: over-refer when uncertain; flag STEMI /
heart block / VT as URGENT; say readable=false when the image can't be read. Screening only.

Key comes from OPENAI_API_KEY env or ecg12/.env (gitignored). Uses stdlib urllib (no deps).
Network call runs on the user's machine (has internet), not the sandbox.
"""
import os, base64, json, urllib.request, urllib.error

def _load_key(name="OPENAI_API_KEY"):
    k = os.environ.get(name)
    if k:
        return k.strip()
    envp = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.exists(envp):
        for line in open(envp):
            if line.strip().startswith(name + "="):
                return line.split("=", 1)[1].strip()
    return None

SYSTEM = (
    "You are a board-certified cardiologist reading a 12-lead ECG from a photograph or scan. "
    "Read it holistically like a human expert: use all 12 leads plus any rhythm strip. "
    "Be SENSITIVITY-FIRST and safety-oriented: when uncertain, over-refer rather than reassure; "
    "flag any life-threatening finding (STEMI/acute ischemia, complete or high-grade AV block, "
    "ventricular tachycardia, VF, long QT, dangerous bradycardia) as URGENT. If the image is too "
    "unclear to read, set readable=false and explain. This is screening decision-support, NOT a "
    "diagnosis. Output STRICT JSON only, matching the requested schema."
)

PROMPT = (
    "Read this 12-lead ECG and return STRICT JSON with exactly these keys:\n"
    "{\n"
    '  "readable": true|false,\n'
    '  "read_fail_reason": string|null,\n'
    '  "rhythm": string,                     // e.g. "Sinus bradycardia", "Atrial fibrillation"\n'
    '  "ventricular_rate_bpm": number|null,\n'
    '  "atrial_rate_bpm": number|null,\n'
    '  "regularity": "regular"|"irregularly irregular"|"regularly irregular"|"unknown",\n'
    '  "p_waves": string,                    // e.g. "present before every QRS", "absent/fibrillatory"\n'
    '  "qrs_width": "narrow"|"wide"|"unknown",\n'
    '  "morphology_findings": [string],      // ST elevation/depression, MI location, ischemia, BBB, LVH, WPW, etc; [] if none\n'
    '  "red_flags": [string],                // life-threatening findings; [] if none\n'
    '  "triage": "URGENT"|"REFER"|"ROUTINE"|"NORMAL",\n'
    '  "confidence": "high"|"medium"|"low",\n'
    '  "one_line": string                    // one-line clinician summary\n'
    "}\n"
    "Rules — BE CONSERVATIVE AND PRECISE, do NOT over-diagnose:\n"
    "- A slow (<60), REGULAR rhythm with a P wave before EVERY QRS and NO dropped beats is "
    "SINUS BRADYCARDIA. Do NOT call it AV block.\n"
    "- Only diagnose 2nd-degree AV block if you clearly see P waves that are NOT followed by a "
    "QRS (dropped beats). Only diagnose 3rd-degree/complete block if P and QRS march at "
    "INDEPENDENT rates (AV dissociation). If every P conducts, it is NOT block.\n"
    "- Do NOT invent ST elevation/depression, peaked/hyperacute T waves, hyperkalaemia, or QT "
    "prolongation. Report a morphology finding ONLY if it is clearly, unambiguously present. "
    "An empty morphology_findings list is the correct answer for a normal-morphology tracing.\n"
    "- Wide (>120 ms) REGULAR tachycardia -> treat as VT (URGENT). Irregularly irregular with no "
    "P waves -> atrial fibrillation. Regular, normal rate, P before every QRS, no abnormality -> "
    "triage NORMAL. Estimate rate by counting QRS on the 10 s rhythm strip × 6 — do not halve it.\n"
    "Match the confidence to what you can actually see; use 'low' if the image is small/unclear. "
    "Give ONLY the JSON."
)

def read_ecg_vision(image_bytes, model="gpt-4o", timeout=90):
    key = _load_key()
    if not key:
        return {"available": False, "error": "no OPENAI_API_KEY (set env or ecg12/.env)"}
    b64 = base64.b64encode(image_bytes).decode()
    body = {
        "model": model, "temperature": 0, "max_tokens": 900,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}", "detail": "high"}},
            ]},
        ],
    }
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        txt = data["choices"][0]["message"]["content"]
        parsed = json.loads(txt)
        parsed["available"] = True
        parsed["model"] = model
        return parsed
    except urllib.error.HTTPError as e:
        try:
            msg = e.read().decode()[:300]
        except Exception:
            msg = ""
        return {"available": False, "error": f"HTTP {e.code}: {msg}"}
    except Exception as e:
        return {"available": False, "error": f"{type(e).__name__}: {e}"}

def read_ecg_gemini(image_bytes, model="gemini-3.5-flash", timeout=120):
    """Read the ECG image with Google Gemini vision. Tries several current models and both
    auth styles (?key= API key, or Authorization: Bearer OAuth token) since key formats vary."""
    key = _load_key("GEMINI_API_KEY")
    if not key:
        return {"available": False, "error": "no GEMINI_API_KEY"}
    b64 = base64.b64encode(image_bytes).decode()
    body = {
        "system_instruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"parts": [{"text": PROMPT},
                                {"inline_data": {"mime_type": "image/png", "data": b64}}]}],
        "generationConfig": {"temperature": 0, "response_mime_type": "application/json"},
    }
    # Strong models ONLY — never silently downgrade to a weaker model that misses lethal
    # findings (2.5-flash missed complete heart block). Retry the primary model instead.
    models = [model, model, "gemini-3-flash-preview"]
    last = "unknown"
    for m in models:
        base = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        for auth in ("param", "bearer"):
            url = base + ("?key=" + key if auth == "param" else "")
            headers = {"Content-Type": "application/json"}
            if auth == "bearer":
                headers["Authorization"] = "Bearer " + key
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read())
                txt = data["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(txt)
                parsed["available"] = True; parsed["model"] = m; parsed["provider"] = "gemini"
                return parsed
            except urllib.error.HTTPError as e:
                try:
                    msg = e.read().decode()[:300]
                except Exception:
                    msg = ""
                last = f"HTTP {e.code}: {msg}"
                if e.code in (401, 403):
                    continue          # try other auth style
                if e.code == 404:
                    break             # model not found → try next model
                return {"available": False, "error": last}
            except Exception as e:
                last = f"{type(e).__name__}: {e}"
                continue
    return {"available": False, "error": last}

def read_ecg(image_bytes, provider=None):
    """Primary entry: read the ECG image with the configured vision provider.
    Default is OpenAI GPT-4o — proven ACCURATE and conservative on our ECG set (sinus
    bradycardia, VT, AF all correct; does not hallucinate). Gemini is deliberately NOT the
    default: it over-reads (invented a STEMI / 2:1 block / hyperkalaemia on a simple
    bradycardia, 2026-07-15). We do NOT fall back to Gemini — a hallucinating reader is worse
    than none; if OpenAI is unavailable the caller uses the honest signal engine instead.
    NOTE: GPT (like Gemini) can MISS complete heart block — the signal heartblock detector is
    the cross-check for that."""
    # Provider is now config, not code: VISION_PROVIDER=gemini|openai (env or ecg12/.env).
    # Default remains openai so nothing changes unless the env var is set.
    if provider is None:
        provider = (os.environ.get("VISION_PROVIDER") or _load_key("VISION_PROVIDER") or "openai").strip().lower()
    if provider == "gemini":
        return read_ecg_gemini(image_bytes)
    return read_ecg_vision(image_bytes)   # OpenAI GPT-4o

if __name__ == "__main__":
    import sys
    prov = sys.argv[2] if len(sys.argv) > 2 else "gemini"
    b = open(sys.argv[1], "rb").read()
    print(json.dumps(read_ecg(b, prov), indent=2))
