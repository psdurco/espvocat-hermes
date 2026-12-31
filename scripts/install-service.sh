#!/usr/bin/env bash
# Installs and enables the bridge as a systemd --user service with autostart
# (linger), logging to data/bridge.log. Requires Hermes CLI ("hermes") installed.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="$UNIT_DIR/espvocat-bridge.service"
HERMES_HOME_DIR="${HERMES_HOME:-$HOME/Hermes/data}"
BIN_PATH="${PATH_HINT:-$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"

mkdir -p "$UNIT_DIR" "$ROOT/data"
cat > "$UNIT" <<EOF
[Unit]
Description=Hermes <-> ESPVOCAT voice bridge (OTA + WebSocket + STT/TTS/agent)
After=network-online.target sound.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$ROOT
Environment=PYTHONUNBUFFERED=1
Environment=HOME=$HOME
Environment=HERMES_HOME=$HERMES_HOME_DIR
Environment=PATH=$BIN_PATH
ExecStart=$ROOT/run_bridge.sh
Restart=always
RestartSec=5
TimeoutStopSec=20
StandardOutput=append:$ROOT/data/bridge.log
StandardError=append:$ROOT/data/bridge.log

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now espvocat-bridge.service
loginctl enable-linger "$USER" 2>/dev/null || \
  echo "NOTE: run 'sudo loginctl enable-linger $USER' to keep the bridge running after logout."
echo "Installed: $UNIT"
echo "Status: systemctl --user status espvocat-bridge"
echo "Logs:   tail -f $ROOT/data/bridge.log"
