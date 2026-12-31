"""Text-to-speech: Piper (offline) and Edge TTS (neural, needs network).

Both backends stream raw PCM s16le mono at whatever rate they produce; the
caller resamples to the 24 kHz the device expects.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

log = logging.getLogger("bridge.tts")


class TTSUnavailable(RuntimeError):
    pass


def post_pcm(pcm: bytes, sample_rate: int = 24000, target_rms: float = 0.12) -> bytes:
    """Normaliza volume por bloco, limita picos e aplica fade-in/out (sem cliques)."""
    if not pcm:
        return pcm
    try:
        import numpy as np
    except ImportError:
        return pcm
    a = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype("float32") / 32768.0
    if a.size == 0:
        return pcm
    rms = float(np.sqrt(np.mean(a * a)))
    peak = float(np.max(np.abs(a)))
    if rms > 1e-4 and peak > 1e-4:
        gain = min(target_rms / rms, 0.95 / peak)
        a = a * gain
    fade = min(int(sample_rate * 0.008), a.size // 2)
    if fade > 0:
        ramp = np.linspace(0.0, 1.0, fade, dtype="float32")
        a[:fade] *= ramp
        a[-fade:] *= ramp[::-1]
    return (np.clip(a, -0.98, 0.98) * 32767).astype("<i2").tobytes()


class PiperTTS:
    """Offline neural TTS. Streams raw PCM from the piper binary."""

    name = "piper"

    def __init__(self, bin_dir: Path, voice: Path) -> None:
        self.exe = Path(bin_dir) / "piper"
        self.voice = Path(voice)
        if not self.exe.exists():
            raise TTSUnavailable(f"piper binary not found at {self.exe}")
        if not self.voice.exists():
            raise TTSUnavailable(f"piper voice not found at {self.voice}")
        self.sample_rate = 24000
        try:
            self.sample_rate = int(
                __import__("json").loads(self.voice.with_suffix(".onnx.json").read_text())["audio"][
                    "sample_rate"
                ]
            )
        except Exception:  # noqa: BLE001 - voice json is optional metadata
            pass
        env = {"LD_LIBRARY_PATH": str(Path(bin_dir)), "ESPEAK_DATA_PATH": str(Path(bin_dir) / "espeak-ng-data")}
        self._env = {**__import__("os").environ, **env}

    def synth(self, text: str) -> bytes:
        cmd = [str(self.exe), "-m", str(self.voice), "--output-raw"]
        proc = subprocess.run(
            cmd, input=text.encode("utf-8"), capture_output=True, env=self._env, timeout=120
        )
        if proc.returncode != 0:
            log.error("piper failed: %s", proc.stderr.decode("utf-8", "replace")[-300:])
            return b""
        return proc.stdout


class KokoroTTS:
    """Voz neural feminina pt-BR local (Kokoro-82M via onnxruntime, CPU)."""

    name = "kokoro"

    def __init__(
        self, model: str, voices: str, voice: str = "pf_dora",
        speed: float = 1.05, language: str = "pt-br",
        pitch: float = 1.0, ffmpeg: str | None = None,
    ) -> None:
        try:
            from kokoro_onnx import Kokoro
            import numpy as np
        except ImportError as exc:
            raise TTSUnavailable("kokoro-onnx não instalado no venv") from exc
        if not Path(model).exists():
            raise TTSUnavailable(f"modelo Kokoro não encontrado em {model}")
        if not Path(voices).exists():
            raise TTSUnavailable(f"voices Kokoro não encontrado em {voices}")
        self._np = np
        self._k = Kokoro(str(model), str(voices))
        self._voice = self._k.get_voice_style(voice)
        self._speed = float(speed)
        self._lang = language
        self._pitch = float(pitch)
        self._ffmpeg = ffmpeg or shutil.which("ffmpeg") or "ffmpeg"
        self.sample_rate = 24000

    def synth(self, text: str) -> bytes:
        np = self._np
        k = self._k
        try:
            try:
                from . import i18n
                lang = i18n.kokoro_lang()
            except Exception:  # noqa: BLE001
                lang = self._lang
            phonemes = k.tokenizer.phonemize(text, lang)
            parts = []
            for chunk in k._split_phonemes(phonemes):
                tokens = np.array(k.tokenizer.tokenize(chunk), dtype=np.int64)
                style = self._voice[len(tokens)]
                out = k.sess.run(None, {
                    "input_ids": [[0, *tokens, 0]],
                    "style": np.asarray(style, dtype=np.float32),
                    # kokoro-onnx 0.6.1 manda int32 aqui e o modelo espera float32
                    "speed": np.array([self._speed], dtype=np.float32),
                })[0]
                parts.append(out)
        except Exception as exc:  # noqa: BLE001
            log.error("kokoro failed: %s", exc)
            return b""
        if not parts:
            return b""
        audio = np.concatenate(parts)
        idx = np.where(np.abs(audio) > 0.004)[0]
        if len(idx):
            audio = audio[idx[0] : idx[-1] + 1]
        pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        if abs(self._pitch - 1.0) > 0.005:
            pcm = self._shift_pitch(pcm)
        return post_pcm(pcm)

    def _shift_pitch(self, pcm: bytes) -> bytes:
        """Ajusta tom/brilho no ffmpeg: rubberband (melhor que asetrate) + EQ."""
        sr = self.sample_rate
        factor = self._pitch
        filt = (f"highpass=f=80,lowpass=f=7600,"
                f"rubberband=pitch={factor:.4f},"
                f"acompressor=threshold=0.12:ratio=2:attack=10:release=120:makeup=1")
        cmd = [
            self._ffmpeg, "-v", "error",
            "-f", "s16le", "-ar", str(sr), "-ac", "1", "-i", "pipe:0",
            "-af", filt, "-f", "s16le", "-ar", str(sr), "-ac", "1", "pipe:1",
        ]
        try:
            proc = subprocess.run(cmd, input=pcm, capture_output=True, timeout=60)
        except Exception as exc:  # noqa: BLE001
            log.error("audio fx failed: %s", exc)
            return pcm
        if proc.returncode != 0 or not proc.stdout:
            log.error("audio fx ffmpeg error: %s", proc.stderr.decode("utf-8", "replace")[-200:])
            return pcm
        return proc.stdout


class XttsTTS:
    """Voz neural local via servidor XTTS-v2 em CUDA (tools/xtts_server.py)."""

    name = "xtts"

    def __init__(self, endpoint: str = "http://127.0.0.1:8124",
                 speaker_wav: str = "", language: str = "pt", timeout: float = 90.0,
                 pitch: float = 1.0, ffmpeg: str | None = None, speed: float = 1.0,
                 temperature: float = 0.85) -> None:
        import urllib.request
        self._url = endpoint.rstrip("/")
        self._speaker = speaker_wav
        self._lang = language
        self._timeout = timeout
        self._pitch = float(pitch)
        self._speed = float(speed)
        self._temperature = float(temperature)
        self._ffmpeg = ffmpeg or shutil.which("ffmpeg") or "ffmpeg"
        self.sample_rate = 24000
        try:
            with urllib.request.urlopen(self._url + "/health", timeout=4) as r:
                if r.status != 200:
                    raise TTSUnavailable(f"xtts health {r.status}")
        except Exception as exc:  # noqa: BLE001
            raise TTSUnavailable(f"servidor XTTS indisponível em {self._url}: {exc}") from exc

    def synth(self, text: str) -> bytes:
        import json
        import urllib.request
        try:
            from . import i18n
            lang = i18n.xtts_lang()
        except Exception:  # noqa: BLE001
            lang = self._lang
        body = json.dumps(
            {"text": text, "speaker_wav": self._speaker,
             "language": lang, "speed": self._speed,
             "temperature": self._temperature},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            self._url + "/tts", data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as r:
                pcm = r.read()
        except Exception as exc:  # noqa: BLE001
            log.error("xtts failed: %s", exc)
            return b""
        if not pcm:
            return b""
        if abs(self._pitch - 1.0) > 0.005:
            filt = (f"highpass=f=80,lowpass=f=7600,"
                    f"rubberband=pitch={self._pitch:.4f}")
            try:
                proc = subprocess.run(
                    [self._ffmpeg, "-v", "error", "-f", "s16le", "-ar", "24000",
                     "-ac", "1", "-i", "pipe:0", "-af", filt, "-f", "s16le",
                     "-ar", "24000", "-ac", "1", "pipe:1"],
                    input=pcm, capture_output=True, timeout=60,
                )
                if proc.returncode == 0 and proc.stdout:
                    pcm = proc.stdout
            except Exception as exc:  # noqa: BLE001
                log.error("xtts fx failed: %s", exc)
        return post_pcm(pcm, 24000)


class EdgeTTS:
    """Microsoft Edge neural voices via the `edge-tts` python package."""

    name = "edge"

    def __init__(self, voice: str = "pt-BR-FranciscaNeural", rate: str = "+0%", ffmpeg: str | None = None) -> None:
        try:
            import edge_tts  # noqa: F401
        except ImportError as exc:
            raise TTSUnavailable("edge-tts not installed (pip install edge-tts)") from exc
        self.voice = voice
        self.rate = rate
        self.ffmpeg = ffmpeg or shutil.which("ffmpeg") or "ffmpeg"
        self.sample_rate = 24000

    def synth(self, text: str) -> bytes:
        import edge_tts

        async def _run() -> bytes:
            tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
            tmp.close()
            try:
                comm = edge_tts.Communicate(text, self.voice, rate=self.rate)
                await comm.save(tmp.name)
                proc = subprocess.run(
                    [self.ffmpeg, "-v", "quiet", "-i", tmp.name,
                     "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1",
                     "-ar", str(self.sample_rate), "-"],
                    capture_output=True, timeout=120,
                )
                return proc.stdout
            finally:
                try:
                    Path(tmp.name).unlink()
                except OSError:
                    pass

        try:
            return asyncio.run(_run())
        except Exception as exc:  # noqa: BLE001 - network/authorization errors vary
            log.error("edge-tts failed: %s", exc)
            return b""


def build_tts(cfg: dict) -> object:
    """Instantiate the configured backend, falling back to local backends."""
    order = cfg.get("tts_engine") or cfg.get("engine") or "kokoro"
    backends = [order] + [b for b in ("xtts", "kokoro", "piper") if b != order]
    last: Exception | None = None
    for name in backends:
        try:
            if name == "xtts":
                return XttsTTS(
                    endpoint=cfg.get("xtts_endpoint", "http://127.0.0.1:8124"),
                    speaker_wav=cfg.get("xtts_speaker_wav", ""),
                    language=cfg.get("xtts_language", "pt"),
                    timeout=float(cfg.get("xtts_timeout", 90.0)),
                    pitch=float(cfg.get("xtts_pitch", 1.0)),
                    ffmpeg=cfg.get("ffmpeg"),
                    speed=float(cfg.get("xtts_speed", 1.0)),
                    temperature=float(cfg.get("xtts_temperature", 0.85)),
                )
            if name == "kokoro":
                return KokoroTTS(
                    cfg["kokoro_model"], cfg["kokoro_voices"],
                    voice=cfg.get("kokoro_voice", "pf_dora"),
                    speed=float(cfg.get("kokoro_speed", 1.05)),
                    language=cfg.get("kokoro_lang", "pt-br"),
                    pitch=float(cfg.get("kokoro_pitch", 1.0)),
                    ffmpeg=cfg.get("ffmpeg"),
                )
            if name == "piper":
                return PiperTTS(cfg["piper_bin_dir"], cfg["piper_voice"])
            if name == "edge":
                return EdgeTTS(cfg.get("edge_voice", "pt-BR-FranciscaNeural"), cfg.get("edge_rate", "+0%"))
        except TTSUnavailable as exc:
            last = exc
            log.warning("tts backend %s unavailable: %s", name, exc)
    raise TTSUnavailable(f"no TTS backend available: {last}")
