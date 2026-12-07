"""
Jarvis' voice on the living-room soundbar (soundbar.py) against a fake multiroom API: the first sentence starts at
once, later ones wait for it, the old source/volume/mute and Spotify come back, a dead bar is a Fallback, the room
picks the bar only while it answers.

    .venv\\Scripts\\python.exe -m unittest discover -s tests -p test_soundbar.py
"""
import isolate  # noqa: F401  (must come first)
import json
import time
import unittest
from unittest import mock

import jarvis_profile
import soundbar
import sonos
import whereabouts


class FakeBar:
    """The bar as measured 26.11.2026: the UIC pause does not stop Spotify, the CP pause does; a clip shows as
    GetCurrentPlayTime; `cp_stubborn` = Spotify keeps playing whatever is sent (the voice must then stay quiet)."""

    def __init__(self, function="bt", volume=7, mute=False, up=True, cp_play=False, cp_stubborn=False):
        self.function, self.volume, self.mute, self.up = function, volume, mute, up
        self.cp_play, self.cp_stubborn, self.clip_len = cp_play, cp_stubborn, None
        self.calls, self.urls = [], []
        self.loud_music = False          # the volume was above 9 while Spotify played: what must never happen

    def cpm(self, cmd, *params):
        if not self.up:
            raise OSError("timed out")
        p = {k: v for _t, k, v in params}
        self.calls.append(("CPM." + cmd, p))
        if cmd == "SetPlaybackControl" and p.get("playbackcontrol") == "pause" and not self.cp_stubborn:
            self.cp_play = False
        if cmd == "GetRadioInfo":
            return f'<response result="ok"><playstatus>{"play" if self.cp_play else "pause"}</playstatus></response>'
        return '<response result="ok"></response>'

    def __call__(self, cmd, *params, raw=""):
        if not self.up:
            raise OSError("timed out")
        p = {k: v for _t, k, v in params}
        self.calls.append((cmd, p))
        if cmd == "GetFunc":
            return f'<response result="ok"><function>{self.function}</function><submode></submode></response>'
        if cmd == "GetVolume":
            return f'<response result="ok"><volume>{self.volume}</volume></response>'
        if cmd == "GetMute":
            return f'<response result="ok"><mute>{"on" if self.mute else "off"}</mute></response>'
        if cmd == "GetCurrentPlayTime":
            if self.clip_len is None:
                return '<response result="ok"><timelength>0</timelength><playtime>0</playtime></response>'
            return f'<response result="ok"><timelength>{round(self.clip_len)}</timelength><playtime>0</playtime></response>'
        if cmd == "SetVolume":
            self.volume = int(p["volume"])
            if self.volume > 9 and self.cp_play:
                self.loud_music = True
        elif cmd == "SetMute":
            self.mute = p["mute"] == "on"
        elif cmd == "SetFunc":
            self.function = p["function"]
        elif cmd == "SetUrlPlayback":
            self.urls.append(raw)
            self.function, self.mute = "wifi", False          # as the real bar does
            self.clip_len = 0.05
        return '<response result="ok"></response>'

    def names(self):
        return [c for c, _ in self.calls]


class Base(unittest.TestCase):
    bar_kwargs = {}

    def setUp(self):
        self.bar = FakeBar(**self.bar_kwargs)
        self.patches = [
            mock.patch.object(soundbar, "HOST", "192.0.2.50"),
            mock.patch.object(soundbar, "_uic", self.bar), mock.patch.object(soundbar, "_cpm", self.bar.cpm),
            mock.patch.object(soundbar, "CYCLE_BT_S", 0), mock.patch.object(soundbar, "CYCLE_WIFI_S", 0),
            mock.patch.object(soundbar, "PAUSE_CONFIRM_S", 0.3), mock.patch.object(soundbar, "RAISE_WAIT_S", 0.3),
            mock.patch.object(soundbar, "LEAD_S", 0.05), mock.patch.object(soundbar, "GAP_S", 0.01),
            mock.patch.object(soundbar, "IDLE_S", 0.15), mock.patch.object(soundbar, "SOURCE_WAIT_S", 0),
            mock.patch.object(soundbar, "WIFI_WAKE_S", 0), mock.patch.object(soundbar, "_answer_running", return_value=False),
            mock.patch.object(soundbar, "voice_volume", lambda quiet=False, now=None: 5 if quiet else 20),
            mock.patch.object(sonos, "start", return_value="http://192.0.2.10:8723"),
            mock.patch.object(sonos, "duration", lambda data, mime, text="": 0.05),
            mock.patch.object(soundbar, "_spotify_on_bar", return_value=None),
        ]
        for p in self.patches:
            p.start()
        soundbar._S.update(session=None, hushed=0.0, checked=0.0, up=False, stuck=True)

    def tearDown(self):
        self.wait_done()
        for p in reversed(self.patches):
            p.stop()

    def wait_done(self, timeout=3):
        end = time.time() + timeout
        while soundbar.speaking() and time.time() < end:
            time.sleep(0.02)
        return not soundbar.speaking()


