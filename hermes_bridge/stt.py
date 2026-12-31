"""Speech-to-text: persistent whisper.cpp server (preferred) or CLI fallback."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

log = logging.getLogger("bridge.stt")

from . import i18n


def is_noise_text(text: str) -> bool:
    """Delegado ao i18n (ruído/alucinação do Whisper no idioma atual)."""
    return i18n.is_noise_text(text)


class WhisperSTT:
    def __init__(
        self,
        bin_dir: Path,
        model: Path,
        language: str | None = None,
        port: int = 8123,
        threads: int = 4,
    ) -> None:
        self.bin_dir = Path(bin_dir)
        self.model = Path(model)
        self.language = language or i18n.whisper_lang()
        self.port = port
        self.threads = threads
        self.proc: subprocess.Popen | None = None
        self._server_bin = self.bin_dir / "whisper-server"
        self._cli_bin = self.bin_dir / "whisper-cli"

    # ------------------------------------------------------------------
    def start(self) -> None:
        if not self._server_bin.exists():
            log.warning("whisper-server not built; using whisper-cli per request")
            return
        if self._port_open():
            log.info("whisper-server already listening on %s", self.port)
            return
        cmd = [
            str(self._server_bin),
            "-m", str(self.model),
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "-l", self.language,
            "-nt",
            "-t", str(self.threads),
            "--prompt", i18n.whisper_prompt(),
        ]
        log.info("starting whisper-server: %s", " ".join(cmd))
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 90
        while time.time() < deadline:
            if self._port_open():
                log.info("whisper-server ready (pid %s)", self.proc.pid)
                return
            if self.proc.poll() is not None:
                log.error("whisper-server exited with code %s", self.proc.returncode)
                return
            time.sleep(0.3)
        log.error("whisper-server did not become ready in time")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def set_language(self, code: str) -> None:
        """Reinicia o whisper-server com outro idioma (-l <code>)."""
        if not code or code == self.language:
            return
        old_lang = self.language
        self.language = code
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            self.proc = None
            deadline = time.time() + 5
            while time.time() < deadline and self._port_open():
                time.sleep(0.1)
            log.info("whisper: idioma %s -> %s (reiniciando servidor)", old_lang, code)
            self.start()
        else:
            log.warning("whisper-server não é filho desta ponte; idioma %s vale no próximo start", code)

    def _port_open(self) -> bool:
        with socket.socket() as s:
            s.settimeout(0.3)
            return s.connect_ex(("127.0.0.1", self.port)) == 0

    # ------------------------------------------------------------------
    def transcribe_pcm(self, pcm: bytes, sample_rate: int = 16000) -> str:
        if not pcm:
            return ""
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as fh:
            wav_path = fh.name
        try:
            with wave.open(wav_path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sample_rate)
                w.writeframes(pcm)
            if self._server_bin.exists():
                return self._via_server(wav_path)
            return self._via_cli(wav_path)
        finally:
            try:
                os.unlink(wav_path)
            except OSError:
                pass

    def _via_server(self, wav_path: str) -> str:
        boundary = "----hermesboundary"
        with open(wav_path, "rb") as fh:
            audio = fh.read()
        parts = []
        for name, value in (("temperature", "0.0"), ("response_format", "json")):
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
            )
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"audio.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n".encode() + audio + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/inference",
            data=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            return (payload.get("text") or "").strip()
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            log.error("whisper-server request failed: %s", exc)
            return self._via_cli(wav_path)

    def _via_cli(self, wav_path: str) -> str:
        if not self._cli_bin.exists():
            log.error("no whisper binary available")
            return ""
        cmd = [
            str(self._cli_bin), "-m", str(self.model), "-f", wav_path,
            "-l", self.language, "-nt", "-np", "-t", str(self.threads),
            "--prompt", i18n.whisper_prompt(),
        ]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=180).stdout
        except subprocess.TimeoutExpired:
            log.error("whisper-cli timed out")
            return ""
        return " ".join(
            line.strip() for line in out.splitlines()
            if line.strip() and not line.strip().startswith("whisper_")
        ).strip()
