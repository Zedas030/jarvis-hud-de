"""
Jarvis' own voice on the living-room soundbar (Samsung HW-J8500, multiroom API on :55001).

Nutzer, 26.11.2026: the soundbar hangs on the LAN now and Jarvis runs on the server — the answers in the living room
should come from the soundbar, not from the Echo's Alexa voice. The soundbar has no Home Assistant entity; it is
reached directly:

  SetUrlPlayback   the bar fetches a clip from the server's clip server (sonos.py, port 8723, LAN only) and plays
                   it; it switches itself to its Wi-Fi source and unmutes for that. Measured 26.11.2026: the fetch
                   comes 0.9 s after the call; resume=1 does NOT bring the old source back (it stayed on Wi-Fi).
  SetFunc          so the source it had before (TV over HDMI/optical, Bluetooth) is set back here, with the volume
                   and the mute it had; music Spotify played on the bar is handed back to it (spotify.transfer).

The bar plays one URL at a time and cuts the running one for a new one, and it did not play an endless live stream
(test 17.11.2026). So every sentence is a clip of its own: the first starts at once, sentences that arrive while one
plays wait and go out together as one clip when it has ended. The voice comes a sentence later than on the Sonos.

  JARVIS_SOUNDBAR_HOST         the bar's address (also listen_duck.py); empty = off
  JARVIS_SOUNDBAR_ROOM         Wohnzimmer — the room it stands in (config/home.json → speakers → <room> →
                               "voice": "soundbar" makes it that room's speaker; the Echo stays the stand-in)
  JARVIS_SOUNDBAR_VOLUME       30 (0-100; 10 and 20 were too quiet, Nutzer 26.11.2026), _LATE 18 from 22 o'clock,
                               _NIGHT 8 after "Gute Nacht"
  JARVIS_SOUNDBAR_MUSIC_MAX    9 — music on the bar never louder than this (Nutzer, 26.11.2026: "nie über 9", the flat
                               booms): after Jarvis spoke the volume goes back to what it was, at most this, before
                               the music plays on; and for a while after any Spotify start/move/volume change the bar
                               is held at or below it (guard_music)
  JARVIS_SOUNDBAR_LEAD_S       0.8 s of silence before the first sentence (0.4 s before later ones): the bar swallowed
                               the first words while it switched its source (first real test 26.11.2026)
  JARVIS_SOUNDBAR_STATE        logs/soundbar.json — the bar's state before an answer, put back after a restart
"""
import json
import os
import pathlib
import re
import threading
import time
import urllib.parse
import urllib.request

import jarvis_log

log = jarvis_log.get(__name__)

