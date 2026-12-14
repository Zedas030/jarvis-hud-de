"""
TV/YouTube go quiet while a living-room satellite listens and Jarvis answers, and come back exactly —
no PC sound, no network.

    .venv\\Scripts\\python.exe -m unittest tests.test_listen_duck -v
"""
import isolate  # noqa: F401  (must come first)
import time
import unittest
from unittest import mock

import listen_duck

PE = "assist_satellite.wohnzimmer_home_assistant_voice_a1b2c4_assist_satellit"
BED = "assist_satellite.respeaker_schlafzimmer_assist_satellit"
SONOS = "media_player.bedroom"
FIRE = "192.0.2.66:5555"


def settle(limit=2.0):
    deadline = time.time() + limit
    while time.time() < deadline and (listen_duck._STATE["pc"] or listen_duck._STATE["bar_muted"]
                                      or listen_duck._STATE["players"]):
        time.sleep(0.02)
    time.sleep(0.05)


def change(eid, old, new):
    return {"entity_id": eid, "old_state": {"state": old}, "new_state": {"state": new}}


class Fake:
    def __init__(self):
        self.vol = {1: ("chrome.exe", 0.8), 2: ("python.exe", 1.0), 3: ("spotify.exe", 0.5)}
        self.bar = {"mute": "off"}
        self.bar_calls = []
        self.players = {SONOS: ["playing", 0.42]}
        self.player_calls = []
        self.tvs = {FIRE: [True, 18]}
        self.tv_calls = []

    def tv(self, host):
        return tuple(self.tvs[host])

    def tv_set(self, host, vol):
        self.tv_calls.append((host, vol))
        self.tvs[host][1] = vol

    def player(self, eid):
        return tuple(self.players[eid])

    def player_set(self, eid, vol):
        self.player_calls.append((eid, vol))
        self.players[eid][1] = vol

    def sessions(self):
        return [(k, n, (lambda k=k: self.vol[k][1]), (lambda v, k=k: self.vol.__setitem__(k, (self.vol[k][0], v))))
                for k, (n, _) in self.vol.items()]

    def soundbar(self, cmd, *params):
        self.bar_calls.append(cmd)
        if cmd == "GetMute":
            return f'<response result="ok"><mute>{self.bar["mute"]}</mute></response>'
        if cmd == "SetMute":
            self.bar["mute"] = params[0][1]
        return '<response result="ok"/>'


