"""
MettleSense Shield — 12-Lead ECG · Phase-0 local endpoint
Run:  bash run_mac.sh      (installs deps + launches)
Then open http://127.0.0.1:8012  in your browser.

Localhost only. ECG images never leave your machine (PHI stays local).
"""
import os
from fastapi import FastAPI, UploadFile, File
from fastapi.responses import JSONResponse, HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
import pipeline as P

app = FastAPI(title="MettleSense Shield — 12-Lead (Phase 0)")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
HERE = os.path.dirname(__file__)

@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(HERE, "shield-12lead.html"), encoding="utf-8") as f:
        html = f.read()
    # never let the browser serve a stale cached page (root cause of "wrong results
    # on refresh" — the browser was showing an old build). Force a fresh fetch each load.
    return HTMLResponse(html, headers={
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "Pragma": "no-cache", "Expires": "0"})

@app.post("/interpret")
async def interpret(file: UploadFile = File(...), engine: str = "auto"):
    data = await file.read()
    try:
        return JSONResponse(P.interpret(data, file.filename or "", engine))
    except Exception as e:
        return JSONResponse({"abstained": True,
                             "message": f"Pipeline error: {e}",
                             "disclaimer": P.DISCLAIMER}, status_code=200)

@app.get("/health")
def health():
    return {"ok": True, "phase": "0", "engine_default": "classical"}
