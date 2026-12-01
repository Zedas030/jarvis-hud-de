#!/usr/bin/env bash
# Jarvis on Linux: supervisor + server, like start-jarvis.bat on Windows.
# As a service: deploy/install-service.sh (systemd, starts at boot, restarts after a crash).
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# Never bill per token: Claude Code runs on the subscription.
unset ANTHROPIC_API_KEY
# claude and uv live in ~/.local/bin, which a systemd service does not have on its PATH
export PATH="$HOME/.local/bin:$PATH"
export PYTHONUNBUFFERED=1
exec .venv/bin/python server.py "$@"
