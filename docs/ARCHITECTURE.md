# Architecture

```
Device (ESP32-S3)               hermes_bridge (Python)                        PC/GPU
┌──────────────────┐            ┌──────────────────────────────────────────┐
│ ES7210 mics+AEC  │  Opus 16k  │ Session thread (ws)                      │
│ ES8311 speaker   │ ─────────► │  ├─ decode → VAD/wake/barge detectors   │
│ ST77916 360×360  │            │  ├─ STT → whisper-server (whisper.cpp)  │
│ CST816S touch    │ ◄───────── │  ├─ HermesAgent → `hermes chat` CLI      │
│ clock/LEDs/batt  │  Opus 24k  │  ├─ social/filler/i18n layer             │
└──────────────────┘            │  ├─ TTS → xtts_server / Kokoro / Piper   │
                                 │  └─ playback queue (paced 60 ms frames) │
                                 └──────────────────────────────────────────┘
```

## Modules

- `server.py` — HTTP `Handler` (OTA, status page, `/say`, `/interject`) and
  `Session`: device protocol, per-session threads (send loop paced at 60 ms,
  idle watchdog, pipeline worker, filler/prewarm helpers), barge-in state
  machine, resume plan (`self._resume`), i18n integration, MCP calls.
- `vad.py` — `UtteranceDetector` (end-of-utterance) and `BargeDetector`
  (non-destructive voice-gated barge-in with pre-roll buffering). Frame
  features: RMS, pitch-range autocorrelation (80–400 Hz), speech-band energy
  ratio (250–3400 Hz), spectral flatness and ZCR.
- `i18n.py` — language packs (pt-BR native, en-US, es-ES, zh-CN): wake acks,
  fillers by intent, social replies, goodbye regex/reply, backchannel words,
  intent regexes, wake-word prefixes/regex, Whisper prompt, STT/TTS language
  codes, noise/hallucination filters, agent language instruction, and
  voice-command language-switch patterns. Language state persisted in
  `data/settings.json`.
- `stt.py` — `WhisperSTT` wrapper around persistent `whisper-server` (with
  `set_language()` restarting it) and `is_noise_text()` (prompt-hallucination
  filter; delegates to i18n).
- `tts.py` — `XttsTTS` (HTTP to `tools/xtts_server.py`), `KokoroTTS`,
  `PiperTTS`, `EdgeTTS`, `build_tts()` failover order. `tools/xtts_server.py`
  keeps XTTS-v2 in CUDA with cached conditioning latents.
- `agent.py` — runs `hermes chat -q <prompt> --oneshot --continue <session>
  --format stream-json`; appends the spoken-style prompt + language
  instruction; parses the result event.
- `ws.py`, `opus.py` — minimal WebSocket server-side framing and Opus
  encode/decode via `opuslib`/`oggopus`-free native bindings.
- `__main__.py` — config (defaults + `config.local.json`), LAN IP detection,
  XTTS server bootstrap, whisper server preload, `serve()`.

## Turn state machine (simplified)

```
listening ──utterance end──► pipeline (STT → gates → agent) ──► begin_speech
   ▲                              │                                   │
   │                              ├─ social/filler cache             │ utter() sentences
   │                              └─ language voice command          ▼
   └──────── end_speech (tts stop) ◄──────────── speaking ◄── barge confirm (abort)
```

Key invariants:
- Playback queue is short (24 frames ≈ 1.44 s) so the resume plan tracks what
  is actually being spoken and `abort` takes effect immediately.
- Each sentence chunk gets 0.16 s of trailing silence and a padded final Opus
  frame (no clipped last word).
- `data/settings.json` is the single source of truth for language; the device
  NVS mirrors it and both sides exchange `{"type":"language"}` messages
  (device → bridge on channel open, bridge → device on change).
- The device firmware draws its overlays (battery ring, volume bar, menus)
  inside the emote display flush callback; the bridge is unaware of them
  except for the `barge` pause message during volume drag.

## Tests

- `tools/test_vad_units.py` — detector/voice-classifier thresholds, wake phrase
  splitting, social/intent/goodbye/backchannel and per-language rules.
- `tools/test_barge_gate.py` — real `Handler`/`Session` over a socket with a
  stub agent/TTS and the real local Whisper server: 11 scenarios (noise during
  long answers, real barge-in timing, resume on junk/echo/backchannel,
  server-wake, touch, AP, volume-drag barge suppression, goodbye, language
  switch by message and by voice).
