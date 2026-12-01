"""house_now: the devices' states go into the context, so a house question needs no home_states round trip."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import commands  # noqa: E402
import ha_events  # noqa: E402
import house_now  # noqa: E402


def st(eid, state, **attrs):
    return {"entity_id": eid, "state": state, "attributes": attrs}


STATES = [
    st("fan.core_300s_series", "on", friendly_name="Core 300S Series", preset_mode="sleep"),
    st("switch.luftreiniger", "on", friendly_name="Luftreiniger"),
    st("light.schlafzimmer_hue", "on", friendly_name="Hue Schlafzimmer", brightness=128),
    st("climate.schlafzimmer_links", "heat", friendly_name="Schlafzimmer links", current_temperature=17.3, temperature=20),
    st("climate.wohnzimmer_rechts", "off", friendly_name="Wohnzimmer Rechts", current_temperature=19.1, temperature=20),
    st("sensor.temperature_humidity_sensor_temperatur_2", "18.5", friendly_name="Schlafzimmer Temperatur",
       device_class="temperature", unit_of_measurement="°C"),
    st("sensor.x1c_druckbetttemperatur", "60", friendly_name="Druckbett", device_class="temperature"),
    st("media_player.schlafzimmer", "playing", friendly_name="Sonos", media_artist="Daft Punk", media_title="Veridis Quo"),
    st("media_player.echo", "idle", friendly_name="Echo"),
    st("switch.kuehlschrank", "on", friendly_name="Kühlschrank"),
    st("switch.p110_internet_access", "on", friendly_name="P110 Internetzugang"),
    st("switch.respeaker_schlafzimmer_mic_mute", "off", friendly_name="ReSpeaker Mic mute"),
    st("light.kaputt", "unavailable", friendly_name="Kaputt"),
    st("switch.kuche_boiler", "off", friendly_name="Küche Boiler"),
]
ROOMS = {"fan.core_300s_series": "Schlafzimmer", "switch.luftreiniger": "Schlafzimmer", "light.schlafzimmer_hue": "Schlafzimmer",
         "climate.schlafzimmer_links": "Schlafzimmer", "climate.wohnzimmer_rechts": "Wohnzimmer",
         "media_player.schlafzimmer": "Schlafzimmer", "switch.kuehlschrank": "Küche"}
METERS = {"switch.luftreiniger": "fan.core_300s_series"}


class Lines(unittest.TestCase):
    def setUp(self):
        self.text = "\n".join(house_now.lines(STATES, lambda e: ROOMS.get(e, ""), METERS))

    def test_what_a_question_needs(self):
        t = self.text
        self.assertIn("Core 300S Series = Luftreiniger (fan.core_300s_series): an, Modus sleep", t)
        self.assertIn("Luftreiniger (switch.luftreiniger): an, nur Messsteckdose, nie schalten, Gerät: fan.core_300s_series", t)
        self.assertIn("Hue Schlafzimmer (light.schlafzimmer_hue): an, 50 %", t)
        self.assertIn("Schlafzimmer links (climate.schlafzimmer_links): heizt, am Heizkörper 17,3 °C, Soll 20 °C", t)
        self.assertIn("Wohnzimmer Rechts (climate.wohnzimmer_rechts): aus, am Heizkörper 19,1 °C\n", t + "\n")
        self.assertIn("Schlafzimmer (Sensoren: Schlafzimmer Temperatur 18,5 °C)", t)   # room from the sensor's name
        self.assertIn("spielt, Daft Punk – Veridis Quo", t)

    def test_noise_left_out(self):
        for gone in ("Druckbett", "Echo", "Kühlschrank", "P110", "Mic mute", "Kaputt"):
            self.assertNotIn(gone, self.text)
        self.assertTrue(self.text.endswith("ohne Raum: Küche Boiler (switch.kuche_boiler): aus"))


class Block(unittest.TestCase):
    def test_only_with_the_live_copy_and_capped(self):
        with unittest.mock.patch.object(ha_events, "states", return_value=None):
            self.assertEqual(house_now.block(), "")
        with unittest.mock.patch.object(ha_events, "states", return_value=STATES * 40), \
                unittest.mock.patch("room_scope.room_of", lambda e: ROOMS.get(e, "")), \
                unittest.mock.patch("jarvis_mcp.metering_only", return_value=METERS), \
                unittest.mock.patch.object(house_now, "MAX_CHARS", 300):
            b = house_now.block()
        self.assertTrue(b.startswith("Haus jetzt (live aus Home Assistant):"))
        self.assertLessEqual(len(b), 302)

    def test_switched_off(self):
        with unittest.mock.patch.object(house_now, "ENABLED", False):
            self.assertEqual(house_now.block(), "")

    def test_only_house_questions_carry_it(self):
        with unittest.mock.patch.object(house_now, "block", return_value="Haus jetzt (live aus Home Assistant):\nX"):
            self.assertIn("Haus jetzt", commands.lean_prefix("Ist das Licht an?", ["memory", "home", "web"]))
            self.assertNotIn("Haus jetzt", commands.lean_prefix("Wer war Goethe?", ["memory", "web"]))


if __name__ == "__main__":
    unittest.main()
