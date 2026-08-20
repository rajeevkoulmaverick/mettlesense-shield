#!/bin/bash
# MettleSense Shield — 12-Lead ECG · Phase-0 · localhost launcher (macOS)
# Data never leaves this machine. Ctrl-C to stop.
set -e
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "→ creating virtual env…"
  python3 -m venv .venv
fi
source .venv/bin/activate
echo "→ installing dependencies…"
pip install -q --upgrade pip
pip install -q -r requirements.txt

# auto-enable the DL digitizer if it's been installed (setup_dl_mac.sh)
if [ -d Open-ECG-Digitizer ] && [ -x .venv-dl/bin/python ]; then
  export OPENECG_HOME="$PWD/Open-ECG-Digitizer"
  export OPENECG_PYTHON="$PWD/.venv-dl/bin/python"
  DL="ENABLED (Open-ECG-Digitizer — calibrated HR active)"
else
  DL="off — classical digitizer (run setup_openecg_mac.sh to enable DL)"
fi

echo ""
echo "  MettleSense Shield · 12-Lead"
echo "  DL digitizer: $DL"
echo "  Open →  http://127.0.0.1:8012"
echo ""
uvicorn app:app --host 127.0.0.1 --port 8012
