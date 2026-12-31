#!/usr/bin/env bash
# Creates .venv-xtts with PyTorch (CUDA 12.8 wheels) + coqui-tts 0.28 for XTTS-v2.
# XTTS-v2 model weights are downloaded on first use from Hugging Face and are
# licensed under the Coqui Public Model License (non-commercial) — see README.
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PY:-python3}
VENV=${VENV:-.venv-xtts}

if [[ ! -d "$VENV" ]]; then
  "$PY" -m venv "$VENV"
fi
PIP="$VENV/bin/pip"
"$PIP" -q install --upgrade pip wheel setuptools

# CUDA 12.8 wheels (for CPU-only machines change cu128 to cpu)
"$PIP" -q install torch==2.11.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cu128
"$PIP" -q install "coqui-tts[codec]==0.28.0" transformers==4.57.1 numpy soundfile
echo "XTTS venv ready: $VENV"
