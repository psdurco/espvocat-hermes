#!/usr/bin/env bash
# Prepares everything the bridge needs:
#   - Python venv (.venv) with bridge requirements
#   - whisper.cpp (STT) built for CUDA when available, else CPU
#   - whisper model ggml-large-v3-turbo
#   - Piper binary + pt-BR voice and Kokoro-82M (fallback TTS engines)
#   - XTTS-v2 venv (.venv-xtts) when --with-xtts is passed (recommended for voice quality)
#
# Usage: ./scripts/setup.sh [--with-xtts]
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PY:-python3}
VENV=${VENV:-.venv}
WITH_XTTS=0
[[ "${1:-}" == "--with-xtts" ]] && WITH_XTTS=1

say() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }

mkdir -p vendor/models vendor/voices vendor/kokoro vendor/xtts data

# ---------------------------------------------------------------- Piper (fallback TTS)
if [[ ! -x vendor/piper/piper ]]; then
  say "Downloading Piper"
  curl -sL -o vendor/piper.tar.gz \
    https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_x86_64.tar.gz
  tar xzf vendor/piper.tar.gz -C vendor
  rm -f vendor/piper.tar.gz
fi

fetch_voice() {
  local rel=$1 name=$2
  [[ -f "vendor/voices/$name.onnx" ]] && return 0
  say "Downloading Piper voice $name"
  curl -sL -o "vendor/voices/$name.onnx" \
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/$rel/$name.onnx"
  curl -sL -o "vendor/voices/$name.onnx.json" \
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/$rel/$name.onnx.json"
}
fetch_voice pt/pt_BR/edresson/low pt_BR-edresson-low

# ---------------------------------------------------------------- whisper.cpp (STT)
if [[ ! -x vendor/whisper.cpp/build/bin/whisper-server ]]; then
  say "Building whisper.cpp (CUDA if nvcc is available, else CPU)"
  [[ -d vendor/whisper.cpp ]] || \
    git clone --depth 1 https://github.com/ggml-org/whisper.cpp vendor/whisper.cpp
  pushd vendor/whisper.cpp >/dev/null
  CUDA_FLAGS=()
  if command -v nvcc >/dev/null 2>&1; then CUDA_FLAGS=(-DGGML_CUDA=ON); fi
  cmake -B build "${CUDA_FLAGS[@]}" -DWHISPER_BUILD_EXAMPLES=ON -DWHISPER_BUILD_TESTS=OFF \
        -DCMAKE_BUILD_TYPE=Release
  cmake --build build -j "$(nproc)" --target whisper-server whisper-cli
  popd >/dev/null
fi

if [[ ! -f vendor/models/ggml-large-v3-turbo.bin ]]; then
  say "Downloading Whisper model ggml-large-v3-turbo (~1.6 GB)"
  curl -L -o vendor/models/ggml-large-v3-turbo.bin \
    https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin
fi

# ---------------------------------------------------------------- Kokoro-82M (fallback TTS + ref voice)
say "Downloading Kokoro-82M (fallback TTS)"
[[ -f vendor/kokoro/kokoro-v1.0.onnx ]] || curl -L -o vendor/kokoro/kokoro-v1.0.onnx \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx
[[ -f vendor/kokoro/voices-v1.0.bin ]] || curl -L -o vendor/kokoro/voices-v1.0.bin \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin

# ---------------------------------------------------------------- Python venv
if [[ ! -d "$VENV" ]]; then
  say "Creating Python venv (.venv)"
  "$PY" -m venv "$VENV"
fi
"$VENV/bin/pip" -q install --upgrade pip
"$VENV/bin/pip" -q install -r requirements.txt

# Reference voice for XTTS (synthetic, generated locally with Kokoro pf_dora)
if [[ ! -f vendor/xtts/ref_voice.wav ]]; then
  say "Generating XTTS reference voice (vendor/xtts/ref_voice.wav)"
  "$VENV/bin/python" - <<'PYEOF'
import wave
from kokoro_onnx import Kokoro
k = Kokoro("vendor/kokoro/kokoro-v1.0.onnx", "vendor/kokoro/voices-v1.0.bin")
samples, sr = k.create(
    "Olá! Eu sou a sua assistente de voz. Estou aqui para ajudar você no que precisar, "
    "seja para responder perguntas, controlar o aparelho ou simplesmente conversar.",
    voice="pf_dora", speed=1.0, lang="pt-br",
)
import numpy as np
pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
with wave.open("vendor/xtts/ref_voice.wav", "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(pcm.tobytes())
print("ok:", len(pcm) / sr, "s")
PYEOF
fi

if [[ $WITH_XTTS == 1 ]]; then
  say "Installing XTTS-v2 runtime (.venv-xtts)"
  ./scripts/setup-xtts.sh
fi

say "Done. Start the bridge with ./run_bridge.sh (or ./scripts/install-service.sh for autostart)."
