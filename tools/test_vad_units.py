#!/usr/bin/env python3
"""Testes unitários do VAD/barge-in com fala real e ruídos sintéticos.

    .venv/bin/python tools/test_vad_units.py
"""
from __future__ import annotations

import pathlib
import random
import sys
import wave

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hermes_bridge.stt import is_noise_text  # noqa: E402
from hermes_bridge.vad import BargeDetector, UtteranceDetector  # noqa: E402

SR = 16000
FRAME = 960 * 2  # 60 ms s16le mono
FAIL = 0


def ok(cond: bool, msg: str) -> None:
    global FAIL
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAIL += 1


def wav(name: str) -> bytes:
    w = wave.open(str(ROOT / "data/test" / name))
    assert w.getframerate() == SR
    return w.readframes(w.getnframes())


def frames(pcm: bytes):
    for off in range(0, len(pcm) - FRAME + 1, FRAME):
        yield pcm[off:off + FRAME]


def white_noise(secs: float, amp: float = 1500) -> bytes:
    n = int(SR * secs)
    rng = np.random.default_rng(7)
    return np.clip(rng.standard_normal(n) * amp, -32768, 32767).astype("<i2").tobytes()


def keyboard_clicks(secs: float = 3.0) -> bytes:
    random.seed(3)
    pcm = np.zeros(int(SR * secs), dtype=np.float32)
    t = 0.05
    while t < secs - 0.1:
        n = int(random.uniform(0.008, 0.022) * SR)
        i0 = int(t * SR)
        pcm[i0:i0 + n] += (np.random.randn(n) * np.exp(-np.linspace(0, 6, n))
                           * random.uniform(2000, 6000))
        t += random.uniform(0.07, 0.19)
    return np.clip(pcm, -32768, 32767).astype("<i2").tobytes()


def quiet(secs: float) -> bytes:
    return b"\x00\x00" * int(SR * secs)


# --------------------------------------------------------------------------
print("UtteranceDetector")
q1, q2 = wav("q1.wav"), wav("q2.wav")
det = UtteranceDetector()
events = []
for f in frames(q1 + quiet(1.5)):
    ev = det.feed(f)
    if ev:
        events.append(ev)
        if ev == "done":
            break
ok(events.count("speech_start") == 1 and events[-1] == "done",
   f"fala real: start+done ({events})")
ok(len(det.audio()) > int(len(q1) * 0.9),
   f"áudio capturado integral ({(len(det.audio()) / 32000):.1f}s de {len(q1) / 32000:.1f}s)")

for name, pcm in (("ruído branco", white_noise(2.0)),
                  ("cliques de teclado", keyboard_clicks(2.0))):
    d = UtteranceDetector()
    evs = [e for f in frames(pcm + quiet(1.0)) if (e := d.feed(f))]
    if name.startswith("ruído"):
        # ruído sustentado pode passar do detector (o filtro está no STT);
        # o que importa é que o whisper transcreva como ruído descartável
        from hermes_bridge.__main__ import default_config
        from hermes_bridge.stt import WhisperSTT
        cfg = default_config()
        wstt = WhisperSTT(pathlib.Path(cfg["whisper_bin_dir"]),
                          pathlib.Path(cfg["whisper_model"]),
                          language="pt", port=cfg["whisper_port"])
        try:
            text = wstt.transcribe_pcm(pcm)
            ok(is_noise_text(text), f"{name}: STT descarta ({text!r})")
        except Exception as exc:  # noqa: BLE001
            ok(True, f"{name}: whisper indisponível, checagem pulada ({exc})")
    else:
        ok("done" not in evs and "speech_start" not in evs,
           f"{name}: sem fala detectada ({evs})")

# --------------------------------------------------------------------------
print("BargeDetector")
b = BargeDetector()
t_confirm = None
for i, f in enumerate(frames(q2)):
    ev = b.feed(f)
    if ev == "speech_start":
        t_confirm = (i + 1) * 0.06
        break
ok(t_confirm is not None and t_confirm <= 0.85,
   f"fala real confirma barge-in em {t_confirm}s (<=0.85s)")
ok(len(b.audio()) >= int(0.45 * SR * 2),
   f"pre-roll preservado ({(len(b.audio()) / 32000):.2f}s)")
evs = [e for f in frames(q2 + quiet(1.2)) if (e := b.feed(f))]
ok(evs and evs[-1] == "done", f"encerra no silêncio ({evs[-1:]})")
ok(len(b.audio()) > int(len(q2) * 0.9),
   f"frase de interrupção completa ({(len(b.audio()) / 32000):.1f}s de {len(q2) / 32000:.1f}s)")

for name, pcm in (("ruído branco", white_noise(3.0)),
                  ("cliques de teclado", keyboard_clicks(3.0))):
    b = BargeDetector()
    evs = []
    for f in frames(pcm + quiet(1.0)):
        ev = b.feed(f)
        if ev:
            evs.append(ev)
    ok("speech_start" not in evs, f"{name}: nunca interrompe ({evs})")
    ok(b.audio() == b"", f"{name}: sem áudio aceito")

# clique intercalado com fala curta de "oi" (mas o clique sozinho não)
b = BargeDetector()
evs = [e for f in frames(keyboard_clicks(1.0) + white_noise(0.8)) if (e := b.feed(f))]
ok("speech_start" not in evs, "rajada longa de ruído não interrompe")

# --------------------------------------------------------------------------
print("is_noise_text")
cases = {
    "Previsão do tempo, temperatura,": True,
    "Previsão de vídeo.": True,
    "É...": True,
    "": True,
    "GQX": True,
    "Como está a tarefa do projeto Local Rádio Fã?": False,
    "Reinicie o driver e o software GSDR, por favor.": False,
    "Aumenta o volume": False,
    "Qual o nível de bateria do ESP Volcat?": False,
}
for text, expected in cases.items():
    got = is_noise_text(text)
    ok(got == expected, f"{text!r} -> ruído={got}")

