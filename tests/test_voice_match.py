"""
Speaker check for the satellites (voice_match.py, remote_ask.hear): features, verdicts, profile, learning, and
that a voice that is not his never reaches the model. The real model is not needed: the embedding is stubbed.

    .venv\\Scripts\\python.exe -m unittest discover -s tests -p test_voice_match.py
"""
import isolate  # noqa: F401  (must come first)
import json
import math
import struct
import unittest
from unittest import mock

import numpy as np

import remote_ask
import voice_match


def tone(seconds, amp=5000):
    n = int(16000 * seconds)
    return b"".join(struct.pack("<h", int(amp * math.sin(i / 8))) for i in range(n))


def unit(*xs):
    v = np.zeros(256)
    v[: len(xs)] = xs
    return v / np.linalg.norm(v)


HIM = unit(1, 0)


class Base(unittest.TestCase):
    def setUp(self):
        voice_match.PROFILE.unlink(missing_ok=True)
        voice_match._STATE.update(profile=None, mtime=None)
        self.patches = [mock.patch.object(voice_match, "MODEL", voice_match.pathlib.Path(__file__)),
                        mock.patch.object(voice_match, "_speech", side_effect=self._speech)]
        for p in self.patches:
            p.start()
        self.speech_s = 2.0
        self.vector = HIM

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        voice_match.PROFILE.unlink(missing_ok=True)

    def _speech(self, pcm):
        return np.zeros(int(16000 * self.speech_s), dtype=np.float32)

    def seed(self, *vectors):
        voice_match._save({"model": "x", "seeds": [{"at": "", "v": list(v)} for v in vectors], "learned": []})


class Features(unittest.TestCase):
    def test_fbank_has_80_bands_every_10_ms_without_mean(self):
        a = np.frombuffer(tone(1.0), dtype=np.int16).astype(np.float32)
        f = voice_match.fbank(a)
        self.assertEqual(f.shape, (98, 80))
        self.assertLess(float(np.abs(f.mean(axis=0)).max()), 1e-3)

    def test_too_short_for_a_frame(self):
        self.assertEqual(voice_match.fbank(np.zeros(100)).shape, (0, 80))


class Verdicts(Base):
    def check(self, vector=None, speech_s=None):
        self.speech_s = self.speech_s if speech_s is None else speech_s
        with mock.patch.object(voice_match, "embed", return_value=HIM if vector is None else vector):
            return voice_match.check(tone(0.1))

    def test_no_profile_changes_nothing(self):
        self.assertEqual(self.check()["verdict"], "off")

    def test_switched_off(self):
        self.seed(HIM)
        with mock.patch.object(voice_match, "ENABLED", False):
            self.assertEqual(self.check()["verdict"], "off")

    def test_his_voice_matches(self):
        self.seed(HIM)
        out = self.check()
        self.assertEqual((out["verdict"], out["score"]), ("match", 1.0))

    def test_a_stranger_is_other(self):
        self.seed(HIM)
        self.assertEqual(self.check(unit(0, 1))["verdict"], "other")

    def test_in_between_is_unsure(self):
        self.seed(HIM)
        self.assertEqual(self.check(unit(0.35, math.sqrt(1 - 0.35 ** 2)))["verdict"], "unsure")

    def test_a_long_clip_has_to_come_closer(self):
        self.seed(HIM)
        v = unit(0.3, math.sqrt(1 - 0.09))
        self.assertEqual(self.check(v, speech_s=2.0)["verdict"], "unsure")
        self.assertEqual(self.check(v, speech_s=6.0)["verdict"], "other")

    def test_too_little_speech_is_not_judged(self):
        self.seed(HIM)
        self.assertEqual(self.check(unit(0, 1), speech_s=0.4)["verdict"], "short")

    def test_trouble_never_rejects(self):
        self.seed(HIM)
        with mock.patch.object(voice_match, "embed", side_effect=RuntimeError("onnx")):
            self.assertEqual(voice_match.check(tone(0.1))["verdict"], "off")


class Profile(Base):
    def test_enrol_replaces_the_seeds(self):
        with mock.patch.object(voice_match, "embed", return_value=HIM):
            self.assertEqual(voice_match.enrol([tone(0.1), tone(0.1)]), 2)
        data = json.loads(voice_match.PROFILE.read_text(encoding="utf-8"))
        self.assertEqual((len(data["seeds"]), data["learned"]), (2, []))
        self.assertTrue(voice_match.ready())

    def test_only_a_very_sure_match_is_learned_and_the_seeds_stay(self):
        self.seed(HIM)
        self.assertFalse(voice_match.learn({"vector": HIM, "score": voice_match.LEARN - 0.01}))
        with mock.patch.object(voice_match, "LEARN_KEEP", 2):
            for _ in range(3):
                self.assertTrue(voice_match.learn({"vector": HIM, "score": 0.9}))
        p = voice_match._load()
        self.assertEqual((len(p["seeds"]), len(p["learned"])), (1, 2))


class Hearing(Base):
    def hear(self, vector, text="Licht aus."):
        class Rec:
            available = True

            def final(self, pcm):
                return text
        self.seed(HIM)
        with mock.patch.object(remote_ask, "_recognizer", return_value=Rec()), \
                mock.patch.object(voice_match, "embed", return_value=vector):
            return remote_ask.hear(tone(1.0))

    def test_his_voice_goes_through(self):
        out = self.hear(HIM)
        self.assertEqual((out["status"], out["text"]), ("ok", "Licht aus."))
        self.assertFalse(remote_ask._doubt())

    def test_the_tv_is_dropped_before_the_model(self):
        out = self.hear(unit(0, 1), "Glaubt ihr, das ist Equaria?")
        self.assertEqual((out["status"], out["text"], out.get("voice")), ("empty", "", "other"))

    def test_a_cut_clip_needs_a_clear_match(self):
        class Rec:
            available = True

            def final(self, pcm):
                return "Glaubt ihr das?"
        self.seed(HIM)
        with mock.patch.object(remote_ask, "_recognizer", return_value=Rec()),                 mock.patch.object(voice_match, "embed", return_value=unit(0.3, math.sqrt(1 - 0.09))):
            self.assertEqual(remote_ask.hear(tone(1.0), cut=True)["status"], "empty")
            self.assertEqual(remote_ask.hear(tone(1.0))["status"], "ok")

    def test_unsure_tells_the_model_once(self):
        out = self.hear(unit(0.35, math.sqrt(1 - 0.35 ** 2)))
        self.assertEqual(out["status"], "ok")
        self.assertTrue(remote_ask._doubt())
        self.assertFalse(remote_ask._doubt())

    def test_hint_with_doubt(self):
        self.assertNotIn("nicht eindeutig", remote_ask.hint_for("Wohnzimmer"))
        self.assertIn("nicht eindeutig nach Nutzer", remote_ask.hint_for("Wohnzimmer", True))
        self.assertLessEqual(len(remote_ask.hint_for("Wohnzimmer", True)), 1000)


if __name__ == "__main__":
    unittest.main()
