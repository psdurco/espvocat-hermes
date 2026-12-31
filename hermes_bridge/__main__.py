#!/usr/bin/env python3
"""Entry point: python3 -m hermes_bridge [--port 8003] [--config config.json]"""

from __future__ import annotations

import argparse
import json
import logging
import socket
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def detect_lan_ip(wait: float = 0.0) -> str:
    """IP da LAN; no boot a rede pode ainda não ter rota, então tenta por `wait` s."""
    import time

    deadline = time.monotonic() + max(0.0, wait)
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            s.close()
        if time.monotonic() >= deadline:
            return "127.0.0.1"
        time.sleep(0.5)


def default_config() -> dict:
    ffmpeg = os.environ.get("FFMPEG") or "ffmpeg"
    if not shutil.which(ffmpeg) and not Path(ffmpeg).exists():
        for candidate in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if Path(candidate).exists():
                ffmpeg = candidate
                break
    port = 8003
    ip = detect_lan_ip(wait=15.0)
    return {
        "host": "0.0.0.0",
        "port": port,
        "host_ip": ip,
        "ws_url": f"ws://{ip}:{port}/xiaozhi/v1/",
        "ota_url": f"http://{ip}:{port}/xiaozhi/ota/",
        "token": "",
        "timezone_offset": -180,
        "opus_bitrate": 48000,
        "stt_language": "pt",
        "whisper_bin_dir": str(ROOT / "vendor/whisper.cpp/build/bin"),
        "whisper_model": str(ROOT / "vendor/models/ggml-large-v3-turbo.bin"),
        "whisper_port": 8123,
        "whisper_threads": 4,
        "tts_engine": "xtts",
        "kokoro_model": str(ROOT / "vendor/kokoro/kokoro-v1.0.onnx"),
        "kokoro_voices": str(ROOT / "vendor/kokoro/voices-v1.0.bin"),
        "kokoro_voice": "pf_dora",
        "kokoro_speed": 0.95,
        "kokoro_pitch": 1.06,
        "kokoro_lang": "pt-br",
        "xtts_endpoint": "http://127.0.0.1:8124",
        "xtts_speaker_wav": str(ROOT / "vendor/xtts/ref_francisca_br.wav"),
        "xtts_language": "pt",
        "xtts_timeout": 90.0,
        "xtts_pitch": 1.0,
        "xtts_speed": 1.0,
        "xtts_temperature": 0.75,
        "piper_bin_dir": str(ROOT / "vendor/piper"),
        "piper_voice": str(ROOT / "vendor/voices/pt_BR-edresson-low.onnx"),
        "edge_voice": "pt-BR-FranciscaNeural",
        "edge_rate": "+0%",
        "ffmpeg": ffmpeg,
        "agent_session": "hermes_espvocat",
        "hermes_bin": "hermes",
        "agent_model": "",
        "agent_timeout": 180.0,
        "turn_log": str(ROOT / "data/turns.jsonl"),
    }


def load_config(path: Path | None) -> dict:
    cfg = default_config()
    for candidate in (path, ROOT / "config.local.json", ROOT / "config.json"):
        if candidate and Path(candidate).exists():
            try:
                data = json.loads(Path(candidate).read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                print(f"config {candidate} inválido: {exc}", file=sys.stderr)
                continue
            cfg.update({k: v for k, v in data.items() if v is not None})
            break
    # keep URLs consistent with the effective port/host when the user overrode them
    if cfg.get("host_ip") and not cfg.get("ws_url"):
        cfg["ws_url"] = f"ws://{cfg['host_ip']}:{cfg['port']}/xiaozhi/v1/"
    return cfg


def ensure_xtts_server(cfg: dict):
    """Sobe tools/xtts_server.py no .venv-xtts se o endpoint ainda não responder."""
    import subprocess
    import time
    import urllib.request

    endpoint = str(cfg.get("xtts_endpoint", "http://127.0.0.1:8124")).rstrip("/")

    def healthy() -> bool:
        try:
            with urllib.request.urlopen(endpoint + "/health", timeout=2) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001
            return False

    if healthy():
        logging.info("XTTS server já ativo em %s", endpoint)
        return None
    py = ROOT / ".venv-xtts/bin/python"
    script = ROOT / "tools/xtts_server.py"
    speaker = cfg.get("xtts_speaker_wav", "")
    if not py.exists() or not script.exists() or not Path(speaker).exists():
        logging.warning("XTTS indisponível (venv/script/voz ausente); usando fallback Kokoro")
        return None
    log_path = ROOT / "data/xtts.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logf = open(log_path, "ab")
    proc = subprocess.Popen(
        [str(py), str(script), "--speaker", speaker,
         "--language", cfg.get("xtts_language", "pt")],
        stdout=logf, stderr=logf, cwd=str(ROOT),
    )
    logging.info("subindo XTTS server (pid %s)...", proc.pid)
    deadline = time.time() + 240
    while time.time() < deadline:
        if healthy():
            logging.info("XTTS server pronto")
            return proc
        if proc.poll() is not None:
            logging.error("XTTS server saiu com código %s; usando fallback", proc.returncode)
            return None
        time.sleep(1.0)
    logging.error("XTTS server não ficou pronto em 240s; usando fallback")
    return proc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hermes <-> ESPVOCAT voice bridge")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--no-stt-server", action="store_true", help="do not preload whisper-server")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-12s %(message)s",
        datefmt="%H:%M:%S",
    )
    cfg = load_config(args.config)
    if args.port:
        cfg["port"] = args.port
        base = cfg.get("ws_url", "")
        if base:
            cfg["ws_url"] = base.replace(f":{base.split(':')[-1].split('/')[0]}", f":{args.port}", 1)
        cfg["ota_url"] = f"http://{cfg['host_ip']}:{args.port}/xiaozhi/ota/"

    xtts_proc = None
    if cfg.get("tts_engine") == "xtts":
        xtts_proc = ensure_xtts_server(cfg)
        if xtts_proc is not None:
            import atexit
            atexit.register(lambda: xtts_proc.terminate())

    from .server import serve
    from .stt import WhisperSTT

    if not args.no_stt_server:
        from . import i18n
        stt = WhisperSTT(
            Path(cfg["whisper_bin_dir"]), Path(cfg["whisper_model"]),
            language=i18n.whisper_lang(), port=cfg.get("whisper_port", 8123),
            threads=cfg.get("whisper_threads", 4),
        )
        stt.start()
        cfg["_stt"] = stt

    try:
        serve(cfg)
    except KeyboardInterrupt:
        logging.info("encerrando")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
