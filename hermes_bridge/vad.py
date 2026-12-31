"""VAD com verificação de voz para PCM mono 16 kHz.

Dois usos, mesma análise de quadro (60 ms):

* ``UtteranceDetector`` — decide quando o usuário terminou de falar enquanto o
  aparelho está ouvindo.
* ``BargeDetector`` — porta de entrada da interrupção durante a fala. Só
  confirma a interrupção depois de acumular fala *com voz* (periodicidade /
  faixa de fala), mantendo o áudio candidato em buffer sem parar a reprodução:
  barulho de teclado, batida ou ventoinha não cala o assistente.

Energia sozinha não basta: clique de teclado e chiado são altos, mas não são
voz. ``_frame_features`` classifica cada quadro em "voz" ou "não-voz" usando
autocorrelação na faixa de pitch (80–400 Hz), razão de energia na faixa de fala
(250–3400 Hz), planicidade espectral e taxa de cruzamento por zero.
"""

from __future__ import annotations

import math
import struct

try:
    import numpy as np
except ImportError:  # pragma: no cover - degrada para energia pura
    np = None

FRAME_SAMPLES = 960  # 60 ms @ 16 kHz
_SR = 16000.0
_HANN = None


def _rms(frame: bytes) -> float:
    if not frame:
        return 0.0
    count = len(frame) // 2
    if not count:
        return 0.0
    samples = struct.unpack("<%dh" % count, frame[: count * 2])
    return math.sqrt(sum(s * s for s in samples) / count)


def _hann(n: int):
    global _HANN
    if _HANN is None or _HANN.size != n:
        _HANN = np.hanning(n).astype(np.float32)
    return _HANN


