"""router._climate_night: "Heizung heute Nacht anlassen" sets the HA flag that skips the bedroom's night switch-off."""
import isolate  # noqa: F401  (must come first)
import unittest
from unittest import mock

import router

HOME = {"climate_groups": {"Schlafzimmer": ["climate.schlafzimmer_links", "climate.schlafzimmer_rechts"],
                           "Wohnzimmer": ["climate.wohnzimmer_links"]}}


class ClimateNight(unittest.TestCase):
    def run_route(self, text, state="heat"):
        calls = []

        def ha(path, body=None):
            calls.append((path, body))
            return {"state": state} if body is None else []
        with mock.patch("jarvis_mcp._ha", side_effect=ha), \
                mock.patch("jarvis_mcp._home", return_value="Erledigt.") as home, \
                mock.patch("jarvis_profile._load_home", return_value=HOME):
            r = router.route(text)
        return r, [c for c in calls if c[1] is not None], home

    def test_keep_on_sets_flag(self):
        for text in ("Heizung heute Nacht anlassen", "Lass die Heizung die ganze Nacht an",
                     "Schalte die Heizung die ganze Nacht über nicht aus"):
            r, posts, home = self.run_route(text)
            self.assertEqual(r["kind"], "local", text)
            self.assertIn("bleibt heute Nacht an", r["reply"])
            self.assertEqual(posts, [("/api/services/input_boolean/turn_on",
                                      {"entity_id": "input_boolean.jarvis_heizung_nacht_an"})])
            home.assert_not_called()

    def test_keep_on_turns_off_heating_on(self):
        r, _, home = self.run_route("Heizung heute Nacht anlassen", state="off")
        self.assertIn("eingeschaltet", r["reply"])
        self.assertEqual(home.call_count, 2)
        self.assertEqual(home.call_args.args[1]["data"], {"hvac_mode": "heat"})

    def test_back_to_normal(self):
        r, posts, _ = self.run_route("Heizung heute Nacht doch normal ausmachen")
        self.assertIn("normale Regel", r["reply"])
        self.assertEqual(posts[0][0], "/api/services/input_boolean/turn_off")

    def test_plain_commands_untouched(self):
        self.assertIsNone(router._climate_night(router._norm("Heizung an")))
        self.assertIsNone(router._climate_night(router._norm("Licht heute Nacht anlassen")))


if __name__ == "__main__":
    unittest.main()
