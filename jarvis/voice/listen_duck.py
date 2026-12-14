"""
While a voice satellite listens, the room's media goes quiet (Nutzer, 19.11.2026).

With YouTube on the PC or the TV running, the Voice PE heard the programme together with "Okay Jarvis …":
its voice detection never found the pause after his sentence, so it listened until Home Assistant's
15 s limit and Whisper wrote down the TV. The satellite cannot tell his voice from the TV's, so the
TV has to step aside for a moment, like Alexa does with her own music:

  - every sound session of this PC except Jarvis' own processes is turned down to DUCK_PC of its volume
  - the soundbar (Samsung multiroom API on :55001, TV sound) is muted, if it was not muted already

When the satellite stops listening, the room stays quiet until Jarvis has answered (like Alexa with her
own music), then everything goes back to exactly where it was; at the latest after MAX_S. Only satellites in one of the rooms WHERE duck
(their Home Assistant area, or the word in their entity id) — the PC and the TV are in the living room.

Other rooms have their own speakers (Nutzer, 22.11.2026: the bedroom, where the ReSpeaker listens next to the
Sonos): PLAYERS names the Home Assistant media players of a room. One that is playing goes down to DUCK_PLAYER
while a satellite of that room listens and comes back afterwards — unless he turned the knob meanwhile.
A TV with Fire OS (the bedroom TV, not a media player with a volume in HA) is reached over ADB instead:
TVS names its address per room; its music volume goes to DUCK_TV of itself, the same way back.

  JARVIS_LISTEN_DUCK          1 (default) / 0 = off
  JARVIS_LISTEN_DUCK_PC       0.1 = factor for the PC's sound sessions, 0 = leave the PC alone
  JARVIS_LISTEN_DUCK_WHERE    wohnzimmer (comma list: the satellite's area in Home Assistant, or part of its entity id)
  JARVIS_LISTEN_DUCK_MAX_S    60
  JARVIS_LISTEN_DUCK_PLAYERS  room=media_player.x, comma list (several per room: repeat the room); empty = none
  JARVIS_LISTEN_DUCK_PLAYER   0.08 = volume level such a player is turned down to
  JARVIS_LISTEN_DUCK_TVS      room=host:5555, comma list: Fire TVs with ADB debugging on; empty = none
  JARVIS_LISTEN_DUCK_TV       0.1 = factor for such a TV's volume
  JARVIS_ADB                  adb.exe (empty = from PATH)
  JARVIS_SOUNDBAR_HOST        e.g. 10.0.0.184; empty = no soundbar
  JARVIS_LISTEN_DUCK_BAR      the room(s) the soundbar stands in, comma list like WHERE (default: WHERE)
  JARVIS_LISTEN_DUCK_STATE    logs/listen_duck.json — what is turned down right now, so a Jarvis that
                              restarts in between (code change, crash) puts it back on the next start
"""
import os
import queue
import re
import threading
import time
import urllib.parse
import urllib.request

import json
import pathlib

import jarvis_log
import pc_link

log = jarvis_log.get(__name__)

ENABLED = os.environ.get("JARVIS_LISTEN_DUCK", "1").strip().lower() not in ("0", "false", "no", "off", "aus")
DUCK_PC = max(0.0, min(1.0, float(os.environ.get("JARVIS_LISTEN_DUCK_PC", "0.1") or 0)))
WHERE = [w.strip().lower() for w in os.environ.get("JARVIS_LISTEN_DUCK_WHERE", "wohnzimmer").split(",") if w.strip()]
MAX_S = float(os.environ.get("JARVIS_LISTEN_DUCK_MAX_S", "60"))
GRACE_S = 1.5        # after the satellite stops listening, before asking whether Jarvis answers
QUIET_S = 0.8        # Jarvis silent this long -> the answer is over
POLL_S = 0.25
SOUNDBAR = os.environ.get("JARVIS_SOUNDBAR_HOST", "").strip()
# 03.12.2026 the soundbar moved to the bedroom TV (optical in): the Fire TV's own volume over ADB no longer
# changes what comes out of the bar, so the bar has to be muted there, and no longer next to the PC.
BAR_ROOMS = [w.strip().lower() for w in os.environ.get("JARVIS_LISTEN_DUCK_BAR", "").split(",") if w.strip()] or WHERE
DUCK_PLAYER = max(0.0, min(1.0, float(os.environ.get("JARVIS_LISTEN_DUCK_PLAYER", "0.08") or 0)))
KNOB = 0.02          # further than this from DUCK_PLAYER afterwards: he turned it himself