ROOT = pathlib.Path(__file__).resolve().parents[2]
HOST = os.environ.get("JARVIS_SOUNDBAR_HOST", "").strip()
ROOM = os.environ.get("JARVIS_SOUNDBAR_ROOM", "Wohnzimmer").strip()
VOLUME = int(os.environ.get("JARVIS_SOUNDBAR_VOLUME", "30") or 30)
LATE_VOLUME = int(os.environ.get("JARVIS_SOUNDBAR_LATE_VOLUME", "18") or 0)
NIGHT_VOLUME = int(os.environ.get("JARVIS_SOUNDBAR_NIGHT_VOLUME", "8") or 8)
MUSIC_MAX = int(os.environ.get("JARVIS_SOUNDBAR_MUSIC_MAX", "9") or 9)
GUARD_S = 20.0           # Spotify applies its own volume a moment after the start
GUARD_EVERY_S = 0.5
LEAD_SILENCE_S = float(os.environ.get("JARVIS_SOUNDBAR_LEAD_S", "0.8") or 0)
NEXT_SILENCE_S = min(LEAD_SILENCE_S, 0.4)
STATE_FILE = pathlib.Path(os.environ.get("JARVIS_SOUNDBAR_STATE", ROOT / "logs" / "soundbar.json"))
ID = "soundbar.samsung"
LEAD_S = 1.2             # call → fetch (0.9 s measured) → first sound
GAP_S = 0.25             # after a clip's end before the next one may cut in
# Nothing more to say this long after the last clip: the old source comes back. 1 s flipped the bar back to
# Bluetooth and again to Wi-Fi twice within one answer (26.11.2026 13:28: the next sentence came 7 s later). While a
# satellite's answer is still being written it stays on Wi-Fi up to ANSWER_HOLD_S.
IDLE_S = 4.0
ANSWER_HOLD_S = 25.0
WIFI_WAKE_S = 3.0        # after switching to Wi-Fi before Spotify Connect answers there
HUSH_MAX_S = 30
AVAILABLE_TTL_S = 15
TIMEOUT = 2.5
SOURCE_WAIT_S = 1.0      # the bar takes the old source before it takes a volume for it
# Measured 26.11.2026 14:30 with Spotify playing: the UIC pause does not stop Spotify, the CP channel's pause does
# (and says so); after that, and after any clip of Jarvis, neither the bar's "play" nor Spotify's resume brings the
# sound back — only Bluetooth and back to Wi-Fi, then a fresh load from Spotify (what switching the device away
# and back in the app does).
PAUSE_CONFIRM_S = 2.5    # the bar must report the music paused within this, or the voice stays quiet
RAISE_WAIT_S = 3.0       # ... and report Jarvis' clip as the one playing, before the volume goes up
CYCLE_BT_S = 2.0
CYCLE_WIFI_S = 4.0

_LOCK = threading.Lock()
# stuck: the bar's player was taken by a clip or a pause since the last Bluetooth-and-back; Spotify started there
# stays silent until unstick() (26.11.2026 14:50: a fresh start of the liked songs, no sound). Unknown at start.
_S = {"session": None, "hushed": 0.0, "checked": 0.0, "up": False, "stuck": True}


def configured():
    return bool(HOST)


def is_bar(eid):
    return eid == ID


def label():
    return f"Soundbar {ROOM}"


def outputs():
    return [{"id": ID, "label": label()}] if configured() else []


# ── the multiroom API ─────────────────────────────────────────
def _uic(cmd, *params, raw=""):
    """One command -> the answer text. Raises when the bar does not answer."""
    xml = f"<name>{cmd}</name>" + raw + "".join(f'<p type="{t}" name="{k}" val="{v}"/>' for t, k, v in params)
    with urllib.request.urlopen(f"http://{HOST}:55001/UIC?cmd=" + urllib.parse.quote(xml), timeout=TIMEOUT) as r:
        return r.read(8000).decode("utf-8", "replace")


def _cpm(cmd, *params):
    """The bar's content-provider channel (Spotify on the bar): same call, other path."""
    xml = f"<name>{cmd}</name>" + "".join(f'<p type="{t}" name="{k}" val="{v}"/>' for t, k, v in params)
    with urllib.request.urlopen(f"http://{HOST}:55001/CPM?cmd=" + urllib.parse.quote(xml), timeout=TIMEOUT) as r:
        return r.read(8000).decode("utf-8", "replace")


def _cp_playing():
    """Spotify (the bar's content provider) plays right now, by the bar's own word."""
    try:
        return _tag(_cpm("GetRadioInfo"), "playstatus") == "play"
    except Exception:  # noqa: BLE001
        return False


def _tag(text, name):
    m = re.search(rf"<{name}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{name}>", text or "", re.S)
    return m.group(1).strip() if m else ""


def snapshot():
    """{"function", "submode", "volume", "mute"} as the bar is now."""
    func = _uic("GetFunc")
    vol = _tag(_uic("GetVolume"), "volume")
    return {"function": _tag(func, "function"), "submode": _tag(func, "submode"),
            "volume": int(vol) if vol.isdigit() else None, "mute": _tag(_uic("GetMute"), "mute") == "on"}


