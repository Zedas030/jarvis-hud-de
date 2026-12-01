"""
Found in the Windows → server check of 25.11.2026: what behaved differently once Jarvis ran on Ubuntu and the
PC was often off, plus the room commands that misbehaved in bed.

    .venv\\Scripts\\python.exe -m unittest tests.test_server_parity -v
"""
import os
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import desktop      # noqa: E402
import jarvis_mcp   # noqa: E402
import listen_duck  # noqa: E402
import pc           # noqa: E402
import pc_link      # noqa: E402
import router       # noqa: E402
import speakers     # noqa: E402
import spotify      # noqa: E402


class RoomMusicOff(unittest.TestCase):
    """"Schlafzimmer, Musik aus" moved the music INTO the bedroom instead of stopping it."""
    def setUp(self):
        router.forget_topic()
        self.music = []
        self.patches = [mock.patch.object(speakers, "rooms", return_value=["Wohnzimmer", "Schlafzimmer"]),
                        mock.patch.object(jarvis_mcp, "_music",
                                          side_effect=lambda a: self.music.append(a) or "Erledigt: pause.")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_room_and_off_pauses(self):
        for text in ("Schlafzimmer, Musik aus.", "Schlafzimmermusik aus.", "Mach die Musik im Schlafzimmer aus.",
                     "Musik im Wohnzimmer pausieren.", "Stoppung, Schlafzimmermusik."):
            self.music.clear()
            r = router.route(text)
            self.assertEqual([a.get("action") for a in self.music], ["pause"], text)
            self.assertTrue(r["silent"], text)

    def test_a_real_move_still_moves(self):
        router.route("Musik aus dem Schlafzimmer ins Wohnzimmer.")
        self.assertEqual(self.music, [{"action": "transfer", "room": "Wohnzimmer"}])
        self.music.clear()
        router.route("Musik im Schlafzimmer an.")
        self.assertEqual(self.music[0]["action"], "on")


class RoomTemperature(unittest.TestCase):
    STATES = {"climate.wz_l": {"state": "heat", "attributes": {"current_temperature": 21.4, "temperature": 21,
                                                               "hvac_action": "heating"}},
              "climate.wz_r": {"state": "heat", "attributes": {"current_temperature": 21.0, "temperature": 21}},
              "climate.sz": {"state": "off", "attributes": {"current_temperature": 17.5, "temperature": 18}}}

    def setUp(self):
        router.forget_topic()
        home = {"climate_groups": {"Wohnzimmer": ["climate.wz_l", "climate.wz_r"], "Schlafzimmer": ["climate.sz"]}}
        self.patches = [mock.patch("jarvis_profile._load_home", return_value=home),
                        mock.patch.object(jarvis_mcp, "_ha",
                                          side_effect=lambda p, b=None: self.STATES.get(p.rsplit("/", 1)[-1], {})),
                        mock.patch("whereabouts.room", return_value="Schlafzimmer")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_room_named(self):
        self.assertEqual(router._room_temp(router._norm("Wie warm ist es im Wohnzimmer?")),
                         "Im Wohnzimmer sind es 21,2 Grad, die Heizung steht auf 21 und heizt gerade, Sir.")

    def test_here_and_heating_off(self):
        self.assertEqual(router._room_temp(router._norm("Wie warm ist es hier drinnen?")),
                         "Im Schlafzimmer sind es 17,5 Grad, die Heizung ist aus, Sir.")

    def test_outside_stays_weather(self):
        self.assertIsNone(router._room_temp(router._norm("Wie warm ist es draußen?")))
        self.assertIsNone(router._room_temp(router._norm("Wie warm wird es morgen?")))
        self.assertIsNone(router._room_temp(router._norm("Stell die Temperatur im Wohnzimmer auf 22.")))


class PcOff(unittest.TestCase):
    """On Windows the PC was always on; on the server "Der PC ist aus" must only answer sentences about the PC."""
    def test_sound_words_without_pc_go_on(self):
        with mock.patch.object(pc, "_handle", side_effect=pc_link.Offline("x")):
            self.assertIsNone(pc.handle(router._norm("Ton aus"), "Ton aus"))
            self.assertIsNone(pc.handle(router._norm("Lautstärke hoch"), "Lautstärke hoch"))
            self.assertEqual(pc.handle(router._norm("Mach den PC leiser"), "Mach den PC leiser"), pc.PC_OFF)
            self.assertEqual(pc.handle(router._norm("Sperr den Rechner"), "Sperr den Rechner"), pc.PC_OFF)

    def test_windows_offline_only_for_window_words(self):
        self.assertIsNone(desktop._plan_offline("heizung links"))
        self.assertIsNone(desktop._plan_offline("wohnzimmer rechts"))
        self.assertEqual(desktop._plan_offline("spotify rechts"), desktop.PC_OFF)
        self.assertEqual(desktop._plan_offline("chrome links und code rechts"), desktop.PC_OFF)


class DuckedPcVolumes(unittest.TestCase):
    """Opera stayed at 10 % when the PC was away the moment the volumes should go back."""
    def setUp(self):
        listen_duck._PC_LATER.clear()
        listen_duck._STATE["pc"] = {101: 0.8, 202: 0.5}

    def tearDown(self):
        listen_duck._PC_LATER.clear()
        listen_duck._STATE["pc"] = {}

    def test_kept_and_put_back_when_the_pc_returns(self):
        with mock.patch.object(listen_duck, "_sessions_up", side_effect=pc_link.Offline("x")):
            listen_duck._pc_up()
        self.assertEqual(listen_duck._PC_LATER, {101: 0.8, 202: 0.5})
        with mock.patch.object(listen_duck, "_sessions_up") as up, mock.patch.object(listen_duck, "_save"):
            listen_duck._pc_later()
        up.assert_called_once_with({101: 0.8, 202: 0.5})
        self.assertEqual(listen_duck._PC_LATER, {})

    def test_still_away_keeps_them(self):
        listen_duck._PC_LATER.update({101: 0.8})
        with mock.patch.object(listen_duck, "_sessions_up", side_effect=pc_link.Failed("x")):
            listen_duck._pc_later()
        self.assertEqual(listen_duck._PC_LATER, {101: 0.8})


class SpotifyVolume(unittest.TestCase):
    """"Musik lauter" pressed the PC's volume keys, which never reached the soundbar."""
    def setUp(self):
        spotify.forget()
        self.patches = [mock.patch.object(spotify, "configured", return_value=True),
                        mock.patch.object(spotify, "_set_volume", return_value=True)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        spotify.forget()

    def test_step_on_the_playing_device(self):
        with mock.patch.object(spotify, "_player", return_value=(True, "bar", 30)):
            self.assertEqual(spotify.step_volume(True), 40)
        spotify._set_volume.assert_called_once_with(40, "bar")

    def test_wake_word_hold_counts_from_the_old_volume(self):
        spotify._HELD.update(device="bar", volume=30, quiet=9)
        with mock.patch.object(spotify, "_player", return_value=(True, "bar", 9)):
            self.assertEqual(spotify.step_volume(False), 20)
        self.assertIsNone(spotify._HELD["volume"])

    def test_nothing_plays(self):
        with mock.patch.object(spotify, "_player", return_value=(False, None, None)):
            self.assertIsNone(spotify.step_volume(True))

    def test_music_tool_uses_it_before_the_keys(self):
        with mock.patch.object(jarvis_mcp, "_speaker_control", return_value=None), \
                mock.patch.object(spotify, "step_volume", return_value=40), \
                mock.patch.object(jarvis_mcp, "_media_key") as keys:
            self.assertEqual(jarvis_mcp._music({"action": "volume_up"}), "Erledigt: volume_up.")
        keys.assert_not_called()


class RelayErrors(unittest.TestCase):
    def test_timeout_or_server_error_is_no_pc_off(self):
        with mock.patch.dict(os.environ, {"JARVIS_PERM_URL": "http://127.0.0.1:9/api/permission/request"}):
            err = urllib.error.HTTPError("u", 500, "x", {}, None)
            with mock.patch("urllib.request.urlopen", side_effect=err):
                with self.assertRaises(pc_link.Failed):
                    pc_link._relay("/api/pc/call", {}, 1)
            with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("t")):
                with self.assertRaises(pc_link.Failed):
                    pc_link._relay("/api/pc/call", {}, 1)
            with mock.patch("urllib.request.urlopen", side_effect=ConnectionRefusedError("r")):
                with self.assertRaises(pc_link.Offline):
                    pc_link._relay("/api/pc/call", {}, 1)


if __name__ == "__main__":
    unittest.main()