class ListenDuck(unittest.TestCase):
    def setUp(self):
        listen_duck.reset()
        self.f = Fake()
        self.talking = [False]
        self.p = [mock.patch.object(listen_duck, "_pc_sessions", self.f.sessions),
                  mock.patch.object(listen_duck, "_bar", self.f.soundbar),
                  mock.patch.object(listen_duck, "SOUNDBAR", "192.0.2.10"),
                  mock.patch.object(listen_duck, "BAR_ROOMS", ["wohnzimmer"]),
                  mock.patch.object(listen_duck, "_player", self.f.player),
                  mock.patch.object(listen_duck, "_player_set", self.f.player_set),
                  mock.patch.object(listen_duck, "_held_elsewhere", lambda eid: eid in self.held),
                  mock.patch.object(listen_duck, "PLAYERS", {"schlafzimmer": [SONOS]}),
                  mock.patch.object(listen_duck, "DUCK_PLAYER", 0.08),
                  mock.patch.object(listen_duck, "_tv", self.f.tv),
                  mock.patch.object(listen_duck, "_tv_set", self.f.tv_set),
                  mock.patch.object(listen_duck, "TVS", {}),
                  mock.patch.object(listen_duck, "DUCK_TV", 0.1),
                  mock.patch.object(listen_duck, "ENABLED", True),
                  mock.patch.object(listen_duck, "GRACE_S", 0),
                  mock.patch.object(listen_duck, "QUIET_S", 0.05),
                  mock.patch.object(listen_duck, "POLL_S", 0.01),
                  mock.patch.object(listen_duck, "_jarvis_talking", lambda: self.talking[0]),
                  mock.patch.object(listen_duck, "_area", lambda sat: self.areas.get(sat, ""))]
        self.areas = {}
        self.held = set()
        for p in self.p:
            p.start()

    def tearDown(self):
        listen_duck.reset()
        for p in self.p:
            p.stop()

    def test_down_while_listening_and_back_after(self):
        self.assertEqual(listen_duck.start(PE), ["PC x2", "Soundbar stumm"])
        self.assertAlmostEqual(self.f.vol[1][1], 0.08)
        self.assertEqual(self.f.vol[2][1], 1.0, "Jarvis' own process is left alone")
        self.assertEqual(self.f.bar["mute"], "on")
        self.assertTrue(listen_duck.end(PE))
        settle()
        self.assertEqual((self.f.vol[1][1], self.f.vol[3][1]), (0.8, 0.5))
        self.assertEqual(self.f.bar["mute"], "off")

    def test_stays_quiet_while_jarvis_answers(self):
        listen_duck.start(PE)
        self.talking[0] = True
        listen_duck.end(PE)
        time.sleep(0.3)
        self.assertAlmostEqual(self.f.vol[1][1], 0.08, msg="still answering: the room stays quiet")
        self.talking[0] = False
        settle()
        self.assertEqual(self.f.vol[1][1], 0.8)

    def test_listening_again_while_answering_keeps_it_down_once(self):
        listen_duck.start(PE)
        self.talking[0] = True
        listen_duck.end(PE)
        listen_duck.start(PE)                     # he talks over the answer
        self.talking[0] = False
        time.sleep(0.3)
        self.assertAlmostEqual(self.f.vol[1][1], 0.08, msg="the first release must not undo the second listening")
        self.assertEqual(self.f.bar_calls.count("SetMute"), 1)
        listen_duck.end(PE)
        settle()
        self.assertEqual(self.f.vol[1][1], 0.8, "back to the volume before the FIRST duck")
        self.assertEqual(self.f.bar["mute"], "off")

    def test_a_soundbar_he_muted_stays_muted(self):
        self.f.bar["mute"] = "on"
        self.assertEqual(listen_duck.start(PE), ["PC x2"])
        listen_duck.end(PE)
        settle()
        self.assertEqual(self.f.bar["mute"], "on")
        self.assertNotIn("SetMute", self.f.bar_calls)

    def test_only_living_room_satellites(self):
        self.assertEqual(listen_duck.start("assist_satellite.esp32_s3_box_3_a1b2c5_assist_satellit"), [])
        self.assertEqual(self.f.vol[1][1], 0.8)

    def test_a_satellite_without_the_room_in_its_id_counts_by_its_area(self):
        # 20.11.2026: the re-flashed Voice PE is assist_satellite.home_assistant_voice_a1b2c3_assist_satellit
        new = "assist_satellite.home_assistant_voice_a1b2c3_assist_satellit"
        self.assertEqual(listen_duck.start(new), [])
        self.areas[new] = "wohnzimmer"
        self.assertEqual(listen_duck.start(new), ["PC x2", "Soundbar stumm"])

    def test_soundbar_off_does_not_stop_the_pc(self):
        def off(cmd, *params):
            raise OSError("timed out")
        with mock.patch.object(listen_duck, "_bar", off):
            self.assertEqual(listen_duck.start(PE), ["PC x2"])
            self.assertTrue(listen_duck.end(PE))
            settle()
        self.assertEqual(self.f.vol[1][1], 0.8)

    def test_safety_limit_brings_it_back(self):
        self.talking[0] = True                    # even while Jarvis still talks
        with mock.patch.object(listen_duck, "MAX_S", 0.05):
            listen_duck.start(PE)
            time.sleep(0.3)
        self.assertEqual(self.f.vol[1][1], 0.8)
        self.assertEqual(self.f.bar["mute"], "off")

    def test_a_restart_in_between_is_put_right_on_the_next_start(self):
        listen_duck.start(PE)
        self.assertTrue(listen_duck.STATE_FILE.exists())
        listen_duck._STATE["timer"].cancel()
        listen_duck._STATE.update(who=set(), pc={}, bar_muted=False, timer=None)   # the process is gone
        self.assertTrue(listen_duck.recover())
        self.assertEqual((self.f.vol[1][1], self.f.vol[3][1]), (0.8, 0.5))
        self.assertEqual(self.f.bar["mute"], "off")
        self.assertFalse(listen_duck.STATE_FILE.exists())
        self.assertFalse(listen_duck.recover(), "nothing left: nothing to do")

    def test_bedroom_satellite_turns_the_bedroom_speaker_down_and_back(self):
        self.assertEqual(listen_duck.start(BED), [SONOS])
        self.assertEqual(self.f.players[SONOS][1], 0.08)
        self.assertEqual(self.f.vol[1][1], 0.8, "the PC is in the living room")
        self.assertEqual(self.f.bar_calls, [])
        self.talking[0] = True
        listen_duck.end(BED)
        time.sleep(0.3)
        self.assertEqual(self.f.players[SONOS][1], 0.08, "still answering: the music stays down")
        self.talking[0] = False
        settle()
        self.assertEqual(self.f.players[SONOS][1], 0.42)

    def test_soundbar_in_the_bedroom_mutes_for_the_bedroom_satellite_only(self):
        # 03.12.2026 the bar moved to the bedroom TV; the PC stays in the living room
        with mock.patch.object(listen_duck, "BAR_ROOMS", ["schlafzimmer"]):
            self.assertEqual(listen_duck.start(PE), ["PC x2"])
            listen_duck.end(PE)
            settle()
            self.assertEqual(self.f.bar_calls, [])
            self.assertEqual(listen_duck.start(BED), ["Soundbar stumm", SONOS])
            self.assertEqual(self.f.bar["mute"], "on")
            self.assertEqual(self.f.vol[1][1], 0.8, "the PC is not in the bedroom")
            listen_duck.end(BED)
            settle()
            self.assertEqual(self.f.bar["mute"], "off")

    def test_living_room_satellite_leaves_the_bedroom_speaker(self):
        listen_duck.start(PE)
        self.assertEqual(self.f.player_calls, [])

    def test_bedroom_satellite_is_found_by_its_area(self):
        new = "assist_satellite.respeaker_0a1b2c_assist_satellit"
        self.areas[new] = "schlafzimmer"
        self.assertEqual(listen_duck.start(new), [SONOS])

    def test_a_silent_or_quiet_speaker_is_left_alone(self):
        self.f.players[SONOS] = ["paused", 0.42]
        self.assertEqual(listen_duck.start(BED), [])
        listen_duck.end(BED)
        settle()
        self.f.players[SONOS] = ["playing", 0.09]
        self.assertEqual(listen_duck.start(BED), [])
        self.assertEqual(self.f.player_calls, [])

    def test_a_speaker_he_turned_meanwhile_keeps_his_volume(self):
        listen_duck.start(BED)
        self.f.players[SONOS][1] = 0.3
        listen_duck.end(BED)
        settle()
        self.assertEqual(self.f.players[SONOS][1], 0.3)

    def test_a_speaker_the_hud_already_holds_down_is_not_touched(self):
        self.held.add(SONOS)
        self.assertEqual(listen_duck.start(BED), [])
        self.assertEqual(self.f.player_calls, [])

    def test_speaker_not_answering_changes_nothing(self):
        def gone(eid):
            raise OSError("timed out")
        with mock.patch.object(listen_duck, "_player", gone):
            self.assertEqual(listen_duck.start(BED), [])
            listen_duck.end(BED)
            settle()
        self.assertEqual(self.f.player_calls, [])

    def test_a_restart_in_between_brings_the_speaker_back(self):
        listen_duck.start(BED)
        listen_duck._STATE["timer"].cancel()
        listen_duck._STATE.update(who=set(), players={}, timer=None)               # the process is gone
        self.assertTrue(listen_duck.recover())
        self.assertEqual(self.f.players[SONOS][1], 0.42)
        self.assertFalse(listen_duck.STATE_FILE.exists())

    def test_bedroom_fire_tv_goes_down_and_back(self):
        with mock.patch.object(listen_duck, "TVS", {"schlafzimmer": [FIRE]}):
            self.assertEqual(listen_duck.start(BED), [SONOS, "TV 192.0.2.66"])
            self.assertEqual(self.f.tvs[FIRE][1], 2)
            listen_duck.end(BED)
            settle()
        self.assertEqual(self.f.tvs[FIRE][1], 18)
        self.assertEqual(self.f.players[SONOS][1], 0.42)

    def test_fire_tv_asleep_or_turned_meanwhile(self):
        with mock.patch.object(listen_duck, "TVS", {"schlafzimmer": [FIRE]}):
            self.f.tvs[FIRE] = [False, 18]
            self.assertNotIn("TV 192.0.2.66", listen_duck.start(BED))
            listen_duck.end(BED)
            settle()
            self.assertEqual(self.f.tv_calls, [])
            self.f.tvs[FIRE] = [True, 18]
            listen_duck.start(BED)
            self.f.tvs[FIRE][1] = 7               # the remote
            listen_duck.end(BED)
            settle()
        self.assertEqual(self.f.tvs[FIRE][1], 7)

    def test_fire_tv_survives_a_restart(self):
        with mock.patch.object(listen_duck, "TVS", {"schlafzimmer": [FIRE]}):
            listen_duck.start(BED)
            listen_duck._STATE["timer"].cancel()
            listen_duck._STATE.update(who=set(), players={}, tvs={}, timer=None)
            self.assertTrue(listen_duck.recover())
        self.assertEqual(self.f.tvs[FIRE][1], 18)

    def test_tvs_setting(self):
        self.assertEqual(listen_duck._tvs_cfg("Schlafzimmer=192.0.2.66, kueche=tv.local:5556, x=bad host"),
                         {"schlafzimmer": ["192.0.2.66:5555"], "kueche": ["tv.local:5556"]})

    def test_players_setting(self):
        self.assertEqual(listen_duck._players_cfg("Schlafzimmer=media_player.a, schlafzimmer=media_player.b,"
                                                  "kueche=media_player.c, x=light.d, =media_player.e"),
                         {"schlafzimmer": ["media_player.a", "media_player.b"], "kueche": ["media_player.c"]})

    def test_events_run_in_order(self):
        listen_duck.on_change(change(PE, "idle", "listening"))
        listen_duck.on_change(change(PE, "listening", "processing"))
        deadline = time.time() + 2
        while listen_duck._JOBS.unfinished_tasks and time.time() < deadline:
            time.sleep(0.02)
        settle()
        self.assertEqual(self.f.vol[1][1], 0.8)
        # mute, read back; unmute, read back
        self.assertEqual(self.f.bar_calls, ["GetMute", "SetMute", "GetMute", "SetMute", "GetMute"])
        self.assertEqual(self.f.bar["mute"], "off")

    # 07.12.2026: from 05.12. evening on the bedroom bar was never muted while the TV ran, failures were invisible
    def test_a_bar_that_answers_late_is_muted_on_the_second_try_and_unmuted_after(self):
        late = {"n": 0}

        def bar(cmd, *params):
            if cmd == "SetMute" and late["n"] == 0:
                late["n"] += 1
                raise OSError("timed out")
            return self.f.soundbar(cmd, *params)
        with mock.patch.object(listen_duck, "_bar", bar), mock.patch.object(listen_duck, "BAR_ROOMS", ["schlafzimmer"]):
            self.assertEqual(listen_duck.start(BED), ["Soundbar stumm", SONOS])
            self.assertEqual(self.f.bar["mute"], "on")
            listen_duck.end(BED)
            settle()
        self.assertEqual(self.f.bar["mute"], "off")

    def test_a_mute_that_arrives_after_the_timeout_is_still_taken_back(self):
        def bar(cmd, *params):
            r = self.f.soundbar(cmd, *params)
            if cmd == "SetMute" and params[0][1] == "on":
                raise OSError("timed out")    # the bar muted, but answered too late (twice)
            return r
        with mock.patch.object(listen_duck, "_bar", bar), mock.patch.object(listen_duck, "BAR_ROOMS", ["schlafzimmer"]):
            listen_duck.start(BED)
            self.assertEqual(self.f.bar["mute"], "on")
            listen_duck.end(BED)
            settle()
        self.assertEqual(self.f.bar["mute"], "off", "never leave his TV silent")

    def test_a_bar_that_does_not_say_whether_it_is_muted_is_muted_anyway(self):
        silent = {"n": 2}                         # no answer to the first question, nor to its second try

        def bar(cmd, *params):
            if cmd == "GetMute" and silent["n"]:
                silent["n"] -= 1
                raise OSError("timed out")
            return self.f.soundbar(cmd, *params)
        with mock.patch.object(listen_duck, "_bar", bar), mock.patch.object(listen_duck, "BAR_ROOMS", ["schlafzimmer"]):
            self.assertIn("Soundbar stumm", listen_duck.start(BED))
            listen_duck.end(BED)
            settle()
        self.assertEqual(self.f.bar["mute"], "off")

    def test_a_mute_or_unmute_that_did_not_stick_is_sent_again(self):
        sticky = {"skip": 1}

        def bar(cmd, *params):
            if cmd == "SetMute" and sticky["skip"]:
                sticky["skip"] -= 1
                self.f.bar_calls.append("SetMute(lost)")
                return '<response result="ok"/>'
            return self.f.soundbar(cmd, *params)
        with mock.patch.object(listen_duck, "_bar", bar), mock.patch.object(listen_duck, "BAR_ROOMS", ["schlafzimmer"]):
            listen_duck.start(BED)
            self.assertEqual(self.f.bar["mute"], "on")
            sticky["skip"] = 1
            listen_duck.end(BED)
            settle()
        self.assertEqual(self.f.bar["mute"], "off")

    def test_why_nothing_went_down_is_in_the_log(self):
        self.f.bar["mute"] = "on"
        with mock.patch.object(listen_duck, "BAR_ROOMS", ["schlafzimmer"]), \
                self.assertLogs(listen_duck.log.name, "INFO") as cm:
            listen_duck.start(BED)
        self.assertTrue(any("Soundbar war schon stumm" in m for m in cm.output), cm.output)


class Adb(unittest.TestCase):
    """07.12.2026: after the TV slept, `adb shell` can hang on the old link instead of failing."""

    def test_a_hanging_link_is_dropped_and_connected_anew(self):
        import subprocess
        calls = []

        def run(args, **kw):
            calls.append(args[1:3])
            if args[1:3] == ["-s", FIRE] and len([c for c in calls if c == ["-s", FIRE]]) == 1:
                raise subprocess.TimeoutExpired(args, kw.get("timeout"))
            return subprocess.CompletedProcess(args, 0, stdout="mWakefulness=Awake\nstreamVolume:18", stderr="")
        with mock.patch("subprocess.run", run), mock.patch.object(listen_duck, "ADB", "adb"):
            self.assertEqual(listen_duck._tv(FIRE), (True, 18))
        self.assertEqual([c[0] for c in calls], ["-s", "disconnect", "connect", "-s"])


if __name__ == "__main__":
    unittest.main()
