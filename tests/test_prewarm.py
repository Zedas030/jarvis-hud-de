"""The Claude processes kept waiting are the setups actually asked for, not one the router never picks."""
import json
import os
import sys
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import remote_ask  # noqa: E402
import runtime  # noqa: E402
import server  # noqa: E402


def row(model, groups, route="llm:simple"):
    return json.dumps({"route": route, "model": model, "groups": groups, "ms": 3000})


class LikelySetups(unittest.TestCase):
    def setUp(self):
        self.log = TMP / "usage_prewarm.jsonl"
        if self.log.exists():
            self.log.unlink()
        p = unittest.mock.patch.object(server, "USAGE_LOG", self.log)
        p.start()
        self.addCleanup(p.stop)
        server._SETUPS.update(at=0.0, list=[])

    def test_most_common_first_and_only_claude_turns(self):
        lines = ([row("haiku", ["memory", "web"])] * 5 + [row("sonnet", ["memory", "home", "health", "web"])] * 3
                 + [row("haiku", ["memory", "mail", "web"])] * 2 + [row("haiku", ["memory", "proposals", "web"])]
                 + [row(None, [], "local:home")] * 9 + [row("haiku", [], "background:reflection")] * 9 + ["kaputt"])
        self.log.write_text("\n".join(lines), encoding="utf-8")
        with unittest.mock.patch.object(runtime, "POOL_SIZE", 4):
            self.assertEqual(server._likely_setups(), [("haiku", ["memory", "web"]),
                                                       ("sonnet", ["memory", "health", "home", "web"]),
                                                       ("haiku", ["memory", "mail", "web"])])

    def test_the_same_groups_in_another_order_are_one_setup(self):
        lines = ([row("haiku", ["memory", "proposals", "episodes", "web"])] * 2
                 + [row("haiku", ["memory", "episodes", "proposals", "web"])] * 2 + [row("haiku", ["memory", "web"])] * 3)
        self.log.write_text("\n".join(lines), encoding="utf-8")
        with unittest.mock.patch.object(runtime, "POOL_SIZE", 2):
            self.assertEqual(server._likely_setups(), [("haiku", ["memory", "episodes", "proposals", "web"])])

    def test_the_router_hands_out_that_order(self):
        r = server.router.route("Was weißt du noch von letzter Woche über den Vorschlag?")
        self.assertEqual(r["groups"], server.router.canonical_groups(r["groups"]))
        self.assertEqual(r["groups"][0], "memory")
        self.assertEqual(server.router.canonical_groups(["web", "memory", "home", "web"]), ["memory", "home", "web"])

    def test_no_history_yet(self):
        self.assertEqual(server._likely_setups(), [(server.router.MODEL_SIMPLE, ["memory", "web"])])

    def test_cached_for_ten_minutes(self):
        self.log.write_text(row("haiku", ["memory", "web"]), encoding="utf-8")
        now = time.time()
        first = server._likely_setups(now)
        self.log.write_text(row("sonnet", ["memory", "web"]), encoding="utf-8")
        self.assertEqual(server._likely_setups(now + 60), first)
        self.assertEqual(server._likely_setups(now + 601), [("sonnet", ["memory", "web"])])

    def test_prewarm_starts_them_rarest_first(self):
        self.log.write_text("\n".join([row("haiku", ["memory", "web"])] * 3 + [row("sonnet", ["memory", "web"])]),
                            encoding="utf-8")
        started = []
        with unittest.mock.patch.object(runtime, "lean_prewarm", side_effect=lambda m, g, s: started.append((m, g))), \
                unittest.mock.patch.object(runtime, "LEAN", True), \
                unittest.mock.patch.object(server.threading, "Thread",
                                           side_effect=lambda target, daemon: unittest.mock.Mock(start=target)):
            server._prewarm_soon()
        self.assertEqual(started, [("sonnet", ["memory", "web"]), ("haiku", ["memory", "web"])])


class Hooks(unittest.TestCase):
    def test_satellite_listening_checks_the_processes(self):
        called = []
        with unittest.mock.patch.object(remote_ask, "ON_LISTEN", [lambda: called.append(1), lambda: 1 / 0]), \
                unittest.mock.patch("voice.local_stt_available", return_value=False):
            remote_ask.warm()                    # a failing hook never stops the Whisper warm-up
        self.assertEqual(called, [1])

    def test_usage_row_says_whether_it_was_warm(self):
        with unittest.mock.patch.object(server, "USAGE_LOG", TMP / "usage_warm.jsonl"):
            self.assertTrue(server.log_usage("llm:simple", "haiku", ["memory"], {}, warm=True)["warm"])
            self.assertNotIn("warm", server.log_usage("local:home", None, [], {}))


if __name__ == "__main__":
    unittest.main()
