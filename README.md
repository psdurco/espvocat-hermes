# ESPVOCAT Hermes Bridge

[![Stars](https://img.shields.io/github/stars/psdurco/espvocat-hermes?style=for-the-badge&logo=github&label=Stars&color=1f6feb)](https://github.com/psdurco/espvocat-hermes/stargazers)
[![Forks](https://img.shields.io/github/forks/psdurco/espvocat-hermes?style=for-the-badge&logo=git&label=Forks&color=2ea043)](https://github.com/psdurco/espvocat-hermes/forks)
[![Issues](https://img.shields.io/github/issues/psdurco/espvocat-hermes?style=for-the-badge&label=Issues&color=fb8c00)](https://github.com/psdurco/espvocat-hermes/issues)
[![Last commit](https://img.shields.io/github/last-commit/psdurco/espvocat-hermes?style=for-the-badge&logo=git&label=Last%20commit&color=007ec6)](https://github.com/psdurco/espvocat-hermes/commits/main)
[![License](https://img.shields.io/github/license/psdurco/espvocat-hermes?style=for-the-badge&label=License&color=brightgreen)](LICENSE)

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Hermes Agent](https://img.shields.io/badge/Agent-Hermes%20CLI-7c3aed?style=for-the-badge)](https://hermes-agent.nousresearch.com/docs)
[![Nous Research](https://img.shields.io/badge/Nous%20Research-Hermes-111827?style=for-the-badge)](https://nousresearch.com/)
[![STT](https://img.shields.io/badge/STT-whisper.cpp-ffb300?style=for-the-badge)](https://github.com/ggml-org/whisper.cpp)
[![XTTS-v2](https://img.shields.io/badge/TTS-XTTS--v2%20%C2%B7%20CUDA-76b900?style=for-the-badge&logo=nvidia&logoColor=white)](https://github.com/coqui-ai/TTS)
[![Kokoro](https://img.shields.io/badge/TTS-Kokoro%20%C2%B7%20Piper-ff6f61?style=for-the-badge)](https://huggingface.co/hexgrad/Kokoro-82M) [![Piper](https://img.shields.io/badge/TTS-Piper-3b82f6?style=for-the-badge)](https://github.com/rhasspy/piper)
![Opus](https://img.shields.io/badge/Audio-Opus%2016%2F24%20kHz-1f6feb?style=for-the-badge)
[![ESP-VoCat](https://img.shields.io/badge/Device-ESP--VoCat%20%C2%B7%20ESP32--S3-e7352c?style=for-the-badge&logo=espressif&logoColor=white)](https://www.espressif.com/)
![Local](https://img.shields.io/badge/100%25%20Local-No%20Cloud-2ea043?style=for-the-badge)
[![Linux](https://img.shields.io/badge/Server-Linux-FCC624?style=for-the-badge&logo=linux&logoColor=black)](https://www.kernel.org/)
![Made in Brazil](https://img.shields.io/badge/Made%20in-Brazil-009c3b?style=for-the-badge)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-ff69b4?style=for-the-badge)](https://github.com/psdurco/espvocat-hermes/pulls)

Turn an **ESP-VoCat** (ESP32-S3 voice kit with a round touch screen) into a local,
always-listening voice assistant powered by the [Hermes](https://hermes-agent.nousresearch.com/docs)
CLI agent running on your own PC/GPU — no cloud voice APIs, no API keys.

```
┌──────────────────────────────┐       Wi-Fi (LAN)        ┌───────────────────────────────────────────┐
│ ESP-VoCat (ESP32-S3)         │  Opus 16 kHz / 60 ms     │ espvocat-hermes bridge (this repo)        │
│  dual mic + AEC + speaker    │ ───────────────────────► │  1. Opus → PCM                            │
│  round 360×360 touch LCD     │                          │  2. whisper.cpp (GPU/CPU)  → text         │
│  menu, volume, battery ring  │ ◄─────────────────────── │  3. Hermes CLI agent (persistent session) │
└──────────────────────────────┘  Opus 24 kHz / 60 ms     │  4. XTTS-v2 / Kokoro / Piper (local TTS)  │
                                                           │  5. PCM → Opus                            │
                                                           └───────────────────────────────────────────┘
```

> Firmware for the device lives in the companion repository:
> **[psdurco/espvocat-firmware-hermes](https://github.com/psdurco/espvocat-firmware-hermes)**
> (source + prebuilt release binaries + flashing guide). Read both READMEs to
> reproduce the full setup.

![ESP-VoCat running the ESPVOCAT firmware](images/espvocat-hero.png)

## What the firmware adds on the device

The companion firmware is a fork of [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32)
for the ESP-VoCat board with these features (all drawn locally, no extra assets):

| Feature | Description |
|---|---|
| **Server-side wake word** | Say **"Oi Hermes"** / "Hi Hermes" / "Hola Hermes" / "你好 Hermes". The device keeps its microphone streaming to the bridge and Whisper does the wake-word detection — any language, no WakeNet model required. |
| **Battery ring** | Thin 8-segment ring hugging the round screen edge: green while discharging (segments disappear as charge drops, red at ≤25%), pulsing light-red while charging on USB, turquoise when full. |
| **Volume touch slider** | Always-visible bar below the eyes (where the cat's mouth would be): drag to set volume 0–100% in 5% steps, applied live to the ES8311 and persisted. |
| **Full-screen touch menu** | **Double-tap** the screen (while awake) to open. Icons: *Back*, *Settings* (gear), *Brightness* (cycles 20–100%), *Status* (battery/volume toast), *Network* (SSID/IP/RSSI toast), *Firmware* (version toast). Inside *Settings*: *Back*, *Wi-Fi* (AP provisioning with QR code), *Language* (flags: pt-BR, en-US, es-ES, zh-CN). Double-tap inside the menu = Back. |
| **Wi-Fi provisioning** | Settings → Wi-Fi starts an open AP (`Xiaozhi-XXXX`) and shows a scannable QR code to join it; the captive portal at `192.168.4.1` configures your home network. Tap the Back icon or double-tap to leave AP mode. |
| **Touch to talk / hang up** | Single tap toggles conversation (interrupt while speaking, hang up while listening — microphone off until next tap) and wakes the screen. |
| **Voice barge-in** | Talk over the answer to interrupt (device AEC + bridge voice-gated barge detector; keyboard noise, knocks and fans do not interrupt). Saying just "uhum/ok" backchannels without cutting the answer. |
| **Multilingual** | PT-BR (native) + English, Spanish, Chinese for everything spoken and written by the bridge; device UI toasts follow the same setting. |
| **Local screen** | Two animated eyes built from the stock Emote assets; the battery ring, volume bar and menu are rendered by the firmware itself. |

### Screens

| Idle (face, battery ring, volume bar) | Main menu |
|---|---|
| ![Idle screen](images/screen-idle.png) | ![Main menu](images/menu-main.png) |

| Settings (Back · Wi-Fi · Language) | Language selection (flags) |
|---|---|
| ![Settings menu](images/menu-settings.png) | ![Language menu](images/menu-languages.png) |

Other bridge capabilities: cached social replies ("obrigado" → "Por nada!"),
context-aware fillers that only fire for real questions/commands, optional
assistant interjections (`POST /say`), sound-aware barge-in resume if a false
interruption happened, and an OpenAI-Realtime-free local pipeline.

## Requirements

- Linux PC with Python 3.10+ (tested on Ubuntu 24.04), `git`, `cmake`, `curl`
- NVIDIA GPU with CUDA 12.x recommended (CPU works, slower) — tested on RTX 3080 10 GB
- [Hermes CLI](https://hermes-agent.nousresearch.com/docs) installed in `PATH`
- ~4 GB free disk for models/venvs (whisper large-v3-turbo ≈ 1.6 GB)
- ESP-VoCat flashed with the firmware from the
  [firmware repository](https://github.com/psdurco/espvocat-firmware-hermes)
  (prebuilt release or self-built)

## Quick start

```bash
git clone https://github.com/psdurco/espvocat-hermes
cd espvocat-hermes
./scripts/setup.sh --with-xtts     # venv, whisper.cpp, models, Piper/Kokoro, XTTS venv
cp config.example.json config.local.json   # optional tweaks (ports, paths)
./scripts/install-service.sh       # systemd --user autostart with linger
tail -f data/bridge.log            # watch it come up
```

`setup.sh` downloads every dependency from its official source:
[whisper.cpp](https://github.com/ggml-org/whisper.cpp),
[ggml-large-v3-turbo.bin](https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin),
[Piper](https://github.com/rhasspy/piper) + [piper-voices](https://huggingface.co/rhasspy/piper-voices),
[Kokoro-82M](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.1),
[coqui-tts](https://github.com/idiap/coqui-ai-TTS) (XTTS-v2, installed with `--with-xtts`).

## Using both repositories together

Full walk-through (≈10 minutes):

1. **Flash the device** — follow the firmware repo README. With a prebuilt
   release, `./flash.sh` downloads the binaries and flashes them over USB
   (preserving Wi-Fi settings). If you build from source, set `CONFIG_OTA_URL`
   to `http://<your-pc-ip>:8003/xiaozhi/ota/` before building (`idf.py menuconfig`
   → Xiaozhi Assistant → OTA URL, or edit `sdkconfig`). A prebuilt image can
   also be pointed at your PC without rebuilding: join the device's setup AP
   and set **Custom OTA URL** in the web portal to the same address.
2. **Start the bridge** (`./run_bridge.sh` or the systemd service). The log
   shows `OTA endpoint: http://<ip>:8003/xiaozhi/ota/` and
   `WebSocket: ws://<ip>:8003/xiaozhi/v1/`. The bridge answers the OTA request
   with the URL the device actually used to reach it, so DHCP changes are fine
   as long as the device's OTA URL points to the PC.
3. **Provision Wi-Fi on the device** — on first boot (or double-tap → gear →
   Wi-Fi) it opens `Xiaozhi-XXXX` and a QR code; scan it, open
   `http://192.168.4.1` and pick your 2.4 GHz network. The device reboots into
   idle, connects to the bridge and the ring/eyes come up.
4. **Talk** — say **"Oi Hermes"** (the wake word is the main way to talk) or
   tap the screen once. Follow-up questions work without repeating the wake
   word for 45 s. Say "tchau" (or "goodbye", "adiós", "再见" — depending on the
   language) to end the exchange; the device goes back to listening for the
   wake word by itself (no tap needed).
5. **Adjust** — drag the turquoise volume bar below the eyes; double-tap for the
   menu (brightness, status, network, firmware version, language, Wi-Fi setup).

```mermaid
sequenceDiagram
    participant Dev as ESP-VoCat (firmware repo)
    participant Br as espvocat-hermes bridge
    participant Agent as Hermes CLI
    participant TTS as XTTS / Kokoro / Piper
    Dev->>Br: hello (features.server_wake, language)
    Dev->>Br: Opus mic frames (always-on, AEC)
    Br->>Br: wake-word gate + VAD
    Br->>Agent: transcribed question
    Agent-->>Br: answer text
    Br->>TTS: normalize_for_speech(text, language)
    TTS-->>Br: PCM 24 kHz
    Br-->>Dev: Opus TTS stream (sentence_start / audio / stop)
```

## Configuration

- `config.local.json` — port/host, model paths, engine selection, agent
  session name. See `config.example.json` for the full list. No credentials
  are needed; keep the bridge on your LAN (the optional `token` is only a
  shared-secret string checked during OTA/WS handshake).
- `data/settings.json` — runtime settings such as the interaction language
  (`{"language": "pt-BR"}`; also `en-US`, `es-ES`, `zh-CN`). Changing the
  language from the device menu or by voice updates this file.
- The agent runs in a persistent Hermes session (default `espvocat`, override
  with `agent_session`).

### Language switching

- **On the device:** double-tap → gear → globe → pick a flag (PT-BR, EN-US,
  ES-ES, ZH-CN). Back (or double-tap) returns to Settings.
- **By voice:** "fale em inglês", "mude para espanhol", "speak Portuguese",
  "说中文"… The confirmation is spoken in the new language. After switching,
  give later voice commands in the new language (the Whisper server listens in
  that language); the on-screen menu is language-independent.
- Switching restarts `whisper-server` with the matching `-l` flag (~2 s) and
  pre-synthesizes the new short phrases in the background.

### HTTP endpoints (LAN)

| Endpoint | Purpose |
|---|---|
| `POST /xiaozhi/ota/` | OTA discovery: returns WebSocket URL + server time |
| `WS /xiaozhi/v1/` | Device protocol (Opus audio + JSON control) |
| `POST /say` or `/interject` | Make the device speak an announcement (`tools/say.py "message"`) |
| `GET /` | Status page (sessions, turns, recent Q/A, language) |
| `GET /device/status` | Battery/volume/status via device MCP |

## Utilities

- `tools/xtts_server.py` — local XTTS-v2 HTTP server (started automatically by the bridge).
- `tools/say.py "message"` — assistant interjection.
- `tools/serial_log.py` — capture the device serial console (for debugging).
- `tools/fake_device.py` — protocol client used by the integration tests.
- Tests: `tools/test_vad_units.py` (VAD/barge/i18n/social) and
  `tools/test_barge_gate.py` (end-to-end over WebSocket with a stub agent/TTS
  and the real Whisper server; 11 scenarios).

```bash
.venv/bin/python tools/test_vad_units.py
.venv/bin/python tools/test_barge_gate.py   # needs whisper-server on :8123
```

## The Hermes skill

`skills/espvocat/SKILL.md` ships with this repository and documents how a
Hermes agent should operate the project: install/update, service control,
logs, flashing, tests and language switching. Copy or symlink the folder into
`~/.hermes/skills/espvocat` to let Hermes load it automatically.

## Troubleshooting

See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md). Common checks:
`systemctl --user status espvocat-bridge`, `tail -f data/bridge.log`,
`curl http://127.0.0.1:8003/`, and verifying the device OTA URL points to your
PC's current LAN IP.

## Documentation

- [docs/USAGE.md](docs/USAGE.md) — configuration keys, operations, device gestures and protocol summary
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — pipeline internals, barge-in, VAD, i18n
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — diagnostics

## License and third-party notices

Our code is MIT (see [LICENSE](LICENSE)). Downloaded components keep their own
licenses: whisper.cpp (MIT) and Whisper models (MIT), Piper (MIT) and voices,
Kokoro-ONNX (Apache-2.0), coqui-tts (MPL-2.0 code) with **XTTS-v2 model weights
under the Coqui Public Model License (non-commercial)** — the weights are not
redistributed here, they are downloaded at runtime. The firmware repository
keeps the xiaozhi-esp32 and Espressif component licenses.
