"""Commands Whisper mishears or the router missed (12.–22.11.2026) now run locally, without Claude."""
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import heard_fix  # noqa: E402
import jarvis_mcp  # noqa: E402
import router  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def dev(eid, name, alias=()):
    base = set(router._norm(name).split())
    al = set(router._norm(" ".join(alias)).split())
    return {"eid": eid, "dom": eid.split(".")[0], "name": name, "base": base, "words": base | al, "alias": al}


HUE = dev("light.schlafzimmer_hue", "Hue Schlafzimmer")
LED = dev("light.licht", "LED", ["Wohnzimmer", "Licht"])
PRINTER = dev("switch.drucker_3d", "3DDrucker", ["3D-Drucker", "3D Drucker", "Drucker"])
DEVICES = [HUE, LED, PRINTER]
ROOMS = {"Schlafzimmer": {"light.schlafzimmer_hue"}, "Wohnzimmer": {"light.licht", "switch.drucker_3d"}}


class Table(unittest.TestCase):
    """The user's table (config/heard.json, not in git: skipped where it is missing) puts these right."""
    def setUp(self):
        path = os.path.join(ROOT, "config", "heard.json")
        if not os.path.exists(path):
            self.skipTest("no config/heard.json here")
        with open(path, encoding="utf-8") as f:
            self.fixes = json.load(f)["fixes"]
        heard_fix.PATH.write_text(json.dumps({"fixes": self.fixes}), encoding="utf-8")
        heard_fix._TABLE.update(mtime=None, rules=[])

    def tearDown(self):
        heard_fix.PATH.unlink(missing_ok=True)

    def test_what_he_said(self):
        for heard, meant in (("Spülmusik im Wohnzimmer.", "Spiel Musik im Wohnzimmer."),
                             ("Spreng meine Lieblingssongs.", "Spiel meine Lieblingssongs."),
                             ("Spiele meine Lieblingszones.", "Spiele meine Lieblingssongs."),
                             ("Lösch den Tömer.", "Lösch den Timer."),
                             ("Een goede nacht.", "Een gute Nacht."),
                             ("Lüfter aus.", "Luftreiniger aus."),
                             ("Luftheimiger an.", "Luftreiniger an.")):
            self.assertEqual(heard_fix.fix(heard), meant)

    def test_real_words_stay(self):
        for text in ("Ist die Spülmaschine fertig?", "Wie hoch ist die Luftfeuchtigkeit?", "Timer für 5 Minuten"):
            self.assertEqual(heard_fix.fix(text), text)


class Rules(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def home(name, args):
            self.calls.append((args["entity_id"], args["service"], args.get("data") or {}))
            return f"Erledigt: {args['entity_id']}."
        self.room = "Schlafzimmer"
        for target, name, value in (
                (router, "_devices", lambda: DEVICES),
                (router, "_scope", lambda n, room=None: {"room": self.room, "sure": True, "candidates": [self.room],
                                                         "status": "ok"}),
                (jarvis_mcp, "_home", home)):
            p = unittest.mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = unittest.mock.patch("room_scope.eids", lambda r: ROOMS.get(r, set()))
        p.start()
        self.addCleanup(p.stop)

    def test_brighter_without_a_lamp_switched_before(self):
        self.assertTrue(router._brightness(router._norm("Licht heller.")))
        self.assertTrue(router._brightness(router._norm("Mach das Licht etwas dunkler, bitte.")))
        self.assertEqual(self.calls, [("light.schlafzimmer_hue", "turn_on", {"brightness_step_pct": 25}),
                                      ("light.schlafzimmer_hue", "turn_on", {"brightness_step_pct": -25})])
        self.assertEqual(router._SWITCHED["devs"], [HUE])          # "noch heller" follows up locally

    def test_brightness_needs_a_lamp_and_no_question(self):
        self.room = "Küche"
        self.assertIsNone(router._brightness(router._norm("Licht heller.")))   # no lamp there: Claude asks
        self.assertIsNone(router._brightness(router._norm("Warum ist das Licht heller?")))
        self.assertIsNone(router._brightness(router._norm("Ist es draußen heller?")))
        self.assertEqual(self.calls, [])

    def test_printer_socket_not_cut_while_printing(self):
        with unittest.mock.patch.object(router, "_printing", return_value=True):
            self.assertIsNone(router._home(router._norm("3D-Drucker aus.")))
        self.assertEqual(self.calls, [])
        with unittest.mock.patch.object(router, "_printing", return_value=False):
            self.assertTrue(router._home(router._norm("3D-Drucker aus.")))
        self.assertTrue(router._home(router._norm("3D-Drucker an.")))
        self.assertEqual([c[:2] for c in self.calls], [("switch.drucker_3d", "turn_off"), ("switch.drucker_3d", "turn_on")])

    def test_unknown_printer_state_counts_as_busy(self):
        with unittest.mock.patch("briefing._ha_states", side_effect=OSError("HA weg")):
            self.assertTrue(router._printing())

    def test_room_and_list_without_a_verb(self):
        with unittest.mock.patch.object(jarvis_mcp, "_music", return_value="Läuft.") as music, \
                unittest.mock.patch.object(router, "_music_target", return_value="Wohnzimmer"):
            self.assertTrue(router._liked(router._norm("Wohnzimmer, Lieblingssongs.")))
            self.assertIsNone(router._liked(router._norm("Welche Lieblingssongs habe ich im Wohnzimmer gehört?")))
        music.assert_called_once_with({"action": "liked", "room": "Wohnzimmer"})



class Devices(unittest.TestCase):
    def test_satellite_lights_are_no_room_lights(self):
        states = [{"entity_id": "light.home_assistant_voice_a1b2c3_led_ring", "state": "off",
                   "attributes": {"friendly_name": "Home Assistant Voice LED Ring"}},
                  {"entity_id": "light.esp32_s3_box_3_a8af8c_screen", "state": "on", "attributes": {"friendly_name": "Screen"}},
                  {"entity_id": "light.schlafzimmer_hue", "state": "off", "attributes": {"friendly_name": "Hue Schlafzimmer"}}]
        self.addCleanup(router._DEV.update, dict(router._DEV))
        with unittest.mock.patch("briefing._ha_states", return_value=states), \
                unittest.mock.patch.object(router, "_aliases", return_value={}), \
                unittest.mock.patch("jarvis_mcp.metering_only", return_value={}):
            router._DEV["at"] = 0
            self.assertEqual([d["eid"] for d in router._devices()], ["light.schlafzimmer_hue"])


if __name__ == "__main__":
    unittest.main()
