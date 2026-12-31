#!/usr/bin/env python3
"""Teste de integração do barge-in: sobe a ponte real (Handler/Session) com
agente e TTS stub num porto aleatório, conecta um cliente que fala o protocolo
xiaozhi e verifica:

  1. resposta longa NÃO é cortada por barulho (cliques de teclado)
  2. fala de verdade interrompe na hora (barge-in confirmado por voz)
  3. barge-in que o STT classifica como ruído RETOMA a resposta de onde parou

    .venv/bin/python tools/test_barge_gate.py
"""
from __future__ import annotations

import io
import json
import logging
import math
import pathlib
import random
import shutil
import socket
import struct
import sys
import threading
import time
import wave
from http.server import ThreadingHTTPServer

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hermes_bridge import server as srv  # noqa: E402
from hermes_bridge.__main__ import default_config  # noqa: E402
from hermes_bridge.opus import OpusEncoder  # noqa: E402
from hermes_bridge.stt import WhisperSTT  # noqa: E402
from hermes_bridge.ws import OP_TEXT  # noqa: E402
from tools.fake_device import ws_connect  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(relativeCreated)7.0f %(levelname)s %(name)s %(message)s")

SR_IN = 16000
FRAME_IN = 960 * 2  # 60 ms s16le
ANSWER = ("Esta é a primeira frase de uma resposta bem comprida. "
          "A segunda frase continuou explicando o assunto com calma. "
          "A terceira frase traz ainda mais detalhes importantes. "
          "A quarta frase continua a explicação completa. "
          "E a quinta frase encerra a resposta inteira. ")


def wav(name: str) -> bytes:
    w = wave.open(str(ROOT / "data/test" / name))
    return w.readframes(w.getnframes())


def silence(secs: float) -> bytes:
    return b"\x00\x00" * int(SR_IN * secs)


def keyboard_clicks(secs: float) -> bytes:
    random.seed(11)
    pcm = np.zeros(int(SR_IN * secs), dtype=np.float32)
    t = 0.05
    while t < secs - 0.1:
        n = int(random.uniform(0.008, 0.022) * SR_IN)
        i0 = int(t * SR_IN)
        pcm[i0:i0 + n] += (np.random.randn(n) * np.exp(-np.linspace(0, 6, n))
                           * random.uniform(2500, 7000))
        t += random.uniform(0.07, 0.16)
    return np.clip(pcm, -32768, 32767).astype("<i2").tobytes()


class StubTTS:
    name = "stub"
    sample_rate = 24000

    def synth(self, text: str) -> bytes:
        dur = max(0.8, 0.05 * len(text))  # ~2 s por frase
        n = int(24000 * dur)
        t = np.arange(n) / 24000.0
        sig = (np.sin(2 * math.pi * 180 * t) * 0.6
               + np.sin(2 * math.pi * 360 * t) * 0.3
               + np.sin(2 * math.pi * 540 * t) * 0.1)
        env = 0.6 + 0.4 * np.sin(2 * math.pi * 3 * t)
        return (sig * env * 6000).astype("<i2").tobytes()


class StubAgent:
    session = "stub"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.answer = ANSWER

    def ask(self, text: str):
        self.calls.append(text)
        time.sleep(0.2)
        return self.answer, 0.2


class StubSTT:
    """STT real (whisper-server local) com opção de forçar ruído uma vez."""

    def __init__(self) -> None:
        cfg = default_config()
        self.real = WhisperSTT(pathlib.Path(cfg["whisper_bin_dir"]),
                               pathlib.Path(cfg["whisper_model"]),
                               language="pt", port=cfg["whisper_port"])
        self.junk_once = False
        self.echo_once: str | None = None

    def transcribe_pcm(self, pcm: bytes, sample_rate: int = 16000) -> str:
        if self.junk_once:
            self.junk_once = False
            return "Previsão do tempo, temperatura,"
        if self.echo_once:
            text, self.echo_once = self.echo_once, None
            return text
        return self.real.transcribe_pcm(pcm, sample_rate)