class Speaking(Base):
    bar_kwargs = {"function": "bt", "volume": 7, "mute": True}

    def test_one_answer_and_the_old_source_back(self):
        secs = soundbar.say([b"ID3abc", b"\xff\xfbdata"], "audio/mpeg", "Gute Nacht, Sir.")
        self.assertGreater(secs, 0)
        self.assertEqual(self.bar.volume, 20)
        self.assertEqual(len(self.bar.urls), 1)
        self.assertIn("http://192.0.2.10:8723/sonos/", self.bar.urls[0])
        self.assertTrue(soundbar.speaking())
        self.assertTrue(self.wait_done())
        self.assertEqual((self.bar.function, self.bar.volume, self.bar.mute), ("bt", 7, True))
        self.assertFalse(soundbar.STATE_FILE.exists())

    def test_sentences_that_wait_go_out_together(self):
        soundbar.say([b"eins"], "audio/mpeg", "Eins.")
        soundbar.say([b"ID3\x00\x00\x00\x00\x00\x00zwei"], "audio/mpeg", "Zwei.")
        soundbar.say([b"drei"], "audio/mpeg", "Drei.")
        self.assertTrue(self.wait_done())
        self.assertEqual(len(self.bar.urls), 2)              # the first at once, the other two as one clip

    def test_stop_while_playing_ends_it(self):
        soundbar.say([b"x"], "audio/mpeg", "Lang.")
        soundbar.stop()
        self.assertIn("SetPlaybackControl", self.bar.names())
        self.assertTrue(self.wait_done())
        self.assertEqual(self.bar.function, "bt")

    def test_stop_with_nothing_playing_does_nothing(self):
        soundbar.stop()
        self.assertNotIn("SetPlaybackControl", self.bar.names())

    def test_stays_on_wifi_while_the_answer_is_written(self):
        """13:28 on 26.11.2026: 1 s after a sentence the bar went back to Bluetooth, then to Wi-Fi again."""
        running = [True]
        with mock.patch.object(soundbar, "_answer_running", lambda: running[0]):
            soundbar.say([b"eins"], "audio/mpeg", "Eins.")
            time.sleep(0.4)                                   # far past IDLE_S, the answer still runs
            self.assertTrue(soundbar.speaking())
            self.assertNotIn("SetFunc", self.bar.names())
            soundbar.say([b"zwei"], "audio/mpeg", "Zwei.")
            running[0] = False
            self.assertTrue(self.wait_done())
        self.assertEqual(self.bar.names().count("SetFunc"), 1)  # back to Bluetooth once, at the end
        self.assertEqual(len(self.bar.urls), 2)

    def test_wifi_for_spotify(self):
        self.bar.volume = 30
        self.assertTrue(soundbar.wake_for_spotify())
        self.assertEqual(self.bar.function, "wifi")
        self.assertEqual(self.bar.volume, 9)                  # down before the music starts
        self.assertFalse(soundbar.wake_for_spotify())        # already there

    def test_restart_puts_the_bar_back(self):
        soundbar.STATE_FILE.write_text(json.dumps({"function": "hdmi", "volume": 9, "mute": False,
                                                   "host": "192.0.2.50"}), encoding="utf-8")
        self.bar.function, self.bar.volume = "wifi", 20
        self.assertTrue(soundbar.recover())
        self.assertEqual((self.bar.function, self.bar.volume), ("hdmi", 9))


