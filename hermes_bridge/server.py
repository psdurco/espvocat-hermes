"""Hermes <-> ESPVOCAT bridge.

Speaks the xiaozhi WebSocket protocol used by the ESP-VoCat firmware:

    device --opus 16k--> bridge --whisper--> text --hermes CLI--> answer
    device <--opus 24k-- bridge <--piper/edge-tts-- audio

Also serves the OTA endpoint the firmware polls at boot to learn where its
WebSocket server lives (so no re-flash is needed to point it here).
"""

from __future__ import annotations

import json
import logging
import queue
import random
import re
import socket
import struct
import threading
import time
import uuid
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import ws as wslib
from .agent import HermesAgent
from .opus import OpusDecoder, OpusEncoder
from . import i18n
from .stt import WhisperSTT, is_noise_text
from .tts import build_tts
from .vad import BargeDetector, UtteranceDetector

log = logging.getLogger("bridge")

SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")
def classify_intent(text: str) -> str:
    """Classificação leve (no idioma atual) para decidir o filler."""
    return i18n.classify_intent(text)
try:
    from num2words import num2words as _num2words
except ImportError:  # pragma: no cover
    _num2words = None

_MONTHS_BY_LANG = {
    "pt-BR": ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
              "agosto", "setembro", "outubro", "novembro", "dezembro"),
    "en-US": ("January", "February", "March", "April", "May", "June", "July",
              "August", "September", "October", "November", "December"),
    "es-ES": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
              "agosto", "septiembre", "octubre", "noviembre", "diciembre"),
    "zh-CN": ("1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月",
              "9月", "10月", "11月", "12月"),
}


def _n2w_int(n: int) -> str:
    if not _num2words:
        return str(int(n))
    try:
        return _num2words(int(n), lang=i18n.num2words_lang())
    except Exception:  # noqa: BLE001 - idioma sem num2words (ex.: zh): tenta pt
        try:
            return _num2words(int(n), lang="pt_BR")
        except Exception:  # noqa: BLE001
            return str(int(n))


