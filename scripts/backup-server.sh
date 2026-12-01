#!/usr/bin/env bash
# Nightly backup of everything that exists only on the Jarvis server: .env, config/, state.json,
# vault/, logs/, backups/ (vault zips, old vault versions), tokens — plus how the machine is set up
# (service unit, firewall rules, Syncthing config). One dated tar.gz per night, pushed over SSH.
#
#   scripts/backup-server.sh           run now
#   deploy/install-backup.sh           install the nightly timer (03:40)
#
# Target and retention come from .env on the server:
#   JARVIS_BACKUP_TARGET=user@host:/path     a folder on a machine this user reaches with its SSH key
#                                            (e.g. the Pi, which has the NAS share mounted)
#   JARVIS_BACKUP_KEEP=21                    archives kept at the target
# The archive holds .env in clear text: keep the target as private as the server itself.
# A failure is pushed to the phone (JARVIS_PHONE_NOTIFY through Home Assistant) and logged.
set -uo pipefail
root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
cd "$root"
envval() { { grep -E "^$1=" .env 2>/dev/null || true; } | tail -1 | cut -d= -f2- | tr -d '\r"'; }
target="$(envval JARVIS_BACKUP_TARGET)"
keep="$(envval JARVIS_BACKUP_KEEP)"; keep="${keep:-21}"
log="$root/logs/backup-server.log"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" | tee -a "$log"; }

fail() {
    say "FEHLER: $*"
    local url token notify
    url="$(envval HA_URL)"; token="$(envval HA_TOKEN)"; notify="$(envval JARVIS_PHONE_NOTIFY)"
    if [ -n "$url" ] && [ -n "$token" ] && [ -n "$notify" ]; then
        curl -s -m 15 -o /dev/null -X POST "${url%/}/api/services/${notify/./\/}" \
            -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
            -d "{\"title\":\"Jarvis-Backup fehlgeschlagen\",\"message\":\"Die nächtliche Sicherung des Jarvis-Servers ist fehlgeschlagen: ${*//\"/}. Log: logs/backup-server.log\",\"data\":{\"tag\":\"jarvis_backup\"}}" || true
    fi
    exit 1
}

[ -n "$target" ] || fail "JARVIS_BACKUP_TARGET fehlt in .env"
host="${target%%:*}"; dir="${target#*:}"
name="jarvis-server-$(date +%Y%m%d-%H%M%S).tar.gz"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

# how the machine is set up — small, and exactly what one forgets after a year
mkdir -p "$tmp/system"
cp -a /etc/systemd/system/jarvis*.service /etc/systemd/system/jarvis*.timer "$tmp/system/" 2>/dev/null || true
cp -a /etc/ssh/sshd_config.d "$tmp/system/" 2>/dev/null || true
cp -a /etc/logrotate.d/jarvis "$tmp/system/" 2>/dev/null || true
sudo -n ufw status verbose > "$tmp/system/ufw-status.txt" 2>/dev/null || true
for c in "$HOME/.local/state/syncthing/config.xml" "$HOME/.config/syncthing/config.xml"; do
    [ -f "$c" ] && cp -a "$c" "$tmp/system/syncthing-config.xml"
done
tailscale status > "$tmp/system/tailscale-status.txt" 2>/dev/null || true
dpkg --get-selections > "$tmp/system/pakete.txt" 2>/dev/null || true
cat .deployed > "$tmp/system/deployed.txt" 2>/dev/null || true

items=()
for f in .env config state.json vault logs backups .garmin_tokens; do [ -e "$f" ] && items+=("$f"); done
# a file that changes while it is read (a log, the search index) is a warning (exit 1), not a failure
tar -czf "$tmp/$name" --warning=no-file-changed --exclude='logs/backup-server.log' --exclude='logs/hear_clips' "${items[@]}" -C "$tmp" system
rc=$?
[ $rc -le 1 ] || fail "tar endete mit $rc"
size=$(stat -c %s "$tmp/$name")
[ "$size" -gt 100000 ] || fail "Archiv verdächtig klein ($size Bytes)"

ssh -o BatchMode=yes -o ConnectTimeout=15 "$host" "mkdir -p '$dir'" || fail "Ziel $host nicht erreichbar"
scp -q -o BatchMode=yes "$tmp/$name" "$host:$dir/.$name.teil" || fail "Übertragung nach $target"
ssh -o BatchMode=yes "$host" "cd '$dir' && mv '.$name.teil' '$name' && gzip -t '$name' && ls -1 jarvis-server-*.tar.gz | sort | head -n -$keep | xargs -r rm -f && ls -1 jarvis-server-*.tar.gz | wc -l" > "$tmp/count" \
    || fail "Prüfung am Ziel"
say "ok: $name ($((size / 1024 / 1024)) MB) nach $target, $(cat "$tmp/count") Archive dort"
