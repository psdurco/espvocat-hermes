#!/usr/bin/env python3
"""Fake ESP-VoCat: exercises the bridge without the hardware.

Streams a WAV file to the bridge exactly like the firmware does (opus 16 kHz,
60 ms frames) and writes whatever TTS audio comes back to a WAV.

    python3 tools/fake_device.py --wav pergunta.wav --out resposta.wav
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import struct
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_bridge.opus import OpusDecoder, OpusEncoder  # noqa: E402
from hermes_bridge.ws import OP_BIN, OP_TEXT, WSConnection  # noqa: E402


def ws_connect(host: str, port: int, path: str) -> WSConnection:
    sock = socket.create_connection((host, port), timeout=10)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("handshake failed")
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    if b"101" not in head.split(b"\r\n")[0]:
        raise RuntimeError(f"handshake rejected: {head!r}")
    if rest:
        # keep-alive bytes would be lost otherwise; the bridge sends nothing
        # before the client hello, so this is only a sanity check.
        print(f"[warn] {len(rest)} stray bytes after handshake", file=sys.stderr)
    return WSConnection(sock)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8003)
    ap.add_argument("--path", default="/xiaozhi/v1/")
    ap.add_argument("--wav", required=True, help="16 kHz mono WAV to send as the user's voice")
    ap.add_argument("--out", default="resposta.wav")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--linger", type=float, default=0.0,
                    help="after TTS finishes, send listen start and stay silent N s; fails on TTS loop")
    args = ap.parse_args()

    conn = ws_connect(args.host, args.port, args.path)
    conn.sock.settimeout(args.timeout)

    conn.send_text(json.dumps({
        "type": "hello",
        "version": 1,
        "transport": "websocket",
        "features": {"mcp": True, "aec": True},
        "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60},
    }))
    opcode, payload = conn.recv()
    print("<- hello:", payload.decode()[:300])
    time_sync = json.loads(payload)

    conn.send_text(json.dumps({"type": "listen", "state": "start", "mode": "manual"}))

    enc = OpusEncoder(16000, 1, 24000)
    with wave.open(args.wav, "rb") as w:
        assert w.getframerate() == 16000, f"wav must be 16 kHz, got {w.getframerate()}"
        pcm = w.readframes(w.getnframes())
    frame = 960 * 2
    sent = 0
    for off in range(0, len(pcm) - frame + 1, frame):
        conn.send_binary(enc.encode(pcm[off : off + frame]))
        sent += 1
    # real firmware keeps streaming while listening: append 1.5 s of silence so
    # the server-side VAD sees the end of speech
    silence = b"\x00\x00" * 960
    for _ in range(25):
        conn.send_binary(enc.encode(silence))
        sent += 1
    print(f"-> sent {sent} opus frames ({len(pcm)/32000:.1f}s of audio)")

    dec = OpusDecoder(24000, 1)
    audio = bytearray()
    speaking = False
    while True:
        item = conn.recv()
        if item is None:
            print("connection closed")
            break
        opcode, payload = item
        if opcode == OP_BIN:
            if speaking:
                audio += dec.decode(payload)
            continue
        msg = json.loads(payload)
        t = msg.get("type")
        if t == "stt":
            print("<- stt:", msg.get("text"))
        elif t == "llm":
            print("<- llm emotion:", msg.get("emotion"))
        elif t == "tts":
            state = msg.get("state")
            print("<- tts:", state, msg.get("text", ""))
            if state == "start":
                speaking = True
            elif state == "stop":
                speaking = False
                break
            elif state == "sentence_start":
                pass
        else:
            print("<-\n", json.dumps(msg, ensure_ascii=False)[:200])

    loop = False
    if args.linger > 0:
        # Reproduz o firmware real: depois do TTS ele manda listen start (auto)
        # e só volta a mandar mic quando o playback drena. Se a ponte responder
        # "Não entendi" nesse silêncio, entra em loop — tem que ficar mudo.
        conn.send_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
        deadline = time.time() + args.linger
        conn.sock.settimeout(0.2)
        while time.time() < deadline:
            try:
                item = conn.recv()
            except socket.timeout:
                continue
            if item is None:
                break
            opcode, payload = item
            if opcode == OP_TEXT:
                msg = json.loads(payload)
                if msg.get("type") == "tts" and msg.get("state") == "start":
                    loop = True
                    print("<- LOOP: ponte iniciou TTS sem fala")
                    break
        conn.sock.settimeout(args.timeout)
        print("<- linger: sem loop" if not loop else "<- linger: LOOP DETECTADO")

    conn.send_text(json.dumps({"type": "listen", "state": "stop"}))
    conn.close()
    if audio:
        with wave.open(args.out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(bytes(audio))
        print(f"wrote {args.out} ({len(audio)/48000:.1f}s)")
    else:
        print("no audio received")
    return 2 if loop else 0


if __name__ == "__main__":
    raise SystemExit(main())
