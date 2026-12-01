"""
The rest of the playlist behind a song the HA automation "Jarvis: Musik wandert mit" moved onto the bedroom Sonos.

Spotify Connect never lists the Sonos Era 100, so HA plays only the running track there, by its Spotify link (HA
knows no playlist). Just before, HA fires the event `jarvis_musik_sonos` {player, track}. Jarvis reads Spotify's
queue at once — the old device still holds the session — waits until the Sonos plays that very track and adds the
queue behind it (media_player.play_media, enqueue add). Without Jarvis the bedroom stops after the one song.

Chosen by Nutzer on 19.11.2026: an exception to "background jobs only propose" (CLAUDE.md, SECURITY.md). It only
fills the queue of a speaker HA just started on his own walk; it never starts, stops or turns up anything.
Widened by Nutzer on 27.11.2026 for the way back (on_back): the song HA brought back is loaded again inside its list.

  on_event(data)              called by ha_events.py for every `jarvis_musik_sonos`
  append(player, track)       the work, in the calling thread; returns a short German result for the log
  on_back(data) / back(track) `jarvis_musik_wohnzimmer` {track}: HA brought the music back onto the living-room
                              soundbar as that one track; Jarvis plays the same song at the same second inside the
                              playlist it remembered on the way out, so the list goes on (27.11.2026, Nutzer:
                              "Er soll dann die komplette Playlist abspielen"). Only when Spotify plays exactly that
                              track without a list; nothing is started, stopped or turned up.

  JARVIS_SONOS_QUEUE          1 (default) / 0 = off
  JARVIS_SONOS_QUEUE_MAX      20 — Spotify's queue endpoint hands out about that many
  JARVIS_SONOS_QUEUE_WAIT_S   20 — how long the Sonos may take to start the track
"""
import os
import re
import threading
import time

import jarvis_log

log = jarvis_log.get(__name__)

ENABLED = os.environ.get("JARVIS_SONOS_QUEUE", "1").strip().lower() not in ("0", "false", "no", "off", "aus")
MAX = int(os.environ.get("JARVIS_SONOS_QUEUE_MAX", "20") or 20)
WAIT_S = float(os.environ.get("JARVIS_SONOS_QUEUE_WAIT_S", "20") or 20)
POLL_S = 1.0
_TRACK = re.compile(r"^spotify:track:[A-Za-z0-9]{22}$")
_CONTEXT = ("spotify:playlist:", "spotify:album:", "spotify:artist:")
_RECENT = {}             # (player, track) -> time: HA restarts its run on sensor flicker, the event can come twice
_LOCK = threading.Lock()
# what played before the walk into the bedroom: {"context", "tracks" (the moved song + what went behind it), "at"}
_MOVED = {}
MOVED_KEEP_S = 6 * 3600


def _ha(path, body=None):
    import jarvis_mcp
    return jarvis_mcp._ha(path, body)


def _logbook(message):
    try:
        _ha("/api/services/logbook/log", {"name": "Jarvis Musik", "entity_id": "input_select.nutzer_raum",
                                          "message": message})
    except Exception:  # noqa: BLE001 — the Jarvis log has it as well
        pass


def _plays(player, track):
    s = _ha(f"/api/states/{player}") or {}
    return s.get("state") == "playing" and track.split(":")[-1] in str((s.get("attributes") or {}).get("media_content_id") or "")


def _remember(track, tracks):
    """The playlist the old device still plays, for the way back (back()). Before 27.11.2026 the living room got
    the song alone and Spotify stopped after it."""
    import spotify
    try:
        state = spotify.playback() or {}
    except Exception:  # noqa: BLE001 — Spotify unreachable: nothing to remember
        state = {}
    with _LOCK:
        _MOVED.clear()
        if str(state.get("context") or "").startswith("spotify:"):
            _MOVED.update(context=state["context"], tracks={track, *tracks}, at=time.time())


