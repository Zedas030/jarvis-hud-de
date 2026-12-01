"""
The rest of the playlist behind a song "Musik wandert mit" moved onto the bedroom Sonos (sonos_queue.py,
spotify.upcoming). Spotify and Home Assistant are faked; no network, no house.

    .venv\\Scripts\\python.exe -m unittest tests.test_sonos_queue -v
"""
import isolate  # noqa: F401  (must come first)
import unittest
from unittest import mock

import sonos_queue
import spotify

SONOS = "media_player.schlafzimmer_schlafzimmer"
NOW = "spotify:track:" + "A" * 22
NEXT = ["spotify:track:" + c * 22 for c in "BCD"]


def queue(current, items):
    return 200, {"currently_playing": {"uri": current}, "queue": [{"uri": u} for u in items]}


class Upcoming(unittest.TestCase):
    def test_rest_of_the_queue_without_the_song_and_repeats(self):
        items = NEXT + [NOW, NEXT[0], "spotify:episode:x"]       # short list: Spotify repeats it
        with mock.patch.object(spotify, "configured", return_value=True), \
                mock.patch.object(spotify, "_api", return_value=queue(NOW, items)):
            self.assertEqual(spotify.upcoming(), NEXT)
            self.assertEqual(spotify.upcoming(2), NEXT[:2])

    def test_nothing_playing_or_offline(self):
        with mock.patch.object(spotify, "configured", return_value=True):
            with mock.patch.object(spotify, "_api", return_value=(204, None)):
                self.assertEqual(spotify.upcoming(), [])
            with mock.patch.object(spotify, "_api", side_effect=OSError("offline")):
                self.assertEqual(spotify.upcoming(), [])


class FakeHa:
    """The Sonos starts the track after `starts_after` state reads; services are recorded."""

    def __init__(self, starts_after=1, track=NOW):
        self.reads, self.starts_after, self.track, self.calls = 0, starts_after, track, []

    def __call__(self, path, body=None):
        if path.startswith("/api/states/"):
            self.reads += 1
            on = self.reads > self.starts_after
            return {"state": "playing" if on else "paused",
                    "attributes": {"media_content_id": f"x-sonos-spotify:spotify%3atrack%3a{self.track[14:]}?sid=9"}}
        self.calls.append((path, body))
        return []


