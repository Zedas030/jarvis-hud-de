"""
Home Assistant integration: listening ends early when the satellite hears the TV, not him (probe.py), and the
server's probe answer (remote_ask.probe). probe.py needs no Home Assistant; it is loaded from its folder.

    .venv\\Scripts\\python.exe -m unittest discover -s tests -p test_ha_probe.py
"""
import isolate  # noqa: F401  (must come first)
import asyncio
import importlib
import pathlib
import sys
import types
import unittest
from unittest import mock

import remote_ask
import voice_match

_DIR = pathlib.Path(__file__).resolve().parents[1] / "ha" / "custom_components" / "jarvis"
_pkg = types.ModuleType("jarvis_ha_probe")
_pkg.__path__ = [str(_DIR)]                 # the package without its __init__ (that one imports homeassistant)
sys.modules["jarvis_ha_probe"] = _pkg
probe = importlib.import_module("jarvis_ha_probe.probe")

W = 100                                     # window bytes in these tests


class Client:
    def __init__(self, answers):
        self.answers = list(answers)
        self.windows = []

    async def probe(self, pcm):
        self.windows.append(len(pcm))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return {"text": "", "status": "probe", "voice": a}


def listen(answers, chunks=20, runs=2):
    """Feeds `chunks` chunks of W/2 bytes like Home Assistant's stream -> (cut after chunk n or None, client)."""
    client = Client(answers)

    async def go():
        p = probe.Prober(client, window_bytes=W, runs=runs)
        audio = bytearray()
        try:
            for n in range(1, chunks + 1):
                audio += b"\0" * (W // 2)
                if p.feed(audio):
                    return n
                await asyncio.sleep(0)       # the probe call finishes between chunks
                await asyncio.sleep(0)
            return None
        finally:
            p.close()
    return asyncio.run(go()), client


class Prober(unittest.TestCase):
    def test_two_foreign_windows_in_a_row_cut(self):
        cut, client = listen(["other", "other"])
        self.assertIsNotNone(cut)
        self.assertEqual(client.windows, [W, W])

    def test_one_foreign_window_is_not_enough(self):
        # 21:02 on 26.11.2026: room noise first, then "Musik aus"
        cut, client = listen(["other", "match"])
        self.assertIsNone(cut)
        self.assertEqual(len(client.windows), 2)       # his voice: no more checks

    def test_unsure_counts_for_nothing(self):
        cut, client = listen(["other", "unsure", "other"])
        self.assertIsNotNone(cut)
        self.assertEqual(len(client.windows), 3)

    def test_no_speech_counts_for_nothing(self):
        cut, client = listen(["other", "short", "other"])
        self.assertIsNotNone(cut)
        self.assertEqual(len(client.windows), 3)

    def test_trouble_never_cuts(self):
        cut, client = listen([RuntimeError("down")])
        self.assertIsNone(cut)
        self.assertEqual(len(client.windows), 1)

    def test_no_profile_on_the_server_stops_asking(self):
        cut, client = listen(["off"])
        self.assertIsNone(cut)
        self.assertEqual(len(client.windows), 1)


class ServerProbe(unittest.TestCase):
    def test_probe_runs_only_the_speaker_check(self):
        with mock.patch.object(voice_match, "check", return_value={"verdict": "other", "score": 0.05}), \
                mock.patch.object(remote_ask, "_recognizer", side_effect=AssertionError("no Whisper")):
            out = remote_ask.probe(b"\0" * 32000)
        self.assertEqual(out, {"text": "", "status": "probe", "voice": "other", "score": 0.05})


if __name__ == "__main__":
    unittest.main()
