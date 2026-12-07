"""
Focus sessions: "Fokus 45 Minuten" — Jarvis holds his notices, starts the focus playlist if one
is set, mentions a distraction once, and sums the session up at the end. 0 tokens.

  while a session runs
    notices    every `say` is shown, not spoken (events.publish asks hold()); alarms still ring
    music      config/home.json → "focus": {"playlist": "spotify:playlist:…"} starts on Spotify
    distraction  the active window's title is checked every EVERY seconds (desktop.py); time in
               a window matching DISTRACT (YouTube, Netflix, Reddit …) adds up — at WARN_MIN
               minutes one spoken hint, no more
  at the end   "45 Minuten Fokus, 8 Minuten davon auf YouTube. Inzwischen: …" with up to three
               held notices (the rest stays in the bell)

state.json → focus: {since, until, held: [text], distract_s, warned, app}

Haus-Extras (02.12.2026): a session also blocks Netflix, Prime Video and Disney+ on the PC in Pi-hole —
Jarvis starts HA's timer.fokus with the session length and switches input_boolean.fokus_modus (HA automation
"Haus-Extras: Fokus-Modus" does the blocking; the timer and Pi 1 lift it even if Jarvis is gone).
JARVIS_FOCUS_PIHOLE=0 turns that off.
"""
import datetime as dt
import logging
import os
import re
import threading
import time

import commands
import events

EVERY = 30
WARN_MIN = int(os.environ.get("JARVIS_FOCUS_WARN_MIN", "10"))
DEFAULT_MIN = int(os.environ.get("JARVIS_FOCUS_DEFAULT_MIN", "45"))
DISTRACT = re.compile(os.environ.get("JARVIS_FOCUS_DISTRACT", r"youtube|netflix|twitch|reddit|twitter|\bx\.com|instagram|tiktok|"
                                                              r"prime video|disney\+|9gag|facebook"), re.I)


def state():
    return commands.load().get("focus") or {}


def active(now=None):
    st = state()
    return bool(st.get("until")) and (now or time.time()) < st["until"]


def hold(text):
    """events.publish: a notice during a session is kept for the summary (and not spoken)."""
    if not active():
        return False
    commands.update_state(lambda d: d.setdefault("focus", {}).setdefault("held", []).append(text[:160]))
    return True


def _music():
    import jarvis_profile as profile
    uri = (profile.ha("focus", {}) or {}).get("playlist")
    if not uri:
        return ""
    try:
        import spotify
        return "Die Fokus-Playlist läuft." if spotify.play_context(uri) else ""
    except Exception:  # noqa: BLE001 — music is a bonus
        return ""


log = logging.getLogger("jarvis.focus")


def _pihole(on, minutes=None):
    """Streaming block on the PC through Home Assistant, in the background (HA away must not slow the answer)."""
    if os.environ.get("JARVIS_FOCUS_PIHOLE", "1") == "0":
        return

    def go():
        try:
            import jarvis_mcp
            if not jarvis_mcp.HA_TOKEN:
                return
            if on:
                jarvis_mcp._ha("/api/services/timer/start",
                               {"entity_id": "timer.fokus", "duration": f"{minutes // 60:02d}:{minutes % 60:02d}:00"})
            jarvis_mcp._ha(f"/api/services/input_boolean/turn_{'on' if on else 'off'}", {"entity_id": "input_boolean.fokus_modus"})
        except Exception as e:  # noqa: BLE001 — the session works without the block
            log.warning("Fokus-Sperre in HA: %s", str(e)[:120])
    threading.Thread(target=go, daemon=True, name="focus-pihole").start()


def start(minutes=None, now=None):
    now = now or time.time()
    minutes = max(5, min(int(minutes or DEFAULT_MIN), 240))
    commands.update_state(lambda d: d.__setitem__("focus", dict(since=now, until=now + minutes * 60, held=[],
                                                                 distract_s=0, warned=False, app="")))
    music = _music()
    _pihole(True, minutes)
    until = time.strftime("%H:%M", time.localtime(now + minutes * 60))
    return (f"Fokus bis {until} Uhr, Sir. Ich halte alles zurück, was nicht klingeln muss, "
            f"und Netflix, Prime und Disney+ sind am PC so lange gesperrt. {music}").strip()


def summary(st, now=None):
    now = now or time.time()
    mins = max(1, round((min(now, st.get("until", now)) - st.get("since", now)) / 60))
    lost = round(st.get("distract_s", 0) / 60)
    text = f"{mins} Minuten Fokus" + (f", {lost} davon in {st.get('app') or 'Ablenkungen'}" if lost else ", ohne Ablenkung") + "."
    held = st.get("held") or []
    if held:
        text += " Inzwischen: " + " ".join(h.removeprefix("Sir, ").rstrip(".") + "." for h in held[:3])
        if len(held) > 3:
            text += f" Und {len(held) - 3} weitere Meldungen in der Glocke."
    return text


def end(now=None):
    st = state()
    if not st.get("until"):
        return "Es läuft keine Fokus-Sitzung, Sir."
    commands.update_state(lambda d: d.__setitem__("focus", {}))
    _pihole(False)
    return "Fokus beendet. " + summary(st, now)


def _foreground():
    try:
        import desktop
        return desktop.foreground_title() or ""
    except Exception:  # noqa: BLE001 — not on Windows, or no desktop
        return ""


def step(now=None):
    now = now or time.time()
    st = state()
    if not st.get("until"):
        return
    if now >= st["until"]:
        commands.update_state(lambda d: d.__setitem__("focus", {}))
        _pihole(False)
        events.publish("say", "Sir, die Fokus-Zeit ist um. " + summary(st, now), kind="focus", priority="critical")
        return
    title = _foreground()
    m = DISTRACT.search(title)
    if not m:
        return
    app = m.group(0).capitalize()

    def mut(d):
        f = d.setdefault("focus", {})
        f["distract_s"] = f.get("distract_s", 0) + EVERY
        f["app"] = app
        if f["distract_s"] >= WARN_MIN * 60 and not f.get("warned"):
            f["warned"] = True
            return True
        return False
    if commands.update_state(mut):
        events.publish("say", f"Sir, {WARN_MIN} Minuten {app}. Nur zur Erinnerung — Sie wollten fokussiert bleiben.",
                       kind="focus", priority="critical")


_START = re.compile(r"\b(fokus(-| )?(sitzung|modus|zeit|phase)?|konzentrationsphase|deep ?work)\b")
_END = re.compile(r"\b(beend\w*|aus|stopp\w*|vorbei|fertig|abbrechen)\b")
_HOWLONG = re.compile(r"\bwie lange (noch|läuft)\b")


def handle(n):
    if not _START.search(n):
        return None
    if _HOWLONG.search(n):
        st = state()
        if not active():
            return "Es läuft keine Fokus-Sitzung, Sir."
        return f"Noch {max(1, round((st['until'] - time.time()) / 60))} Minuten Fokus, Sir."
    if _END.search(n):
        return end()
    import scheduler
    mins = scheduler.duration(scheduler.numify(n))
    return start((mins // 60) if mins else None)


def start_loop():
    import background
    background.loop("focus", EVERY, step, pausable=False)
