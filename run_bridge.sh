#!/usr/bin/env bash
# Starts the Hermes <-> ESPVOCAT bridge (uses .venv when present).
set -euo pipefail
cd "$(dirname "$0")"
PY="$PWD/.venv/bin/python"
[[ -x "$PY" ]] || PY=python3
exec "$PY" -m hermes_bridge "$@"