class Append(unittest.TestCase):
    def setUp(self):
        sonos_queue._RECENT.clear()
        self.p = [mock.patch.object(sonos_queue.time, "sleep"), mock.patch.object(sonos_queue, "WAIT_S", 5)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def run_with(self, ha, tracks, ctx=""):
        with mock.patch.object(sonos_queue, "_ha", ha), \
                mock.patch.object(spotify, "upcoming", return_value=tracks), \
                mock.patch.object(spotify, "playback", return_value={"context": ctx, "track": NOW}), \
                mock.patch.object(spotify, "now_playing", return_value=(ctx, NOW, None)):
            return sonos_queue.append(SONOS, NOW)

    def test_the_playlist_is_remembered_for_the_way_back(self):
        self.run_with(FakeHa(starts_after=0), NEXT, ctx="spotify:user:me:collection")
        self.assertEqual(sonos_queue._MOVED["context"], "spotify:user:me:collection")
        self.assertEqual(sonos_queue._MOVED["tracks"], {NOW, *NEXT})
        self.run_with(FakeHa(starts_after=0), NEXT, ctx="")                # one song alone: nothing to bring back
        self.assertEqual(sonos_queue._MOVED, {})

    def queued(self, ha):
        return [(b["media_content_type"], b["media_content_id"]) for p, b in ha.calls if p.endswith("/play_media")]

    def test_waits_for_the_song_then_adds_the_queue_behind_it(self):
        ha = FakeHa(starts_after=2)
        self.assertEqual(self.run_with(ha, NEXT), "3 angehängt")
        self.assertEqual(self.queued(ha), [("music", u) for u in NEXT])
        self.assertTrue(all(b["enqueue"] == "add" and b["entity_id"] == SONOS for p, b in ha.calls if p.endswith("/play_media")))
        self.assertTrue(any(p.endswith("/logbook/log") for p, _ in ha.calls))

    def test_no_queue_takes_the_playlist(self):
        ha = FakeHa(starts_after=0)
        self.run_with(ha, [], ctx="spotify:playlist:xyz")
        self.assertEqual(self.queued(ha), [("playlist", "spotify:playlist:xyz")])

    def test_liked_songs_without_queue_add_nothing(self):
        ha = FakeHa(starts_after=0)
        self.run_with(ha, [], ctx="spotify:user:me:collection")
        self.assertEqual(self.queued(ha), [])

    def test_sonos_never_plays_the_song_nothing_is_added(self):
        ha = FakeHa(starts_after=10 ** 6)
        with mock.patch.object(sonos_queue.time, "time", side_effect=[0, 1, 2, 6, 7, 8]):
            self.assertIn("nicht gestartet", self.run_with(ha, NEXT))
        self.assertEqual(self.queued(ha), [])

    def test_another_song_on_the_sonos_is_not_ours(self):
        ha = FakeHa(starts_after=0, track=NEXT[2])
        with mock.patch.object(sonos_queue.time, "time", side_effect=[0, 1, 6, 7]):
            self.run_with(ha, NEXT)
        self.assertEqual(self.queued(ha), [])


class Back(unittest.TestCase):
    """27.11.2026: HA brings the music back onto the living-room soundbar as one track, Spotify stopped after it."""
    CTX = "spotify:user:me:collection"

    def setUp(self):
        sonos_queue._RECENT.clear()
        sonos_queue._MOVED.clear()
        sonos_queue._MOVED.update(context=self.CTX, tracks={NOW, *NEXT}, at=sonos_queue.time.time())
        self.p = [mock.patch.object(sonos_queue.time, "sleep"), mock.patch.object(sonos_queue, "WAIT_S", 5),
                  mock.patch.object(sonos_queue, "_logbook")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        sonos_queue._MOVED.clear()

    def state(self, track=NEXT[1], context="", playing=True):
        return {"device_id": "bar", "device_name": "Wohnzimmer", "playing": playing, "context": context,
                "track": track, "position_ms": 83000}

    def run_back(self, track, states, took=True):
        with mock.patch.object(spotify, "playback", side_effect=states), \
                mock.patch.object(spotify, "play_in_context", return_value=took) as play:
            return sonos_queue.back(track), play

    def test_same_song_same_second_inside_the_playlist(self):
        result, play = self.run_back(NEXT[1], [None, self.state()])     # HA's start takes a moment
        self.assertEqual(result, "Playlist wieder dran")
        play.assert_called_once_with(self.CTX, NEXT[1], 83000, "bar")
        self.assertEqual(sonos_queue._MOVED, {}, "used once")

    def test_nothing_changes_when_it_is_not_ours(self):
        _, play = self.run_back("spotify:track:" + "Z" * 22, [self.state()])       # he started another song
        play.assert_not_called()
        _, play = self.run_back(NEXT[1], [self.state(context="spotify:playlist:wecker")])   # alarm playlist
        play.assert_not_called()
        with mock.patch.object(sonos_queue.time, "time", side_effect=[0, 1, 2, 6, 7, 8]):
            sonos_queue._MOVED["at"] = 0
            result, play = self.run_back(NEXT[1], [self.state(track=NOW)] * 5)        # Spotify never plays it
        self.assertIn("nicht", result)
        play.assert_not_called()

    def test_nothing_remembered_or_too_old(self):
        sonos_queue._MOVED.clear()
        _, play = self.run_back(NEXT[1], [self.state()])
        play.assert_not_called()
        sonos_queue._MOVED.update(context=self.CTX, tracks={NEXT[1]}, at=0)
        _, play = self.run_back(NEXT[1], [self.state()])
        play.assert_not_called()

    def test_refused_keeps_the_memory_and_says_so(self):
        result, _ = self.run_back(NEXT[1], [self.state()], took=False)
        self.assertIn("nicht angenommen", result)
        self.assertEqual(sonos_queue._MOVED["context"], self.CTX)

    def test_event_checks_and_repeats(self):
        with mock.patch.object(sonos_queue, "back", return_value="ok") as back, \
                mock.patch.object(sonos_queue.threading, "Thread") as th:
            th.return_value.start = lambda: th.call_args.kwargs["target"]()
            self.assertFalse(sonos_queue.on_back({"track": "nope"}))
            self.assertTrue(sonos_queue.on_back({"track": NOW}))
            self.assertFalse(sonos_queue.on_back({"track": NOW}), "HA restarted its run")
            back.assert_called_once_with(NOW)
            with mock.patch.object(sonos_queue, "ENABLED", False):
                self.assertFalse(sonos_queue.on_back({"track": NEXT[0]}))


class OnEvent(unittest.TestCase):
    def setUp(self):
        sonos_queue._RECENT.clear()

    def test_bad_data_and_repeats_are_ignored(self):
        with mock.patch.object(sonos_queue, "append", return_value="ok") as app, \
                mock.patch.object(sonos_queue.threading, "Thread") as th:
            th.return_value.start = lambda: th.call_args.kwargs["target"]()
            self.assertFalse(sonos_queue.on_event({"player": "light.x", "track": NOW}))
            self.assertFalse(sonos_queue.on_event({"player": SONOS, "track": "c l o s e"}))
            self.assertTrue(sonos_queue.on_event({"player": SONOS, "track": NOW}))
            self.assertFalse(sonos_queue.on_event({"player": SONOS, "track": NOW}), "HA restarted its run")
            app.assert_called_once_with(SONOS, NOW)

    def test_switched_off(self):
        with mock.patch.object(sonos_queue, "ENABLED", False):
            self.assertFalse(sonos_queue.on_event({"player": SONOS, "track": NOW}))


if __name__ == "__main__":
    unittest.main()
