"""
Claude's usage limit is an error, not an answer (02.12.2026).

When the subscription limit is reached, the Claude CLI does not fail: it streams a made-up assistant message
("You've hit your 5-hour limit · resets 8:10pm", model "<synthetic>", 0 tokens) and a result with is_error.
runtime._consume turned that into a normal reply, so Jarvis read the limit text aloud and the stand-ins
(Groq, Gemini, Ollama) never got the turn. These tests feed _consume the lines the CLI really sends.

    .venv\\Scripts\\python.exe -m unittest tests.test_claude_limit -v
"""
import collections
import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import runtime  # noqa: E402

LIMIT = "You've hit your 5-hour limit · resets 8:10pm (Europe/Berlin)"
RATE = {"type": "rate_limit_event", "rate_limit_info": {
    "status": "rejected", "resetsAt": int(time.time()) + 3600, "rateLimitType": "five_hour"}}


class _Popen:
    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0


class _FakeProc:
    """Looks like runtime._Proc to _consume: the stream-json lines are already there."""

    def __init__(self, events):
        self.q = collections.deque(json.dumps(e) + "\n" for e in events)
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.done.set()
        self.errbuf = collections.deque()
        self.proc = _Popen()

    def kill(self):
        pass


def _synthetic(text):
    return {"type": "assistant", "error": "rate_limit", "message": {
        "model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 0, "output_tokens": 0}}}


def _events(lines):
    return list(runtime._consume(_FakeProc(lines), time.monotonic(), None))


class ClaudeLimit(unittest.TestCase):
    def test_limit_message_is_an_error_not_a_reply(self):
        evs = _events([RATE, _synthetic(LIMIT),
                       {"type": "result", "subtype": "success", "is_error": True, "result": LIMIT}])
        kinds = [e["t"] for e in evs]
        self.assertNotIn("delta", kinds)                  # nothing to read aloud
        self.assertEqual(kinds[-1], "error")
        self.assertIn("limit", evs[-1]["message"])
        self.assertEqual(evs[0]["t"], "ratelimit")        # server.py still stores it for claude_blocked
        self.assertEqual(evs[0]["status"], "rejected")

    def test_result_with_is_error_and_no_text_is_an_error(self):
        evs = _events([{"type": "result", "subtype": "success", "is_error": True, "result": LIMIT}])
        self.assertEqual([e["t"] for e in evs], ["error"])

    def test_normal_answer_still_streams(self):
        evs = _events([
            {"type": "assistant", "message": {"model": "claude-haiku", "id": "m1",
                                              "content": [{"type": "text", "text": "Guten Abend, Sir."}],
                                              "usage": {"input_tokens": 5, "output_tokens": 4}}},
            {"type": "result", "subtype": "success", "is_error": False, "result": "Guten Abend, Sir.",
             "usage": {"input_tokens": 5, "output_tokens": 4}}])
        kinds = [e["t"] for e in evs]
        self.assertIn("delta", kinds)
        self.assertEqual(kinds[-1], "complete")

    def test_blocked_after_the_rejected_event(self):
        import fallback_llm
        usage = dict(t="ratelimit", status="rejected", resets=time.time() + 3600, at=time.time())
        self.assertTrue(fallback_llm.claude_blocked(usage))


if __name__ == "__main__":
    unittest.main()