class StubBridge:
    def __init__(self) -> None:
        self.cfg = {"opus_bitrate": 24000, "sentence_gap": 0.12, "wake_followup_s": 4.0}
        self.stt = StubSTT()
        self.tts = StubTTS()
        self.agent = StubAgent()
        self.mcp = srv._MCP()
        self.fillers = ("Deixa eu ver rapidinho.",)
        self.last_filler = ""
        self.filler_cache: dict = {}
        self.session_lock = threading.Lock()
        self.sessions: list = []
        self.active = 0
        self.log_turn = lambda *a, **k: None

    def set_language(self, code, persist: bool = True) -> bool:
        from hermes_bridge import i18n
        canonical = i18n.normalize(code)
        if not canonical or canonical == i18n.get_language():
            return False
        i18n.set_language(canonical, persist=False)
        return True


def start_server(bridge: StubBridge):
    handler = type("TestHandler", (srv.Handler,), {"bridge": bridge})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


class Device:
    """Cliente que fala o protocolo xiaozhi como o ESPVOCAT (realtime)."""

    def __init__(self, port: int, server_wake: bool = False) -> None:
        self.conn = ws_connect("127.0.0.1", port, "/xiaozhi/v1/")
        self.conn.sock.settimeout(0.2)
        self.enc = OpusEncoder(SR_IN, 1, 24000)
        self.events: list[tuple[float, str, str]] = []
        self.audio_frames = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.t0 = time.monotonic()
        self.conn.send_text(json.dumps({
            "type": "hello", "version": 1, "transport": "websocket",
            "features": {"mcp": True, "mcp_20260728": True, "udp_probe": True,
                         "aec": False, "glyph_push": False, "server_wake": server_wake},
            "audio_params": {"format": "opus", "sample_rate": 16000,
                             "channels": 1, "frame_duration": 60}}))
        deadline = time.time() + 5
        while time.time() < deadline:
            item = self.conn.recv()
            if not item:
                continue
            op, pl = item
            if op == OP_TEXT and json.loads(pl).get("type") == "hello":
                break
        self.conn.send_text(json.dumps({"type": "listen", "state": "start",
                                        "mode": "realtime"}))
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self) -> None:
        while not self._stop.is_set():
            try:
                item = self.conn.recv()
            except socket.timeout:
                continue
            except OSError:
                break
            if not item:
                continue
            op, pl = item
            if op == OP_TEXT:
                try:
                    m = json.loads(pl)
                except json.JSONDecodeError:
                    continue
                kind = m.get("type", "?")
                if kind == "tts":
                    detail = m.get("state", "")
                    if detail == "sentence_start":
                        detail += "|" + (m.get("text") or "")[:30]
                elif kind == "stt":
                    detail = m.get("text", "")
                else:
                    detail = json.dumps(m.get("emotion") or m)[:40]
                with self._lock:
                    self.events.append((time.monotonic() - self.t0, kind, detail))
            else:
                with self._lock:
                    self.audio_frames += 1

    def snapshot(self):
        with self._lock:
            return list(self.events), self.audio_frames

    def stream(self, pcm: bytes, pace: float = 0.06) -> None:
        for off in range(0, len(pcm) - FRAME_IN + 1, FRAME_IN):
            self.conn.send_binary(self.enc.encode(pcm[off:off + FRAME_IN]))
            time.sleep(pace)

    def pump_until(self, predicate, timeout: float) -> bool:
        """Envia silêncio (microfone aberto) até predicate(snapshot) virar True."""
        sil = b"\x00\x00" * 960
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.conn.send_binary(self.enc.encode(sil))
            time.sleep(0.06)
            if predicate(*self.snapshot()):
                return True
        return False

    def close(self) -> None:
        self._stop.set()
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


def has_answer_done(events, n_sentences: int) -> bool:
    starts = [e for e in events if e[1] == "tts" and e[2] == "start"]
    sents = [e for e in events if e[1] == "tts" and e[2].startswith("sentence_start")]
    stops = [e for e in events if e[1] == "tts" and e[2] == "stop"]
    return len(sents) >= n_sentences and bool(stops) and len(starts) >= 1 and stops[-1][0] > sents[-1][0]


