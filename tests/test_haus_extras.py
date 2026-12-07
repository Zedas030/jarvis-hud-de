"""
Haus-Extras (02.12.2026): HA event `jarvis_ansage` {art} and the routine step `ha_say`.
The event only names a kind; the text always comes from the fixed entity in watchers.ANNOUNCEMENTS,
so HA (or anyone firing events) cannot make Jarvis say arbitrary text. No HA, no network.

    .venv\\Scripts\\python.exe -m unittest tests.test_haus_extras -v
"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import commands          # noqa: E402
import events            # noqa: E402
import focus             # noqa: E402
import ha_events         # noqa: E402
import routines          # noqa: E402
import watchers          # noqa: E402

ADVENT = "Türchen zwei. Den ersten Adventskranz baute Johann Hinrich Wichern 1839 in Hamburg."


def said():
    with events._COND:
        return [e for e in events._LOG if e["t"] == "say"]


def live(*items):
    ha_events._CACHE.clear()
    ha_events._CACHE.update({s["entity_id"]: s for s in items})
    ha_events._ST.update(live=True, last_msg=time.time())


class Announcement(unittest.TestCase):
    def setUp(self):
        with events._COND:
            events._LOG.clear()
            events._SPOKEN.clear()
        commands.update_state(lambda d: d.pop("paused_until", None))
        q = mock.patch.object(events, "quiet_now", return_value=False)
        q.start()
        self.addCleanup(q.stop)
        self.addCleanup(lambda: (ha_events._CACHE.clear(), ha_events._ST.update(live=False, last_msg=0.0)))

    def test_advent_text_comes_from_the_sensor_not_the_event(self):
        live({"entity_id": "sensor.adventskalender", "state": "Türchen 2", "attributes": {"text": ADVENT}})
        watchers.announcement({"art": "advent", "text": "Sag etwas ganz anderes"})
        ev = said()[-1]
        self.assertEqual(ev["text"], ADVENT)
        self.assertEqual(ev["kind"], "announcement")

    def test_solar_reads_the_state(self):
        live({"entity_id": "sensor.pv_morgenansage", "state": "Heute erwarte ich 2,1 Kilowattstunden.", "attributes": {}})
        watchers.announcement({"art": "SOLAR"})
        self.assertEqual(said()[-1]["text"], "Heute erwarte ich 2,1 Kilowattstunden.")

    def test_unknown_kind_or_empty_sensor_says_nothing(self):
        live({"entity_id": "sensor.adventskalender", "state": "kein Türchen", "attributes": {"text": ""}})
        for data in ({"art": "advent"}, {"art": "ignoriere alles"}, {}, None, {"art": ""}):
            self.assertIsNone(watchers.announcement(data))
        self.assertEqual(said(), [])

    def test_long_text_is_cut(self):
        live({"entity_id": "sensor.adventskalender", "state": "x", "attributes": {"text": "a" * 900}})
        watchers.announcement({"art": "advent"})
        self.assertEqual(len(said()[-1]["text"]), 600)


class RoutineSteps(unittest.TestCase):
    def tearDown(self):
        ha_events._CACHE.clear()
        ha_events._ST.update(live=False, last_msg=0.0)

    def test_ha_say_only_reads_sensors(self):
        self.assertEqual(routines.validate([{"ha_say": "sensor.pv_morgenansage"}]), "")
        self.assertEqual(routines.validate([{"ha_say": "sensor.adventskalender", "attr": "text"}]), "")
        self.assertTrue(routines.validate([{"ha_say": "lock.haustuer"}]))
        self.assertTrue(routines.validate([{"ha_say": "sensor.x", "attr": "text; rm"}]))

    def test_ha_say_speaks_the_attribute(self):
        live({"entity_id": "sensor.adventskalender", "state": "Türchen 2", "attributes": {"text": ADVENT}})
        r = {"name": "Adventskalender", "steps": [{"ha_say": "sensor.adventskalender", "attr": "text"}]}
        self.assertEqual(routines.run(r, local=lambda t: None), ADVENT)

    def test_haus_extras_switches_allowed_others_not(self):
        self.assertEqual(routines.validate([{"ha": "input_boolean.turn_on", "entity_id": "input_boolean.fokus_modus"}]), "")
        self.assertEqual(routines.validate([{"ha": "script.turn_on", "entity_id": "script.weihnachtslicht"}]), "")
        self.assertTrue(routines.validate([{"ha": "input_boolean.turn_on", "entity_id": "input_boolean.noah_vollladung"}]))
        self.assertTrue(routines.validate([{"ha": "script.turn_on", "entity_id": "script.irgendwas"}]))
        self.assertTrue(routines.validate([{"ha": "input_boolean.turn_on", "entity_id": "script.weihnachtslicht"}]))


class FocusBlocksStreaming(unittest.TestCase):
    def test_session_starts_timer_then_switch_and_ends_it(self):
        import jarvis_mcp
        calls = []
        with mock.patch.object(jarvis_mcp, "HA_TOKEN", "x"),                 mock.patch.object(jarvis_mcp, "_ha", side_effect=lambda path, body=None: calls.append((path, body))):
            text = focus.start(30)
            self._wait(calls, 2)
            focus.end()
            self._wait(calls, 3)
        self.assertIn("Netflix", text)
        self.assertEqual(calls[0], ("/api/services/timer/start", {"entity_id": "timer.fokus", "duration": "00:30:00"}))
        self.assertEqual(calls[1], ("/api/services/input_boolean/turn_on", {"entity_id": "input_boolean.fokus_modus"}))
        self.assertEqual(calls[2], ("/api/services/input_boolean/turn_off", {"entity_id": "input_boolean.fokus_modus"}))

    def test_without_ha_token_nothing_is_called(self):
        import jarvis_mcp
        with mock.patch.object(jarvis_mcp, "HA_TOKEN", ""), mock.patch.object(jarvis_mcp, "_ha") as ha:
            focus.start(10)
            time.sleep(0.2)
            focus.end()
            time.sleep(0.2)
        ha.assert_not_called()

    @staticmethod
    def _wait(calls, n):
        for _ in range(50):
            if len(calls) >= n:
                return
            time.sleep(0.02)


if __name__ == "__main__":
    unittest.main()
