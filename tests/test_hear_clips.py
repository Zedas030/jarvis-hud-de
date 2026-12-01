"""
The satellites' clips kept for scripts/hear_replay.py (hear_clips.py): levels, index, limits, off switch.

    .venv\\Scripts\\python.exe -m unittest discover -s tests -p test_hear_clips.py
"""
import isolate  # noqa: F401  (must come first)
import math
import shutil
import struct
import unittest
from unittest import mock

import hear_clips
import remote_ask


def tone(seconds, amp):
    n = int(16000 * seconds)
    return b"".join(struct.pack("<h", int(amp * math.sin(i / 8))) for i in range(n))


class HearClips(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(hear_clips.DIR, ignore_errors=True)

    def test_levels(self):
        lv = hear_clips.levels(tone(1, 3277))            # ~ -20 dB peak, -23 dB RMS
        self.assertEqual(lv["seconds"], 1.0)
        self.assertAlmostEqual(lv["peak_db"], -20.0, delta=0.2)
        self.assertAlmostEqual(lv["rms_db"], -23.0, delta=0.3)
        self.assertEqual(lv["clipped"], 0.0)
        self.assertEqual(hear_clips.levels(b"")["rms_db"], -120.0)

    def test_save_and_read_back(self):
        pcm = tone(0.5, 8000)
        row = hear_clips.save(pcm, "Licht an.", "groq", 321, now=1_700_000_000)
        self.assertEqual(row["ear"], "groq")
        got = hear_clips.recent()
        self.assertEqual([r["text"] for r in got], ["Licht an."])
        self.assertEqual(hear_clips.pcm_of(got[0]), pcm)

    def test_only_the_newest_and_not_too_old(self):
        with mock.patch.object(hear_clips, "KEEP", 3):
            for i in range(5):
                hear_clips.save(tone(0.1, 1000), f"Satz {i}", "pc", 10, now=1_700_000_000 + i)
        self.assertEqual([r["text"] for r in hear_clips.recent()], ["Satz 2", "Satz 3", "Satz 4"])
        self.assertEqual(len(list(hear_clips.DIR.glob("*.wav"))), 3)

    def test_off_keeps_nothing(self):
        with mock.patch.object(hear_clips, "ENABLED", False):
            self.assertIsNone(hear_clips.save(tone(0.1, 1000), "x", "pc", 1))
        self.assertEqual(hear_clips.recent(), [])

    def test_hear_keeps_the_clip(self):
        class Rec:
            available = True

            def final(self, pcm):
                return "Gute Nacht."
        with mock.patch.object(remote_ask, "_recognizer", return_value=Rec()):
            out = remote_ask.hear(tone(1, 5000))
        self.assertEqual(out["status"], "ok")
        self.assertEqual([r["text"] for r in hear_clips.recent()], ["Gute Nacht."])


if __name__ == "__main__":
    unittest.main()