def available():
    """The bar answers (checked at most every AVAILABLE_TTL_S). Off the network → the Echo speaks instead."""
    if not configured():
        return False
    now = time.time()
    with _LOCK:
        if _S["session"] is not None or now - _S["checked"] < AVAILABLE_TTL_S:
            return _S["up"] or _S["session"] is not None
    try:
        up = bool(_tag(_uic("GetFunc"), "function"))
    except Exception:  # noqa: BLE001
        up = False
    with _LOCK:
        _S.update(checked=now, up=up)
    return up


PLAY_CONFIRM_S = 3.0


def _is_event(r):
    """The answer is an event the bar sent on its own ("PausePlaybackEvent" after Spotify was paused), not the
    reply to the command — its result says nothing about the clip."""
    return bool(re.search(r"<method>\w*Event</method>", r or ""))


def _play_url(url, expect_s=None):
    _S["stuck"] = True

    def send():
        return _uic("SetUrlPlayback", ("dec", "buffersize", 0), ("dec", "seektime", 0), ("dec", "resume", 0),
                    raw=f'<p type="cdata" name="url" val="empty"><![CDATA[{url}]]></p>')

    r = send()
    # The bar sometimes answers with an event of its own ("PausePlaybackEvent", when Spotify had just been paused)
    # instead of the command's reply — even one with result="ng" (27.11.2026 08:52, the answer was lost). Such an
    # answer is no verdict: the bar is asked whether the clip runs, and given the URL once more if not.
    if _is_event(r):
        if expect_s is None or _clip_confirmed(expect_s):
            return
        log.info("Soundbar: Satz nach %s nicht gestartet, zweiter Versuch", _tag(r, "method"))
        r = send()
        if _is_event(r):
            if _clip_confirmed(expect_s):
                return
            raise OSError(f"SetUrlPlayback: Satz läuft nicht ({_tag(r, 'method')})")
    if 'result="ng"' in r or not r.strip():
        raise OSError(f"SetUrlPlayback: {re.sub(r'<speakerip>.*?</speakerip>', '', r)[:300]}")


def _clip_confirmed(expect_s):
    end = time.time() + PLAY_CONFIRM_S
    while time.time() < end:
        if _clip_running(expect_s):
            return True
        time.sleep(0.15)
    return False


def with_silence(data, mime, seconds):
    """The clip with `seconds` of silence in front (MP3 frames of its own format; the ID3 tag goes, it would sit
    in the middle). Other formats and clips without a frame stay as they are."""
    import sonos
    if seconds <= 0 or mime != "audio/mpeg":
        return data
    body = sonos._skip_id3(data)
    info = sonos._mp3_frame(body)
    if not info:
        return data
    bps, frame = info
    per_frame = len(frame) * 8 / bps
    return frame * max(1, round(seconds / per_frame)) + body


def _answer_running():
    """A satellite's question is still being answered (remote_ask): more sentences may come."""
    try:
        import remote_ask
        with remote_ask._ACTIVE_LOCK:
            return bool(remote_ask._ACTIVE["asks"] or remote_ask._ACTIVE["voices"])
    except Exception:  # noqa: BLE001
        return False


def is_spotify_name(name):
    return configured() and bool(name) and str(name).lower() == _spotify_name().lower()


