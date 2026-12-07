"""
Whisper in the cloud as the step between the PC's graphics card and the server's own CPU model
(voice.whisper_run) — no network: the HTTP call is replaced.

    .venv\Scripts\python.exe -m unittest discover -s tests -p test_cloud_stt.py
"""
import isolate  # noqa: F401  (must come first)
import io
import json
import os
import unittest
from unittest import mock

import voice

PCM = b"\x01\x00" * 16000          # one second
REAL_SPEECH_ONLY = voice._speech_only


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Groq(unittest.TestCase):
    def setUp(self):
        self.saved = (voice.CLOUD_STT, dict(voice._CLOUD_STT), voice._whisper_pcm, os.environ.get("GROQ_API_KEY"))
        only = mock.patch.object(voice, "_speech_only", side_effect=lambda pcm: pcm)   # the VAD has its own test
        only.start()
        self.addCleanup(only.stop)
        voice.CLOUD_STT = "groq"
        voice._CLOUD_STT.update(down_until=0.0, last="")
        os.environ["GROQ_API_KEY"] = "test-key"
        voice._whisper_pcm = lambda *a, **k: "lokal gehört"

    def tearDown(self):
        voice.CLOUD_STT, state, voice._whisper_pcm, key = self.saved
        voice._CLOUD_STT.clear()
        voice._CLOUD_STT.update(state)
        if key is None:
            os.environ.pop("GROQ_API_KEY", None)
        else:
            os.environ["GROQ_API_KEY"] = key


class CloudStt(_Groq):
    def test_sentence_goes_to_groq_with_prompt_and_language(self):
        seen = {}

        def fake(req, timeout=0):
            seen.update(url=req.full_url, body=req.data, auth=req.get_header("Authorization"), timeout=timeout)
            return Answer(json.dumps({"text": "Licht aus", "segments": [
                {"text": " Licht aus.", "no_speech_prob": 0.01, "avg_logprob": -0.2, "compression_ratio": 1.1},
                {"text": " Untertitel", "no_speech_prob": 0.9, "avg_logprob": -1.6, "compression_ratio": 1.0}]}).encode())
        with mock.patch("urllib.request.urlopen", fake):
            text = voice.whisper_run(PCM, 5, True, "Jarvis, Sir.", True)
        self.assertEqual(text, "Licht aus.")                      # the ghost segment is dropped like locally
        self.assertEqual(seen["url"], voice.GROQ_STT_URL)
        self.assertEqual(seen["auth"], "Bearer test-key")
        self.assertIn(b'name="language"\r\n\r\nde', seen["body"])
        self.assertIn(voice.CLOUD_STT_PROMPT.encode(), seen["body"])   # a sentence, not the local word list
        self.assertNotIn(b"Jarvis, Sir.", seen["body"])
        self.assertIn(b"RIFF", seen["body"])
        self.assertEqual(voice._CLOUD_STT["last"], "groq")

    def test_failure_falls_back_and_pauses_the_cloud(self):
        calls = []

        def boom(req, timeout=0):
            calls.append(1)
            raise OSError("timed out")
        with mock.patch("urllib.request.urlopen", boom):
            self.assertEqual(voice.whisper_run(PCM, 5, True, "", True), "lokal gehört")
            self.assertEqual(voice.whisper_run(PCM, 5, True, "", True), "lokal gehört")
        self.assertEqual(len(calls), 1)                           # the second sentence does not wait again
        self.assertFalse(voice.cloud_stt_ready())

    def test_partials_and_off_stay_local(self):
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("no cloud for partials")):
            self.assertEqual(voice.whisper_run(PCM, 1, False, "", False), "lokal gehört")
            voice.CLOUD_STT = ""
            self.assertEqual(voice.whisper_run(PCM, 5, True, "", True), "lokal gehört")
            voice.CLOUD_STT = "groq"
            os.environ["GROQ_API_KEY"] = ""
            self.assertEqual(voice.whisper_run(PCM, 5, True, "", True), "lokal gehört")