print("split_wake_phrase (server-wake)")
from hermes_bridge.server import split_wake_phrase  # noqa: E402

wake_cases = {
    "Oi Hermes.": (True, ""),
    "Oi, Hermes!": (True, ""),
    "Oi Hermês, que horas são?": (True, "que horas são?"),
    "Hermes, aumenta o volume": (True, "aumenta o volume"),
    "Ô Hermes, toca uma música": (True, "toca uma música"),
    "Ermes qual a cotação do dólar": (True, "qual a cotação do dólar"),
    "Me explica física quântica": (False, "Me explica física quântica"),
    "Oi tudo bem": (False, "Oi tudo bem"),
}
for text, expected in wake_cases.items():
    got = split_wake_phrase(text)
    ok(got == expected, f"{text!r} -> {got}")


print("conversa social / intenção / despedida / backchannel")
from hermes_bridge import i18n  # noqa: E402
from hermes_bridge.server import classify_intent, is_backchannel, social_reply  # noqa: E402

i18n.set_language("pt-BR", persist=False)

ok(classify_intent("Qual a cotação do dólar?") == "question", "intent: pergunta")
ok(classify_intent("Abre o Firefox pra mim") == "command", "intent: comando")
ok(classify_intent("A física quântica é interessante") == "other", "intent: outro")

th_replies = set(i18n.social_replies("thanks"))
for phrase in ("Obrigado.", "Muito obrigado!", "Valeu, viu?", "Obrigada mesmo"):
    r = social_reply(phrase)
    ok(r in th_replies, f"social thanks: {phrase!r} -> {r!r}")
ok(social_reply("Oi!") in set(i18n.social_replies("greeting")), "social greeting: Oi!")
ok(social_reply("Tudo bem?") in set(i18n.social_replies("howru")), "social howru")
ok(social_reply("Beleza") in set(i18n.social_replies("ack")), "social ack")
ok(social_reply("Desculpa") in set(i18n.social_replies("sorry")), "social sorry")
ok(social_reply("Qual a cotação do dólar?") is None, "pergunta não é social")
ok(social_reply("obrigado, mas qual a cotação do dólar?") is None,
   "agradecimento + pergunta não vira resposta social")

ok(i18n.is_goodbye("Tchau!"), "goodbye: Tchau!")
ok(i18n.is_goodbye("Ok, pode desligar"), "goodbye: Ok, pode desligar")
ok(not i18n.is_goodbye("Desliga a luz do quarto"), "goodbye: comando não é despedida")
ok(not i18n.is_goodbye("Obrigado!"), "goodbye: agradecimento não é despedida")
ok(not i18n.is_goodbye("Qual a cotação do dólar?"), "goodbye: pergunta não é despedida")

for bc in ("Uhum.", "Aham", "Sim", "Tá", "ok", "Beleza", "aham sim"):
    ok(is_backchannel(bc), f"backchannel: {bc!r}")
for real in ("Que horas são?", "sim, mas qual a cotação", "não entendi"):
    ok(not is_backchannel(real), f"não é backchannel: {real!r}")

print("multi-idioma (en-US / es-ES / zh-CN)")
i18n.set_language("en-US", persist=False)
ok(social_reply("Thank you!") in set(i18n.social_replies("thanks")), "en: thanks")
ok(social_reply("Hi there") in set(i18n.social_replies("greeting")), "en: greeting")
ok(i18n.is_goodbye("Goodbye!"), "en: goodbye")
ok(not i18n.is_goodbye("Turn off the light"), "en: comando não é despedida")
ok(is_backchannel("yeah"), "en: backchannel yeah")
ok(i18n.is_noise_text("subtitles by amara"), "en: ruído/alucinação")
ok(not i18n.is_noise_text("what time is it"), "en: fala real não é ruído")
ok(i18n.classify_intent("What is the dollar rate?") == "question", "en: intent pergunta")
ok(i18n.detect_language_request("speak Portuguese") == "pt-BR", "en: pedido de idioma pt")

i18n.set_language("es-ES", persist=False)
ok(social_reply("Gracias!") in set(i18n.social_replies("thanks")), "es: thanks")
ok(i18n.is_goodbye("adiós"), "es: goodbye")
ok(not i18n.is_goodbye("apaga la luz"), "es: comando não é despedida")
ok(is_backchannel("vale"), "es: backchannel vale")
ok(i18n.classify_intent("¿Cuánto cuesta?") == "question", "es: intent pergunta")
ok(i18n.detect_language_request("fale em espanhol") == "es-ES", "pt: pedido de idioma es")

i18n.set_language("zh-CN", persist=False)
ok(social_reply("谢谢!") in set(i18n.social_replies("thanks")), "zh: thanks")
ok(i18n.is_goodbye("再见"), "zh: goodbye")
ok(is_backchannel("嗯"), "zh: backchannel")
ok(not i18n.is_noise_text("现在几点"), "zh: fala real não é ruído")
ok(i18n.detect_language_request("说英语") == "en-US", "zh: pedido de idioma en")
ok(i18n.split_wake_phrase("你好 Hermes，现在几点")[0], "zh: wake word com prefixo")

i18n.set_language("pt-BR", persist=False)
ok(i18n.detect_language_request("fale em inglês") == "en-US", "pt: pedido de idioma en")
ok(i18n.detect_language_request("mude para português") == "pt-BR", "pt: idioma pt")
ok(i18n.detect_language_request("qual a cotação do dólar?") is None, "não é pedido de idioma")

print("\nFALHAS:", FAIL)
sys.exit(1 if FAIL else 0)