class LeadSilence(unittest.TestCase):
    """26.11.2026, first real test: the bar swallowed the first words while switching to its Wi-Fi source."""
    FRAME = bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x01" * 413          # MPEG-1 layer III, 128 kbit/s, 44.1 kHz

    def test_silence_in_front_and_the_tag_gone(self):
        clip = b"ID3\x03\x00\x00\x00\x00\x00\x02ab" + self.FRAME * 3
        out = soundbar.with_silence(clip, "audio/mpeg", 0.8)
        self.assertFalse(out.startswith(b"ID3"))
        self.assertTrue(out.endswith(self.FRAME * 3))
        silent = (len(out) - len(self.FRAME) * 3) // len(self.FRAME)
        self.assertAlmostEqual(silent * len(self.FRAME) * 8 / 128000, 0.8, delta=0.03)
        self.assertAlmostEqual(sonos.duration(out, "audio/mpeg"), 0.8 + 3 * 417 * 8 / 128000, delta=0.05)

    def test_other_formats_unchanged(self):
        self.assertEqual(soundbar.with_silence(b"RIFFxxxx", "audio/wav", 0.8), b"RIFFxxxx")
        self.assertEqual(soundbar.with_silence(b"no frame", "audio/mpeg", 0.8), b"no frame")


class SpotifyStartOnTheBar(Base):
    bar_kwargs = {"function": "bt", "volume": 25}

    def spotify_patches(self, answers):
        import spotify
        return [mock.patch.object(spotify, "configured", return_value=True),
                mock.patch.object(spotify, "_api", side_effect=lambda *a, **k: answers.pop(0)),
                mock.patch.object(spotify, "devices", return_value=[{"id": "d1", "name": "Wohnzimmer"}]),
                mock.patch.object(spotify, "PLAY_WAKE_S", 0),
                mock.patch.object(soundbar, "_spotify_name", return_value="Wohnzimmer")]

    def run_with(self, answers, fn):
        ps = self.spotify_patches(answers)
        for x in ps:
            x.start()
        try:
            return fn()
        finally:
            for x in reversed(ps):
                x.stop()

    def test_bar_made_ready_before_the_start(self):
        """Bluetooth gave 404 and a player stuck after a clip gave silence (26.11.2026): Wi-Fi, freed, at most 9."""
        import spotify
        answers = [(204, None)]
        self.assertTrue(self.run_with(answers, lambda: spotify.play_context("spotify:playlist:x", "d1")))
        self.assertEqual(self.bar.function, "wifi")
        self.assertEqual([p["function"] for c, p in self.bar.calls if c == "SetFunc"], ["bt", "wifi"])
        self.assertEqual(self.bar.volume, 9)
        self.assertFalse(soundbar._S["stuck"])
        self.assertEqual(answers, [])

    def test_free_bar_is_left_alone(self):
        import spotify
        self.bar.function = "wifi"
        soundbar._S["stuck"] = False
        self.assertTrue(self.run_with([(204, None)], lambda: spotify.play_context("spotify:playlist:x", "d1")))
        self.assertNotIn("SetFunc", self.bar.names())

    def test_a_clip_makes_it_stuck_again(self):
        soundbar._S["stuck"] = False
        soundbar._play_url("http://192.0.2.10:8723/sonos/x.mp3")
        self.assertTrue(soundbar._S["stuck"])


PLAYING = {"device_id": "d1", "device_name": "Wohnzimmer", "playing": True, "context": "spotify:playlist:x",
           "track": "spotify:track:t", "position_ms": 61000}