FAIL = 0


def check(cond: bool, msg: str) -> None:
    global FAIL
    print(("  ok   " if cond else "  FAIL ") + msg, flush=True)
    if not cond:
        FAIL += 1


def dump(events) -> None:
    for t, k, d in events:
        print(f"     {t:6.2f}s {k:5s} {d}")


def answer_sentences() -> int:
    return len(srv.split_sentences(ANSWER))


N_SENT = answer_sentences()


def test_noise_does_not_cut(port: int) -> None:
    print("TESTE 1: barulho de teclado durante resposta longa")
    dev = Device(port)
    dev.stream(wav("q1.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(
        lambda ev, _: any(e[1] == "tts" and e[2] == "start" for e in ev), 15)
    check(ok, "ponte começou a resposta")
    dev.stream(keyboard_clicks(2.0))
    dev.stream(silence(0.4))
    dev.stream(keyboard_clicks(2.0))
    dev.stream(silence(0.4))
    ok = dev.pump_until(lambda ev, _: has_answer_done(ev, N_SENT), 40)
    ev, _ = dev.snapshot()
    if not ok:
        dump(ev)
    check(ok, "resposta longa terminou inteira (todas as frases até o tts stop)")
    stops = [e for e in ev if e[1] == "tts" and e[2] == "stop"]
    starts = [e for e in ev if e[1] == "tts" and e[2] == "start"]
    exp_s = sum(max(0.8, 0.05 * len(x)) for x in srv.split_sentences(ANSWER))
    _, frames = dev.snapshot()
    check(frames * 0.06 >= exp_s - 0.15,
          f"audio integro (sem comer o fim): {frames * 0.06:.2f}s >= {exp_s:.2f}s")
    check(len(starts) == 1, f"nenhum tts start extra durante ruído (starts={len(starts)})")
    check(len(stops) >= 1, "tts stop só no final")
    stts = [e for e in ev if e[1] == "stt"]
    check(len(stts) == 1, f"nenhum turno extra transcrito (stt={len(stts)})")
    dev.close()


def test_real_barge(port: int) -> None:
    print("TESTE 2: interrupção por voz real")
    dev = Device(port)
    dev.stream(wav("q1.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(
        lambda ev, _: any(e[1] == "tts" and e[2].startswith("sentence_start") for e in ev), 15)
    check(ok, "primeira frase da resposta começou")
    t_barge = time.monotonic()
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ev, _ = dev.snapshot()
    stops = [e for e in ev if e[1] == "tts" and e[2] == "stop"]
    check(bool(stops), "reprodução interrompida (tts stop)")
    if stops:
        dt = stops[0][0] - (t_barge - dev.t0)
        check(0.3 <= dt <= 1.2, f"interrupção confirmada em {dt:.2f}s de fala")
    check(dev.pump_until(lambda ev, _: len([e for e in ev if e[1] == "stt"]) >= 2, 10),
          "segunda pergunta transcrita")
    ev, _ = dev.snapshot()
    stts = [e for e in ev if e[1] == "stt"]
    check(len(stts) >= 2 and stts[-1][2] != stts[0][2],
          f"transcrição da interrupção: {stts[-1][2]!r}")
    dev.close()


def test_false_barge_resumes(port: int, bridge: StubBridge, mode: str = "junk") -> None:
    print(f"TESTE 3: barge-in com STT ruidoso retoma a resposta (modo={mode})")
    dev = Device(port)
    dev.stream(wav("q1.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(
        lambda ev, _: any(e[1] == "tts" and e[2].startswith("sentence_start") for e in ev), 15)
    check(ok, "primeira frase da resposta começou")
    if mode == "junk":
        bridge.stt.junk_once = True  # o STT do barge vai devolver ruído
    else:
        bridge.stt.echo_once = srv.split_sentences(ANSWER)[0]  # eco do próprio assistente
    calls_before = len(bridge.agent.calls)
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    done = dev.pump_until(lambda ev, _: has_answer_done(ev, N_SENT), 45)
    ev, _ = dev.snapshot()
    if not done:
        dump(ev)
    sents = [e for e in ev if e[1] == "tts" and e[2].startswith("sentence_start")]
    starts = [e for e in ev if e[1] == "tts" and e[2] == "start"]
    check(len(starts) >= 2, f"resposta retomada num novo tts start (starts={len(starts)})")
    check(len(sents) >= N_SENT, f"todas as {N_SENT} frases foram faladas (sents={len(sents)})")
    check((sents[-1][2].split("|", 1)[-1] if sents else "") != "",
          "última frase = fim da resposta")
    check(len(bridge.agent.calls) == calls_before,
          "agente não foi chamado de novo (mesma resposta retomada)")
    dev.close()


def test_server_wake(port: int, bridge: StubBridge) -> None:
    print("TESTE 4: wake word no servidor ('Oi Hermes')")
    dev = Device(port, server_wake=True)
    base = len(bridge.agent.calls)
    # 1) fala qualquer, sem a wake word: ignorada
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    dev.pump_until(lambda ev, _: False, 2.5)  # só mantém o mic aberto
    ev, _ = dev.snapshot()
    starts = [e for e in ev if e[1] == "tts" and e[2] == "start"]
    check(not starts and len(bridge.agent.calls) == base,
          "fala sem 'Hermes' não abre turno")
    # 2) só a chamada: resposta curta (stub de STT devolve 'Oi Hermes.')
    bridge.stt.echo_once = "Oi Hermes."
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(lambda ev, _: any(e[1] == "tts" and e[2] == "stop" for e in ev), 8)
    ev, _ = dev.snapshot()
    sents = [e for e in ev if e[1] == "tts" and e[2].startswith("sentence_start")]
    check(ok and len(bridge.agent.calls) == base, "'Oi Hermes' sozinho responde curto sem chamar o agente")
    ack_txt = sents[-1][2].split("|", 1)[-1].lower() if sents else ""
    check(any(k in ack_txt for k in ("pode falar", "pois não", "tudo bem")),
          f"resposta de chamada: {ack_txt!r}")
    # 3) pergunta seguinte sem wake word (janela aberta)
    stops_before = len([e for e in ev if e[1] == "tts" and e[2] == "stop"])
    dev.stream(wav("q1.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(lambda ev, _: len(bridge.agent.calls) > base, 10)
    check(ok, "pergunta seguinte entra sem repetir a wake word")
    dev.pump_until(lambda ev, _: len([e for e in ev if e[1] == "tts" and e[2] == "stop"]) > stops_before + 1, 30)
    # 4) janela expira (4 s): volta a exigir a wake word
    dev.pump_until(lambda ev, _: False, 4.5)
    ev2, _ = dev.snapshot()
    n_calls = len(bridge.agent.calls)
    n_starts = len([e for e in ev2 if e[1] == "tts" and e[2] == "start"])
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    dev.pump_until(lambda ev, _: False, 2.5)
    ev3, _ = dev.snapshot()
    check(len(bridge.agent.calls) == n_calls and
          len([e for e in ev3 if e[1] == "tts" and e[2] == "start"]) == n_starts,
          "depois da janela, fala sem 'Hermes' é ignorada de novo")
    # 5) 'Oi Hermes, <comando>' no mesmo turno vai direto para o agente
    bridge.stt.echo_once = "Oi Hermes, qual a cotação do dólar?"
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(lambda ev, _: len(bridge.agent.calls) > n_calls, 10)
    check(ok and bridge.agent.calls[-1].lower().find("hermes") < 0,
          f"wake word removida do comando ({bridge.agent.calls[-1][:50]!r})")
    dev.close()


def test_server_wake_touch(port: int, bridge: StubBridge) -> None:
    print("TESTE 5: toque na tela abre a conversa (server-wake)")
    dev = Device(port, server_wake=True)
    base = len(bridge.agent.calls)
    dev.pump_until(lambda ev, _: False, 0.5)
    dev.conn.send_text(json.dumps({"type": "listen", "state": "detect", "text": "toque"}))
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(lambda ev, _: len(bridge.agent.calls) > base, 10)
    check(ok, "pergunta após toque na tela entra sem 'Hermes'")
    dev.close()


def test_touch_abort_during_speech(port: int, bridge: StubBridge) -> None:
    print("TESTE 6: toque durante a fala interrompe e volta a ouvir")
    dev = Device(port, server_wake=True)
    dev.conn.send_text(json.dumps({"type": "listen", "state": "detect", "text": "toque"}))
    dev.stream(wav("q1.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(
        lambda ev, _: any(e[1] == "tts" and e[2].startswith("sentence_start") for e in ev), 15)
    check(ok, "resposta começou")
    base = len(bridge.agent.calls)
    n_stops = len([e for e in dev.snapshot()[0] if e[1] == "tts" and e[2] == "stop"])
    dev.conn.send_text(json.dumps({"type": "abort"}))  # firmware: AbortSpeaking(None)
    ok = dev.pump_until(
        lambda ev, _: len([e for e in ev if e[1] == "tts" and e[2] == "stop"]) > n_stops, 5)
    check(ok, "tts stop enviado no abort por toque")
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(lambda ev, _: len(bridge.agent.calls) > base, 10)
    check(ok, "depois do toque, a fala seguinte é aceita sem 'Hermes'")
    dev.close()


def test_barge_suppressed_by_slider(port: int, bridge: StubBridge) -> None:
    print("TESTE 7: slider de volume suspende o barge-in durante a fala")
    bridge.cfg["wake_followup_s"] = 30.0  # resposta longa: janela folgada neste teste
    dev = Device(port, server_wake=True)
    dev.conn.send_text(json.dumps({"type": "listen", "state": "detect", "text": "toque"}))
    dev.stream(wav("q1.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(
        lambda ev, _: any(e[1] == "tts" and e[2].startswith("sentence_start") for e in ev), 15)
    check(ok, "resposta começou")
    dev.conn.send_text(json.dumps({"type": "barge", "enabled": False}))
    dev.stream(wav("q2.wav"))
    dev.stream(silence(0.5))
    ev, _ = dev.snapshot()
    starts = [e for e in ev if e[1] == "tts" and e[2] == "start"]
    check(len(starts) == 1, f"slider ativo: fala nao interrompe a resposta (starts={len(starts)})")
    dev.conn.send_text(json.dumps({"type": "barge", "enabled": True}))
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(lambda ev, _: len([e for e in ev if e[1] == "stt"]) >= 2, 10)
    check(ok, "barge-in reativado volta a interromper por voz")
    dev.close()


def test_social_fast_reply(port: int, bridge: StubBridge) -> None:
    print("TESTE 8: 'obrigado' responde em cache, sem agente e sem filler")
    dev = Device(port)
    base = len(bridge.agent.calls)
    bridge.stt.echo_once = "Obrigado!"
    t0 = time.monotonic()
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(lambda ev, _: any(e[1] == "tts" and e[2] == "stop" for e in ev), 8)
    ev, _ = dev.snapshot()
    sents = [e for e in ev if e[1] == "tts" and e[2].startswith("sentence_start")]
    txt = sents[0][2].split("|", 1)[-1].lower() if sents else ""
    check(ok and len(bridge.agent.calls) == base, "não chamou o agente")
    check(any(k in txt for k in ("por nada", "de nada", "disponha", "agradeço")),
          f"resposta social: {txt!r}")
    check(len(sents) == 1, f"sem filler (frases={len(sents)})")
    dev.close()


def test_backchannel_does_not_interrupt(port: int, bridge: StubBridge) -> None:
    print("TESTE 9: 'aham' durante a fala não interrompe (retoma)")
    dev = Device(port)
    dev.stream(wav("q1.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(
        lambda ev, _: any(e[1] == "tts" and e[2].startswith("sentence_start") for e in ev), 15)
    check(ok, "resposta começou")
    calls_before = len(bridge.agent.calls)
    bridge.stt.echo_once = "Aham."
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    done = False
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        ev, _ = dev.snapshot()
        starts = [e for e in ev if e[1] == "tts" and e[2] == "start"]
        sents = [e for e in ev if e[1] == "tts" and e[2].startswith("sentence_start")]
        stops = [e for e in ev if e[1] == "tts" and e[2] == "stop"]
        if len(starts) >= 2 and sents and stops and stops[-1][0] > sents[-1][0]:
            done = True
            break
        dev.pump_until(lambda ev, _: False, 0.4)
    ev, _ = dev.snapshot()
    check(done, "resposta retomada após backchannel")
    check(len(bridge.agent.calls) == calls_before, "agente não foi chamado de novo")
    dev.close()


def test_goodbye_desliga_mic(port: int, bridge: StubBridge) -> None:
    print("TESTE 10: 'tchau' fecha a sessao com mensagem goodbye")
    dev = Device(port)
    bridge.stt.echo_once = "Tchau!"
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(lambda ev, _: any(e[1] == "goodbye" for e in ev), 12)
    ev, _ = dev.snapshot()
    check(ok, "ponte enviou {type:goodbye} antes de fechar")
    check(any(e[1] == "tts" and e[2] == "stop" for e in ev), "resposta de despedida falada")
    dev.close()


def test_language_switch(port: int, bridge: StubBridge) -> None:
    print("TESTE 11: troca de idioma (mensagem do aparelho e comando de voz)")
    from hermes_bridge import i18n
    i18n.set_language("pt-BR", persist=False)
    dev = Device(port)
    dev.conn.send_text(json.dumps({"type": "language", "code": "en-US"}))
    time.sleep(0.3)
    check(i18n.get_language() == "en-US", "mensagem do aparelho trocou para en-US")
    base = len(bridge.agent.calls)
    bridge.stt.echo_once = "Thanks!"
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(
        lambda ev, _: any(e[1] == "tts" and e[2] == "stop" for e in ev), 8)
    ev, _ = dev.snapshot()
    sents = [e for e in ev if e[1] == "tts" and e[2].startswith("sentence_start")]
    txt = sents[-1][2].split("|", 1)[-1] if sents else ""
    check(ok and len(bridge.agent.calls) == base and txt in i18n.social_replies("thanks"),
          f"resposta social em ingles ({txt!r})")
    # comando de voz: volta para portugues
    bridge.stt.echo_once = "fale em portugues"
    dev.stream(wav("q2.wav"))
    dev.stream(silence(1.2))
    ok = dev.pump_until(
        lambda ev, _: len([e for e in ev if e[1] == "tts" and e[2].startswith("sentence_start")]) >= 2, 8)
    ev, _ = dev.snapshot()
    sents = [e for e in ev if e[1] == "tts" and e[2].startswith("sentence_start")]
    txt2 = sents[-1][2].split("|", 1)[-1] if sents else ""
    check(i18n.get_language() == "pt-BR", "comando de voz voltou para pt-BR")
    check(ok and "portugu" in txt2.lower(), f"confirmacao em portugues ({txt2!r})")
    dev.close()
    i18n.set_language("pt-BR", persist=False)


def main() -> int:
    if not shutil.which("true"):
        return 1
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", default_config()["whisper_port"])) != 0:
            print("whisper-server não está ouvindo na porta de STT; abortando")
            return 1
    bridge = StubBridge()
    httpd = start_server(bridge)
    port = httpd.server_address[1]
    try:
        test_noise_does_not_cut(port)
        test_real_barge(port)
        test_false_barge_resumes(port, bridge, "junk")
        test_false_barge_resumes(port, bridge, "echo")
        test_server_wake(port, bridge)
        test_server_wake_touch(port, bridge)
        test_touch_abort_during_speech(port, bridge)
        test_barge_suppressed_by_slider(port, bridge)
        test_social_fast_reply(port, bridge)
        test_backchannel_does_not_interrupt(port, bridge)
        test_goodbye_desliga_mic(port, bridge)
        test_language_switch(port, bridge)
    finally:
        httpd.shutdown()
    print("\nFALHAS:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
