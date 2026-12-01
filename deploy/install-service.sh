#!/usr/bin/env bash
# Install or update the Jarvis service for the current user and this checkout.
#   deploy/install-service.sh            install, enable at boot, (re)start
#   deploy/install-service.sh --remove   stop and remove
set -euo pipefail
root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
unit=/etc/systemd/system/jarvis.service
if [ "${1:-}" = "--remove" ]; then
    sudo systemctl disable --now jarvis.service 2>/dev/null || true
    sudo rm -f "$unit"
    sudo systemctl daemon-reload
    echo "Jarvis-Dienst entfernt."
    exit 0
fi
[ -x "$root/.venv/bin/python" ] || { echo "Fehlt: $root/.venv (siehe docs/installation.md)"; exit 1; }
mkdir -p "$root/logs"
chmod +x "$root/start-jarvis.sh"
sed -e "s|__USER__|$(id -un)|g" -e "s|__ROOT__|$root|g" "$root/deploy/jarvis.service" | sudo tee "$unit" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable jarvis.service
sudo systemctl restart jarvis.service
sleep 3
echo "Dienst: $(systemctl is-active jarvis.service)"
echo "Log: $root/logs/console.log   Neustart: sudo systemctl restart jarvis"
