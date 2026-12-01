"""A socket that only measures a device's power is never switched; the device itself (a fan) can be set."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import briefing  # noqa: E402
import jarvis_mcp  # noqa: E402
import jarvis_profile  # noqa: E402
import router  # noqa: E402
import routines  # noqa: E402

REAL_HOME = jarvis_mcp._home           # test_router.py swaps it for a fake at import, after this file
PLUG, FAN = "switch.luftreiniger", "fan.core_300s_series"
HOME = {"metering_only": {"_comment": "x", PLUG: FAN, "switch.kuehlschrank_messung": ""}}
STATES = [{"entity_id": PLUG, "state": "on", "attributes": {"friendly_name": "Luftreiniger"}},
          {"entity_id": FAN, "state": "on", "attributes": {"friendly_name": "Core 300S Series"}},
          {"entity_id": "switch.tv", "state": "off", "attributes": {"friendly_name": "TV Steckdose"}}]


class Base(unittest.TestCase):
    def setUp(self):
        if REAL_HOME.__name__ != "_home":
            self.skipTest("jarvis_mcp._home was replaced before this file was imported")
        self.calls = []

        def ha(path, body=None):
            self.calls.append((path, body))
            if path == "/api/states":
                return STATES
            if path.startswith("/api/states/"):
                return {"state": "on", "attributes": {}}
            return None
        for target, name, value in ((jarvis_profile, "_load_home", lambda: HOME), (jarvis_mcp, "_ha", ha),
                                    (jarvis_mcp, "HA_TOKEN", "x"), (jarvis_mcp, "VERIFY_S", 0)):
            p = unittest.mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def control(self, **args):
        return REAL_HOME("home_control", args)

    def services(self):
        return [(p, b) for p, b in self.calls if p.startswith("/api/services/")]


class Socket(Base):
    def test_never_switched_whatever_the_service(self):
        for service in ("turn_off", "turn_on", "toggle", "switch.turn_off"):
            out = self.control(entity_id=PLUG, service=service)
            self.assertIn("nur eine Messsteckdose", out)
            self.assertIn(FAN, out)
        self.assertIn("Abgelehnt", self.control(entity_id="switch.kuehlschrank_messung", service="turn_off"))
        self.assertEqual(self.services(), [])

    def test_other_sockets_still_switch(self):
        self.assertIn("Erledigt", self.control(entity_id="switch.tv", service="turn_on"))
        self.assertEqual(self.services(), [("/api/services/switch/turn_on", {"entity_id": "switch.tv"})])

    def test_home_states_says_so(self):
        out = REAL_HOME("home_states", {"search": "luftreiniger"})
        self.assertIn(f"nur Messsteckdose, nie schalten; das Gerät steuert man über {FAN}", out)
        self.assertNotIn("Messsteckdose", REAL_HOME("home_states", {"search": "tv"}))

    def test_routines_refuse_it(self):
        self.assertIn("Messsteckdose", routines.validate([{"ha": "switch.turn_off", "entity_id": PLUG}]))
        self.assertEqual(routines.validate([{"ha": "fan.set_preset_mode", "entity_id": FAN,
                                             "data": {"preset_mode": "sleep"}}]), "")
        with self.assertRaises(PermissionError):
            routines._ha_step({"ha": "switch.turn_off", "entity_id": PLUG})
        self.assertEqual(self.services(), [])

    def test_the_local_router_never_picks_it(self):
        states, at, cached = briefing._ha_states, router._DEV["at"], router._DEV["list"]
        briefing._ha_states = lambda: STATES
        router._DEV["at"] = 0
        try:
            self.assertEqual(sorted(d["eid"] for d in router._devices()), [FAN, "switch.tv"])
        finally:
            briefing._ha_states = states
            router._DEV.update(at=at, list=cached)


class Fan(Base):
    def test_domain_prefix_and_data_as_text(self):
        # the three calls refused as "ungültiger Dienst" on 22.11.2026 17:02
        self.assertIn("Erledigt", self.control(entity_id=FAN, service="fan.set_preset_mode", data='{"preset_mode": "auto"}'))
        self.assertIn("Erledigt", self.control(entity_id=FAN, service="fan.turn_on", data='{"preset_mode": "sleep"}'))
        self.assertIn("Erledigt", self.control(entity_id=FAN, service="set_percentage", data={"percentage": 66}))
        self.assertEqual(self.services(), [
            ("/api/services/fan/set_preset_mode", {"preset_mode": "auto", "entity_id": FAN}),
            ("/api/services/fan/turn_on", {"preset_mode": "sleep", "entity_id": FAN}),
            ("/api/services/fan/set_percentage", {"percentage": 66, "entity_id": FAN})])

    def test_foreign_prefix_and_bad_data(self):
        self.assertIn("passt nicht", self.control(entity_id=FAN, service="switch.turn_off"))
        self.assertIn("passt nicht", self.control(entity_id="light.x", service="homeassistant.restart"))
        self.assertIn("ungültiger Dienst", self.control(entity_id=FAN, service="fan.turn_on/../x"))
        self.assertIn("kein gültiges JSON", self.control(entity_id=FAN, service="turn_on", data="{kaputt"))
        self.assertIn("Objekt", self.control(entity_id=FAN, service="turn_on", data="[1]"))
        self.assertEqual(self.services(), [])


if __name__ == "__main__":
    unittest.main()