def _pause_music(spotify_name):
    """Music on the bar stops before Jarvis speaks and only plays on when he is done (_restore). -> True when the
    bar reports it paused. The UIC pause alone left Spotify playing, and the volume then went to 30 over the music
    (26.11.2026 14:30, "die ganze Wohnung hat vibriert"); the CP channel's pause stops it. Spotify is paused in its
    own session too, so its position waits for the fresh load afterwards."""
    _S["stuck"] = True
    for call in (lambda: _cpm("SetPlaybackControl", ("str", "playbackcontrol", "pause")),
                 lambda: _uic("SetPlaybackControl", ("str", "playbackcontrol", "pause"))):
        try:
            call()
        except Exception as e:  # noqa: BLE001
            log.debug("pause: %s", str(e)[:120])
    if spotify_name:
        try:
            import spotify
            code, _ = spotify._api("PUT", "/me/player/pause")
            if not spotify._ok(code):
                log.warning("Spotify-Pause vor der Antwort: HTTP %s", code)
        except Exception as e:  # noqa: BLE001
            log.warning("Spotify-Pause vor der Antwort: %s", str(e)[:120])
    end = time.time() + PAUSE_CONFIRM_S
    while _cp_playing():
        if time.time() > end:
            return False
        time.sleep(0.15)
    return True


def _clip_running(expect_s):
    """The bar plays a clip of about this length (Jarvis' own, not the music) on its Wi-Fi source."""
    try:
        if _tag(_uic("GetFunc"), "function") != "wifi":
            return False
        t = _uic("GetCurrentPlayTime")
        length, played = _tag(t, "timelength"), _tag(t, "playtime")
        return length.isdigit() and abs(int(length) - expect_s) <= 1.5 and played.isdigit() and int(played) <= expect_s + 1
    except Exception:  # noqa: BLE001
        return False


def _raise_safely(vol, expect_s):
    """Up to the voice's volume only once the bar says the music is not playing and Jarvis' clip is. Never on a
    guess: a quiet Jarvis is wrong, a booming flat is worse (Nutzer, 26.11.2026). -> True when raised."""
    end = time.time() + RAISE_WAIT_S
    while time.time() < end:
        if not _cp_playing() and _clip_running(expect_s):
            _uic("SetVolume", ("dec", "volume", vol))
            return True
        time.sleep(0.15)
    log.warning("Soundbar: Musik nicht sicher aus oder Satz nicht bestätigt, Lautstärke bleibt unten")
    return False


def unstick(volume=None):
    """Bluetooth and back to Wi-Fi: frees the bar's player for Spotify after a clip or a pause (see PAUSE_CONFIRM_S).
    The volume goes to `volume` (at most MUSIC_MAX) before and after, so nothing starts loud."""
    vol = _music_volume(volume)
    _uic("SetVolume", ("dec", "volume", vol))
    _uic("SetFunc", ("str", "function", "bt"))
    time.sleep(CYCLE_BT_S)
    _uic("SetFunc", ("str", "function", "wifi"))
    time.sleep(CYCLE_WIFI_S)
    _uic("SetVolume", ("dec", "volume", vol))
    _S["stuck"] = False
    log.info("Soundbar frei für Spotify (Bluetooth und zurück, Lautstärke %s)", vol)


def ready_for_spotify():
    """Before Spotify starts or moves onto the bar: its Wi-Fi source, a free player, at most MUSIC_MAX. Bluetooth/TV
    gave 404, a player stuck after a clip gave silence. Not while Jarvis speaks there (his restore does it).
    -> True when something had to be done."""
    if not configured() or speaking():
        return False
    try:
        func = _tag(_uic("GetFunc"), "function")
        if func == "wifi" and not _S["stuck"]:
            return False
        vol = _tag(_uic("GetVolume"), "volume")
        unstick(int(vol) if vol.isdigit() else None)
        return True
    except Exception as e:  # noqa: BLE001
        log.debug("ready: %s", str(e)[:120])
        return False


_GUARD = {"until": 0.0, "thread": None}


def _clamp_once():
    """The bar on its Wi-Fi source (music) and louder than MUSIC_MAX -> down to MUSIC_MAX. Not while Jarvis speaks
    on it (his voice is meant to be louder). -> the volume it set, or None."""
    if speaking():
        return None
    try:
        if _tag(_uic("GetFunc"), "function") != "wifi":
            return None
        vol = _tag(_uic("GetVolume"), "volume")
        if vol.isdigit() and int(vol) > MUSIC_MAX:
            _uic("SetVolume", ("dec", "volume", MUSIC_MAX))
            log.info("Soundbar-Musik von %s auf %s begrenzt", vol, MUSIC_MAX)
            return MUSIC_MAX
    except Exception as e:  # noqa: BLE001
        log.debug("clamp: %s", str(e)[:120])
    return None