class SpotifyReload(unittest.TestCase):
    """26.11.2026: after Jarvis spoke on the bar, "play"/transfer to itself was ignored — Spotify said "läuft",
    nothing was heard until he switched the device away and back in the app (a fresh load)."""

    def test_reload_is_a_load_at_the_same_song_and_second(self):
        import spotify
        calls = []
        with mock.patch.object(spotify, "_api", side_effect=lambda m, p, body=None, **k: calls.append((m, p, body)) or (204, None)):
            self.assertTrue(spotify.reload(PLAYING))
        self.assertEqual(calls, [("PUT", "/me/player/play?device_id=d1", {
            "position_ms": 61000, "context_uri": "spotify:playlist:x", "offset": {"uri": "spotify:track:t"}})])

    def test_reload_falls_back_to_the_song_alone(self):
        import spotify
        answers = [(400, None), (204, None)]
        calls = []
        with mock.patch.object(spotify, "_api", side_effect=lambda m, p, body=None, **k: calls.append(body) or answers.pop(0)):
            self.assertTrue(spotify.reload(dict(PLAYING, context="spotify:user:u:collection")))
        self.assertEqual(calls[1], {"uris": ["spotify:track:t"], "position_ms": 61000})

    def test_reload_asks_again_before_giving_up_the_list(self):
        """27.11.2026: a 404 right after Bluetooth and back made it the song alone, and Spotify stopped after it."""
        import spotify
        answers = [(404, None), (204, None)]
        calls = []
        with mock.patch.object(spotify, "PLAY_WAKE_S", 0), \
                mock.patch.object(spotify, "_api", side_effect=lambda m, p, body=None, **k: calls.append(body) or answers.pop(0)):
            self.assertTrue(spotify.reload(dict(PLAYING, context="spotify:user:u:collection")))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["context_uri"], "spotify:user:u:collection")

    def test_play_in_context_is_the_song_at_its_second_inside_the_list(self):
        import spotify
        calls = []
        with mock.patch.object(spotify, "configured", return_value=True), \
                mock.patch.object(spotify, "_api", side_effect=lambda m, p, body=None, **k: calls.append((p, body)) or (204, None)):
            self.assertTrue(spotify.play_in_context("spotify:user:u:collection", "spotify:track:t", 83000, "bar"))
            self.assertFalse(spotify.play_in_context("", "spotify:track:t"))
            self.assertFalse(spotify.play_in_context("spotify:user:u:collection", "spotify:episode:e"))
        self.assertEqual(calls, [("/me/player/play?device_id=bar", {"context_uri": "spotify:user:u:collection",
                                                                    "offset": {"uri": "spotify:track:t"}, "position_ms": 83000})])

    def test_transfer_to_the_active_device_reloads(self):
        import spotify
        calls = []
        with mock.patch.object(spotify, "configured", return_value=True),                 mock.patch.object(spotify, "devices", return_value=[{"id": "d1", "name": "Wohnzimmer", "is_active": True}]),                 mock.patch.object(spotify, "playback", return_value=PLAYING),                 mock.patch.object(spotify, "_api", side_effect=lambda m, p, body=None, **k: calls.append((m, p)) or (204, None)):
            self.assertEqual(spotify.transfer("Wohnzimmer"), (True, "Wohnzimmer"))
        self.assertEqual(calls, [("PUT", "/me/player/play?device_id=d1")])

    def test_musik_an_nudges_a_silent_bar(self):
        import jarvis_mcp
        import spotify
        with mock.patch.object(soundbar, "HOST", "192.0.2.50"),                 mock.patch.object(soundbar, "_spotify_name", return_value="Wohnzimmer"),                 mock.patch.object(spotify, "playback", return_value=PLAYING),                 mock.patch.object(spotify, "reload", return_value=True) as reload, \
                mock.patch.object(soundbar, "snapshot", return_value={"volume": 13}), \
                mock.patch.object(soundbar, "unstick") as unstick:
            jarvis_mcp._nudge_soundbar()
        unstick.assert_called_once_with(13)              # the bar's player freed first, at most 9 inside
        reload.assert_called_once_with(PLAYING)


