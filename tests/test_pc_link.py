"""
The link between Jarvis on the server and the agent on the PC (pc_link.py) — over a real loopback
socket, with a stand-in agent in a thread. Nothing leaves this machine.

    .venv\\Scripts\\python.exe -m unittest tests.test_pc_link -v      (Linux: .venv/bin/python)
"""
import isolate  # noqa: F401  (must come first)
import os
import threading
import time
import unittest

import pc_link


class Remote:
    """Pretends this process is the server (JARVIS_PC=remote) for the length of a with-block."""
    def __enter__(self):
        self.saved = (pc_link.MODE, pc_link.REMOTE, pc_link.OFF)
        pc_link.MODE, pc_link.REMOTE, pc_link.OFF = "remote", True, False
        return self

    def __exit__(self, *exc):
        pc_link.MODE, pc_link.REMOTE, pc_link.OFF = self.saved


class LocalMode(unittest.TestCase):
    def test_marked_function_stays_itself(self):
        @pc_link.on_pc("test.local_add")
        def add(a, b):
            return a + b
        self.assertEqual(add(2, 3), 5)                       # on the PC nothing is wrapped
        self.assertIs(pc_link.REGISTRY["test.local_add"], add)
        self.assertEqual(pc_link.call("test.local_add", 4, 5), 9)
        self.assertFalse(pc_link.online())                   # "online" only means something on the server

    def test_frames_carry_bytes_and_umlauts(self):
        import json
        data = {"a": b"\x00\xff\x10", "t": "Lautstärke — 30 %", "n": [1, 2.5, None]}
        back = json.loads(json.dumps(data, default=pc_link._default), object_hook=pc_link._hook)
        self.assertEqual(back, data)


class Loopback(unittest.TestCase):
    """Hub and agent in one process: the agent side answers from REGISTRY."""
    @classmethod
    def setUpClass(cls):
        os.environ["JARVIS_PC_TOKEN"] = "test-token-123"
        cls.remote = Remote()
        cls.remote.__enter__()
        pc_link._HUB.update(started=False, sock=None, state={})
        assert pc_link.start(port=0)
        cls.port = pc_link._HUB["port_bound"]
        cls.calls = []

        def add(a, b=0):
            return a + b

        def boom():
            raise ValueError("kaputt")

        def slow():
            time.sleep(1.5)
            return "spät"

        def echo(data):
            return data

        def note(x):
            cls.calls.append(x)

        pc_link.REGISTRY.update({"t.add": add, "t.boom": boom, "t.slow": slow, "t.echo": echo, "t.note": note})
        cls.stop = threading.Event()
        cls.agent = threading.Thread(
            target=pc_link.serve, args=([f"127.0.0.1:{cls.port}"], lambda: {"pc_audio": True, "n": 7}, cls.stop),
            daemon=True)
        cls.agent.start()
        end = time.time() + 5
        while time.time() < end and not (pc_link.online() and pc_link.state("n") == 7):
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.stop.set()
        sock = pc_link._HUB.get("sock")
        if sock is not None:
            pc_link._drop(sock, "test over")
        try:
            pc_link._HUB["server"].close()
        except (KeyError, OSError):
            pass
        pc_link._HUB.update(started=False)
        cls.remote.__exit__()
        os.environ.pop("JARVIS_PC_TOKEN", None)

    def test_connected_and_state(self):
        self.assertTrue(pc_link.online())
        self.assertIs(pc_link.state("pc_audio", False), True)
        self.assertEqual(pc_link.state("fehlt", "x"), "x")

    def test_call_result_and_kwargs(self):
        self.assertEqual(pc_link.call("t.add", 2, b=40), 42)

    def test_bytes_both_ways(self):
        blob = bytes(range(256)) * 300                          # ~77 kB, like a few seconds of audio
        self.assertEqual(pc_link.call("t.echo", blob), blob)

    def test_error_on_the_pc_is_failed_not_offline(self):
        with self.assertRaises(pc_link.Failed) as cm:
            pc_link.call("t.boom")
        self.assertIn("kaputt", str(cm.exception))

    def test_function_the_agent_does_not_offer_is_offline(self):
        """The duck-only agent (pc_agent.py --nur-leiser, 26.11.2026) offers two functions: for every other one
        the PC counts as off ("Der PC ist aus"), not as broken."""
        with self.assertRaises(pc_link.Offline):
            pc_link.call("t.gibt_es_nicht")

    def test_timeout_is_failed(self):
        t0 = time.time()
        with self.assertRaises(pc_link.Failed):
            pc_link.call("t.slow", timeout=0.3)
        self.assertLess(time.time() - t0, 1.2)

    def test_notify_does_not_wait(self):
        pc_link.notify("t.note", "hallo")
        end = time.time() + 3
        while time.time() < end and "hallo" not in self.calls:
            time.sleep(0.02)
        self.assertIn("hallo", self.calls)

    def test_decorator_forwards_on_the_server(self):
        real = pc_link.REGISTRY["t.add"]

        @pc_link.on_pc("t.add", offline="aus")
        def never_runs_here(a, b=0):
            raise AssertionError("ran on the server")
        pc_link.REGISTRY["t.add"] = real          # one process plays both ends: the "PC" keeps the real one
        self.assertEqual(never_runs_here(1, b=2), 3)

    def test_relay_for_child_processes(self):
        self.assertEqual(pc_link.serve_relay("/api/pc/call", {"call": "t.add", "args": [1, 2]}),
                         {"ok": True, "result": 3})
        self.assertTrue(pc_link.serve_relay("/api/pc/state", {})["online"])
        self.assertIn("error", pc_link.serve_relay("/api/pc/call", {"call": "t.boom"}))