def guard_music(seconds=GUARD_S):
    """For `seconds` from now the bar's music volume is held at or below MUSIC_MAX (one watcher thread)."""
    if not configured() or MUSIC_MAX <= 0:
        return
    with _LOCK:
        _GUARD["until"] = max(_GUARD["until"], time.time() + seconds)
        t = _GUARD["thread"]
        if t is not None and t.is_alive():
            return

        def watch():
            while time.time() < _GUARD["until"]:
                _clamp_once()
                time.sleep(GUARD_EVERY_S)
        t = threading.Thread(target=watch, daemon=True, name="soundbar-guard")
        _GUARD["thread"] = t
    t.start()


def wake_for_spotify():
    """Spotify Connect on the bar answers play with 404 while the bar sits on Bluetooth or the TV (26.11.2026:
    "Musik an" three times "nicht gestartet", Spotify's own wake-up did not help). Its Wi-Fi source first.
    -> True when it was switched."""
    if not configured():
        return False
    try:
        if _tag(_uic("GetFunc"), "function") == "wifi":
            return False
        vol = _tag(_uic("GetVolume"), "volume")
        if vol.isdigit() and int(vol) > MUSIC_MAX:
            _uic("SetVolume", ("dec", "volume", MUSIC_MAX))     # before the music, not after
        _uic("SetFunc", ("str", "function", "wifi"))
    except Exception as e:  # noqa: BLE001
        log.debug("wifi: %s", str(e)[:120])
        return False
    log.info("Soundbar auf WLAN geschaltet, damit Spotify sie erreicht")
    time.sleep(WIFI_WAKE_S)
    return True


def voice_volume(quiet=False, now=None):
    if quiet:
        return NIGHT_VOLUME
    import sonos
    if LATE_VOLUME > 0 and sonos._late(now):
        return min(VOLUME, LATE_VOLUME)
    return VOLUME


# ── what was playing before: Spotify on the bar ──────────────
def _spotify_name():
    import speakers
    try:
        _name, device, _player = speakers.spotify_device(ROOM)
    except Exception:  # noqa: BLE001
        device = None
    return device or ROOM


def _spotify_on_bar():
    """Spotify plays on the bar right now (or the wake word holds it there) -> spotify.playback() of it (where to
    start again afterwards), else None."""
    try:
        import spotify
        if not spotify.configured():
            return None
        st = spotify.playback()
        if not st:
            return None
        held = spotify._HELD.get("device") is not None and spotify._HELD.get("device") == st.get("device_id")
        return st if (st["playing"] or held) and is_spotify_name(st.get("device_name")) else None
    except Exception as e:  # noqa: BLE001
        log.debug("spotify: %s", str(e)[:120])
        return None


def _save(before):
    try:
        if before:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps(dict(before, host=HOST)), encoding="utf-8")
        else:
            STATE_FILE.unlink(missing_ok=True)
    except OSError as e:
        log.warning("state: %s", str(e)[:120])


def _music_volume(vol):
    return MUSIC_MAX if vol is None else min(int(vol), MUSIC_MAX)


