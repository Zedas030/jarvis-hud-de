"""
What went wrong in the bedroom on 25.11.2026 with the PC off, put right without Home Assistant or Claude:
"TV Schlafzimmer an" with the bedroom plug offline switched on the living-room TV, and
"Starte die Gute-Nacht-Routine" was no routine for Jarvis, so Claude rebuilt it and switched other things.

    .venv\\Scripts\\python.exe -m unittest discover -s tests -p test_night_2511.py
"""
import os
import sys
import json
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_room_scope import Base, CALLS, DEVICES  # noqa: E402  (isolate comes first there)

import briefing       # noqa: E402
import router         # noqa: E402
import routines       # noqa: E402


class BedroomPlugOffline(Base):
    room, busy = "Schlafzimmer", {"Schlafzimmer"}

    def setUp(self):
        super().setUp()
        states = [{"entity_id": e, "state": "unavailable" if e == "switch.tv_schlafzimmer" else "off",
                   "attributes": {"friendly_name": n}} for e, n in DEVICES]
        p = mock.patch.object(briefing, "_ha_states", return_value=states)
        p.start()
        self.patches.insert(0, p)        # Base stops its patches in order: this one must go first
        router._DEV["at"] = 0

    def test_named_dead_tv_is_not_the_living_room_tv(self):
        reply = self.say("TV Schlafzimmer an")
        self.assertEqual(CALLS, [])
        self.assertIn("TV Schlafzimmer ist gerade nicht erreichbar", reply)

    def test_tv_here_is_dead_says_so(self):
        reply = self.say("TV an")
        self.assertEqual(CALLS, [])
        self.assertIn("nicht erreichbar", reply)

    def test_other_room_still_works(self):
        self.say("TV im Wohnzimmer an")
        self.assertEqual(CALLS, [("switch.tv", "turn_on", {})])


class LivingRoomPlugOffline(Base):
    """The dead bedroom plug changes nothing in the living room."""

    def setUp(self):
        super().setUp()
        states = [{"entity_id": e, "state": "unavailable" if e == "switch.tv_schlafzimmer" else "off",
                   "attributes": {"friendly_name": n}} for e, n in DEVICES]
        p = mock.patch.object(briefing, "_ha_states", return_value=states)
        p.start()
        self.patches.insert(0, p)        # Base stops its patches in order: this one must go first
        router._DEV["at"] = 0

    def test_tv_an_is_the_living_room_tv(self):
        self.say("TV an")
        self.assertEqual(CALLS, [("switch.tv", "turn_on", {})])


class RoutineByName(unittest.TestCase):
    def setUp(self):
        routines.PATH.write_text(json.dumps([{"name": "Gute Nacht", "triggers": ["gute nacht"],
                                              "steps": [{"say": "Schlafen Sie gut, Sir."}]}]), encoding="utf-8")
        routines._CACHE["mtime"] = None
        self.addCleanup(lambda: routines.PATH.unlink(missing_ok=True))

    def test_name_before_the_word(self):
        for text in ("Starte die Gute-Nacht-Routine.", "Gute-Nacht-Routine starten", "Gute Nacht Routine",
                     "Jarvis, starte bitte die Gute-Nacht-Routine", "Sperrte die gute Nachtroutine."):
            self.assertEqual((routines.find(text) or {}).get("name"), "Gute Nacht", text)

    def test_questions_and_edits_run_nothing(self):
        for text in ("Was macht die Gute-Nacht-Routine?", "Lösch die Gute-Nacht-Routine",
                     "Ändere die Gute-Nacht-Routine", "Erstell eine neue Gute-Nacht-Routine"):
            self.assertIsNone(routines.find(text), text)


if __name__ == "__main__":
    unittest.main()
