"""
Notices nobody read out: the server says them in the user's room.

A notice ("Der 3D-Druck ist fertig", a timer) goes to the HUD tab on the PC, and that tab reads it out —
through the PC, or through the speaker of the room the user is in. That was enough while Jarvis ran on the
PC and opened the tab himself. On the server Jarvis runs around the clock, the tab does not: the PC is off,
the tab is closed, or the browser put a background tab to sleep. The print finished at 17:18 on 25.11.2026
and nobody said so.

So a notice that no HUD claimed within JARVIS_NOTICE_GRACE_S seconds (events.spoken) is said here, on the
speaker "Wo ich bin" resolves to (sonos.resolve: the Echo or Sonos of the room the presence sensors see the
user in). A HUD that comes round to it later is told it was said already (/api/speak, Session.say).
No room speaker (nobody seen, a room without one): it stays unsaid — only the PC could, and
"Willkommen zurück" sums up what was missed. Notices that are only shown (quiet hours, focus, the hourly
limit) are left alone. JARVIS_NOTICE_GRACE_S=0 turns this off.
"""
import os
import threading
import time

import alexa_voice
import events
import jarvis_log
import sonos

log = jarvis_log.get(__name__)

GRACE_S = float(os.environ.get("JARVIS_NOTICE_GRACE_S", "8") or 0)
ALARM_GRACE_S = 60.0         # the HUD rings up to 45 s before it reads an alarm out
MAX_AGE_S = 180.0            # older than this it is no longer news worth interrupting for
_TOLD = set()                # event ids already logged as "no speaker"
_STATE = {"thread": None}


def _busy():
    """Jarvis is in a conversation at a HUD: the notice waits, as it does in the HUD itself."""
    try:
        import voice_ws
        return any(s.busy() for s in voice_ws.sessions())
    except Exception:  # noqa: BLE001
        return False


def _say(target, text):
    if alexa_voice.is_alexa(target):
        alexa_voice.say(target, text)          # the Echo reads the text itself
        return
    import voice
    chunks, mime, _ = voice.speak_stream(text)
    sonos.say(target, chunks, mime, text, quiet=events.sleeping())


def check(now=None):
    """One round; -> the texts said. Never raises."""
    said = []
    if GRACE_S <= 0:
        return said
    late = events.unspoken(now, GRACE_S, ALARM_GRACE_S, MAX_AGE_S)
    if not late or _busy():
        return said
    try:
        target = sonos.resolve(sonos.AUTO) if sonos.configured() else ""
    except Exception:  # noqa: BLE001 — Home Assistant away: next round
        target = ""
    for ev in late:
        if not target or (not alexa_voice.is_alexa(target) and sonos.hushed(target)):
            if ev["id"] not in _TOLD:
                _TOLD.add(ev["id"])
                log.info("Meldung blieb ungesagt (kein HUD, kein Lautsprecher im Raum): %s", ev["text"][:80])
            continue
        if not events.spoken(ev["text"], "server"):
            continue                           # a HUD took it in this very moment
        try:
            _say(target, ev["text"])
            said.append(ev["text"])
            log.info("Meldung vom Server durchgesagt (%s, kein HUD nach %d s): %s", sonos.label(target),
                     round((now or time.time()) - ev["at"]), ev["text"][:80])
        except Exception as e:  # noqa: BLE001
            log.warning("Meldung nicht durchgesagt (%s): %s", sonos.label(target), str(e)[:120])
    if len(_TOLD) > 500:
        _TOLD.clear()
    return said


def start():
    if GRACE_S <= 0 or _STATE["thread"] is not None:
        return

    def loop():
        while True:
            time.sleep(1.0)
            try:
                check()
            except Exception as e:  # noqa: BLE001
                log.warning("notice_voice: %s", str(e)[:120])
    _STATE["thread"] = threading.Thread(target=loop, daemon=True, name="notice-voice")
    _STATE["thread"].start()