def append(player, track):
    import spotify
    tracks = spotify.upcoming(MAX)
    _remember(track, tracks)
    if not tracks:
        ctx = spotify.now_playing()[0]
        tracks = [ctx] if ctx.startswith(_CONTEXT) else []
    if not tracks:
        return "nichts anzuhängen (Spotify kennt keine Warteschlange)"
    end = time.time() + WAIT_S
    while True:
        try:
            if _plays(player, track):
                break
        except Exception:  # noqa: BLE001 — HA restarting: try again until the time is up
            pass
        if time.time() >= end:
            return "Sonos hat den Titel nicht gestartet, nichts angehängt"
        time.sleep(POLL_S)
    added = 0
    for uri in tracks:
        kind = "playlist" if uri.startswith(_CONTEXT) else "music"
        try:
            _ha("/api/services/media_player/play_media",
                {"entity_id": player, "media_content_type": kind, "media_content_id": uri, "enqueue": "add"})
            added += 1
        except Exception as e:  # noqa: BLE001 — one track Sonos does not take must not cost the rest
            log.warning("Sonos-Warteschlange %s: %s", uri, str(e)[:120])
    if not added:
        return "Sonos hat nichts angenommen"
    what = "die Playlist" if tracks[0].startswith(_CONTEXT) else f"{added} Titel aus der Spotify-Warteschlange"
    _logbook(f"Jarvis hängt {what} hinter das Lied (der Sonos spielt danach weiter).")
    return f"{added} angehängt"


def on_event(data):
    if not ENABLED:
        return False
    player = str((data or {}).get("player") or "")
    track = str((data or {}).get("track") or "")
    if not (player.startswith("media_player.") and _TRACK.match(track)):
        return False
    now = time.time()
    with _LOCK:
        for k, t in list(_RECENT.items()):
            if now - t > 120:
                _RECENT.pop(k, None)
        if (player, track) in _RECENT:
            return False
        _RECENT[(player, track)] = now

    def run():
        try:
            log.info("Musik wandert ins Schlafzimmer: %s", append(player, track))
        except Exception as e:  # noqa: BLE001 — never let it break the live view
            log.warning("Sonos-Warteschlange: %s", str(e)[:160])

    threading.Thread(target=run, daemon=True, name="sonos-queue").start()
    return True


def back(track):
    """HA just started `track` alone on the living-room soundbar (the way back from the Sonos). Same song, same
    second, inside the remembered playlist. Returns a short German result for the log."""
    import spotify
    with _LOCK:
        moved = dict(_MOVED)
    ctx = moved.get("context") or ""
    if not ctx or time.time() - moved.get("at", 0) > MOVED_KEEP_S:
        return "keine Playlist gemerkt, der Titel bleibt allein"
    if track not in moved.get("tracks", ()):
        return "ein anderer Titel als der gewanderte, nichts geändert"   # he started something else meanwhile
    end = time.time() + WAIT_S
    while True:
        try:
            state = spotify.playback()
        except Exception:  # noqa: BLE001
            state = None
        if state and state.get("playing") and state.get("track") == track:
            break
        if time.time() >= end:
            return "Spotify spielt den Titel nicht, nichts geändert"
        time.sleep(POLL_S)
    if state.get("context"):
        return "die Playlist läuft schon"                # the alarm playlist, or Spotify kept the list itself
    if not spotify.play_in_context(ctx, track, state.get("position_ms", 0), state.get("device_id")):
        return "Spotify hat die Playlist nicht angenommen, der Titel bleibt allein"
    with _LOCK:
        _MOVED.clear()
    _logbook("Jarvis setzt die Playlist im Wohnzimmer fort (gleicher Titel, gleiche Stelle).")
    return "Playlist wieder dran"


def on_back(data):
    if not ENABLED:
        return False
    track = str((data or {}).get("track") or "")
    if not _TRACK.match(track):
        return False
    now = time.time()
    with _LOCK:
        if now - _RECENT.get(("back", track), 0) < 120:
            return False                                  # HA restarted its run on sensor flicker
        _RECENT[("back", track)] = now

    def run():
        try:
            log.info("Musik zurück im Wohnzimmer: %s", back(track))
        except Exception as e:  # noqa: BLE001 — never let it break the live view
            log.warning("Playlist im Wohnzimmer: %s", str(e)[:160])

    threading.Thread(target=run, daemon=True, name="sonos-back").start()
    return True
