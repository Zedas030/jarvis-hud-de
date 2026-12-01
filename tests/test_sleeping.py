"""
Soft voice after "Gute Nacht", not by the clock (events.sleeping, 17.11.2026).

    .venv\\Scripts\\python.exe -m unittest tests.test_sleeping -v
"""
import datetime as dt
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import daytime   # noqa: E402
import events    # noqa: E402

NIGHT = dt.datetime(2026, 11, 17, 0, 30)


class Sleeping(unittest.TestCase):
    def setUp(self):
        events._SLEEP.update(at=0.0, state=None)
        self.p = [mock.patch.object(events, "SLEEP_ENTITY", "input_boolean.jarvis_gute_nacht"),
                  mock.patch.object(events, "quiet_now", return_value=True)]     # it is night by the clock
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        events._SLEEP.update(at=0.0, state=None)

    def test_awake_at_night_is_not_quiet(self):
        with mock.patch.object(events, "_sleep_state", return_value="off"):
            self.assertFalse(events.sleeping())

    def test_after_good_night_quiet(self):
        with mock.patch.object(events, "_sleep_state", return_value="on"):
            self.assertTrue(events.sleeping())

    def test_unknown_falls_back_to_the_clock(self):
        with mock.patch.object(events, "_sleep_state", return_value=None):
            self.assertTrue(events.sleeping())

    def test_without_entity_the_clock(self):
        with mock.patch.object(events, "SLEEP_ENTITY", ""), \
                mock.patch.object(events, "_sleep_state", side_effect=AssertionError("no HA call")):
            self.assertTrue(events.sleeping())

    def test_whisper_mode_follows_good_night(self):
        with mock.patch.object(daytime, "_WHISPER_SET", False), mock.patch.object(daytime, "override", return_value=None), \
                mock.patch.object(daytime, "ENABLED", True), mock.patch.object(events, "_sleep_state", return_value="off"), \
                mock.patch.object(daytime.dt, "datetime", mock.Mock(now=mock.Mock(return_value=NIGHT))):
            self.assertNotEqual(daytime.mode(), "nacht")      # 0:30, awake: no whispering
        with mock.patch.object(daytime, "_WHISPER_SET", False), mock.patch.object(daytime, "override", return_value=None), \
                mock.patch.object(daytime, "ENABLED", True), mock.patch.object(events, "_sleep_state", return_value="on"):
            self.assertEqual(daytime.mode(), "nacht")


if __name__ == "__main__":
    unittest.main()


MORNING = dt.datetime(2026, 11, 27, 8, 50)


class WokeUp(unittest.TestCase):
    """27.11.2026 08:50: up without an alarm, "Gute Nacht" still on, the soundbar answered at 8 ("extrem leise")."""

    def setUp(self):
        events._SLEEP.update(at=0.0, state=None)
        self.calls = []

        def urlopen(req, timeout=None):
            self.calls.append((req.full_url, req.data))
            return mock.MagicMock()
        self.p = [mock.patch.object(events, "SLEEP_ENTITY", "input_boolean.jarvis_gute_nacht"),
                  mock.patch.dict(os.environ, {"HA_URL": "http://ha.example.local:8123", "HA_TOKEN": "t"}),
                  mock.patch("urllib.request.urlopen", side_effect=urlopen)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        events._SLEEP.update(at=0.0, state=None)

    def test_living_room_in_the_morning_turns_it_off(self):
        with mock.patch.object(events, "_sleep_state", return_value="on"):
            self.assertTrue(events.woke_up("Wohnzimmer", MORNING))
        self.assertEqual(self.calls[0][0], "http://ha.example.local:8123/api/services/input_boolean/turn_off")
        self.assertIn(b"input_boolean.jarvis_gute_nacht", self.calls[0][1])
        self.assertEqual(events._SLEEP["state"], "off")

    def test_bedroom_bath_night_or_already_off_change_nothing(self):
        with mock.patch.object(events, "_sleep_state", return_value="on"):
            self.assertFalse(events.woke_up("Schlafzimmer", MORNING))
            self.assertFalse(events.woke_up("Bad", MORNING))
            self.assertFalse(events.woke_up("Wohnzimmer", dt.datetime(2026, 11, 27, 3, 0)))
            self.assertFalse(events.woke_up("", MORNING))
        with mock.patch.object(events, "_sleep_state", return_value="off"):
            self.assertFalse(events.woke_up("Wohnzimmer", MORNING))
        self.assertEqual(self.calls, [])


class MorningAtTheSatellite(unittest.TestCase):
    """Only his own voice wakes the house: a TV or a guest at the living-room satellite does not."""

    def test_only_a_voice_match_counts(self):
        import remote_ask
        with mock.patch.object(events, "woke_up", return_value=True) as woke:
            for verdict, called in (("match", True), ("unsure", False), ("other", False), ("", False)):
                woke.reset_mock()
                remote_ask._VOICE.update(at=__import__("time").time(), verdict=verdict)
                remote_ask._morning("Wohnzimmer")
                self.assertEqual(woke.called, called, verdict)
            remote_ask._VOICE.update(at=0.0, verdict="match")          # an old verdict is no proof
            woke.reset_mock()
            remote_ask._morning("Wohnzimmer")
            self.assertFalse(woke.called)
        remote_ask._VOICE.update(at=0.0, verdict="")
