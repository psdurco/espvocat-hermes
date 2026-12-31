# Troubleshooting

**Device connects then closes immediately / no audio**
- Check `tail -f data/bridge.log`: look for `device hello` and
  `server-wake ativo`.
- Confirm the device's OTA URL points to this PC: open the device setup AP and
  the **Custom OTA URL** field, or rebuild the firmware with
  `CONFIG_OTA_URL="http://<pc-ip>:8003/xiaozhi/ota/"`.
- The PC's IP is logged at startup (`OTA endpoint: http://<ip>:8003/...`).

**"utterance too short, ignored"**
- Speech was shorter than ~300 ms above the noise floor or below the voice
  ratio. Speak a bit closer/louder; whisper prompt/noise settings can be tuned
  in `hermes_bridge/i18n.py`.

**Long answers get cut by noise**
- Barge-in needs ~480 ms of voiced speech; keyboard/fan clicks are rejected.
  While dragging the volume bar the bridge suspends barge-in (`barge` message
  from firmware). Check the log for `barge-in ignorado: ruído sem voz`.

**Barge-in confirmed but was noise / echo**
- The answer resumes automatically (`barge-in falso: retomando resposta`).
- Whisper server missing/port busy: `ss -ltn | grep 8123`; the bridge restarts
  it on language change.

**No sound at all**
- Verify `xtts_server` health: `curl http://127.0.0.1:8124/health`.
- Check GPU memory: `nvidia-smi`; CPU-only machines can set `tts_engine` to
  `kokoro` or `piper`.
- Volume: drag the turquoise bar or ask the device for Status.

**Language switch does not stick**
- `data/settings.json` holds `{"language": "..."}`. The menu selection also
  writes device NVS and sends `{"type":"language"}`. After switching, give
  voice commands in the new language (Whisper listens in that language).

**Wi-Fi provisioning**
- Double-tap → gear → Wi-Fi starts the `Xiaozhi-XXXX` AP and shows a QR
  (`WIFI:T:nopass;S:Xiaozhi-XXXX;;`). The portal is `http://192.168.4.1`.
  Back icon or double-tap exits AP mode and reconnects to the saved network.

**Reset / start over**
- Delete `data/settings.json` to reset language to pt-BR.
- Delete `config.local.json` to use defaults.
- On the device: hold BOOT during reset for Wi-Fi provisioning AP after erase,
  or reflash the firmware (`./flash.sh --full` wipes NVS).

**Tests fail because whisper is not running**
- `tools/test_barge_gate.py` needs `whisper-server` on port 8123 (start the
  bridge first, or `./run_bridge.sh --no-stt-server=false`).