class SpotifyOnTheBar(Base):
    bar_kwargs = {"function": "wifi", "volume": 15, "cp_play": True}

    def test_music_plays_on_afterwards_never_above_9(self):
        """Nutzer, 26.11.2026: music on the bar never above 9 — and the volume goes down before the music."""
        at_transfer, spotify_calls = [], []
        with mock.patch.object(soundbar, "_spotify_on_bar", return_value=PLAYING), \
                mock.patch("spotify._api", side_effect=lambda m, p, **k: spotify_calls.append((m, p)) or (204, None)), \
                mock.patch("spotify.reload", side_effect=lambda st, device=None: at_transfer.append((self.bar.volume, st)) or True):
            soundbar.say([b"x"], "audio/mpeg", "Hallo.")
            self.assertEqual(self.bar.volume, 20)            # the voice is louder than the music
            names = self.bar.names()
            # the music stops first, then the clip, and only then the voice's volume — never music at 20/30
            self.assertLess(names.index("CPM.SetPlaybackControl"), names.index("SetUrlPlayback"))
            self.assertLess(names.index("SetUrlPlayback"), names.index("SetVolume"))
            self.assertFalse(self.bar.loud_music)
            self.assertIn(("PUT", "/me/player/pause"), spotify_calls)
            self.assertTrue(self.wait_done())
        self.assertEqual(at_transfer, [(9, PLAYING)])      # a fresh load at the same song, at 9
        funcs = [p["function"] for c, p in self.bar.calls if c == "SetFunc"]
        self.assertEqual(funcs, ["bt", "wifi"])          # Bluetooth and back frees the bar's player first
        self.assertFalse(self.bar.loud_music)
        self.assertEqual(self.bar.volume, 9)

    def test_quieter_music_stays_quieter(self):
        self.bar.volume = 4
        with mock.patch.object(soundbar, "_spotify_on_bar", return_value=PLAYING), \
                mock.patch("spotify._api", return_value=(204, None)), mock.patch("spotify.reload", return_value=True):
            soundbar.say([b"x"], "audio/mpeg", "Hallo.")
            self.assertTrue(self.wait_done())
        self.assertEqual(self.bar.volume, 4)

    def test_guard_holds_spotify_down(self):
        self.bar.volume = 35                                  # Spotify brought its own volume along
        with mock.patch.object(soundbar, "GUARD_EVERY_S", 0.01):
            soundbar.guard_music(0.2)
            time.sleep(0.1)
            self.assertEqual(self.bar.volume, 9)
            self.bar.volume = 40
            time.sleep(0.05)
            self.assertEqual(self.bar.volume, 9)
            time.sleep(0.25)
        self.bar.volume = 30                                  # the guard is over: his own knob is his
        time.sleep(0.05)
        self.assertEqual(self.bar.volume, 30)

    def test_guard_leaves_the_tv_alone(self):
        self.bar.function, self.bar.volume = "hdmi", 25
        self.assertIsNone(soundbar._clamp_once())
        self.assertEqual(self.bar.volume, 25)

    def test_spotify_start_triggers_the_guard(self):
        import spotify
        with mock.patch.object(soundbar, "guard_music") as guard:
            spotify._music_moved("PUT", "/me/player/play?device_id=d1", 204)
            spotify._music_moved("PUT", "/me/player/pause", 204)
            spotify._music_moved("GET", "/me/player", 200)
        self.assertEqual(guard.call_count, 1)