def _restore(before):
    """The bar as it was before Jarvis spoke: source, volume, mute; Spotify plays on where it was — the volume
    first and never above MUSIC_MAX for music, so the music does not start at the voice's 30."""
    if not before:
        return
    try:
        if before.get("function") and before["function"] != "wifi":
            _uic("SetFunc", ("str", "function", before["function"]))
            time.sleep(SOURCE_WAIT_S)
            if before.get("volume") is not None:
                _uic("SetVolume", ("dec", "volume", int(before["volume"])))
        else:
            # the bar's player is stuck after Jarvis' clip: Bluetooth and back frees it, at the music's volume
            unstick(before.get("volume"))
            if before.get("spotify"):
                import spotify
                # a fresh load, not a transfer: the bar's own player took over while Jarvis spoke and ignores a
                # plain "play" — Spotify said "läuft" and the bar stayed silent (26.11.2026)
                if not spotify.reload(before["spotify"]):
                    ok, why = spotify.transfer(before["spotify"].get("device_name") or _spotify_name())
                    if not ok:
                        log.warning("Spotify zurück: %s", why)
        if before.get("mute"):
            _uic("SetMute", ("str", "mute", "on"))
        log.info("Soundbar zurück: %s, Lautstärke %s%s", before.get("function"), before.get("volume"),
                 ", Spotify weiter" if before.get("spotify") else "")
    except Exception as e:  # noqa: BLE001 — the bar went off meanwhile: nothing to put back
        log.warning("Soundbar zurück: %s", str(e)[:120])
    _save(None)


def recover():
    """At start: a Jarvis that restarted while speaking left the bar on Wi-Fi at voice volume. Never raises."""
    try:
        left = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if left.get("host") != HOST or not configured():
        _save(None)
        return False
    _restore(left)
    log.info("Soundbar nach Neustart zurückgestellt (%s)", left.get("function"))
    return True


# ── one answer: a session from the first clip until the old source is back ──
class _Session:
    def __init__(self, quiet):
        self.queue = []                  # (bytes, mime, text) waiting for the running clip to end
        self.busy_until = 0.0            # when the clip on the bar has finished
        self.stopped = False
        self.quiet = quiet
        self.before = None
        self.raised = False              # the voice's volume is set (only once music off and the clip confirmed)
        self.cond = threading.Condition(_LOCK)
        self.done = threading.Event()   # the old source is back (a new answer waits for that before its snapshot)

    def start(self, data, mime, text):
        """Snapshot, voice volume, first clip — synchronously, so a dead bar is a Fallback for this sentence."""
        before = snapshot()
        if before.get("function") == "wifi":
            before["spotify"] = _spotify_on_bar()
        try:
            import listen_duck           # muted while the satellite listened: that is not his mute
            if listen_duck._STATE.get("bar_muted"):
                before["mute"] = True
        except Exception:  # noqa: BLE001
            pass
        self.before = before
        _save(before)
        try:
            if before.get("function") == "wifi" and not _pause_music(before.get("spotify")):
                log.warning("Soundbar: Musik ließ sich nicht anhalten")
            # Clip first, voice volume after, and only once the bar confirms the music is off and the clip plays:
            # the music played at 30 before (Nutzer, 26.11.2026: "die ganze Wohnung pumpt"). The clip starts with
            # LEAD_SILENCE_S of silence, so the volume is up before the first word.
            expect = self._clip(data, mime, text, LEAD_SILENCE_S)
            vol = voice_volume(self.quiet)
            self.raised = _raise_safely(vol, expect)
        except Exception:
            _restore(before)
            raise
        log.info("Soundbar spricht (vorher %s, Lautstärke %s → %s)", before.get("function"), before.get("volume"),
                 vol if self.raised else "unverändert")
        threading.Thread(target=self._run, daemon=True, name="soundbar").start()

    def _clip(self, data, mime, text, silence=NEXT_SILENCE_S):
        """-> the clip's length in seconds."""
        import sonos
        data = with_silence(data, mime, silence)
        length = sonos.duration(data, mime, text)
        _play_url(f"{sonos.start()}/sonos/{sonos._keep(data, mime)}", length)
        self.busy_until = time.time() + LEAD_S + length
        return length

    def _run(self):
        import sonos
        while True:
            with _LOCK:
                parts = []
                while not self.stopped:
                    now = time.time()
                    wait = self.busy_until + GAP_S - now
                    if wait <= 0 and _S["hushed"] <= now:
                        if self.queue:
                            parts, self.queue = self.queue, []
                            break
                        idle = now - self.busy_until
                        if idle > IDLE_S and not (idle < ANSWER_HOLD_S and _answer_running()):
                            self.stopped = True          # closing: a sentence from now on waits for the restore
                            break
                    self.cond.wait(max(0.05, min(wait if wait > 0 else 0.25, 1.0)))
            if not parts:
                break
            mime = parts[0][1]
            same = [p for p in parts if p[1] == mime]
            rest = [p for p in parts if p[1] != mime]
            data = same[0][0] + b"".join(sonos._skip_id3(p[0]) for p in same[1:]) if mime == "audio/mpeg" \
                else same[0][0]
            with _LOCK:
                self.queue = (same[1:] if mime != "audio/mpeg" else []) + rest + self.queue
            try:
                expect = self._clip(data, mime, " ".join(p[2] for p in same))
                if not self.raised:
                    self.raised = _raise_safely(voice_volume(self.quiet), expect)
            except Exception as e:  # noqa: BLE001 — the bar went away mid-answer: the rest is lost, the source comes back
                log.warning("Soundbar: %s", str(e)[:120])
                break
        with _LOCK:
            self.stopped = True
        _restore(self.before)
        with _LOCK:
            if _S["session"] is self:
                _S["session"] = None
        self.done.set()

    def left(self):
        import sonos
        queued = sum(sonos.duration(d, m, t) for d, m, t in self.queue)
        return max(0.0, self.busy_until - time.time()) + queued + (LEAD_S if self.queue else 0)


