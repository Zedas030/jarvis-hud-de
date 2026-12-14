#!/usr/bin/env bash
# Code from this checkout (the PC, where it is developed) -> the Jarvis server, where it runs.
#
#   bash scripts/deploy-server.sh              copy the code; Jarvis restarts itself once nobody is talking
#   bash scripts/deploy-server.sh --restart    ... and restart the service right away
#   bash scripts/deploy-server.sh --dry        only show what would be copied
#   bash scripts/deploy-server.sh --force      deploy even though the server holds changes of its own
#
# The server's code folder is a git repo of its own (since 2026-12-07, Claude works there at night):
# the deploy stops while it holds commits not yet taken over with scripts/server-nacht.sh holen, or
# uncommitted changes, because copying would overwrite them. After copying, the server commits the new
# state and moves its tag "deployed"; Claude's Jarvis memory is synced both ways (server-nacht.sh wissen).
#
# Travels: everything git knows or would add (tracked + new files that are not ignored) — code, ui,
# scripts, tests, docs, the *.example configs. Never travels: .env, config/ (except the examples),
# vault/, logs/, backups/, state.json, models/, tokens. Those live on the server only; change them
# there (ssh) — a copy on the PC is stale the moment Jarvis runs on the server.
# Files deleted here are deleted there, inside the code folders only.
#
# Target: JARVIS_SERVER_SSH (first entry) and JARVIS_SERVER_DIR (default jarvis-hud, relative to the
# home folder) from this PC's .env, or as arguments:  deploy-server.sh user@host [folder]
set -euo pipefail
cd "$(dirname "$0")/.."

restart=0; dry=0; force=0; args=()
for a in "$@"; do
    case "$a" in
        --restart) restart=1 ;;
        --dry) dry=1 ;;
        --force) force=1 ;;
        *) args+=("$a") ;;
    esac
done
envval() { { grep -E "^$1=" .env 2>/dev/null || true; } | tail -1 | cut -d= -f2- | tr -d '\r"' | cut -d, -f1; }
server="${args[0]:-$(envval JARVIS_SERVER_SSH)}"
dir="${args[1]:-$(envval JARVIS_SERVER_DIR)}"
dir="${dir:-jarvis-hud}"
[ -n "$server" ] || { echo "Kein Server: JARVIS_SERVER_SSH in .env setzen oder user@host angeben."; exit 1; }

# code folders: synced with deletion. ui/vendor (wake word runtime, 14 MB) is fetched on the server itself.
folders="jarvis ui scripts tests agent deploy docs ha pi skills"
list="$(mktemp)"; trap 'rm -f "$list"' EXIT
git ls-files -co --exclude-standard -z \
    | tr '\0' '\n' \
    | grep -v -E '^(config/|vault/|logs/|backups/|\.claude/|\.agents/|\.github/)' \
    | while IFS= read -r f; do if [ -f "$f" ]; then printf '%s\n' "$f"; fi; done > "$list"
git ls-files -co --exclude-standard -- 'config/*.example.*' >> "$list"
n=$(wc -l < "$list")
echo "$n Dateien -> $server:$dir"
if [ "$dry" = 1 ]; then cat "$list"; exit 0; fi

if [ "$force" = 0 ]; then
    waiting="$(bash scripts/server-nacht.sh status)"
    case "$waiting" in
        "Auf dem Server wartet:"*)
            echo "$waiting"
            echo "Abgebrochen: das Kopieren würde diese Änderungen überschreiben."
            echo "Erst holen (bash scripts/server-nacht.sh holen) oder bewusst überschreiben (--force)."
            exit 1 ;;
    esac
fi

stamp="$(git rev-parse --short HEAD 2>/dev/null || echo '?')$(git diff --quiet 2>/dev/null || echo '+')"
tar -czf - -T "$list" | ssh -o BatchMode=yes "$server" "
set -e
mkdir -p '$dir' && cd '$dir'
rm -rf .deploy-new && mkdir .deploy-new
tar -xzf - -C .deploy-new
for d in $folders; do
    [ -d .deploy-new/\$d ] || continue
    mkdir -p \$d
    rsync -a --delete --exclude=__pycache__ --exclude=/vendor .deploy-new/\$d/ \$d/
    rm -rf .deploy-new/\$d
done
mkdir -p config
[ -d .deploy-new/config ] && cp -a .deploy-new/config/. config/ && rm -rf .deploy-new/config
cp -a .deploy-new/. . && rm -rf .deploy-new
chmod +x start-jarvis.sh deploy/install-service.sh scripts/*.sh 2>/dev/null || true
echo '$stamp '\$(date '+%Y-%m-%d %H:%M:%S') > .deployed
if [ -d .git ]; then
    git add -A && { git commit -q -m \"Deploy vom PC: \$(cat .deployed)\" >/dev/null || true; }
    git tag -f deployed >/dev/null && git tag -d geholt >/dev/null 2>&1 || true
fi
"
echo "Übertragen (Stand $stamp)."
bash scripts/server-nacht.sh wissen >/dev/null 2>&1 || echo "(Memory-Abgleich mit dem Server fehlgeschlagen: bash scripts/server-nacht.sh wissen)"
if [ "$restart" = 1 ]; then
    ssh -o BatchMode=yes "$server" "sudo -n systemctl restart jarvis.service && sleep 4 && systemctl is-active jarvis.service"
else
    echo "Jarvis lädt den neuen Code von selbst, sobald 90 s niemand spricht (sofort: --restart)."
fi
