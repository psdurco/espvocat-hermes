#!/usr/bin/env python3
"""Servidor HTTP local do XTTS-v2 (roda no .venv-xtts com CUDA).

POST /tts {"text": "...", "speaker_wav": "...", "language": "pt"} -> PCM s16le 24 kHz mono
GET  /health -> {"ok": true}
"""
from __future__ import annotations

import argparse
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8124)
    ap.add_argument("--speaker", required=True)
    ap.add_argument("--language", default="pt")
    args = ap.parse_args()

    os.environ.setdefault("COQUI_TOS_AGREED", "1")
    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio

    # torchaudio 2.11 usa torchcodec (quebra por libtorchcodec_image.so neste
    # ambiente); carregamos WAV direto com soundfile para o XTTS.
    def _load_wav(path, *args, **kwargs):
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        return torch.from_numpy(data.T.copy()), sr

    torchaudio.load = _load_wav

    from TTS.api import TTS

    tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to("cuda")
    model = tts.synthesizer.tts_model
    lock = threading.Lock()
    cache: dict[str, tuple] = {}

    def latents(path: str):
        if path not in cache:
            gpt, emb = model.get_conditioning_latents(audio_path=path)
            cache[path] = (gpt, emb)
        return cache[path]

    latents(args.speaker)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # silencioso
            pass

        def _send(self, status: int, ctype: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            if self.path.rstrip("/").endswith("/health"):
                self._send(200, "application/json", b'{"ok": true, "model": "xtts-v2"}')
            else:
                self._send(404, "application/json", b'{"ok": false}')

        def do_POST(self):  # noqa: N802
            if not self.path.rstrip("/").endswith("/tts"):
                self._send(404, "application/json", b'{"ok": false}')
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                text = (data.get("text") or "").strip()
                text = re.sub(r"\.+\s*$", "", text).strip() or text
                speaker = data.get("speaker_wav") or args.speaker
                lang = data.get("language") or args.language
                speed = float(data.get("speed", 1.0))
                temperature = float(data.get("temperature", 0.85))
                if not text:
                    raise ValueError("text vazio")
                with lock:
                    gpt, emb = latents(speaker)
                    out = model.inference(
                        text=text, language=lang,
                        gpt_cond_latent=gpt, speaker_embedding=emb,
                        temperature=temperature, length_penalty=1.0,
                        repetition_penalty=2.0, top_k=50, top_p=0.9,
                        speed=speed, enable_text_splitting=False,
                    )
                    wav = out["wav"]
                if hasattr(wav, "detach"):
                    wav = wav.detach().cpu().numpy()
                pcm = (np.clip(np.asarray(wav, dtype="float32"), -1.0, 1.0) * 32767).astype("<i2").tobytes()
                self._send(200, "application/octet-stream", pcm)
            except Exception as exc:  # noqa: BLE001
                msg = json.dumps({"error": str(exc)}).encode()
                self._send(500, "application/json", msg)

    print(f"XTTS server ready on http://{args.host}:{args.port}", flush=True)
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