class Offline(unittest.TestCase):
    def test_no_agent_means_offline_values(self):
        with Remote():
            saved = dict(pc_link._HUB)
            pc_link._HUB.update(started=True, sock=None, state={})
            try:
                @pc_link.on_pc("t.off1", offline="Der PC ist aus")
                def a():
                    return "an"

                @pc_link.on_pc("t.off2", offline=lambda n: n * 2)
                def b(n):
                    return n

                @pc_link.on_pc("t.off3")
                def c():
                    return 1
                self.assertEqual(a(), "Der PC ist aus")
                self.assertEqual(b(4), 8)
                with self.assertRaises(pc_link.Offline):
                    c()
                self.assertFalse(pc_link.online())
                self.assertEqual(pc_link.state("pc_audio", False), False)
                self.assertEqual(pc_link.serve_relay("/api/pc/call", {"call": "t.off3"}), {"ok": False, "offline": True})
            finally:
                pc_link._HUB.clear()
                pc_link._HUB.update(saved)

    def test_wrong_token_is_refused(self):
        with Remote():
            os.environ["JARVIS_PC_TOKEN"] = "richtig"
            saved = dict(pc_link._HUB)
            pc_link._HUB.update(started=False, sock=None, state={})
            try:
                self.assertTrue(pc_link.start(port=0))
                port = pc_link._HUB["port_bound"]
                import socket
                with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
                    lock = threading.Lock()
                    hello = pc_link._recv(s)["hello"]
                    pc_link._send(s, {"nonce": "abc", "mac": "0" * 64, "host": "fremd"}, lock)   # no token: a guess
                    s.settimeout(3)
                    with self.assertRaises((ConnectionError, OSError)):
                        pc_link._recv(s)                                  # the server hangs up, no answer
                self.assertTrue(hello)
                self.assertFalse(pc_link.online())
                pc_link._HUB["server"].close()
            finally:
                pc_link._HUB.clear()
                pc_link._HUB.update(saved)
                os.environ.pop("JARVIS_PC_TOKEN", None)


class PcOff(unittest.TestCase):
    """What the user hears on the server while the PC is off."""
    def test_pc_handle_says_so(self):
        import pc
        saved = (pc.volume, pc.set_volume, pc.lock)

        def off(*a, **k):
            raise pc_link.Offline("pc")
        pc.volume = pc.set_volume = pc.lock = off
        try:
            self.assertEqual(pc.handle("pc lautstärke auf 30 prozent", "PC Lautstärke auf 30 Prozent"), pc.PC_OFF)
            # without the PC named it may mean a room speaker: not "Der PC ist aus" (25.11.2026)
            self.assertIsNone(pc.handle("lautstärke auf 30 prozent", "Lautstärke auf 30 Prozent"))
            self.assertEqual(pc.handle("sperr den pc", "Sperr den PC"), pc.PC_OFF)
            self.assertIsNone(pc.handle("wie wird das wetter", "Wie wird das Wetter"))
        finally:
            pc.volume, pc.set_volume, pc.lock = saved

    def test_media_keys_say_so(self):
        # 01.12.2026: `pc` was only imported inside _music, so play/pause with the PC off ended in a NameError
        import jarvis_mcp
        import pc
        for action in ("play_pause", "mute", "next"):
            self.assertIn(pc.PC_OFF, jarvis_mcp._keys_off(action))
        self.assertIn("keine Musik", jarvis_mcp._keys_off("volume_up"))

    def test_window_command_offline(self):
        import desktop
        self.assertEqual(desktop._plan_offline("spotify nach rechts"), desktop.PC_OFF)
        self.assertEqual(desktop._plan_offline("chrome links und code rechts"), desktop.PC_OFF)
        self.assertIsNone(desktop._plan_offline("bieg an der ampel rechts ab und dann"))


if __name__ == "__main__":
    unittest.main()