def _players_cfg(text):
    out = {}
    for part in (text or "").split(","):
        room, _, eid = part.strip().partition("=")
        room, eid = room.strip().lower(), eid.strip()
        if room and re.fullmatch(r"media_player\.[a-z0-9_]+", eid):
            out.setdefault(room, []).append(eid)
    return out


PLAYERS = _players_cfg(os.environ.get("JARVIS_LISTEN_DUCK_PLAYERS", ""))
DUCK_TV = max(0.0, min(1.0, float(os.environ.get("JARVIS_LISTEN_DUCK_TV", "0.1") or 0)))
ADB = os.environ.get("JARVIS_ADB", "").strip()


def _tvs_cfg(text):
    out = {}
    for part in (text or "").split(","):
        room, _, host = part.strip().partition("=")
        room, host = room.strip().lower(), host.strip()
        if room and re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?", host):
            out.setdefault(room, []).append(host if ":" in host else host + ":5555")
    return out


TVS = _tvs_cfg(os.environ.get("JARVIS_LISTEN_DUCK_TVS", ""))
ROOT = pathlib.Path(__file__).resolve().parents[2]
STATE_FILE = pathlib.Path(os.environ.get("JARVIS_LISTEN_DUCK_STATE", ROOT / "logs" / "listen_duck.json"))
# Jarvis' own voice and system sounds are not the room's media
IGNORE = {p.strip().lower() for p in os.environ.get("JARVIS_PC_AUDIO_IGNORE", "python.exe,pythonw.exe").split(",")
          if p.strip()}

_LOCK = threading.Lock()
_STATE = {"who": set(), "pc": {}, "bar_muted": False, "players": {}, "tvs": {}, "timer": None, "cycle": 0}


_AREA = {}               # satellite -> (asked at, its Home Assistant area in lower case)
AREA_TTL_S = 600


