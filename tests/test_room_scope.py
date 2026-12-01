"""
Room-aware commands (room_scope.py): "Licht an", "wärmer", "TV an" without a room mean the room the presence
sensors see the user in; unsure -> "Wohnzimmer oder Schlafzimmer?"; Home Assistant down -> as before, and the
device that answers instead of the room's speaker says why, once. No Home Assistant, no Sonos, no Claude.

    .venv\\Scripts\\python.exe -m unittest tests.test_room_scope -v
"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import briefing       # noqa: E402
import jarvis_mcp     # noqa: E402
import jarvis_profile  # noqa: E402
import learning       # noqa: E402
import room_scope     # noqa: E402
import router         # noqa: E402
import sonos          # noqa: E402
import whereabouts    # noqa: E402

DEVICES = [("light.licht", "Licht"), ("switch.tv", "TV"), ("switch.tv_schlafzimmer", "TV Schlafzimmer"),
           ("switch.luftreiniger", "Luftreiniger"), ("switch.tv_led", "TV LED"), ("switch.pc", "PC"),
           ("switch.schlafzimmer_schlafzimmer_tv_autoplay", "Schlafzimmer TV-Autoplay")]     # a Sonos setting
AREAS = {"light.licht": "Wohnzimmer", "switch.tv": "Wohnzimmer", "switch.pc": "Wohnzimmer",
         "climate.wohnzimmer_links": "Wohnzimmer", "switch.tv_schlafzimmer": "Schlafzimmer",
         "switch.luftreiniger": "Schlafzimmer", "switch.schlafzimmer_schlafzimmer_tv_autoplay": "Schlafzimmer", "climate.schlafzimmer_links": "Schlafzimmer",
         "binary_sensor.bad_aufenthaltserkennung_bad": "Bad"}
HOME = {"device_aliases": {"light.licht": ["Wohnzimmer", "Licht", "Lampe"]},
        "climate_groups": {"Wohnzimmer": ["climate.wohnzimmer_links"], "Schlafzimmer": ["climate.schlafzimmer_links"]},
        "room_scope": {"inside": {"Bad": "Schlafzimmer"},
                       "sensors": {"Wohnzimmer": ["binary_sensor.wz"], "Schlafzimmer": ["binary_sensor.sz"],
                                   "Bad": ["binary_sensor.bad"]}}}
CALLS = []
CLIMATE = {}             # entity -> {"state": ..., "attributes": {...}}


def fake_home(name, args):
    CALLS.append((args["entity_id"], args["service"], args.get("data") or {}))
    return f"Erledigt: {args['service']} für {args['entity_id']}."


class Base(unittest.TestCase):
    room, busy, offline = "Wohnzimmer", {"Wohnzimmer"}, False

    def setUp(self):
        CALLS.clear()
        CLIMATE.clear()
        CLIMATE.update({"climate.wohnzimmer_links": {"state": "heat", "attributes": {"temperature": 20}},
                        "climate.schlafzimmer_links": {"state": "heat", "attributes": {"temperature": 20}}})
        self.saved_dev = dict(router._DEV)
        states = [{"entity_id": e, "state": "off", "attributes": {"friendly_name": n}} for e, n in DEVICES]
        self.patches = [
            mock.patch.object(briefing, "_ha_states", return_value=states),
            mock.patch.object(jarvis_mcp, "_home", side_effect=fake_home),
            mock.patch.object(jarvis_mcp, "_ha", side_effect=lambda path, body=None: CLIMATE.get(path.rsplit("/", 1)[-1], {})),
            mock.patch.object(jarvis_profile, "_load_home", return_value=HOME),
            mock.patch.object(jarvis_profile, "ha", side_effect=lambda k, d=None: HOME.get(k, d)),
            mock.patch.object(room_scope, "ENABLED", True),
            mock.patch.object(whereabouts, "configured", return_value=True),
            mock.patch.object(whereabouts, "room", side_effect=lambda now=None: self.room),
            mock.patch.object(whereabouts, "offline", side_effect=lambda: self.offline),
            mock.patch.object(room_scope, "_busy", side_effect=lambda now=None: self.busy),
            mock.patch.object(room_scope, "_areas", return_value={"map": AREAS, "names": {}}),
        ]
        for p in self.patches:
            p.start()
        router._DEV["at"] = 0
        router._CHOICE.update(n="", devs=[], at=0.0, yes=False)
        router._ROOMQ.update(n="", rooms=[], handler=None, at=0.0)
        learning.PATH.unlink(missing_ok=True)
        learning._CACHE["mtime"] = None

    def tearDown(self):
        for p in self.patches:
            p.stop()
        router._DEV.clear()
        router._DEV.update(self.saved_dev)

    def say(self, text):
        r = router.route(text)
        self.assertEqual(r["kind"], "local", f"{text!r} ging ans LLM")
        return r["reply"]


class LivingRoom(Base):
    def test_light_on(self):
        self.say("Licht an")
        self.assertEqual(CALLS, [("light.licht", "turn_on", {})])

    def test_tv_is_the_living_room_tv(self):
        self.say("TV an")
        self.assertEqual(CALLS, [("switch.tv", "turn_on", {})])

    def test_heating_without_room(self):
        self.say("Heizung aus")
        self.assertEqual(CALLS, [("climate.wohnzimmer_links", "set_hvac_mode", {"hvac_mode": "off"})])


class Bedroom(Base):
    room, busy = "Schlafzimmer", {"Schlafzimmer"}

    def test_tv_is_the_bedroom_tv(self):
        self.say("Mach den TV an")
        self.assertEqual(CALLS, [("switch.tv_schlafzimmer", "turn_on", {})])

    def test_named_room_wins(self):
        self.say("TV im Wohnzimmer an")
        self.assertEqual(CALLS, [("switch.tv", "turn_on", {})])

    def test_no_light_here_asks_then_yes(self):
        reply = self.say("Licht an")
        self.assertEqual(CALLS, [])
        self.assertIn("Im Schlafzimmer habe ich kein Licht", reply)
        self.assertIn("im Wohnzimmer anmachen?", reply)
        self.say("Ja")
        self.assertEqual(CALLS, [("light.licht", "turn_on", {})])

    def test_light_on_uses_the_bedroom_lamp(self):
        hue = {"entity_id": "light.schlafzimmer_hue", "state": "off", "attributes": {"friendly_name": "Hue Schlafzimmer"}}
        states = [{"entity_id": e, "state": "off", "attributes": {"friendly_name": nm}} for e, nm in DEVICES] + [hue]
        areas = dict(AREAS, **{"light.schlafzimmer_hue": "Schlafzimmer"})
        extra = [mock.patch.object(briefing, "_ha_states", return_value=states),
                 mock.patch.object(room_scope, "_areas", return_value={"map": areas, "names": {}})]
        for p in extra:
            p.start()
        try:
            router._DEV["at"] = 0
            self.say("Licht an")
            self.assertEqual(CALLS, [("light.schlafzimmer_hue", "turn_on", {})])
            CALLS.clear()
            router._DEV["at"] = 0
            self.say("Licht aus")
            self.assertEqual(CALLS, [("light.schlafzimmer_hue", "turn_off", {})])
            CALLS.clear()
            with mock.patch.object(learning, "alias", return_value=["light.licht"]):   # learned once for the LED
                self.say("Licht an")
            self.assertEqual(CALLS, [("light.schlafzimmer_hue", "turn_on", {})])
        finally:
            for p in reversed(extra):
                p.stop()

    def test_a_learned_wording_still_asks(self):
        with mock.patch.object(learning, "alias", return_value=["light.licht"]):
            self.assertIn("kein Licht", self.say("Licht an"))
        self.assertEqual(CALLS, [])

    def test_no_light_here_asks_then_no(self):
        self.say("Licht an")
        self.assertIn("dann nicht", self.say("Nein"))
        self.assertEqual(CALLS, [])

    def test_light_off_from_bed_just_goes(self):
        self.say("Licht aus")
        self.assertEqual(CALLS, [("light.licht", "turn_off", {})])

    def test_warmer(self):
        self.assertIn("auf 21 Grad", self.say("Mach es wärmer"))
        self.assertEqual(CALLS, [("climate.schlafzimmer_links", "set_temperature", {"temperature": 21.0})])

    def test_warmer_turns_an_off_heating_on(self):
        CLIMATE["climate.schlafzimmer_links"] = {"state": "off", "attributes": {"temperature": 5}}
        self.assertIn("an, 20 Grad", self.say("wärmer"))
        self.assertEqual(CALLS, [("climate.schlafzimmer_links", "set_hvac_mode", {"hvac_mode": "heat"}),
                                 ("climate.schlafzimmer_links", "set_temperature", {"temperature": 20.0})])

    def test_colder_when_off(self):
        CLIMATE["climate.schlafzimmer_links"] = {"state": "off", "attributes": {"temperature": 5}}
        self.assertIn("schon aus", self.say("kälter bitte"))
        self.assertEqual(CALLS, [])

    def test_a_sentence_about_the_weather_is_no_command(self):
        self.assertIsNone(router._climate(router._norm("Draußen wird es heute kälter als gestern")))


class Unsure(Base):
    room, busy = "Wohnzimmer", {"Schlafzimmer"}   # the helper still says living room, the bedroom sensor sees him

    def test_asks_when_it_matters(self):
        reply = self.say("TV an")
        self.assertEqual(CALLS, [])
        self.assertIn("Wohnzimmer oder Schlafzimmer", reply)
        self.say("Schlafzimmer")
        self.assertEqual(CALLS, [("switch.tv_schlafzimmer", "turn_on", {})])

    def test_no_question_when_both_rooms_mean_the_same(self):
        self.say("Licht aus")
        self.assertEqual(CALLS, [("light.licht", "turn_off", {})])

    def test_learned_wording_just_goes(self):
        with mock.patch.object(learning, "alias", return_value=["light.licht"]):
            self.say("Licht an")
        self.assertEqual(CALLS, [("light.licht", "turn_on", {})])

    def test_bare_light_on_asks_when_both_rooms_have_a_lamp(self):
        # acceptance 27.11.2026: the learned "licht" -> LED switched the living room while walking into the bedroom
        hue = {"entity_id": "light.schlafzimmer_hue", "state": "off", "attributes": {"friendly_name": "Hue Schlafzimmer"}}
        states = [{"entity_id": e, "state": "off", "attributes": {"friendly_name": nm}} for e, nm in DEVICES] + [hue]
        areas = dict(AREAS, **{"light.schlafzimmer_hue": "Schlafzimmer"})
        with mock.patch.object(briefing, "_ha_states", return_value=states), \
                mock.patch.object(room_scope, "_areas", return_value={"map": areas, "names": {}}), \
                mock.patch.object(learning, "alias", side_effect=lambda n: ["light.licht"] if "licht" in n else []):
            router._DEV["at"] = 0
            self.assertIn("Wohnzimmer oder Schlafzimmer", self.say("Licht an"))
            self.assertEqual(CALLS, [])
            self.say("Schlafzimmer")
        self.assertEqual(CALLS, [("light.schlafzimmer_hue", "turn_on", {})])

    def test_heating_asks(self):
        self.assertIn("oder", self.say("wärmer"))
        self.say("im Wohnzimmer")
        self.assertEqual(CALLS, [("climate.wohnzimmer_links", "set_temperature", {"temperature": 21.0})])

    def test_cancel(self):
        self.say("TV an")
        self.assertIn("dann nicht", self.say("vergiss es"))
        self.assertEqual(CALLS, [])

    def test_current(self):
        self.assertEqual(room_scope.current(), {"room": "Wohnzimmer", "sure": False,
                                                "candidates": ["Wohnzimmer", "Schlafzimmer"], "status": "ok"})


class Fallbacks(Base):
    room, busy = "Schlafzimmer", {"Schlafzimmer"}

    def test_switched_off_behaves_as_before(self):
        with mock.patch.object(room_scope, "ENABLED", False):
            self.say("TV an")
            self.assertIsNone(router._climate(router._norm("Heizung an")))
            self.assertEqual(room_scope.current()["status"], "off")
        self.assertEqual(CALLS, [("switch.tv", "turn_on", {})])

    def test_home_assistant_down_behaves_as_before(self):
        self.offline = True
        self.say("TV an")
        self.assertEqual(CALLS, [("switch.tv", "turn_on", {})])
        self.assertIn("nicht erreichbar", room_scope.line())

    def test_nobody_seen_keeps_the_last_room(self):
        self.busy = set()                          # asleep: no sensor sees him, the helper keeps the room
        self.assertTrue(room_scope.current()["sure"])

    def test_bathroom_is_its_own_room(self):
        # 27.11.2026 (Nutzer): "Schlafzimmer, Licht an" must not switch the bath LED any more
        self.assertEqual(room_scope.room_of("binary_sensor.bad_aufenthaltserkennung_bad"), "Bad")
        self.assertNotIn("binary_sensor.bad_aufenthaltserkennung_bad", room_scope.eids("Schlafzimmer"))
        self.assertIn("binary_sensor.bad_aufenthaltserkennung_bad", room_scope.eids("Bad"))


class Bath(Base):
    """27.11.2026: the bath is its own room. The helper still says "Schlafzimmer" there (the bath is reached
    through the bedroom); the bath sensor decides, and answers come from the bedroom speaker."""
    room = "Schlafzimmer"
    LED = ("light.bad_led", "LED Bad")
    HUE = ("light.schlafzimmer_hue", "Hue Schlafzimmer")

    def setUp(self):
        super().setUp()
        states = [{"entity_id": e, "state": "off", "attributes": {"friendly_name": nm}}
                  for e, nm in DEVICES + [self.LED, self.HUE]]
        areas = dict(AREAS, **{"light.bad_led": "Bad", "light.schlafzimmer_hue": "Schlafzimmer"})
        self.bath_patches = [mock.patch.object(briefing, "_ha_states", return_value=states),
                             mock.patch.object(room_scope, "_areas", return_value={"map": areas, "names": {}})]
        for p in self.bath_patches:
            p.start()
        router._DEV["at"] = 0

    def tearDown(self):
        for p in reversed(self.bath_patches):     # before Base's own patches of the same names, or they stay on
            p.stop()
        super().tearDown()

    def test_in_the_bath(self):
        self.busy = {"Bad"}
        self.assertEqual(room_scope.current(), {"room": "Bad", "sure": True, "candidates": ["Bad"], "status": "ok"})
        self.say("Licht an")
        self.assertEqual(CALLS, [("light.bad_led", "turn_on", {})])
        self.assertIn("im Bad", room_scope.line())
        self.assertNotIn("zählen als ein", room_scope.line())

    def test_in_the_bedroom_only_the_bedroom_lamp(self):
        self.busy = {"Schlafzimmer"}
        self.say("Licht an")
        self.assertEqual(CALLS, [("light.schlafzimmer_hue", "turn_on", {})])

    def test_named_bedroom_leaves_the_bath_alone(self):
        self.busy = {"Bad"}
        self.say("Licht im Schlafzimmer an")
        self.assertEqual(CALLS, [("light.schlafzimmer_hue", "turn_on", {})])

    def test_both_sensors_busy_keeps_the_bedroom(self):
        self.busy = {"Schlafzimmer", "Bad"}              # walking in: the bedroom sensor holds 15 s
        self.assertEqual(room_scope.current()["room"], "Schlafzimmer")

    def test_answers_from_the_bedroom_speaker(self):
        self.busy = {"Bad"}
        self.assertEqual(room_scope.answer_room("Wohnzimmer"), "Schlafzimmer")
        self.assertEqual(room_scope.answer_room("Bad"), "Schlafzimmer")


class AnswerRoom(Base):
    """19.11.2026: the answer to a voice satellite goes where someone is; with several rooms busy (or none),
    to the room of the satellite that heard him."""
    def test_one_busy_room_wins_over_the_satellite(self):
        self.busy = {"Schlafzimmer"}
        self.assertEqual(room_scope.answer_room("Wohnzimmer"), "Schlafzimmer")
        self.busy = {"Wohnzimmer"}
        self.assertEqual(room_scope.answer_room("Schlafzimmer"), "Wohnzimmer")

    def test_several_busy_rooms_take_the_satellites_room(self):
        self.busy = {"Wohnzimmer", "Schlafzimmer"}
        self.assertEqual(room_scope.answer_room("Schlafzimmer"), "Schlafzimmer")
        self.assertEqual(room_scope.answer_room("Wohnzimmer"), "Wohnzimmer")
        self.assertEqual(room_scope.answer_room("Bad"), "Schlafzimmer")       # area mapped onto its room

    def test_nobody_seen_takes_the_helpers_room(self):
        self.busy, self.room = set(), "Wohnzimmer"            # sitting still: the helper still holds the room
        self.assertEqual(room_scope.answer_room("Schlafzimmer"), "Wohnzimmer")
        self.room = ""                                       # nobody known at all: the satellite's room
        self.assertEqual(room_scope.answer_room("Schlafzimmer"), "Schlafzimmer")

    def test_ha_down_takes_the_satellites_room(self):
        self.busy, self.room = None, ""
        self.assertEqual(room_scope.answer_room("Schlafzimmer"), "Schlafzimmer")

    def test_satellite_without_area(self):
        self.busy, self.room = {"Wohnzimmer", "Schlafzimmer"}, "Wohnzimmer"
        self.assertEqual(room_scope.answer_room(""), "Wohnzimmer")              # the presence helper
        self.busy = {"Schlafzimmer"}
        self.assertEqual(room_scope.answer_room(""), "Schlafzimmer")

    def test_feature_off_keeps_the_satellites_room(self):
        self.busy = {"Schlafzimmer"}
        with mock.patch.object(room_scope, "ENABLED", False):
            self.assertEqual(room_scope.answer_room("Wohnzimmer"), "Wohnzimmer")


class Context(Base):
    room, busy = "Wohnzimmer", {"Wohnzimmer"}

    def test_line_lists_the_devices_of_the_room(self):
        line = room_scope.line()
        self.assertIn("im Wohnzimmer", line)
        self.assertIn("light.licht", line)
        self.assertIn("climate.wohnzimmer_links", line)
        self.assertNotIn("switch.pc", line)        # keeps things alive: never meant by "aus"
        self.assertNotIn("Schlafzimmer (", line)

    def test_unsure_line_says_so(self):
        self.busy = {"Schlafzimmer"}
        self.assertIn("unsicher", room_scope.line())


class Presence(unittest.TestCase):
    """whereabouts.room(): a hiccup keeps the last room for STALE_S, then it is no longer trusted."""

    def setUp(self):
        whereabouts.forget()
        self.p = [mock.patch.object(whereabouts, "configured", return_value=True)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        whereabouts.forget()

    def _answer(self, state):
        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return ('{"state": "%s"}' % state).encode()
        return mock.patch.object(whereabouts.urllib.request, "urlopen", return_value=R())

    def test_hiccup_then_stale(self):
        with self._answer("Schlafzimmer"):
            self.assertEqual(whereabouts.room(1000.0), "Schlafzimmer")
        self.assertFalse(whereabouts.offline())
        with mock.patch.object(whereabouts.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertEqual(whereabouts.room(1100.0), "Schlafzimmer")
            self.assertTrue(whereabouts.offline())
            self.assertEqual(whereabouts.room(1000.0 + whereabouts.STALE_S + 50), "")
        with self._answer("Wohnzimmer"):
            self.assertEqual(whereabouts.room(2000.0), "Wohnzimmer")
        self.assertFalse(whereabouts.offline())

    def test_unavailable_helper_counts_as_offline(self):
        with self._answer("unavailable"):
            self.assertEqual(whereabouts.room(1000.0), "")
        self.assertTrue(whereabouts.offline())


class Output(unittest.TestCase):
    """"Wo ich bin" without presence or with a dead Sonos: the device answers and says why, once."""
    SZ = "media_player.schlafzimmer_schlafzimmer"

    def setUp(self):
        sonos._NOTE.update(why="", told="")
        sonos._PLAYER.clear()
        self.offline, self.state = False, "playing"
        self.p = [mock.patch.object(whereabouts, "room", return_value="Schlafzimmer"),
                  mock.patch.object(whereabouts, "offline", side_effect=lambda: self.offline),
                  mock.patch.object(whereabouts, "speaker", return_value=self.SZ),
                  mock.patch.object(sonos, "label", side_effect=lambda e: "Sonos Schlafzimmer" if e == self.SZ else ""),
                  mock.patch.object(sonos, "_ha", side_effect=lambda path, body=None:
                                    ('{"state": "%s"}' % self.state).encode())]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        sonos._NOTE.update(why="", told="")
        sonos._PLAYER.clear()

    def test_room_speaker(self):
        self.assertEqual(sonos.resolve(sonos.AUTO), self.SZ)
        self.assertEqual(sonos.fallback_note(), "")

    def test_presence_down_told_once(self):
        self.offline = True
        self.assertEqual(sonos.resolve(sonos.AUTO), "")
        self.assertIn("welchem Raum", sonos.fallback_note())
        sonos.resolve(sonos.AUTO)
        self.assertEqual(sonos.fallback_note(), "")
        self.offline = False                        # back: the next outage is told again
        self.assertEqual(sonos.resolve(sonos.AUTO), self.SZ)
        self.offline = True
        sonos.resolve(sonos.AUTO)
        self.assertIn("welchem Raum", sonos.fallback_note())

    def test_unavailable_sonos(self):
        self.state = "unavailable"
        self.assertEqual(sonos.resolve(sonos.AUTO), "")
        self.assertIn("Sonos Schlafzimmer ist gerade nicht erreichbar", sonos.fallback_note())

    def test_failed_announcement(self):
        self.assertIn("antwortet nicht", sonos.failed(self.SZ))
        self.assertEqual(sonos.resolve(sonos.AUTO), "")      # remembered as dead for PLAYER_TTL_S
        sonos._PLAYER[self.SZ] = (time.time() - sonos.PLAYER_TTL_S - 1, False)
        self.assertEqual(sonos.resolve(sonos.AUTO), self.SZ)  # alive again after the next look


if __name__ == "__main__":
    unittest.main()
