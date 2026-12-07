"""musikquiz: guesses, rounds and the record — no Home Assistant, no Sonos, no Spotify."""
import isolate  # noqa: F401  (must come first)
import threading
import unittest
from unittest import mock

import musikquiz as mq
import router

TRACKS = [f"spotify:track:{i:022d}" for i in range(12)]


class Matching(unittest.TestCase):
    def test_artist_spelled_the_german_way(self):
        self.assertTrue(mq._close("dreik", "Drake"))
        self.assertTrue(mq._close("jay cole", "J. Cole"))
        self.assertTrue(mq._close("ich glaube das ist beyonce", "Beyoncé"))
        self.assertTrue(mq._close("die weeknd", "The Weeknd"))

    def test_title_without_extras(self):
        self.assertTrue(mq._close("blinding lights", mq._clean_title("Blinding Lights - Remastered 2020")))
        self.assertEqual(mq._clean_title("Song (feat. X)"), "Song")

    def test_wrong_guess(self):
        self.assertFalse(mq._close("adele", "Drake"))
        self.assertFalse(mq._close("eminem", "Taylor Swift"))

    def test_several_artists(self):
        self.assertEqual(mq._artists("Calvin Harris, Dua Lipa"), ["Calvin Harris", "Dua Lipa"])
        self.assertEqual(mq._artists("Macklemore & Ryan Lewis"), ["Macklemore", "Ryan Lewis"])

    def test_koeln(self):
        self.assertEqual(mq._koeln("drake"), mq._koeln("dreik"))


class Game(unittest.TestCase):
    def setUp(self):
        if "jarvis-test-" not in str(mq.PATH):
            raise RuntimeError(f"{mq.PATH} is not in a test folder — real data at risk")
        mq.reset()
        self.addCleanup(mq.reset)      # an open game would take every later test's sentence as a guess
        mq.PATH.unlink(missing_ok=True)
        self.later = []
        p = [mock.patch.object(mq, "_player", return_value=("Wohnzimmer", "media_player.wz")),
             mock.patch.object(mq, "_tracks", return_value=list(TRACKS)),
             mock.patch.object(mq, "_state", return_value={"state": "paused"}),
             mock.patch.object(mq, "_after_reply", side_effect=lambda gid, fn, extra_s=0: self.later.append(fn)),
             mock.patch.object(mq, "_idle_check"),
             mock.patch.object(mq, "_ha"),
             mock.patch("whereabouts.room", return_value="Wohnzimmer")]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def _round(self, artist="Drake", title="Hotline Bling"):
        """What _play would do once the Sonos plays: the round is open with this song."""
        with mq._LOCK:
            mq._Q["round"] += 1
            mq._Q.update(tries=0, open=True, song={"uri": "x", "artist": artist, "title": title},
                         ready=threading.Event())
            mq._Q["ready"].set()

    def test_start_says_how_and_asks_nothing(self):
        reply = router._local("Jarvis, lass uns ein Musikquiz spielen", router.LOCAL_HANDLERS)
        self.assertEqual(reply[1], "musikquiz")
        self.assertIn("Song eins kommt", reply[0])
        self.assertNotIn("?", reply[0])            # a question would open the mic and duck the song
        self.assertTrue(mq.active())
        self.assertEqual(len(set(mq._Q["songs"])), mq.ROUNDS)
        self.assertEqual(len(self.later), 1)       # the first song starts after the answer

    def test_right_wrong_and_record(self):
        mq.handle("musikquiz")
        self._round()
        self.assertIn("„Hotline Bling“ von Drake. Weiter mit Song zwei", mq.handle("dreik"))
        self.assertEqual(mq._Q["score"], 1)
        self._round("Adele", "Hello")
        self.assertNotIn("Das war", mq.handle("rihanna"))   # a first miss: one more try
        self.assertEqual(mq._Q["tries"], 1)
        self.assertIn("Das war „Hello“ von Adele", mq.handle("beyonce"))
        for _ in range(mq.ROUNDS - 2):
            self._round("Daft Punk", "Get Lucky")
            last = mq.handle("get lucky")
        self.assertIn(f"Endstand: {mq.ROUNDS - 1} von {mq.ROUNDS}", last)
        self.assertIn("erster Rekord", last)
        self.assertFalse(mq.active())
        self.assertEqual(mq._load()["best"], mq.ROUNDS - 1)
        self.assertIn(f"{mq.ROUNDS - 1} von {mq.ROUNDS}", mq.handle("was ist mein rekord im musikquiz"))

    def test_house_command_is_no_guess(self):
        mq.handle("musikquiz")
        self._round()
        self.assertIsNone(mq.handle("schalte das licht im wohnzimmer an"))
        self.assertIn("fängt mit D an", mq.handle("gib mir einen tipp"))
        self.assertIn("Das war", mq.handle("keine ahnung"))

    def test_end_early_brings_music_back(self):
        with mock.patch.object(mq, "_state", return_value={"state": "playing"}):
            mq.handle("musikquiz")
        self._round()
        reply = mq.handle("quiz beenden")
        self.assertIn("Quiz beendet", reply)
        self.assertIn("Musik kommt gleich wieder", reply)
        self.assertNotIn("best", mq._load())       # an unfinished game sets no record
        with mock.patch("jarvis_mcp._music_liked") as liked:
            self.later[-1]()
        liked.assert_called_once_with("Wohnzimmer")
        self.assertEqual(mq._Q, {})

    def test_no_quiz_words_no_quiz(self):
        self.assertIsNone(mq.handle("wie ist das wetter"))
        self.assertIsNone(mq.handle("drake"))


if __name__ == "__main__":
    unittest.main()