class CloudStt2611(_Groq):
    """25.11.2026, PC off, bedroom: Groq on the raw clip with the local comma list answered in lists of
    invented words. Now a spoken-style prompt, the speech-only clip, Groq's own pause on a rate limit."""

    def test_only_noise_never_reaches_groq(self):
        with mock.patch.object(voice, "_speech_only", return_value=b""), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("noise went to Groq")):
            self.assertEqual(voice.whisper_run(PCM, 5, True, "Jarvis, Telenot, Dedrone.", True), "")

    def test_groq_gets_the_speech_only_clip(self):
        seen = {}

        def fake(req, timeout=0):
            seen["body"] = req.data
            return Answer(json.dumps({"text": "Gute Nacht."}).encode())
        with mock.patch.object(voice, "_speech_only", return_value=b"\x07\x00" * 8000), \
                mock.patch("urllib.request.urlopen", fake):
            self.assertEqual(voice.whisper_run(PCM, 5, True, "x", True), "Gute Nacht.")
        self.assertIn(b"\x07\x00" * 100, seen["body"])
        self.assertNotIn(b"\x01\x00" * 100, seen["body"])

    def test_prompt_is_a_sentence_plus_house_names(self):
        with mock.patch("voice_stt.home_names", return_value=["Wohnzimmer", "Schlafzimmer", "Luftreiniger"]):
            p = voice._cloud_prompt("Jarvis, Axis, Salto, Telenot, Dedrone, Grafana.")
        self.assertTrue(p.startswith(voice.CLOUD_STT_PROMPT))
        self.assertIn("Luftreiniger", p)
        self.assertNotIn("Telenot", p)

    def test_prompt_recited_on_noise_is_dropped(self):
        # 05.12.2026: large-v3 answered pure room noise with the prompt's name tail
        names = ["Wohnzimmer", "Gaming", "Govee", "Groove", "Bad-LED", "Badlicht", "Wohnzimmerlicht"]
        with mock.patch("voice_stt.home_names", return_value=names):
            cue = voice._cloud_prompt("")
        for noise in ("Wohnzimmer, Gaming, Groove, Groove, Bad-LED, Bad-LED, Badlicht, Wohnzimmerlicht.",
                      "Wohnzimmer, Gaming, Grove, Groove, Badelein, Groove, Badelein.",
                      "Licht an, TV an, Musik aus, mach den Fernseher im Schlafzimmer an."):
            self.assertTrue(voice._prompt_echo(noise, cue), noise)
        for real in ("Licht an.", "Wohnzimmerlicht aus.", "Wohnzimmer, Heizung aus.", "Licht an, Musik aus, TV an.",
                     "Wohnzimmerlicht und Badlicht aus.", "Wohnzimmerheizung aus, Schlafzimmerheizung an."):
            self.assertFalse(voice._prompt_echo(real, cue), real)

        def fake(req, timeout=0):
            return Answer(json.dumps({"text": "Wohnzimmer, Gaming, Groove, Bad-LED, Badlicht."}).encode())
        with mock.patch("voice_stt.home_names", return_value=names), mock.patch("urllib.request.urlopen", fake):
            self.assertEqual(voice.whisper_run(PCM, 5, True, "x", True), "")

    def test_large_v3_is_the_default_model(self):
        self.assertEqual(voice.GROQ_STT_MODEL, os.environ.get("WHISPER_GROQ_MODEL", "whisper-large-v3"))

    def test_rate_limit_pauses_as_long_as_groq_says(self):
        import urllib.error
        err = urllib.error.HTTPError(voice.GROQ_STT_URL, 429, "Too Many Requests", {"retry-after": "12"}, None)
        self.assertEqual(voice._cloud_pause(err), 12.0)
        self.assertEqual(voice._cloud_pause(OSError("timed out")), 60.0)

    def test_vad_without_speech_keeps_the_clip(self):
        try:
            import faster_whisper.vad  # noqa: F401
        except Exception:  # noqa: BLE001
            self.skipTest("faster-whisper not installed")
        # no speech found: the whole clip goes (26.11.2026: a short "Ja" was thrown away unheard)
        self.assertEqual(REAL_SPEECH_ONLY(b"\x00\x00" * 32000), b"\x00\x00" * 32000)


if __name__ == "__main__":
    unittest.main()
