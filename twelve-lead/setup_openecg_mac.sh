#!/bin/bash
# Install Open-ECG-Digitizer (Ahus-AIM, Apache-2.0) LOCALLY on macOS — NO Homebrew.
# Uses `uv` (no-admin Python manager) for Python 3.12 + a git-lfs binary for weights.
# After this, run_mac.sh auto-detects it → DL digitizer active (real calibrated HR).
set -e
cd "$(dirname "$0")"
LOG="$PWD/openecg_setup.log"; : > "$LOG"
say(){ echo "$@" | tee -a "$LOG"; }

# 1) uv — no-brew Python version manager/installer
if ! command -v uv >/dev/null 2>&1; then
  say "→ installing uv (no admin needed)…"
  curl -LsSf https://astral.sh/uv/install.sh | sh >>"$LOG" 2>&1
fi
export PATH="$HOME/.local/bin:$PATH"

# 2) git-lfs binary (no brew) — needed to fetch the model weights
if ! command -v git-lfs >/dev/null 2>&1; then
  case "$(uname -m)" in arm64) A=arm64;; *) A=amd64;; esac
  say "→ fetching git-lfs ($A)…"
  curl -fsSL -o /tmp/glfs.zip \
    "https://github.com/git-lfs/git-lfs/releases/download/v3.5.1/git-lfs-darwin-${A}-v3.5.1.zip"
  unzip -o /tmp/glfs.zip -d /tmp/glfs >/dev/null
  mkdir -p .venv/bin && cp /tmp/glfs/git-lfs-*/git-lfs .venv/bin/ && chmod +x .venv/bin/git-lfs
fi
export PATH="$PWD/.venv/bin:$PATH"
git lfs install >>"$LOG" 2>&1

# 3) clone Open-ECG-Digitizer + pull weights (~114 MB, Ahus-AIM LFS)
[ -d Open-ECG-Digitizer ] || git clone https://github.com/Ahus-AIM/Open-ECG-Digitizer.git >>"$LOG" 2>&1
say "→ pulling model weights (~114 MB)…"
( cd Open-ECG-Digitizer && git lfs pull ) >>"$LOG" 2>&1

# 4) Python 3.12 env for the digitizer + its deps (torch etc.)
say "→ creating Python 3.12 env + installing deps (torch/ray/transformers — a few min)…"
uv python install 3.12 >>"$LOG" 2>&1
uv venv --python 3.12 .venv-dl >>"$LOG" 2>&1
uv pip install --python .venv-dl -r Open-ECG-Digitizer/requirements.txt >>"$LOG" 2>&1

say ""
say "✅ Open-ECG-Digitizer installed."
say "   Restart the app:  bash run_mac.sh   (it auto-enables the DL digitizer)"
say "   Full log: $LOG"