class EventInsteadOfOk(Base):
    """26.11.2026 13:56/15:08: the bar answered SetUrlPlayback with its own PausePlaybackEvent, played the clip,
    and Jarvis took it for a failure — the answers went to the Echo."""

    def test_event_answer_is_no_failure(self):
        real = self.bar

        def bar(cmd, *params, raw=""):
            out = real(cmd, *params, raw=raw)
            if cmd == "SetUrlPlayback":
                return '<?xml version="1.0"?><UIC><method>PausePlaybackEvent</method><response result="ok"/></UIC>'.replace(' result="ok"', "")
            return out
        with mock.patch.object(soundbar, "_uic", bar):
            soundbar.say([b"x"], "audio/mpeg", "Hallo.")
            self.assertTrue(soundbar.speaking())
            self.assertTrue(self.wait_done())

    def test_event_with_ng_while_the_clip_runs_is_no_failure(self):
        """27.11.2026 08:52: a PausePlaybackEvent with result="ng" — the answer was dropped and nothing was said."""
        real = self.bar

        def bar(cmd, *params, raw=""):
            out = real(cmd, *params, raw=raw)
            if cmd == "SetUrlPlayback":
                return '<UIC><method>PausePlaybackEvent</method><response result="ng"></response></UIC>'
            return out
        with mock.patch.object(soundbar, "_uic", bar):
            soundbar._play_url("http://192.0.2.10/x.mp3", 0.05)
        self.assertEqual(len(self.bar.urls), 1)

    def test_event_and_no_clip_tries_once_more_then_fails(self):
        sent = []

        def bar(cmd, *params, raw=""):
            if cmd == "SetUrlPlayback":
                sent.append(raw)
                return '<UIC><method>PausePlaybackEvent</method><response result="ng"></response></UIC>'
            return self.bar(cmd, *params, raw=raw)
        with mock.patch.object(soundbar, "_uic", bar), mock.patch.object(soundbar, "PLAY_CONFIRM_S", 0.2):
            with self.assertRaises(OSError):
                soundbar._play_url("http://192.0.2.10/x.mp3", 0.05)
        self.assertEqual(len(sent), 2)

    def test_ng_is_a_failure(self):
        with mock.patch.object(soundbar, "_uic", lambda cmd, *a, raw="": '<response result="ng"></response>'):
            with self.assertRaises(OSError):
                soundbar._play_url("http://192.0.2.10/x.mp3")


class StubbornMusic(Base):
    """The music does not stop: Jarvis speaks at the old volume instead of turning the music up to 30."""
    bar_kwargs = {"function": "wifi", "volume": 8, "cp_play": True, "cp_stubborn": True}

    def test_voice_stays_quiet_rather_than_loud_music(self):
        with mock.patch.object(soundbar, "_spotify_on_bar", return_value=PLAYING), \
                mock.patch("spotify._api", return_value=(204, None)), mock.patch("spotify.reload", return_value=True):
            soundbar.say([b"x"], "audio/mpeg", "Hallo.")
            self.assertEqual(self.bar.volume, 8)
            self.assertTrue(self.wait_done())
        self.assertFalse(self.bar.loud_music)
        self.assertLessEqual(self.bar.volume, 9)


class TvOnTheBar(Base):
    """The clip did not take over (bar still on the TV): no 30 over the TV either."""
    bar_kwargs = {"function": "hdmi", "volume": 12}

    def test_no_raise_while_the_tv_plays(self):
        with mock.patch.object(soundbar, "_play_url", lambda url, expect_s=None: None):
            soundbar.say([b"x"], "audio/mpeg", "Hallo.")
            self.assertEqual(self.bar.volume, 12)
            self.assertTrue(self.wait_done())
        self.assertEqual(self.bar.volume, 12)


class DeadBar(Base):
    bar_kwargs = {"up": False}

    def test_fallback_carries_the_sound(self):
        with mock.patch.object(sonos, "label", return_value="Soundbar Wohnzimmer"):
            with self.assertRaises(sonos.Fallback) as cm:
                sonos.say(soundbar.ID, iter([b"ab", b"cd"]), "audio/mpeg", "Hallo.")
        self.assertEqual(cm.exception.data, b"abcd")
        self.assertFalse(soundbar.speaking())


class RoomPicksTheBar(Base):
    HOME = {"Wohnzimmer": {"notify": "notify.alexa_media_echo", "voice": "soundbar"}}

    def test_bar_when_it_answers_else_the_echo(self):
        with mock.patch.object(jarvis_profile, "ha", lambda k, d=None: self.HOME if k == "speakers" else d):
            self.assertEqual(whereabouts.speaker("Wohnzimmer"), soundbar.ID)
            self.bar.up = False
            soundbar._S.update(checked=0.0)
            self.assertEqual(whereabouts.speaker("Wohnzimmer"), "notify.alexa_media_echo")

    def test_outputs_and_label(self):
        # the real .env names the room since 03.12.2026 ("Fernseher"); a test that loaded it first must not matter
        with mock.patch.object(soundbar, "ROOM", "Wohnzimmer"):
            self.assertIn({"id": soundbar.ID, "label": "Soundbar Wohnzimmer"}, soundbar.outputs())


if __name__ == "__main__":
    unittest.main()