def say(chunks, mime, text="", quiet=False):
    """One sentence on the bar; -> seconds until it has finished. Raises (sonos.Fallback by the caller) when the
    answer cannot start. Joins the answer still running there."""
    data = b"".join(c for c in chunks if c)
    if not data:
        return 0.0
    while True:
        with _LOCK:
            s = _S["session"]
            if s is not None and not s.stopped:
                s.queue.append((data, mime, text))
                s.cond.notify_all()
                return round(s.left(), 1)
            if s is None:
                s = _Session(quiet)
                _S["session"] = s
                break
        s.done.wait(8)                   # the last answer is still putting the old source back
        with _LOCK:
            if _S["session"] is s:       # a restore that hangs does not block the voice for good
                _S["session"] = None
    try:
        s.start(data, mime, text)
    except Exception as e:
        log.warning("Soundbar: Start fehlgeschlagen: %s", str(e)[:160])
        with _LOCK:
            s.stopped = True
            if _S["session"] is s:
                _S["session"] = None
            _S.update(up=False, checked=time.time())
        s.done.set()
        raise
    return round(s.left(), 1)


def play(data, mime, text="", quiet=False):
    return say([data], mime, text, quiet)


def stop(hold=False):
    """Talked over: the clip stops, nothing queued is said. hold=True keeps further sentences back (sonos.stop)."""
    with _LOCK:
        s = _S["session"]
        now = time.time()
        _S["hushed"] = now + HUSH_MAX_S if hold else 0.0
        if not hold and (s is None or (s.busy_until <= now and not s.queue)):
            return                       # nothing plays: only the hold is lifted (the engine does that per sentence)
        if s is not None:
            s.queue = []
            if not hold:
                s.stopped = True
            s.busy_until = min(s.busy_until, time.time())
            s.cond.notify_all()
    if s is not None:
        try:
            _uic("SetPlaybackControl", ("str", "playbackcontrol", "pause"))
        except Exception as e:  # noqa: BLE001
            log.debug("pause: %s", str(e)[:120])


def speaking():
    """An answer runs on the bar, or its old source is not back yet."""
    with _LOCK:
        return _S["session"] is not None


def hushed():
    with _LOCK:
        return _S["hushed"] > time.time()