def _frame_features(frame: bytes) -> tuple[float, bool]:
    """Devolve (rms na escala int16, é_voz)."""
    if not frame:
        return 0.0, False
    if np is None:
        return _rms(frame), True
    x = np.frombuffer(frame[: len(frame) // 2 * 2], dtype="<i2").astype(np.float32)
    n = x.size
    if n < 160:
        return 0.0, False
    xc = x - x.mean()
    rms = float(np.sqrt(np.mean(xc * xc)))
    if rms < 1.0:
        return rms, False

    # espectro (janela de Hann) para faixa de fala e planicidade
    X = np.fft.rfft(xc * _hann(n))
    P = X.real * X.real + X.imag * X.imag
    f = np.fft.rfftfreq(n, 1.0 / _SR)
    band_all = (f >= 80.0) & (f <= 6000.0)
    band_sp = (f >= 250.0) & (f <= 3400.0)
    tot = float(P[band_all].sum()) + 1e-9
    speech_ratio = float(P[band_sp].sum()) / tot
    band_f = (f >= 100.0) & (f <= 4000.0)
    p = P[band_f] + 1e-9
    flatness = float(np.exp(np.mean(np.log(p))) / np.mean(p))
    zcr = float(np.mean(xc[1:] * xc[:-1] < 0.0))

    # periodicidade na faixa de pitch da fala (80–400 Hz)
    P0 = np.abs(np.fft.rfft(xc)) ** 2
    ac = np.fft.irfft(P0, n)[:n]
    per = 0.0
    if ac[0] > 0:
        ac = ac / ac[0]
        lo = max(2, int(_SR / 400.0))  # 40
        hi = min(n // 2, int(_SR / 80.0))  # 200
        if hi > lo:
            per = float(ac[lo:hi].max())

    # voz = energia na faixa de fala + (periodicidade OU fala não-vozeada
    # com espectro concentrado e sem chiado). Critérios relaxados para
    # aguentar fala baixa/atenuada pelo AEC do aparelho; ruído branco,
    # clique de teclado, batida e ventoinha continuam de fora.
    if speech_ratio < 0.30:
        voiced = False
    else:
        voiced = per >= 0.22 or (speech_ratio >= 0.45 and flatness <= 0.45 and zcr <= 0.30)
    return rms, voiced


class UtteranceDetector:
    """Acumula PCM e decide quando o usuário parou de falar.

    Porta de entrada: o início da fala exige energia sustentada E ao menos um
    quadro com voz; o fim só é aceito se a fala acumulada tiver proporção de
    voz suficiente (cliques/estalos são descartados).
    """

    def __init__(
        self,
        min_speech_ms: float = 300,
        end_silence_ms: float = 500,
        max_utterance_s: float = 20.0,
        start_frames: int = 3,
        absolute_floor: float = 350.0,
        min_voiced_ratio: float = 0.0,
        noise_gain: float = 2.6,
    ) -> None:
        self.min_speech_ms = min_speech_ms
        self.end_silence_ms = end_silence_ms
        self.max_utterance_s = max_utterance_s
        self.start_frames = start_frames
        self.absolute_floor = absolute_floor
        self.min_voiced_ratio = min_voiced_ratio
        self.noise_gain = noise_gain
        self.reset()

    def reset(self) -> None:
        self.buf = bytearray()
        self.started = False
        self.speech_frames = 0
        self.speech_ms = 0.0
        self.voiced_ms = 0.0
        self.silence_ms = 0.0
        self.noise = 120.0
        self.peak = 0.0
        self._loud_run = 0
        self._voiced_run = 0

    def feed(self, frame: bytes) -> str | None:
        """Adiciona um quadro. Devolve 'speech_start', 'done' ou None."""
        if not frame:
            return None
        level, voiced = _frame_features(frame)
        frame_ms = 1000.0 * (len(frame) // 2) / _SR
        threshold = max(self.absolute_floor, self.noise * self.noise_gain)
        loud = level > threshold

        if not self.started:
            # acompanha o piso de ruído enquanto ocioso
            if not loud:
                self.noise = min(level, self.noise * 0.98 + level * 0.02)
                self._loud_run = 0
                self._voiced_run = 0
                self.buf.clear()
                return None
            self._loud_run += 1
            if voiced:
                self._voiced_run += 1
            self.buf += frame
            if len(self.buf) > FRAME_SAMPLES * 2 * 10:
                self.buf = self.buf[-FRAME_SAMPLES * 2 * 10 :]
            if self._loud_run >= self.start_frames and (
                    self.min_voiced_ratio <= 0.0 or self._voiced_run >= 1):
                self.started = True
                self.speech_frames = self._loud_run
                self.speech_ms = frame_ms * self.speech_frames
                self.voiced_ms = frame_ms * self._voiced_run
                self.peak = level
                return "speech_start"
            return None

        self.buf += frame
        if loud:
            self.speech_frames += 1
            self.speech_ms += frame_ms
            if voiced:
                self.voiced_ms += frame_ms
            self.silence_ms = 0.0
            self.peak = max(self.peak, level)
        else:
            self.silence_ms += frame_ms
            self.noise = self.noise * 0.995 + level * 0.005

        if self.silence_ms >= self.end_silence_ms:
            ok = self.speech_ms >= self.min_speech_ms
            if ok and self.min_voiced_ratio > 0:
                ok = self.voiced_ms >= self.speech_ms * self.min_voiced_ratio
            return "done" if ok else "cancel"
        if self.speech_ms >= self.max_utterance_s * 1000:
            return "done"
        return None

    def audio(self) -> bytes:
        return bytes(self.buf)

    def level_hint(self) -> str:
        return (f"speech={self.speech_ms:.0f}ms voiced={self.voiced_ms:.0f}ms "
                f"peak={self.peak:.0f} noise={self.noise:.0f}")


class BargeDetector:
    """Interrupção durante a fala, não destrutiva e com verificação de voz.

    O áudio candidato é acumulado em segundo plano enquanto o assistente
    continua falando. Só quando acumula ``confirm_ms`` de fala E a proporção
    de quadros com voz passa de ``min_voiced_ratio`` é que ``feed()`` devolve
    ``"speech_start"`` — e o buffer já contém o começo da frase (pre-roll),
    então nada do que o usuário disse se perde. Candidatos que não passam
    (teclado, batida, ventoinha, tosse curta) são descartados sem tocar na
    reprodução.
    """

    def __init__(
        self,
        absolute_floor: float = 600.0,
        confirm_ms: float = 480.0,
        end_silence_ms: float = 600.0,
        max_utterance_s: float = 20.0,
        noise_gain: float = 3.0,
        min_voiced_ratio: float = 0.35,
        gap_ms: float = 350.0,
        reject_loud_ms: float = 800.0,
    ) -> None:
        self.absolute_floor = absolute_floor
        self.confirm_ms = confirm_ms
        self.end_silence_ms = end_silence_ms
        self.max_utterance_s = max_utterance_s
        self.noise_gain = noise_gain
        self.min_voiced_ratio = min_voiced_ratio
        self.gap_ms = gap_ms
        self.reject_loud_ms = reject_loud_ms
        self.reset()

    def reset(self) -> None:
        self.buf = bytearray()
        self.cand_ms = 0.0
        self.cand_voiced_ms = 0.0
        self.speech_ms = 0.0
        self.silence_ms = 0.0
        self.noise = 120.0
        self.peak = 0.0
        self.confirmed = False
        self._gap_ms = 0.0
        self._rejected = False
        self._reject_quiet_ms = 0.0
        self._reject_info: str | None = None

    def _drop_candidate(self) -> None:
        self.buf.clear()
        self.cand_ms = 0.0
        self.cand_voiced_ms = 0.0
        self.peak = 0.0
        self._gap_ms = 0.0

    def feed(self, frame: bytes) -> str | None:
        """Devolve 'speech_start' (interromper!), 'done' ou None."""
        if not frame:
            return None
        level, voiced = _frame_features(frame)
        frame_ms = 1000.0 * (len(frame) // 2) / _SR
        threshold = max(self.absolute_floor, self.noise * self.noise_gain)
        loud = level > threshold

        # candidato rejeitado (ruído longo): ignora até haver pausa
        if self._rejected:
            if loud:
                self._reject_quiet_ms = 0.0
            else:
                self._reject_quiet_ms += frame_ms
                if self._reject_quiet_ms >= 300.0:
                    self._rejected = False
                    self._reject_quiet_ms = 0.0
                    self._drop_candidate()
            return None

        if not self.confirmed:
            if loud:
                self.buf += frame
                self.cand_ms += frame_ms
                if voiced:
                    self.cand_voiced_ms += frame_ms
                self.peak = max(self.peak, level)
                self._gap_ms = 0.0
                if len(self.buf) > int(_SR * 2 * 8):
                    del self.buf[: len(self.buf) - int(_SR * 2 * 8)]
                if self.cand_ms >= self.confirm_ms:
                    ratio = self.cand_voiced_ms / max(1e-6, self.cand_ms)
                    if ratio >= self.min_voiced_ratio:
                        self.confirmed = True
                        self.speech_ms = self.cand_ms
                        self.silence_ms = 0.0
                        return "speech_start"
                    if self.cand_ms >= self.confirm_ms + self.reject_loud_ms:
                        self._reject_info = (f"dur={self.cand_ms:.0f}ms "
                                             f"voz={ratio * 100:.0f}% peak={self.peak:.0f}")
                        self._rejected = True
                        self._reject_quiet_ms = 0.0
                        self._drop_candidate()
                return None
            # silêncio: candidato sem voz acumulada é descartado após gap
            if self.cand_ms > 0:
                self._gap_ms += frame_ms
                if self._gap_ms >= self.gap_ms:
                    self._drop_candidate()
            else:
                self.noise = min(level, self.noise * 0.98 + level * 0.02)
            return None

        # confirmado: continua capturando até o silêncio (fim da frase)
        self.buf += frame
        if loud:
            self.speech_ms += frame_ms
            self.silence_ms = 0.0
            self.peak = max(self.peak, level)
        else:
            self.silence_ms += frame_ms
        if self.silence_ms >= self.end_silence_ms:
            return "done"
        if self.speech_ms >= self.max_utterance_s * 1000:
            return "done"
        return None

    def drain_reject(self) -> str | None:
        info, self._reject_info = self._reject_info, None
        return info

    def audio(self) -> bytes:
        return bytes(self.buf)

    def level_hint(self) -> str:
        return (f"barge speech={self.speech_ms:.0f}ms peak={self.peak:.0f} "
                f"noise={self.noise:.0f}")