def _area(satellite):
    """The satellite's area in Home Assistant, '' when unknown. Never raises."""
    at, area = _AREA.get(satellite, (0.0, ""))
    if time.time() - at < AREA_TTL_S:
        return area
    try:
        import jarvis_mcp as j
        req = urllib.request.Request(
            j.HA_URL + "/api/template", method="POST",
            data=json.dumps({"template": "{{ area_name('%s') or '' }}" % satellite.replace("'", "")}).encode(),
            headers={"Authorization": f"Bearer {j.HA_TOKEN}", "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            area = r.read(200).decode("utf-8", "replace").strip().lower()
    except Exception as e:  # noqa: BLE001 — HA not answering: what was known last stays
        log.debug("area: %s", str(e)[:120])
    _AREA[satellite] = (time.time(), area)
    return area


def _in(satellite, rooms):
    """Which of these rooms the satellite stands in: by its entity id, else by its area in HA."""
    # 20.11.2026: the re-flashed Voice PE came back as assist_satellite.home_assistant_voice_a1b2c3_… — no
    # room in its id any more, and nothing was turned down all evening. Its area in HA says where it stands.
    if not ENABLED or not satellite or not rooms:
        return []
    sat = satellite.lower()
    hit = [w for w in rooms if w in sat]
    if not hit:
        area = _area(satellite)
        hit = [w for w in rooms if area and w in area]
    return hit


def applies(satellite):
    """A satellite in the PC's room."""
    return bool(_in(satellite, WHERE))


def bar_here(satellite):
    """A satellite in the soundbar's room."""
    return bool(SOUNDBAR) and bool(_in(satellite, BAR_ROOMS))


def players_for(satellite):
    """The Home Assistant media players of the satellite's room."""
    return [eid for room in _in(satellite, list(PLAYERS)) for eid in PLAYERS[room]]


def tvs_for(satellite):
    """The Fire TVs (ADB addresses) of the satellite's room."""
    return [host for room in _in(satellite, list(TVS)) for host in TVS[room]]


# ---- the PC: per-app volume (pycaw), so his master volume is never touched

def _pc_sessions():
    """[(key, name, get(), set(v))] for every sound session of this PC."""
    try:
        import comtypes
        comtypes.CoInitialize()
    except Exception:  # noqa: BLE001 — already initialised in this thread
        pass
    from pycaw.pycaw import AudioUtilities
    out = []
    for s in AudioUtilities.GetAllSessions():
        name = (s.Process.name() if s.Process else "").lower()
        vol = s.SimpleAudioVolume
        out.append((s.ProcessId, name, vol.GetMasterVolume, lambda v, vol=vol: vol.SetMasterVolume(v, None)))
    return out


# The two steps that touch the PC's sound sessions carry everything they need, so on the server
# (JARVIS_PC=remote) they run in the PC agent while the bookkeeping (_STATE, the state file) stays here.

@pc_link.on_pc("listen_duck.sessions_down", offline=lambda *a, **k: {}, timeout=5)
def _sessions_down(already, factor, ignore):
    """Turn every session down that is not in `already`; -> {session key: volume before}."""
    done = {}
    known = {int(k) for k in already}
    for key, name, get, put in _pc_sessions():
        if not name or name in ignore or key in known:
            continue
        was = get()
        done[key] = was
        put(was * factor)
    return done


@pc_link.on_pc("listen_duck.sessions_up", timeout=5)      # Offline is raised: _pc_up keeps the volumes then
def _sessions_up(back):
    back = {int(k): float(v) for k, v in back.items()}
    for key, _name, _get, put in _pc_sessions():
        if key in back:
            put(back[key])


def _pc_down():
    if not DUCK_PC or DUCK_PC >= 1:
        return 0
    done = _sessions_down(list(_STATE["pc"]), DUCK_PC, sorted(IGNORE)) or {}
    _STATE["pc"].update({int(k): float(v) for k, v in done.items()})
    return len(done)


# Volumes the PC could not take back (asleep, or the agent not reconnected yet after a server restart):
# kept here and in the state file, put back as soon as the agent is there again. Before 25.11.2026 they
# were dropped, and Opera/YouTube stayed at 10 %.
_PC_LATER = {}


def _pc_up():
    back = _STATE["pc"]
    _STATE["pc"] = {}
    if not back:
        return
    try:
        _sessions_up(back)
    except (pc_link.Offline, pc_link.Failed) as e:
        _PC_LATER.update(back)
        log.info("PC nicht erreichbar (%s): %d Lautstärken kommen zurück, sobald er wieder da ist", str(e)[:60],
                 len(back))


def _pc_later():
    """pc_link.ON_CONNECT: the agent is back — the volumes it missed go back now."""
    if not _PC_LATER:
        return
    back = dict(_PC_LATER)
    try:
        _sessions_up(back)
    except (pc_link.Offline, pc_link.Failed) as e:
        log.info("PC-Lautstärken noch offen: %s", str(e)[:80])
        return
    for k in back:
        _PC_LATER.pop(k, None)
    _save()
    log.info("PC wieder da: %d Lautstärken zurückgestellt", len(back))


if pc_link.REMOTE and _pc_later not in pc_link.ON_CONNECT:
    pc_link.ON_CONNECT.append(_pc_later)


# ---- the soundbar: Samsung multiroom API (HW-J8500), the TV plays through it

# 07.12.2026: from 05.12. evening on the bar was never muted again while the bedroom TV ran (06.12. 00:10, 08:07,
# 23:37, TV on per its socket) and nobody saw why: every failure went to the debug log. The bar on Wi-Fi in the
# bedroom answers late now and then (1.5 s was the limit). Now: longer limit, a second try, the mute counts as ours
# before the call (a late mute is still taken back), the result is read back, and every miss is in the log.
BAR_TIMEOUT_S = 3.0


def _bar(cmd, *params):
    """One UIC command -> response text ('' when the soundbar is off or answers nothing)."""
    xml = f"<name>{cmd}</name>" + "".join(f'<p type="str" name="{k}" val="{v}"/>' for k, v in params)
    url = f"http://{SOUNDBAR}:55001/UIC?cmd=" + urllib.parse.quote(xml)
    with urllib.request.urlopen(url, timeout=BAR_TIMEOUT_S) as r:
        return r.read(4000).decode("utf-8", "replace")


def _bar_twice(cmd, *params):
    try:
        return _bar(cmd, *params)
    except Exception:  # noqa: BLE001 — once more; the second failure goes to the caller
        time.sleep(0.2)
        return _bar(cmd, *params)


def _bar_muted_now():
    """True / False, None when the bar does not answer."""
    try:
        return "<mute>on</mute>" in _bar_twice("GetMute")
    except Exception as e:  # noqa: BLE001
        log.info("Soundbar antwortet nicht (%s)", str(e)[:80])
        return None


def _bar_down(notes=None):
    """Mute the bar. -> True when Jarvis muted it (and will take it back)."""
    if not SOUNDBAR:
        return False
    was = _bar_muted_now()
    if was:
        if notes is not None:
            notes.append("Soundbar war schon stumm")
        return False                     # muted by him: leave it, and leave it muted afterwards
    _STATE["bar_muted"] = True           # before the call: a mute that arrives late is still taken back
    _bar_twice("SetMute", ("mute", "on"))
    if _bar_muted_now() is False:        # read back: the bar said ok but plays on -> once more
        _bar_twice("SetMute", ("mute", "on"))
    return True


def _bar_up():
    if _STATE["bar_muted"]:
        _STATE["bar_muted"] = False
        _bar_twice("SetMute", ("mute", "off"))
        if _bar_muted_now():             # still muted: once more, never leave his TV silent
            _bar_twice("SetMute", ("mute", "off"))


# ---- a room's speakers in Home Assistant (the bedroom Sonos)

def _ha(path, body=None):
    import jarvis_mcp as j
    req = urllib.request.Request(
        j.HA_URL + path, method="POST" if body is not None else "GET",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {j.HA_TOKEN}", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.loads(r.read() or b"null")


def _player(eid):
    """-> (state, volume level or None)."""
    st = _ha(f"/api/states/{eid}") or {}
    vol = (st.get("attributes") or {}).get("volume_level")
    return st.get("state"), (float(vol) if isinstance(vol, (int, float)) else None)


def _player_set(eid, vol):
    _ha("/api/services/media_player/volume_set", {"entity_id": eid, "volume_level": vol})


def _held_elsewhere(eid):
    # a HUD session (iPad on the Sonos) already holds this speaker down and will put it back itself
    try:
        import sonos
        return eid in sonos._HELD
    except Exception:  # noqa: BLE001
        return False


def _players_down(eids):
    done = []
    for eid in eids:
        if eid in _STATE["players"] or _held_elsewhere(eid):
            continue
        try:
            state, vol = _player(eid)
            if state != "playing" or vol is None or vol <= DUCK_PLAYER + KNOB:
                continue                 # silent, or quiet enough already
            _player_set(eid, DUCK_PLAYER)
            _STATE["players"][eid] = vol
            done.append(eid)
        except Exception as e:  # noqa: BLE001 — HA or the speaker not answering: the others still go down
            log.debug("%s: %s", eid, str(e)[:120])
    return done


def _players_up():
    back = _STATE["players"]
    _STATE["players"] = {}
    for eid, was in back.items():
        try:
            _state, vol = _player(eid)
            if vol is not None and abs(vol - DUCK_PLAYER) > KNOB:
                continue                 # turned by hand meanwhile: that is the volume wanted now
            _player_set(eid, was)
        except Exception as e:  # noqa: BLE001
            log.warning("%s zurück: %s", eid, str(e)[:120])


# ---- a Fire TV over ADB (the bedroom TV: in HA only as an Alexa device, without a volume)

def _adb(host, script, timeout=4):
    import shutil
    import subprocess
    import hostos
    exe = ADB or shutil.which("adb") or "adb"

    def run(*a, t=timeout):
        return subprocess.run([exe, *a], capture_output=True, text=True, timeout=t, **hostos.QUIET)

    try:
        r = run("-s", host, "shell", script)
        stale = r.returncode != 0 and ("not found" in r.stderr or "offline" in r.stderr or "closed" in r.stderr)
    except subprocess.TimeoutExpired:
        # 07.12.2026: after the TV slept, the old link can hang instead of failing -> drop it and connect anew
        r, stale = None, True
    if stale:
        try:
            run("disconnect", host, t=2)
        except subprocess.TimeoutExpired:
            pass
        run("connect", host, t=4)        # the TV slept or adb restarted: connect once, then again
        r = run("-s", host, "shell", script)
    if r.returncode != 0:
        raise OSError((r.stderr or r.stdout).strip()[:120] or f"adb {r.returncode}")
    return r.stdout


_TV_READ = "dumpsys power | grep -m1 mWakefulness=; dumpsys audio | grep -A6 '^- STREAM_MUSIC:'"


def _tv(host):
    """-> (awake, music volume or None)."""
    out = _adb(host, _TV_READ)
    m = re.search(r"streamVolume:(\d+)", out)
    # "Dreaming" is the screensaver: the TV is on and may still play music
    return bool(re.search(r"mWakefulness=(Awake|Dreaming)", out)), (int(m.group(1)) if m else None)


def _tv_set(host, vol):
    _adb(host, f"cmd media_session volume --stream 3 --set {int(vol)} >/dev/null 2>&1")


def _tvs_down(hosts):
    done = []
    for host in hosts:
        if host in _STATE["tvs"] or not DUCK_TV or DUCK_TV >= 1:
            continue
        try:
            awake, vol = _tv(host)
            low = max(1, round((vol or 0) * DUCK_TV))
            if not awake or vol is None or vol <= low:
                continue                 # off, or quiet enough already
            _tv_set(host, low)
            _STATE["tvs"][host] = [vol, low]
            done.append(f"TV {host.split(':')[0]}")
        except Exception as e:  # noqa: BLE001 — TV off or not on the network
            log.info("TV %s nicht leiser: %s", host, str(e)[:120])
    return done


def _tvs_up():
    back = _STATE["tvs"]
    _STATE["tvs"] = {}
    for host, (was, low) in back.items():
        try:
            _awake, vol = _tv(host)
            if vol is not None and vol != low:
                continue                 # turned with the remote meanwhile: his volume stays
            _tv_set(host, was)
        except Exception as e:  # noqa: BLE001
            log.warning("tv %s zurück: %s", host, str(e)[:120])


def _save():
    # 19.11.2026 09:41: Jarvis restarted while the PC was turned down, and Opera stayed at 10 %
    try:
        pc = {**_PC_LATER, **_STATE["pc"]}          # still owed to the PC counts as turned down
        if pc or _STATE["bar_muted"] or _STATE["players"] or _STATE["tvs"]:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({"pc": {str(k): v for k, v in pc.items()},
                                              "bar_muted": _STATE["bar_muted"], "bar": SOUNDBAR,
                                              "players": _STATE["players"], "tvs": _STATE["tvs"]}),
                                  encoding="utf-8")
        else:
            STATE_FILE.unlink(missing_ok=True)
    except OSError as e:
        log.warning("state: %s", str(e)[:120])


def recover():
    """At start: whatever an earlier Jarvis left turned down goes back. Never raises."""
    try:
        left = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    with _LOCK:
        if _STATE["who"]:
            return False
        _STATE["pc"] = {int(k): float(v) for k, v in (left.get("pc") or {}).items()}
        _STATE["bar_muted"] = bool(left.get("bar_muted")) and left.get("bar") == SOUNDBAR
        _STATE["players"] = {str(k): float(v) for k, v in (left.get("players") or {}).items()}
        _STATE["tvs"] = {str(k): [int(v[0]), int(v[1])] for k, v in (left.get("tvs") or {}).items()}
        try:
            _pc_up()
        except Exception as e:  # noqa: BLE001
            log.warning("pc zurück: %s", str(e)[:120])
        try:
            _bar_up()
        except Exception as e:  # noqa: BLE001
            log.warning("soundbar zurück: %s", str(e)[:120])
        _players_up()
        _tvs_up()
        _STATE["pc"], _STATE["bar_muted"], _STATE["players"], _STATE["tvs"] = {}, False, {}, {}
        _save()
    log.info("Lautstärke nach Neustart zurückgestellt")
    return True


# ---- start / end

def _jarvis_talking():
    """A satellite question is still being answered, or Jarvis' voice still plays on a room speaker."""
    import remote_ask
    import satellite_followup
    if satellite_followup.pending():     # Jarvis asked back: the mic opens again in a moment
        return True
    with remote_ask._ACTIVE_LOCK:
        if remote_ask._ACTIVE["asks"] or remote_ask._ACTIVE["voices"]:
            return True
    import alexa_voice
    import sonos
    for out in sonos.outputs():
        eid = out["id"]
        if (alexa_voice.speaking(eid) if alexa_voice.is_alexa(eid) else sonos.speaking(eid)):
            return True
    return False


def start(satellite):
    """The satellite began listening. Never raises."""
    here, bar, players, tvs = applies(satellite), bar_here(satellite), players_for(satellite), tvs_for(satellite)
    if not here and not bar and not players and not tvs:
        return []
    done = []
    with _LOCK:
        _STATE["cycle"] += 1
        _STATE["who"].add(satellite)
        if here:
            try:
                n = _pc_down()           # sessions already turned down (still waiting for the answer) stay as they are
                if n:
                    done.append(f"PC x{n}")
            except Exception as e:  # noqa: BLE001 — no pycaw / not Windows: nothing to turn down
                log.debug("pc: %s", str(e)[:120])
        notes, bar_done, bar_job = [], [], None
        if bar and not _STATE["bar_muted"]:
            def _bar_job():
                try:
                    if _bar_down(notes):
                        bar_done.append("Soundbar stumm")
                except Exception as e:  # noqa: BLE001 — soundbar off or not on the network
                    notes.append(f"Soundbar: {str(e)[:80]}")
            # alongside the TV and the speakers: a bar that answers late must not hold them up
            bar_job = threading.Thread(target=_bar_job, daemon=True, name="listen-duck-bar")
            bar_job.start()
        rest = _players_down(players) + _tvs_down(tvs)
        if bar_job:
            bar_job.join(4 * BAR_TIMEOUT_S)
        done += bar_done + rest
        _save()
        if _STATE["timer"]:
            _STATE["timer"].cancel()
        t = threading.Timer(MAX_S, lambda: _restore("Sicherheitsgrenze"))
        t.daemon = True
        _STATE["timer"] = t
        t.start()
    if done or notes:
        log.info("%s hört zu: leiser %s%s", satellite, ", ".join(done) or "nichts",
                 f" ({'; '.join(notes)})" if notes else "")
    return done


def _restore(why=""):
    with _LOCK:
        _STATE["who"].clear()
        _STATE["cycle"] += 1             # a release still waiting for the answer gives up
        t, _STATE["timer"] = _STATE["timer"], None
        if t and t is not threading.current_thread():
            t.cancel()
        try:
            _pc_up()
        except Exception as e:  # noqa: BLE001
            log.warning("pc zurück: %s", str(e)[:120])
        try:
            _bar_up()
        except Exception as e:  # noqa: BLE001
            log.warning("soundbar zurück: %s", str(e)[:120])
        _players_up()
        _tvs_up()
        _STATE["pc"], _STATE["bar_muted"], _STATE["players"], _STATE["tvs"] = {}, False, {}, {}
        _save()
    if why:
        log.info("Lautstärke zurück (%s)", why)
    return True


def _release(cycle):
    # Alexa keeps her music down until she has answered: the room stays quiet while Jarvis thinks and speaks
    # (19.11.2026, Nutzer' test: YouTube came back the moment he stopped talking and drowned the Echo)
    time.sleep(GRACE_S)                  # the question reaches /api/ask a moment after the satellite stops
    quiet_since = None
    while True:
        with _LOCK:
            if _STATE["cycle"] != cycle:
                return False             # listening again, or already restored
        try:
            talking = _jarvis_talking()
        except Exception as e:  # noqa: BLE001 — no speaker info: don't hold the room hostage
            log.debug("talking: %s", str(e)[:120])
            talking = False
        now = time.time()
        if talking:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = now
        elif now - quiet_since >= QUIET_S:
            with _LOCK:
                if _STATE["cycle"] != cycle:
                    return False
            return _restore()
        time.sleep(POLL_S)


def end(satellite):
    """The satellite stopped listening: everything back once Jarvis has answered. Never raises."""
    with _LOCK:
        if satellite not in _STATE["who"]:
            return False
        _STATE["who"].discard(satellite)
        if _STATE["who"]:
            return False
        cycle = _STATE["cycle"]
    threading.Thread(target=_release, args=(cycle,), daemon=True, name="listen-duck-release").start()
    return True


def on_change(data):
    """ha_events hands over every assist_satellite.* state change (via satellite_quiet)."""
    eid = str((data or {}).get("entity_id") or "")
    if not eid.startswith("assist_satellite."):
        return
    new = ((data.get("new_state") or {}).get("state")) or ""
    old = ((data.get("old_state") or {}).get("state")) or ""
    if new == "listening" and old != "listening":
        _queue(start, eid)
    elif old == "listening" and new != "listening":
        _queue(end, eid)


_JOBS = queue.Queue()


def _worker():
    while True:
        fn, eid = _JOBS.get()
        try:
            fn(eid)
        except Exception as e:  # noqa: BLE001 — start/end never raise, but the worker must survive anyway
            log.warning("listen_duck: %s", str(e)[:120])
        finally:
            _JOBS.task_done()


def _queue(fn, eid):
    # one worker in arrival order: a short "listening" must never be ended before it was started
    if not _STATE.get("worker"):
        _STATE["worker"] = threading.Thread(target=_worker, daemon=True, name="listen-duck")
        _STATE["worker"].start()
    _JOBS.put((fn, eid))


def reset():
    """For the tests."""
    with _LOCK:
        if _STATE["timer"]:
            _STATE["timer"].cancel()
        _STATE.update(who=set(), pc={}, bar_muted=False, players={}, tvs={}, timer=None, cycle=_STATE["cycle"] + 1)
