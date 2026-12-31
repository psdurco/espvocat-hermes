# ESPVOCAT Hermes — Operations Guide

## 1. What runs where

| Component | Host | Started by |
|---|---|---|
| `hermes_bridge` (OTA + WebSocket + pipeline) | PC | `./run_bridge.sh` / systemd user service |
| `whisper-server` (STT, whisper.cpp) | PC | bridge on startup (port 8123) |
| `tools/xtts_server.py` (XTTS-v2 TTS) | PC | bridge on startup (port 8124) |
| `hermes chat --continue <session>` | PC | bridge per voice turn |
| Firmware + display overlays | ESP-VoCat | device boot |

Audio protocol: device → bridge Opus 16 kHz mono 60 ms frames; bridge → device
Opus 24 kHz mono 60 ms frames. The device reports `features.server_wake`, so the
microphone streams continuously and the bridge does wake-word detection with
Whisper ("Oi Hermes" / "Hi Hermes" / "Hola Hermes" / "你好 Hermes").

## 2. Configuration keys (`config.local.json`)

| Key | Meaning |
|---|---|
| `host` / `port` | HTTP+WebSocket listen address (default `0.0.0.0:8003`) |
| `token` | optional shared secret checked on OTA/WS handshake |
| `whisper_*` | whisper.cpp binaries, model path, port (8123), threads |
| `tts_engine` | `xtts` (default), `kokoro`, `piper`, `edge` |
| `xtts_*` | XTTS server URL (8124), reference wav, pitch/speed/temperature |
| `kokoro_*`, `piper_*`, `edge_*` | fallback TTS configuration |
| `agent_session` | Hermes persistent session name |
| `agent_timeout` | seconds before giving up on a turn |
| `sentence_gap`, `tts_tail_silence_s` | natural pacing between chunks |
| `wake_followup_s` | seconds a conversation stays open without the wake word |

Runtime state (language, etc.) is stored in `data/settings.json`. Language
codes: `pt-BR` (default), `en-US`, `es-ES`, `zh-CN`.

## 3. Service control

```bash
systemctl --user status espvocat-bridge
systemctl --user restart espvocat-bridge
journalctl --user -u espvocat-bridge -f        # or: tail -f data/bridge.log
curl -s http://127.0.0.1:8003/ | sed -n '1,40p'
```

## 4. Device gestures (firmware)

| Gesture | Action |
|---|---|
| Say "Oi Hermes" / tap screen | Start talking (opens a 45 s conversation window) |
| Single tap while speaking | Interrupt answer (stops audio, opens mic) |
| Single tap while listening/idle | Hang up (microphone off until next tap) |
| Double-tap (screen awake) | Open the full-screen menu |
| Double-tap inside menu | Back (same as the Back icon) |
| Drag the bottom bar | Volume 0–100% in 5% steps |
| Menu → gear → Wi-Fi | Start setup AP + show join QR (`Xiaozhi-XXXX`, portal `192.168.4.1`) |
| Back icon / double-tap on QR screen | Leave AP mode |
| Menu → gear → globe → flag | Select language (PT/EN/ES/ZH) |
| Menu → sun | Brightness cycle 20/40/60/80/100% |
| Menu → battery / wifi / chip | Toast: battery & volume, network (SSID/IP/RSSI), firmware version |
| Say "tchau"/"goodbye"/"adiós"/"再见" | End session; microphone stays off until next tap |

## 5. Voice pipeline behaviour

1. **VAD** — energy gate + voice classifier (pitch periodicity, speech band
   energy, spectral flatness, ZCR). Keyboard clicks, thumps and fans are ignored.
2. **Wake gate** — in `server_wake` mode speech without the wake word is
   ignored unless a conversation window is open (tap or 45 s window).
3. **Barge-in** — while the bridge is speaking, a candidate utterance is
   buffered *before* playback is stopped; playback only stops once ~480 ms of
   voiced speech is confirmed. The pre-roll is kept, so the start of the
   interrupting phrase is not lost. While the volume bar is being dragged the
   firmware sends `{"type":"barge","enabled":false}` so the mic cannot
   interrupt.
4. **Social fast-path** — thanks/greetings/ok/sorry/compliments are answered
   from a pre-synthesized cache (~0.2 s) without calling the agent.
5. **Fillers** — only for questions/commands and only when the agent takes
   longer than 1.2–1.8 s; phrasing depends on intent.
6. **Recovery** — if a confirmed barge-in turns out to be noise, an echo of the
   assistant itself, or a short backchannel ("uhum", "ok"), the interrupted
   answer resumes from the current sentence.
7. **Language** — every spoken/transcribed/regex layer is per-language (see
   `hermes_bridge/i18n.py`); switching restarts `whisper-server` with the new
   `-l` language and pre-synthesizes the new phrases in the background.

## 6. Protocol summary (device ↔ bridge)

- Device `hello` carries `features.server_wake: true` (microphone always on)
  and `audio_params` (opus 16 kHz, 60 ms).
- Control messages from device: `listen` (`start` realtime / `detect` "toque" /
  `stop`), `abort`, `barge {enabled}`, `language {code}`, `mcp`.
- Bridge → device: `tts {start|sentence_start|stop}`, `stt {text}`,
  `llm {emotion}`, `language {code}`, `goodbye`, plus raw Opus binary frames.
- `POST /xiaozhi/ota/` returns `websocket.url` built from the request `Host`
  header, so changing the PC's DHCP address does not require reflashing as
  long as the device reaches the PC's OTA URL.
