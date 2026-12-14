#!/usr/bin/env bash
# Changes made on the Jarvis server itself (Claude there via Remote Control or the web terminal, e.g. at
# night from the phone) -> this checkout, where Jarvis is developed.
#
#   bash scripts/server-nacht.sh            show what is waiting on the server
#   bash scripts/server-nacht.sh holen      apply the server's new commits to this working tree (uncommitted),
#                                           then sync Claude's Jarvis memory both ways
#   bash scripts/server-nacht.sh wissen     only sync Claude's Jarvis memory (PC <-> server, newer file wins)
#
# Since 2026-12-07 the server's code folder is a git repo of its own: branch "server", tag "deployed" = the
# state of the last deploy-server.sh from here, tag "geholt" = last commit taken over with "holen".
# deploy-server.sh refuses to deploy while the server holds commits that were not fetched, or uncommitted
# changes — a deploy would overwrite them.
set -euo pipefail
cd "$(dirname "$0")/.."

envval() { { grep -E "^$1=" .env 2>/dev/null || true; } | tail -1 | cut -d= -f2- | tr -d '\r"' | cut -d, -f1; }
server="$(envval JARVIS_SERVER_SSH)"
dir="$(envval JARVIS_SERVER_DIR)"; dir="${dir:-jarvis-hud}"
[ -n "$server" ] || { echo "Kein Server: JARVIS_SERVER_SSH in .env setzen."; exit 1; }
mode="${1:-status}"
on_server() { ssh -o BatchMode=yes "$server" "$@"; }

# Claude's project memory for Jarvis on both machines
pc_mem="$HOME/.claude/projects/C--Users-nutzer-jarvis-hud/memory"
srv_mem='.claude/projects/-home-nutzer-jarvis-hud/memory'

wissen() {
    mkdir -p "$pc_mem"
    on_server "mkdir -p $srv_mem && cd $srv_mem && tar -cf - --files-from=/dev/null \$(ls *.md 2>/dev/null)" \
        | tar -xf - --keep-newer-files --warning=no-ignore-newer -C "$pc_mem"
    (cd "$pc_mem" && tar -cf - --files-from=/dev/null $(ls *.md 2>/dev/null)) \
        | on_server "tar -xf - --keep-newer-files --warning=no-ignore-newer -C $srv_mem"
    echo "Claude-Memory für Jarvis abgeglichen (PC <-> Server, die neuere Datei gewinnt)."
}

waiting() {
    on_server "cd '$dir' && [ -d .git ] || exit 0
        excl=''; git rev-parse -q --verify geholt >/dev/null && excl='^geholt'
        git log --format='  %h %ad %s' --date=format:'%d.%m. %H:%M' HEAD ^deployed \$excl
        git status --short | sed 's/^/  offen: /'"
}

case "$mode" in
    status)
        w="$(waiting)"
        if [ -n "$w" ]; then echo "Auf dem Server wartet:"; echo "$w"; echo "Übernehmen: bash scripts/server-nacht.sh holen"
        else echo "Auf dem Server wartet nichts."; fi
        ;;
    holen)
        dirty="$(on_server "cd '$dir' && git status --short")"
        if [ -n "$dirty" ]; then
            echo "Auf dem Server liegen noch nicht committete Änderungen:"; echo "$dirty"
            echo "Erst dort committen (Claude auf dem Server: \"committe deine Änderungen\") oder verwerfen."
            exit 1
        fi
        git fetch -q --no-tags "$server:$dir" 2>/dev/null \
            +refs/heads/server:refs/jarvis-server/server +refs/tags/deployed:refs/jarvis-server/deployed
        base=refs/jarvis-server/deployed
        if on_server "cd '$dir' && git rev-parse -q --verify geholt >/dev/null"; then
            git fetch -q --no-tags "$server:$dir" +refs/tags/geholt:refs/jarvis-server/geholt
            # only what came after the last "holen" (and after the last deploy)
            if git merge-base --is-ancestor refs/jarvis-server/deployed refs/jarvis-server/geholt; then
                base=refs/jarvis-server/geholt
            fi
        fi
        n="$(git rev-list --count "$base"..refs/jarvis-server/server)"
        if [ "$n" = 0 ]; then echo "Keine neuen Commits auf dem Server."; else
            echo "$n Commit(s) vom Server:"
            git log --format='  %h %ad %s' --date=format:'%d.%m. %H:%M' "$base"..refs/jarvis-server/server
            if git diff --binary "$base" refs/jarvis-server/server | git apply --reject --whitespace=nowarn; then
                echo "In den Arbeitsbaum übernommen (nicht committet)."
            else
                echo "Nicht sauber anwendbar: Teile, die nicht passten, liegen als *.rej neben den Dateien: von Hand einarbeiten."
            fi
            on_server "cd '$dir' && git tag -f geholt HEAD >/dev/null"
            echo "Auf dem Server als geholt markiert; der nächste deploy-server.sh nimmt es wieder mit."
        fi
        wissen
        ;;
    wissen) wissen ;;
    *) sed -n '2,13p' "$0"; exit 2 ;;
esac
