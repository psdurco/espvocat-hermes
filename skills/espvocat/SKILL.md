---
name: espvocat
description: Use when operating the ESPVOCAT voice assistant (ESP-VoCat + Hermes bridge): install/update, service control, logs, flashing, tests, language.
---

# ESPVOCAT Hermes voice assistant

The project is two repositories used together:

- **Bridge (this repo):** local voice pipeline on the PC —
  `hermes_bridge` (OTA + WebSocket + STT/TTS/agent) plus `tools/` utilities.
- **Firmware:** [psdurco/espvocat-firmware-hermes](https://github.com/psdurco/espvocat-firmware-hermes)
  — xiaozhi-esp32 fork for ESP-VoCat with server-side wake word, battery ring,
  touch volume bar, full-screen menu, Wi-Fi QR provisioning and multilingual UI.

## Commands

```bash
# first-time setup (venv, whisper.cpp, models, Piper/Kokoro; add --with-xtts)
./scripts/setup.sh --with-xtts

# run in foreground or install systemd --user autostart
./run_bridge.sh
./scripts/install-service.sh
systemctl --user status espvocat-bridge
tail -f data/bridge.log

# make the device speak an announcement
python3 tools/say.py "message"

# tests (unit; integration needs whisper-server on :8123)
.venv/bin/python tools/test_vad_units.py
.venv/bin/python tools/test_barge_gate.py
```

## Troubleshooting routine

1. `systemctl --user is-active espvocat-bridge` and `curl -s http://127.0.0.1:8003/`.
2. `tail -n 80 data/bridge.log`: look for `device hello`, `server-wake ativo`,
   `stt (...)`, `tts start/stop`, `barge-in`, `idioma`.
3. Verify `curl http://127.0.0.1:8124/health` and `ss -ltn | grep -E '8003|8123|8124'`.
4. Device side: serial log via `python3 tools/serial_log.py /dev/ttyACM0 5`
   (gestures print `TOUCH PRESS x,y`, menu prints `Menu aberto`, `Idioma: ...`).
5. Wi-Fi/OTA: check the device portal `Custom OTA URL` matches
   `http://<pc-ip>:8003/xiaozhi/ota/`; the bridge logs `OTA check from ...`.

## Language

Change from device: double-tap → gear → globe → pick flag; or say
"fale em inglês" / "speak Portuguese" / "说中文". Persisted in
`data/settings.json` (bridge) and NVS (device). After switching, voice
commands must be spoken in the new language.