def normalize_for_speech(text: str) -> str:
    """Prepara o texto para o TTS: números, moedas, datas, horas, limpeza de markdown."""
    t = text
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"[*_`#~|>]+", " ", t)
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", t)

    def _money(m: re.Match) -> str:
        reais = int(m.group(1).replace(".", ""))
        cents = int(m.group(2)) if m.group(2) else 0
        s = _n2w_int(reais) + (" real" if reais == 1 else " reais")
        if cents:
            s += " e " + _n2w_int(cents) + (" centavo" if cents == 1 else " centavos")
        return s
    t = re.sub(r"R\$\s*(\d{1,3}(?:\.\d{3})*|\d+)(?:,(\d{2}))?", _money, t)

    def _dec_words_str(s: str) -> str:
        a, b = s.replace(".", ",").split(",")
        dec = _n2w_int(int(b)) if len(b) <= 2 else " ".join(_n2w_int(int(c)) for c in b)
        return f"{_n2w_int(int(a))} vírgula {dec}"

    def _dec_words(m: re.Match) -> str:
        return _dec_words_str(m.group(0))

    def _pct(m: re.Match) -> str:
        try:
            suffix = {"pt-BR": " por cento", "en-US": " percent",
                      "es-ES": " por ciento", "zh-CN": "%"}.get(
                i18n.get_language(), " por cento")
            return _dec_words_str(m.group(1)) + suffix
        except Exception:  # noqa: BLE001
            return m.group(0)
    t = re.sub(r"(\d+(?:[.,]\d+)?)\s*%", _pct, t)

    def _date(m: re.Match) -> str:
        d, mo = int(m.group(1)), int(m.group(2))
        lang = i18n.get_language()
        months = _MONTHS_BY_LANG.get(lang, _MONTHS_BY_LANG["pt-BR"])
        month = months[mo - 1] if 1 <= mo <= 12 else str(mo)
        if lang == "en-US":
            s = f"{month} {_n2w_int(d)}"
        elif lang == "es-ES":
            s = f"{_n2w_int(d)} de {month}"
        elif lang == "zh-CN":
            s = f"{month}{d}日"
        else:
            s = f"{_n2w_int(d)} de {month}"
        if m.group(3):
            y = m.group(3)
            yy = int(y) if len(y) == 4 else 2000 + int(y)
            if lang == "en-US":
                s += f", {_n2w_int(yy)}"
            elif lang == "es-ES":
                s += f" de {_n2w_int(yy)}"
            elif lang == "zh-CN":
                s += ""
            else:
                s += " de " + _n2w_int(yy)
        return s
    t = re.sub(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", _date, t)

    lang = i18n.get_language()

    def _hour(m: re.Match) -> str:
        h, mi = int(m.group(1)), int(m.group(2))
        if lang == "en-US":
            s = _n2w_int(h)
            if mi:
                s += " " + _n2w_int(mi)
            return s
        if lang == "es-ES":
            s = _n2w_int(h) + (" hora" if h == 1 else " horas")
            if mi:
                s += " y " + _n2w_int(mi) + (" minuto" if mi == 1 else " minutos")
            return s
        if lang == "zh-CN":
            return f"{h}点{mi if mi else ''}"
        s = _n2w_int(h) + (" hora" if h == 1 else " horas")
        if mi:
            s += " e " + _n2w_int(mi) + (" minuto" if mi == 1 else " minutos")
        return s
    t = re.sub(r"\b(\d{1,2})[h:](\d{2})\b", _hour, t)
    units = {
        "pt-BR": (" quilômetros por hora", " quilômetros", " quilos"),
        "en-US": (" kilometers per hour", " kilometers", " kilograms"),
        "es-ES": (" kilómetros por hora", " kilómetros", " kilos"),
        "zh-CN": ("公里每小时", "公里", "公斤"),
    }.get(lang, (" quilômetros por hora", " quilômetros", " quilos"))
    t = re.sub(r"(\d+)\s*km/h", lambda m: _n2w_int(int(m.group(1))) + units[0], t, flags=re.I)
    t = re.sub(r"(\d+)\s*km\b", lambda m: _n2w_int(int(m.group(1))) + units[1], t, flags=re.I)
    t = re.sub(r"(\d+)\s*kg\b", lambda m: _n2w_int(int(m.group(1))) + units[2], t, flags=re.I)
    if _num2words and lang in ("pt-BR", "en-US", "es-ES"):
        t = re.sub(r"\b\d+,\d+\b", _dec_words, t)
        t = re.sub(r"\b\d{1,3}(?:\.\d{3})+\b", lambda m: _n2w_int(int(m.group(0).replace(".", ""))), t)
        t = re.sub(r"\b\d+\b", lambda m: _n2w_int(int(m.group(0))), t)
    elif _num2words and lang == "zh-CN":
        t = re.sub(r"\b\d{1,3}(?:\.\d{3})+\b", lambda m: _n2w_int(int(m.group(0).replace(".", ""))), t)
        t = re.sub(r"\b\d+\b", lambda m: _n2w_int(int(m.group(0))), t)
    t = t.replace("nº", "número")
    # XTTS pronuncia ";" ":" "—" "..." como palavras ("ponto e vírgula",
    # "dois pontos", "reticências"...): deixa só vírgula, ponto, ! e ?.
    t = t.replace("…", ".").replace("...", ".")
    t = t.replace(";", ",").replace(":", ",")
    t = t.replace("—", ",").replace("–", ",")
    t = t.replace("-", " ").replace("/", " ")
    t = re.sub(r"[\"'“”‘’()\[\]{}]", "", t)
    t = re.sub(r"\s*,\s*", ", ", t)
    t = re.sub(r",\s*([.!?])", r"\1", t)
    t = re.sub(r"([!?.,])\1+", r"\1", t)
    t = re.sub(r"^[\s,]+", "", t)
    t = re.sub(r",\s*$", ".", t.strip())
    # XTTS às vezes fala o ponto final como "ponto": remove ponto(s) no fim
    t = re.sub(r"\.+\s*$", "", t.strip()).strip()
    return re.sub(r"\s+", " ", t).strip()


def social_reply(text: str) -> str | None:
    """Conversa social (no idioma atual) -> resposta curta em cache."""
    return i18n.social_reply(text)


def is_backchannel(text: str) -> bool:
    return i18n.is_backchannel(text)


def pick_filler(intent: str, last: str) -> str:
    return i18n.pick_filler(intent, last)


SENTENCE_GAP_S = 0.18  # pausa base entre frases (com jitter); mais natural que 0,30 fixo


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
def resample(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    if src_rate == dst_rate or not pcm:
        return pcm
    src = array("h")
    src.frombytes(pcm[: len(pcm) // 2 * 2])
    n_src = len(src)
    if n_src == 0:
        return b""
    n_dst = int(n_src * dst_rate / src_rate)
    step = src_rate / dst_rate
    out = array("h", bytes(2 * n_dst))
    for i in range(n_dst):
        pos = i * step
        i0 = int(pos)
        i1 = min(i0 + 1, n_src - 1)
        frac = pos - i0
        out[i] = int(src[i0] * (1.0 - frac) + src[i1] * frac)
    return out.tobytes()


def split_sentences(text: str, max_len: int = 160) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    chunks: list[str] = []
    for part in SENTENCE_RE.split(text):
        part = part.strip()
        while len(part) > max_len:
            cut = part.rfind(" ", 0, max_len)
            cut = cut if cut > 40 else max_len
            chunks.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            chunks.append(part)
    return chunks


def xtts_chunks(text: str, max_len: int = 240) -> list[str]:
    """Agrupa frases em blocos maiores para o XTTS manter a prosódia entre frases."""
    chunks: list[str] = []
    cur = ""
    for s in split_sentences(text):
        if cur and len(cur) + 1 + len(s) > max_len:
            chunks.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip() if cur else s
    if cur:
        chunks.append(cur)
    return chunks


def _looks_like_echo(text: str, answer: str | None) -> bool:
    """True se a transcrição parece eco do que o próprio assistente está
    falando (AEC imperfeito no aparelho): maioria dos tokens vem da resposta."""
    if not answer:
        return False
    tt = re.findall(r"[a-zà-ú0-9]+", (text or "").lower())
    if len(tt) < 2:
        return False
    aa = set(re.findall(r"[a-zà-ú0-9]+", answer.lower()))
    hits = sum(1 for t in tt if t in aa)
    return hits / len(tt) >= 0.6


# ---- wake word no servidor (firmware envia mic sempre: features.server_wake) ----
WAKE_FOLLOWUP_S = 45.0


def split_wake_phrase(text: str) -> tuple[bool, str]:
    """Separa a wake word do comando (regex/prefixos do idioma atual)."""
    return i18n.split_wake_phrase(text)


def pick_emotion(text: str) -> str:
    """Escolhe uma emoção que existe nos assets do ESP-VoCat (emote.json)."""
    low = text.lower()
    if any(w in low for w in ("kkk", "haha", "rsrs", "piada", "engraçad", "divertid", "rindo")):
        return "laughing"
    if any(w in low for w in ("amei", "adorei", "te amo", "que fofo", "meu bem", "querido")):
        return "loving"
    if any(w in low for w in ("erro", "não consegui", "falhou", "desculpe", "problema", "não entendi", "não sei", "que pena")):
        return "sad"
    if any(w in low for w in ("nossa", "uau", "sério", "inacreditável", "surpresa", "chocante")):
        return "surprised"
    if any(w in low for w in ("raiva", "odeio", "absurdo", "ridículo", "irritad")):
        return "angry"
    if any(w in low for w in ("tchau", "até logo", "até mais", "até a próxima", "adeus")):
        return "winking"
    if any(w in low for w in ("dormir", "sono", "cansad", "descans")):
        return "sleepy"
    if any(w in low for w in ("parabéns", "que bom", "feliz", "ótimo", "perfeito", "legal", "gostei", "bacana", "boa notícia")):
        return "happy"
    if any(w in low for w in ("claro", "pronto", "feito", "confirmado", "com certeza", "pode deixar")):
        return "confident"
    if "?" in text:
        return "thinking"
    if "!" in text:
        return "happy"
    return "neutral"


# ----------------------------------------------------------------------
# one device session
# ----------------------------------------------------------------------
class Session:
    def __init__(self, conn: socket.socket, bridge: "Bridge") -> None:
        self.bridge = bridge
        self.ws = wslib.WSConnection(conn)
        self.decoder = OpusDecoder(16000, 1)
        self.encoder = OpusEncoder(24000, 1, bridge.cfg["opus_bitrate"])
        self.detector = UtteranceDetector()
        # Barge-in com verificação de voz: barulho (teclado, batida, ventoinha)
        # não interrompe a resposta; só fala de verdade, e sem cortar o começo.
        self.barge_detector = BargeDetector()
        self.realtime = False
        self.barge_capturing = False
        self.interjecting = False
        self._turn = 0
        # plano da resposta em andamento, para retomar se o barge-in era ruído
        self._resume: dict | None = None
        # texto da última resposta (para reconhecer eco do próprio aparelho)
        self._answer_text = ""
        # True enquanto há sessão de TTS aberta (do tts start ao tts stop)
        self._speaking_audio = False
        # wake word no servidor (firmware com mic sempre ativo no idle)
        self.server_wake = False
        self._awake_until = 0.0
        self._wake_window = WAKE_FOLLOWUP_S
        # barge-in suspenso enquanto o usuário arrasta o slider de volume
        self._barge_suppressed = False
        self.session_id = uuid.uuid4().hex[:8]
        self.listening = False
        self.worker: threading.Thread | None = None
        self.abort = threading.Event()
        # fila curta = só ~1,4 s de antecedência: o utter() acompanha o que está
        # de fato tocando (plano de retomada por frase) e o barge-in corta rápido
        self.out_q: queue.Queue = queue.Queue(maxsize=24)
        self._speak_lock = threading.Lock()
        self._ws_lock = threading.Lock()
        self.turns = 0
        self.last_audio = 0.0
        self._last_send = 0.0
        self._emotion: str | None = None
        self._closed = threading.Event()
        self._mcp_id = 0
        self._mcp_lock = threading.Lock()
        self._mcp_waiters: dict[str, tuple[threading.Event, list]] = {}
        self._sender = threading.Thread(target=self._send_loop, name=f"tx-{self.session_id}", daemon=True)
        self._sender.start()
        self._watchdog = threading.Thread(target=self._idle_watch, name=f"wd-{self.session_id}", daemon=True)
        self._watchdog.start()

    def _idle_watch(self) -> None:
        """Close an utterance when the device stops streaming audio mid-listen."""
        while not self._closed.is_set():
            time.sleep(0.15)
            if not self.listening or (self.worker and self.worker.is_alive()):
                continue
            # Só encerra se já chegou áudio dessa fala: depois do TTS o aparelho
            # leva ~1-2 s drenando o playback antes de voltar a mandar microfone.
            if (self.last_audio and time.time() - self.last_audio > 2.0
                    and self.detector.audio()):
                log.info("[%s] audio stopped arriving, closing utterance", self.session_id)
                self.finish_utterance(reason="idle")

    # -------------------- transport --------------------
    def _send_loop(self) -> None:
        # O firmware só guarda 20 quadros (1,2 s) na fila de decodificação e
        # descarta o resto; por isso o envio é ritmado em 60 ms por quadro,
        # igual ao tempo real de reprodução.
        frame_interval = 0.06
        cushion = 3 * frame_interval  # 3 quadros (180 ms) de folga no aparelho
        next_send = 0.0
        while True:
            item = self.out_q.get()
            if item is None:
                break
            now = time.monotonic()
            if next_send == 0.0 or now > next_send + 0.5:
                next_send = now - cushion + frame_interval
            if now < next_send:
                time.sleep(next_send - now)
            try:
                with self._ws_lock:
                    self.ws.send_binary(item)
                self._last_send = time.monotonic()
            except Exception:  # noqa: BLE001
                break
            next_send += frame_interval

    def send_json(self, payload: dict) -> None:
        try:
            with self._ws_lock:
                self.ws.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass

    def enqueue_audio(self, opus_frame: bytes) -> None:
        if self.abort.is_set():
            return
        try:
            self.out_q.put(opus_frame, timeout=2.0)
        except queue.Full:
            log.warning("playback queue full, dropping frame")

    def flush_audio(self) -> None:
        while True:
            try:
                self.out_q.get_nowait()
            except queue.Empty:
                break

    # -------------------- protocol --------------------
    def run(self) -> None:
        log.info("[%s] connection opened", self.session_id)
        try:
            first = self.ws.recv()
            if not first:
                return
            opcode, payload = first
            if opcode != wslib.OP_TEXT:
                log.warning("[%s] first frame is not text (%s)", self.session_id, opcode)
                return
            hello = json.loads(payload.decode("utf-8", "replace"))
            log.info("[%s] device hello: %s", self.session_id, json.dumps(hello, ensure_ascii=False)[:400])
            feats = hello.get("features") or {}
            if isinstance(feats, dict):
                self.server_wake = bool(feats.get("server_wake"))
            if self.server_wake:
                self._wake_window = float(self.bridge.cfg.get("wake_followup_s", WAKE_FOLLOWUP_S))
                log.info("[%s] server-wake ativo (wake word: 'Oi Hermes')", self.session_id)
            self.send_json({
                "type": "hello",
                "transport": "websocket",
                "session_id": self.session_id,
                "audio_params": {
                    "format": "opus",
                    "sample_rate": 24000,
                    "channels": 1,
                    "frame_duration": 60,
                },
            })
            while not self._closed.is_set():
                item = self.ws.recv()
                if item is None:
                    break
                opcode, payload = item
                if opcode == wslib.OP_BIN:
                    self.on_audio(payload)
                elif opcode == wslib.OP_TEXT:
                    try:
                        msg = json.loads(payload.decode("utf-8", "replace"))
                    except json.JSONDecodeError:
                        continue
                    self.on_json(msg)
        except Exception as exc:  # noqa: BLE001
            log.exception("[%s] session error: %s", self.session_id, exc)
        finally:
            self._closed.set()
            self.abort.set()
            try:
                self.out_q.put_nowait(None)
            except queue.Full:
                pass
            self.ws.close()
            self.decoder.close()
            self.encoder.close()
            log.info("[%s] connection closed (%d turns)", self.session_id, self.turns)

    def on_json(self, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype == "listen":
            state = msg.get("state")
            if state in ("start", "detect"):
                self.start_listening(msg.get("text") or "", msg.get("mode") or "")
            elif state == "stop":
                if self.listening:
                    self.finish_utterance(reason="device-stop")
        elif mtype == "abort":
            log.info("[%s] abort (%s)", self.session_id, msg.get("reason"))
            self.abort_playback()
            if not self.interjecting:
                # toque na tela durante a fala: o aparelho vai voltar para
                # escuta (tts stop) — a ponte precisa voltar a ouvir também
                self.detector.reset()
                self.barge_detector.reset()
                self.barge_capturing = False
                self.last_audio = 0.0
                self.listening = True
                if self.server_wake:
                    self._awake_until = time.time() + self._wake_window
        elif mtype == "barge":
            suppress = not bool(msg.get("enabled", True))
            if suppress != self._barge_suppressed:
                self._barge_suppressed = suppress
                self.barge_detector.reset()
                self.barge_capturing = False
                log.info("[%s] barge-in %s", self.session_id,
                         "suspenso (slider de volume)" if suppress else "reativado")
        elif mtype == "language":
            code = i18n.normalize(msg.get("code") or "")
            if code and code != i18n.get_language():
                log.info("[%s] aparelho trocou o idioma -> %s", self.session_id, code)
                self.bridge.set_language(code)
        elif mtype == "mcp":
            payload = msg.get("payload") or {}
            if "method" not in payload and "id" in payload:
                self._mcp_resolve(payload)
            else:
                self.bridge.mcp.handle(self, payload)
        else:
            log.debug("[%s] json: %s", self.session_id, msg)

    # -------------------- MCP client (aparelho = servidor MCP) --------------------
    def _mcp_resolve(self, payload: dict) -> None:
        waiter = self._mcp_waiters.pop(str(payload.get("id")), None)
        if waiter:
            ev, box = waiter
            box.append(payload)
            ev.set()

    def mcp_call(self, name: str, arguments: dict | None = None, timeout: float = 5.0) -> dict | None:
        """Chama uma ferramenta MCP do aparelho (ex.: self.get_device_status)."""
        with self._mcp_lock:
            self._mcp_id += 1
            rid = f"bridge-{self._mcp_id}"
        ev = threading.Event()
        box: list = []
        self._mcp_waiters[rid] = (ev, box)
        try:
            self.send_json({"type": "mcp", "payload": {
                "jsonrpc": "2.0", "id": rid, "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}}}})
            if not ev.wait(timeout):
                return None
            return box[0] if box else None
        finally:
            self._mcp_waiters.pop(rid, None)

    def _cancelled(self, turn: int) -> bool:
        return self._closed.is_set() or turn != self._turn

    def send_emotion(self, emotion: str) -> None:
        if not emotion or emotion == self._emotion:
            return
        self._emotion = emotion
        self.send_json({"type": "llm", "session_id": self.session_id, "emotion": emotion})

    def start_listening(self, wake_text: str = "", mode: str = "") -> None:
        if mode:
            self.realtime = (mode == "realtime")
        if self.worker and self.worker.is_alive():
            self.abort_playback()
        self.detector.reset()
        self.barge_detector.reset()
        self.barge_capturing = False
        self._speaking_audio = False
        self.last_audio = 0.0
        self._emotion = None
        self.listening = True
        if wake_text:
            log.info("[%s] wake word: %s", self.session_id, wake_text)
            if self.server_wake:
                # toque na tela ("toque") ou wake word: abre a janela de conversa
                self._awake_until = time.time() + self._wake_window
                # toque na tela = wake word: mesma saudação falada, sem precisar
                # falar nada depois (ex.: "Oi! Pode falar.").
                self._start_wake_ack(wake_text)

    def _wake_ack(self, wake_text: str, turn: int) -> None:
        try:
            ack = random.choice(getattr(self.bridge, "wake_acks", None) or i18n.wake_acks())
            log.info("[%s] wake word (%s); respondendo %r", self.session_id, wake_text, ack)
            if not self.begin_speech("happy", turn):
                return
            with self._speak_lock:
                self.utter([ack], turn)
            self.end_speech(turn)
        except Exception as exc:  # noqa: BLE001
            log.exception("[%s] wake ack error: %s", self.session_id, exc)
        finally:
            if not self._closed.is_set():
                self.detector.reset()
                self.barge_detector.reset()
                self.barge_capturing = False
                self.last_audio = 0.0
                self.listening = True

    def _start_wake_ack(self, wake_text: str) -> None:
        if self._closed.is_set() or self.interjecting:
            return
        if self.worker and self.worker.is_alive():
            return
        self._turn += 1
        turn = self._turn
        self.listening = False
        self.worker = threading.Thread(target=self._wake_ack, args=(wake_text, turn),
                                       name="wake-ack", daemon=True)
        self.worker.start()

    def on_audio(self, payload: bytes) -> None:
        self.last_audio = time.time()
        if not self.realtime:
            if not self.listening or (self.worker and self.worker.is_alive()):
                return
            try:
                pcm = self.decoder.decode(payload)
            except Exception:  # noqa: BLE001
                return
            self._feed_listen(pcm)
            return
        # realtime (AEC no aparelho): microfone continua ativo durante a fala
        if self.listening:
            try:
                pcm = self.decoder.decode(payload)
            except Exception:  # noqa: BLE001
                return
            self.barge_capturing = False
            self._feed_listen(pcm)
            return
        if not (self.barge_capturing or (self.worker and self.worker.is_alive())):
            return
        if self.interjecting:
            return
        if not self._speaking_audio and not self.barge_capturing:
            # pipeline em STT/agente sem áudio tocando: descarta o rabo da fala
            # recém-capturada para não abrir um turno que cancela o atual
            return
        if self._barge_suppressed:
            # slider de volume sendo arrastado: mic não interrompe a fala
            return
        try:
            pcm = self.decoder.decode(payload)
        except Exception:  # noqa: BLE001
            return
        event = self.barge_detector.feed(pcm)
        if event == "speech_start":
            log.info("[%s] barge-in confirmado (voz): usuário interrompeu", self.session_id)
            self.barge_capturing = True
            # mantém o plano da resposta: se o STT disser que era só ruído,
            # a fala é retomada de onde parou
            self.abort_playback(keep_resume=True)
        elif event == "done":
            audio = self.barge_detector.audio()
            self.barge_capturing = False
            self.barge_detector.reset()
            if audio:
                self.finish_utterance(reason="barge-in", audio=audio)
        else:
            rejected = self.barge_detector.drain_reject()
            if rejected:
                log.info("[%s] barge-in ignorado: ruído sem voz (%s)", self.session_id, rejected)

    def _feed_listen(self, pcm: bytes) -> None:
        event = self.detector.feed(pcm)
        if event == "speech_start":
            log.debug("[%s] speech start", self.session_id)
        elif event == "done":
            self.finish_utterance(reason="vad")
        elif event == "cancel":
            log.info("[%s] utterance too short, ignored (%s)", self.session_id,
                     self.detector.level_hint())
            self.detector.reset()

    def finish_utterance(self, reason: str, audio: bytes | None = None) -> None:
        hint = self.detector.level_hint() if audio is None else "barge"
        if audio is None:
            audio = self.detector.audio()
        self.listening = False
        log.info("[%s] utterance end (%s) %s, %.1fs", self.session_id, reason,
                 hint, len(audio) / 32000.0)
        if not audio:
            log.info("[%s] empty utterance, ignored", self.session_id)
            return
        self._turn += 1
        turn = self._turn
        self.barge_capturing = False
        self.barge_detector.reset()
        self.worker = threading.Thread(
            target=self.pipeline, args=(audio, turn, reason),
            name=f"pipe-{self.session_id}", daemon=True
        )
        self.worker.start()

    def abort_playback(self, keep_resume: bool = False) -> None:
        self._turn += 1
        if not keep_resume:
            self._resume = None
        self._speaking_audio = False
        self.flush_audio()
        self.send_json({"type": "tts", "state": "stop", "session_id": self.session_id})

    def interject(self, text: str) -> bool:
        """Interrompe o usuário para falar algo importante (como numa ligação)."""
        if self._closed.is_set() or not text.strip():
            return False
        self.abort_playback()
        self._turn += 1
        turn = self._turn
        self.interjecting = True
        self.listening = False
        self.barge_capturing = False
        self.barge_detector.reset()

        def run() -> None:
            try:
                msg = "Licença, tenho um aviso importante! " + text.strip()
                self.send_emotion("shocked")
                if not self.begin_speech("happy", turn):
                    return
                with self._speak_lock:
                    total = self.utter([msg], turn)
                if total:
                    self._emotion_timeline(split_sentences(msg), total, 0.0, turn)
                self.end_speech(turn)
            except Exception as exc:  # noqa: BLE001
                log.exception("[%s] interject error: %s", self.session_id, exc)
            finally:
                self.interjecting = False

        self.worker = threading.Thread(target=run, name="interject", daemon=True)
        self.worker.start()
        log.info("[%s] interject: %s", self.session_id, text[:120])
        return True

    def _resume_noise_turn(self, turn: int, reason: str) -> None:
        """STT devolveu ruído/sem fala. Se um barge-in cortou a resposta, retoma
        de onde parou; senão volta a ouvir."""
        if reason == "barge-in" and self._resume_speech(turn):
            return
        if self._cancelled(turn):
            return
        self._resume = None
        self.detector.reset()
        self.last_audio = 0.0
        self.listening = True

    def _resume_speech(self, turn: int) -> bool:
        """Retoma a resposta interrompida por um barge-in que era só ruído."""
        plan = self._resume
        if not plan or plan.get("key") != "answer":
            return False
        if time.time() - float(plan.get("ts", 0.0)) > 120.0:
            self._resume = None
            return False
        chunks = list(plan.get("chunks") or [])[int(plan.get("idx", 0)):]
        if not chunks or self._cancelled(turn):
            self._resume = None
            return False
        log.info("[%s] barge-in falso: retomando resposta (%d trecho(s) restantes)",
                 self.session_id, len(chunks))
        if not self.begin_speech("confident", turn):
            return False
        with self._speak_lock:
            self.utter(chunks, turn, resume_key="answer")
        self.end_speech(turn)
        return True

    def _gate_wake(self, text: str, turn: int) -> str:
        """Filtro de wake word quando o firmware está em modo server-wake
        (microfone sempre ativo, sem WakeNet no aparelho).

        Devolve o texto que deve seguir para o agente (pode ser vazio se só
        houve a chamada ou se a fala foi ignorada)."""
        now = time.time()
        woke, rest = split_wake_phrase(text)
        if woke:
            self._awake_until = now + self._wake_window
            if (len(re.findall(r"[a-zà-ú0-9]+", rest.lower())) >= 2
                    or social_reply(rest) is not None):
                log.info("[%s] wake word detectada -> comando: %r", self.session_id, rest)
                return rest
            ack = random.choice(getattr(self.bridge, "wake_acks", None) or i18n.wake_acks())
            log.info("[%s] wake word detectada (%r); respondendo %r", self.session_id, text, ack)
            self.send_json({"type": "stt", "session_id": self.session_id, "text": text})
            if not self.begin_speech("happy", turn):
                return ""
            with self._speak_lock:
                self.utter([ack], turn)
            self.end_speech(turn)
            return ""
        if now <= self._awake_until:
            self._awake_until = now + self._wake_window
            return text
        log.info("[%s] server-wake: fala sem 'Hermes' ignorada: %r", self.session_id, text)
        self._resume = None
        self.detector.reset()
        self.last_audio = 0.0
        self.listening = True
        return ""

    # -------------------- the actual voice turn --------------------
    def pipeline(self, pcm: bytes, turn: int, reason: str = "") -> None:
        bridge = self.bridge
        try:
            t0 = time.time()
            text = bridge.stt.transcribe_pcm(pcm)
            log.info("[%s] stt (%.2fs): %r", self.session_id, time.time() - t0, text)
            if self._cancelled(turn):
                return
            if is_noise_text(text) or (reason == "barge-in" and self._resume
                                        and _looks_like_echo(text, self._answer_text)):
                log.info("[%s] stt ignorado (ruído/sem fala): %r", self.session_id, text)
                self._resume_noise_turn(turn, reason)
                return
            if reason == "barge-in" and is_backchannel(text):
                log.info("[%s] backchannel ignorado (nao interrompe): %r", self.session_id, text)
                self._resume_noise_turn(turn, reason)
                return
            if self.server_wake:
                text = self._gate_wake(text, turn)
                if not text or self._cancelled(turn):
                    return
            new_lang = i18n.detect_language_request(text)
            if new_lang is not None:
                log.info("[%s] comando de idioma: %r -> %s", self.session_id, text, new_lang)
                self._resume = None
                self.send_json({"type": "stt", "session_id": self.session_id, "text": text})
                bridge.set_language(new_lang)
                if not self.begin_speech("happy", turn):
                    return
                reply = i18n.language_changed_reply()
                bridge.log_turn(self.session_id, text, reply, 0.0)
                self.turns += 1
                with self._speak_lock:
                    self.utter([reply], turn)
                self.end_speech(turn)
                return
            self._resume = None
            self.send_json({"type": "stt", "session_id": self.session_id, "text": text})
            reply = social_reply(text)
            if reply is not None:
                log.info("[%s] conversa social: %r -> %r", self.session_id, text, reply)
                if not self.begin_speech("happy", turn):
                    return
                bridge.log_turn(self.session_id, text, reply, 0.0)
                self.turns += 1
                with self._speak_lock:
                    self.utter([reply], turn)
                self.end_speech(turn)
                return
            if not self.begin_speech("thinking", turn):
                return

            if i18n.is_goodbye(text):
                reply = i18n.goodbye_reply()
                log.info("[%s] goodbye detectado: %r", self.session_id, text)
                bridge.log_turn(self.session_id, text, reply, 0.0)
                self.turns += 1
                with self._speak_lock:
                    self.utter([reply], turn)
                self.end_speech(turn)
                if self._cancelled(turn):
                    return
                time.sleep(0.4)
                # avisa o aparelho (server-wake) que é despedida de verdade:
                # ele desliga o microfone até o próximo toque
                self.send_json({"type": "goodbye"})
                time.sleep(0.3)
                self._closed.set()
                try:
                    self.ws.close()
                except Exception:  # noqa: BLE001
                    pass
                log.info("[%s] sessão encerrada a pedido do usuário", self.session_id)
                return

            answer_ready = threading.Event()
            intent = classify_intent(text)

            def filler() -> None:
                if self._cancelled(turn):
                    return
                # só para tarefa/pergunta e só quando o agente demora de fato
                if answer_ready.wait(random.uniform(1.2, 1.8)) or self._cancelled(turn):
                    return
                phrase = pick_filler(intent, bridge.last_filler)
                bridge.last_filler = phrase
                log.info("[%s] filler [%s]: %s", self.session_id, intent, phrase)
                with self._speak_lock:
                    if not answer_ready.is_set() and not self._cancelled(turn):
                        self.utter([phrase], turn)

            threading.Thread(target=filler, name="filler", daemon=True).start()
            answer_text, elapsed = bridge.agent.ask(text)
            answer_ready.set()
            if self._cancelled(turn):
                log.info("[%s] turno cancelado durante o agente", self.session_id)
                return
            log.info("[%s] agent (%.2fs): %s", self.session_id, elapsed, answer_text[:220])
            self._answer_text = answer_text
            bridge.log_turn(self.session_id, text, answer_text, elapsed)
            self.turns += 1
            if not answer_text:
                with self._speak_lock:
                    self.utter([i18n.no_answer()], turn)
                self.end_speech(turn)
                return
            answer_emotion = pick_emotion(answer_text)
            if answer_emotion in ("neutral", "thinking"):
                answer_emotion = "happy"
            self.send_emotion(answer_emotion)
            queued_before = self.out_q.qsize() * 0.06
            with self._speak_lock:
                if getattr(bridge.tts, "name", "") == "xtts":
                    total_s = self.utter(xtts_chunks(answer_text), turn, resume_key="answer")
                else:
                    total_s = self.utter(split_sentences(answer_text), turn, resume_key="answer")
            sentences = split_sentences(answer_text)
            if total_s and len(sentences) > 1 and not self._cancelled(turn):
                threading.Thread(target=self._emotion_timeline,
                                 args=(sentences, total_s, queued_before, turn),
                                 daemon=True).start()
            self.end_speech(turn)
        except Exception as exc:  # noqa: BLE001
            log.exception("[%s] pipeline error: %s", self.session_id, exc)
            try:
                if not self._cancelled(turn):
                    self.utter(["Deu erro aqui no servidor."], turn)
                    self.end_speech(turn)
            except Exception:  # noqa: BLE001
                pass

    # -------------------- speech output --------------------
    def begin_speech(self, emotion: str = "neutral", turn: int | None = None) -> bool:
        if turn is not None and self._cancelled(turn):
            return False
        self.barge_detector.reset()
        self.barge_capturing = False
        self._speaking_audio = True
        self.send_emotion(emotion)
        self.send_json({"type": "tts", "state": "start"})
        log.info("[%s] tts start [%s]", self.session_id, emotion)
        time.sleep(0.2)
        return True if turn is None else not self._cancelled(turn)

    def utter(self, sentences: list[str], turn: int | None = None,
              resume_key: str | None = None) -> float:
        """Send sentence text + audio inside an open tts session. Returns audio seconds."""
        total_s = 0.0
        for idx, sentence in enumerate(sentences):
            if turn is not None and self._cancelled(turn):
                break
            if resume_key:
                self._resume = {"key": resume_key, "chunks": list(sentences),
                                "idx": idx, "ts": time.time()}
            t_syn = time.time()
            if sentence in self.bridge.filler_cache:
                pcm, tts_sr = self.bridge.filler_cache[sentence]
            else:
                pcm = self.bridge.tts.synth(normalize_for_speech(sentence))
                tts_sr = self.bridge.tts.sample_rate
            if not pcm:
                continue
            if turn is not None and self._cancelled(turn):
                return total_s
            log.debug("[%s] tts chunk synth %.2fs audio %.2fs", self.session_id,
                      time.time() - t_syn, len(pcm) / (2 * tts_sr))
            sentence_emotion = pick_emotion(sentence)
            if sentence_emotion != "neutral":
                self.send_emotion(sentence_emotion)
            self.send_json({"type": "tts", "state": "sentence_start", "text": sentence})
            pcm24 = resample(pcm, tts_sr, 24000)
            # cauda de silêncio: o XTTS termina a frase "na carne" e o corte
            # seco + borda de quadro comia o fim da última palavra
            tail_s = float(self.bridge.cfg.get("tts_tail_silence_s", 0.16))
            if tail_s > 0:
                pcm24 = pcm24 + b"\x00\x00" * int(24000 * tail_s)
            total_s += len(pcm24) / 48000.0
            if idx > 0:
                base_gap = float(self.bridge.cfg.get("sentence_gap", SENTENCE_GAP_S))
                gap = max(0.10, base_gap + random.uniform(-0.03, 0.03))
                pcm24 = b"\x00\x00" * int(24000 * gap) + pcm24
            frame_bytes = 1440 * 2
            for off in range(0, len(pcm24), frame_bytes):
                if turn is not None and self._cancelled(turn):
                    return total_s
                chunk = pcm24[off : off + frame_bytes]
                if len(chunk) < frame_bytes:
                    # completa o último quadro com silêncio (antes era descartado)
                    chunk = chunk + b"\x00\x00" * ((frame_bytes - len(chunk)) // 2)
                try:
                    frame = self.encoder.encode(chunk)
                except Exception:  # noqa: BLE001
                    return total_s
                if turn is not None and self._cancelled(turn):
                    return total_s
                try:
                    self.out_q.put(frame, timeout=2.0)
                except queue.Full:
                    log.warning("playback queue full, dropping frame")
        if resume_key and (turn is None or not self._cancelled(turn)):
            self._resume = None
        return total_s

    def _emotion_timeline(self, sentences: list[str], total_s: float, start_delay: float,
                          turn: int | None = None) -> None:
        """Muda a expressão dos olhos no ritmo das frases durante o áudio."""
        if start_delay > 0:
            time.sleep(start_delay)
        t0 = time.monotonic()
        total_chars = max(1, sum(len(s) for s in sentences))
        acc = 0
        for i, sentence in enumerate(sentences):
            if i > 0:
                acc += len(sentences[i - 1])
                target = total_s * acc / total_chars
                wait = target - (time.monotonic() - t0)
                if wait > 0:
                    time.sleep(wait)
            if self._closed.is_set() or (turn is not None and self._cancelled(turn)):
                return
            emo = pick_emotion(sentence)
            if emo in ("neutral", "thinking"):
                emo = "confident" if i % 2 else "happy"
            self.send_emotion(emo)

    def end_speech(self, turn: int | None = None) -> None:
        if turn is not None and self._cancelled(turn):
            return
        deadline = time.time() + 120
        while (not self.out_q.empty() and not self._closed.is_set()
               and time.time() < deadline
               and (turn is None or not self._cancelled(turn))):
            time.sleep(0.02)
        if turn is not None and self._cancelled(turn):
            return
        mono_deadline = time.monotonic() + 2.0
        while (not self._closed.is_set() and time.monotonic() - self._last_send < 0.08
               and time.monotonic() < mono_deadline):
            time.sleep(0.01)
        for _ in range(10):
            if turn is not None and self._cancelled(turn):
                return
            time.sleep(0.03)
        if turn is not None and self._cancelled(turn):
            return
        self.send_json({"type": "tts", "state": "stop"})
        self._speaking_audio = False
        if self.server_wake and self._awake_until > 0:
            # conversa continua sem repetir a wake word por mais um tempo
            self._awake_until = time.time() + self._wake_window
        log.info("[%s] tts stop", self.session_id)
        if self.realtime and not self._closed.is_set():
            self.detector.reset()
            self.barge_detector.reset()
            self.barge_capturing = False
            self.last_audio = 0.0
            self.listening = True
            log.debug("[%s] voltou a ouvir (realtime)", self.session_id)


# ----------------------------------------------------------------------
# HTTP + WebSocket server
# ----------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    bridge: "Bridge" = None  # type: ignore[assignment]

    def log_message(self, fmt: str, *args) -> None:  # noqa: D102
        log.debug("http: " + fmt, *args)

    # ---------- OTA ----------
    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if path.rstrip("/").endswith("/ota/activate"):
            self._json({"ok": True, "activation": {"message": ""}})
            return
        if path.rstrip("/").endswith("/ota"):
            try:
                info = json.loads(body.decode("utf-8", "replace") or "{}")
            except json.JSONDecodeError:
                info = {}
            version = (info.get("application") or {}).get("version", "?")
            log.info("OTA check from %s (fw %s)", self.client_address[0], version)
            self._json(self.bridge.ota_response(self.headers.get("Host")))
            return
        if path.rstrip("/").endswith("/say") or path.rstrip("/").endswith("/interject"):
            raw = body.decode("utf-8", "replace").strip()
            text = ""
            try:
                data = json.loads(raw) if raw else {}
                if isinstance(data, dict):
                    text = str(data.get("text") or "")
                elif isinstance(data, str):
                    text = data
            except json.JSONDecodeError:
                text = raw
            text = text.strip()
            if not text:
                self._json({"ok": False, "error": "texto vazio"}, status=400)
                return
            ok = self.bridge.interject(text)
            self._json({"ok": ok, "error": "" if ok else "nenhuma sessão ativa"})
            return
        self._json({"ok": False, "error": "unknown endpoint"}, status=404)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if self.headers.get("Upgrade", "").lower() == "websocket":
            self._websocket()
            return
        if path.startswith("/xiaozhi/ota"):
            self._json({"ok": True, "service": "hermes-espvocat-bridge"})
            return
        if path == "/device/status":
            self._json(self.bridge.device_status())
            return
        self._status_page()

    # ---------- plumbing ----------
    def _json(self, payload: dict, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _status_page(self) -> None:
        st = self.bridge.status()
        html = f"""<!doctype html><meta charset=utf-8>
<title>Hermes ESPVOCAT bridge</title>
<style>body{{font-family:system-ui;background:#111;color:#eee;padding:2rem}}
code{{background:#222;padding:.15rem .4rem;border-radius:4px}}</style>
<h2>Hermes &lt;-&gt; ESPVOCAT</h2>
<p>OTA: <code>{st['ota_url']}</code><br>WebSocket: <code>{st['ws_url']}</code></p>
<p>STT: {st['stt']}<br>TTS: {st['tts']}<br>Agent session: {st['session']}</p>
<p>Sessões ativas: {st['sessions']} &middot; turnos: {st['turns']}</p>
<h3>Últimos turnos</h3><pre>{json.dumps(st['last_turns'], ensure_ascii=False, indent=1)}</pre>"""
        data = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _websocket(self) -> None:
        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            self.send_error(400, "missing Sec-WebSocket-Key")
            return
        accept = wslib.accept_key(key)
        self.wfile.write(
            (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode()
        )
        self.wfile.flush()
        conn = self.connection
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(None)
        self.close_connection = True
        session = Session(conn, self.bridge)
        with self.bridge.session_lock:
            self.bridge.active += 1
            self.bridge.sessions.append(session)
        try:
            session.run()
        finally:
            with self.bridge.session_lock:
                self.bridge.active -= 1
                if session in self.bridge.sessions:
                    self.bridge.sessions.remove(session)


class _MCP:
    """Tiny MCP stub: answers initialize/tools/list so the device is happy."""

    def handle(self, session: Session, payload: dict) -> None:
        method = payload.get("method")
        rid = payload.get("id")
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hermes-bridge", "version": "1.0.0"},
            }
            session.send_json({"type": "mcp", "payload": {"jsonrpc": "2.0", "id": rid, "result": result}})
        elif method == "tools/list":
            session.send_json({"type": "mcp", "payload": {"jsonrpc": "2.0", "id": rid, "result": {"tools": []}}})
        elif rid is not None:
            session.send_json({"type": "mcp", "payload": {"jsonrpc": "2.0", "id": rid, "result": {}}})


class Bridge:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.stt = cfg.get("_stt") or WhisperSTT(
            Path(cfg["whisper_bin_dir"]), Path(cfg["whisper_model"]),
            language=cfg.get("stt_language", "pt"), port=cfg.get("whisper_port", 8123),
            threads=cfg.get("whisper_threads", 4),
        )
        self.tts = build_tts(cfg)
        self.agent = HermesAgent(
            session=cfg.get("agent_session", "hermes_espvocat"),
            binary=cfg.get("hermes_bin", "hermes"),
            model=cfg.get("agent_model") or None,
            timeout=cfg.get("agent_timeout", 180.0),
        )
        self.mcp = _MCP()
        self.last_filler = ""
        self.filler_cache: dict[str, tuple[bytes, int]] = {}
        self.fillers = tuple(i18n.fillers_all())
        self.wake_acks = list(i18n.wake_acks())
        self.social_replies = i18n.pack()["social"]
        self._prewarm_cache()
        self.session_lock = threading.Lock()
        self.sessions: list[Session] = []
        self.active = 0
        self.total_turns = 0
        self.last_turns: list[dict] = []
        self.log_path = Path(cfg.get("turn_log", "data/turns.jsonl"))
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def _prewarm_cache(self) -> int:
        """Pré-sintetiza as frases curtas do idioma atual (fillers, social, etc.)."""
        added = 0
        try:
            for phrase in i18n.prewarm_phrases():
                if phrase in self.filler_cache:
                    continue
                pcm = self.tts.synth(normalize_for_speech(phrase))
                if pcm:
                    self.filler_cache[phrase] = (pcm, self.tts.sample_rate)
                    added += 1
            log.info("cache de frases (%s): %d (%d novas)",
                     i18n.get_language(), len(self.filler_cache), added)
        except Exception as exc:  # noqa: BLE001
            log.warning("prewarm cache falhou: %s", exc)
        return added

    def set_language(self, code: str | None, persist: bool = True) -> bool:
        canonical = i18n.normalize(code)
        if not canonical:
            return False
        if canonical == i18n.get_language():
            return False
        old = i18n.get_language()
        i18n.set_language(canonical, persist=persist)
        log.info("idioma da interação: %s -> %s", old, canonical)
        self.fillers = tuple(i18n.fillers_all())
        self.wake_acks = list(i18n.wake_acks())
        self.social_replies = i18n.pack()["social"]
        try:
            fn = getattr(self.stt, "set_language", None)
            if fn is not None:
                fn(i18n.whisper_lang())
        except Exception as exc:  # noqa: BLE001
            log.warning("troca de idioma do STT falhou: %s", exc)
        threading.Thread(target=self._prewarm_cache, name="i18n-prewarm", daemon=True).start()
        with self.session_lock:
            sessions = list(self.sessions)
        for sess in sessions:
            try:
                sess.send_json({"type": "language", "code": canonical})
            except Exception:  # noqa: BLE001
                pass
        return True

    # ---------- info ----------
    def interject(self, text: str) -> bool:
        with self.session_lock:
            sess = self.sessions[-1] if self.sessions else None
        if sess is None:
            return False
        return sess.interject(text)

    def ota_response(self, host: str | None = None) -> dict:
        url = self.cfg["ws_url"]
        # O aparelho chegou até nós por um endereço que funciona: se o Host do
        # pedido não for loopback, respondemos com ele (imune a IP detectado
        # errado no boot ou a mudança de IP do PC).
        if host:
            h = host.strip()
            if h.startswith("["):
                h = h.split("]")[0] + "]"
            else:
                h = h.split(":")[0]
            if h and not h.startswith(("127.", "localhost", "::1")):
                url = f"ws://{host.strip()}/xiaozhi/v1/"
        return {
            "websocket": {
                "url": url,
                "token": self.cfg.get("token", ""),
                "version": 1,
            },
            "server_time": {
                "timestamp": int(time.time() * 1000),
                "timezone_offset": self.cfg.get("timezone_offset", -180),
            },
        }

    def device_status(self, timeout: float = 5.0) -> dict:
        """Pergunta ao aparelho conectado o status (bateria, volume, tela) via MCP."""
        with self.session_lock:
            sess = self.sessions[-1] if self.sessions else None
        if sess is None:
            return {"ok": False, "error": "nenhuma sessão ativa"}
        resp = sess.mcp_call("self.get_device_status", {}, timeout=timeout)
        if resp is None:
            return {"ok": False, "error": "aparelho não respondeu"}
        return {"ok": True, "response": resp}

    def log_turn(self, session: str, question: str, answer: str, elapsed: float) -> None:
        with self.session_lock:
            self.total_turns += 1
            entry = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "session": session,
                "q": question,
                "a": answer,
                "agent_s": round(elapsed, 2),
            }
            self.last_turns = (self.last_turns + [entry])[-8:]
        try:
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def status(self) -> dict:
        return {
            "ota_url": self.cfg["ota_url"],
            "ws_url": self.cfg["ws_url"],
            "stt": f"whisper.cpp ({Path(self.cfg['whisper_model']).name})",
            "tts": getattr(self.tts, "name", "?"),
            "language": i18n.get_language(),
            "session": self.agent.session,
            "sessions": self.active,
            "turns": self.total_turns,
            "last_turns": self.last_turns,
        }


def serve(cfg: dict) -> None:
    bridge = Bridge(cfg)
    Handler.bridge = bridge
    logging.info("OTA endpoint: %s", cfg["ota_url"])
    logging.info("WebSocket   : %s", cfg["ws_url"])
    logging.info("TTS backend : %s", getattr(bridge.tts, "name", "?"))
    server = ThreadingHTTPServer((cfg.get("host", "0.0.0.0"), cfg["port"]), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    finally:
        server.server_close()
