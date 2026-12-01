#!/usr/bin/env bash
# Install the nightly backup timer for this checkout (target: JARVIS_BACKUP_TARGET in .env).
#   deploy/install-backup.sh            install and enable
#   deploy/install-backup.sh --remove
set -euo pipefail
root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
if [ "${1:-}" = "--remove" ]; then
    sudo systemctl disable --now jarvis-backup.timer 2>/dev/null || true
    sudo rm -f /etc/systemd/system/jarvis-backup.service /etc/systemd/system/jarvis-backup.timer
    sudo systemctl daemon-reload
    echo "Backup-Timer entfernt."
    exit 0
fi
chmod +x "$root/scripts/backup-server.sh"
sed -e "s|__USER__|$(id -un)|g" -e "s|__ROOT__|$root|g" "$root/deploy/jarvis-backup.service" | sudo tee /etc/systemd/system/jarvis-backup.service >/dev/null
sudo cp "$root/deploy/jarvis-backup.timer" /etc/systemd/system/jarvis-backup.timer
sudo systemctl daemon-reload
sudo systemctl enable --now jarvis-backup.timer
systemctl list-timers jarvis-backup.timer --no-pager | sed -n 1,2p
