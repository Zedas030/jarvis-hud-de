"""
The user's PC as a remote hand. Jarvis lives on a server without screen, sound card or graphics
card; everything that means "this PC" — volume, windows, clipboard, screen, apps, the GPU for
Whisper and the local voice — stays on the Windows PC and is reached through this link.

  JARVIS_PC=local    (default) Jarvis runs on the PC itself: every function runs in this process
  JARVIS_PC=remote   Jarvis runs on the server: functions marked with @on_pc run on the PC agent
  JARVIS_PC=off      there is no PC at all: marked functions answer with their offline value

  @on_pc("pc.volume", offline=None)     mark a function; `offline` is returned while the PC is off
                                        (a callable gets the arguments), RAISE lets Offline through
  call(name, *args, timeout=10)         run a marked function on the PC -> result, or raises Offline/Failed
  notify(name, *args)                   the same without waiting for an answer (never raises)
  online()                              is the PC agent connected right now
  state(key, default)                   what the agent reports about the PC once a second (see agent/pc_agent.py)
  start()                               server side: accept the agent (called from server.main)
  serve(addresses, state_fn)            agent side: connect to the server and answer its calls, forever

The agent dials out to the server (no listening port and no firewall rule on the PC); a dropped
connection is how the server learns within seconds that the PC went to sleep. Both ends prove they
hold JARVIS_PC_TOKEN (HMAC over fresh nonces, the token never travels). Frames are a 4-byte length
and JSON; bytes travel as {"$b64": ...}. The link carries audio and screenshots, so the server only
listens on 127.0.0.1 and the agent reaches it through its SSH tunnel (agent/pc_agent.py), which also
brings the HUD to the PC's localhost.
"""
import base64
import concurrent.futures
import functools
import hashlib
import hmac
import json
import os
import secrets
import socket
import struct
import threading
import time

import jarvis_log

log = jarvis_log.get(__name__)

MODE = os.environ.get("JARVIS_PC", "local").strip().lower() or "local"
REMOTE = MODE == "remote"
OFF = MODE == "off"
PORT = int(os.environ.get("JARVIS_PC_LINK_PORT", "8740") or 8740)
BIND = os.environ.get("JARVIS_PC_LINK_BIND", "127.0.0.1").strip() or "127.0.0.1"
STALE_S = 6.0                 # no frame from the agent for this long: the PC is gone
MAX_FRAME = 96 * 1024 * 1024
RAISE = object()

REGISTRY = {}                 # name -> the real function (filled by @on_pc at import)
ON_CONNECT = []               # server side: called (in a thread) each time the PC agent has connected
_HUB = {"sock": None, "last": 0.0, "state": {}, "host": "", "since": 0.0, "started": False}
_PENDING = {}                 # call id -> [event, reply]
_LOCK = threading.Lock()
_SEND = threading.Lock()
_IDS = iter(range(1, 2 ** 62))


class Offline(Exception):
    """The PC agent is not connected (PC off, asleep, or JARVIS_PC=off)."""


class Failed(Exception):
    """The function ran on the PC and raised, or did not answer in time."""


def _token():
    return os.environ.get("JARVIS_PC_TOKEN", "").strip().encode()


# ── frames ───────────────────────────────────────────────────

def _default(o):
    if isinstance(o, (bytes, bytearray, memoryview)):
        return {"$b64": base64.b64encode(bytes(o)).decode("ascii")}
    if isinstance(o, (set, frozenset)):
        return sorted(o, key=str)
    if hasattr(o, "__fspath__"):
        return os.fspath(o)
    return str(o)


def _hook(d):
    if len(d) == 1 and "$b64" in d:
        return base64.b64decode(d["$b64"])
    return d


def _send(sock, obj, lock=_SEND):
    data = json.dumps(obj, default=_default, ensure_ascii=False).encode("utf-8")
    with lock:
        sock.sendall(struct.pack(">I", len(data)) + data)


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(1 << 20, n - len(buf)))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return bytes(buf)


def _recv(sock):
    (n,) = struct.unpack(">I", _recv_exact(sock, 4))
    if n > MAX_FRAME:
        raise ConnectionError("frame too large")
    return json.loads(_recv_exact(sock, n).decode("utf-8"), object_hook=_hook)


def _mac(*parts):
    return hmac.new(_token(), "|".join(parts).encode(), hashlib.sha256).hexdigest()


# ── marking functions ────────────────────────────────────────

def on_pc(name, offline=RAISE, timeout=10.0):
    def mark(fn):
        REGISTRY[name] = fn
        if not (REMOTE or OFF):
            return fn

        @functools.wraps(fn)
        def remote(*args, **kwargs):
            try:
                return call(name, *args, timeout=timeout, **kwargs)
            except Offline:
                if offline is RAISE:
                    raise
                return offline(*args, **kwargs) if callable(offline) else offline
        remote.local = fn
        return remote
    return mark


# ── server side ──────────────────────────────────────────────

def _relay(path, body, timeout):
    """Jarvis' other processes (the MCP tool server, background jobs) have no link of their own: they ask
    the server process, which holds it — the same local, token-guarded way they ask for a confirmation card."""
    import urllib.request
    base = os.environ.get("JARVIS_PERM_URL", "").replace("/api/permission/request", "")
    if not base:
        raise Offline("kein Server")
    req = urllib.request.Request(
        base + path, data=json.dumps(body, default=_default).encode("utf-8"), method="POST",
        headers={"content-type": "application/json", "X-Jarvis-Perm": os.environ.get("JARVIS_PERM_TOKEN", "")})
    import urllib.error
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"), object_hook=_hook)
    except (TimeoutError, urllib.error.HTTPError) as e:
        # the server took the call but did not answer in time, or failed: the PC may well have run it,
        # so it is no "PC ist aus" (pc_command would say "nicht ausgeführt")
        raise Failed(f"Server: {str(e)[:80]}") from e
    except OSError as e:
        raise Offline(str(e)[:80]) from e


_RELAY_STATE = {"at": 0.0, "data": None}


def _relayed_state():
    if time.time() - _RELAY_STATE["at"] > 1.0:
        try:
            data = _relay("/api/pc/state", {}, 2)
        except (Offline, Failed):
            data = {"online": False, "state": {}}
        _RELAY_STATE.update(at=time.time(), data=data)
    return _RELAY_STATE["data"]


def online():
    if not REMOTE:
        return False
    if not _HUB["started"]:
        return bool(_relayed_state().get("online"))
    with _LOCK:
        return _HUB["sock"] is not None and time.time() - _HUB["last"] < STALE_S


def state(key, default=None):
    """The agent's last report (pc_audio, tts_ready, stt_gpu, gpu ...). `default` while it is offline."""
    if not online():
        return default
    if not _HUB["started"]:
        return (_relayed_state().get("state") or {}).get(key, default)
    return _HUB["state"].get(key, default)


def serve_relay(path, body):
    """The server process answers _relay() of its own child processes (server.py, /api/pc/...)."""
    if path == "/api/pc/state":
        return {"online": online(), "state": dict(_HUB["state"]) if online() else {}}
    name = str(body.get("call") or "")
    try:
        result = call(name, *(body.get("args") or []), timeout=float(body.get("timeout") or 10),
                      **(body.get("kwargs") or {}))
        if body.get("notify"):
            return {"ok": True}
        return {"ok": True, "result": result}
    except Offline:
        return {"ok": False, "offline": True}
    except Failed as e:
        return {"ok": False, "error": str(e)}


def info():
    """For the status page and the doctor."""
    return {"mode": MODE, "online": online(), "host": _HUB["host"], "since": _HUB["since"], "port": PORT}


def call(name, *args, timeout=10.0, **kwargs):
    if not REMOTE:
        if OFF or name not in REGISTRY:
            raise Offline(name)
        return REGISTRY[name](*args, **kwargs)
    if not _HUB["started"]:
        reply = _relay("/api/pc/call", {"call": name, "args": list(args), "kwargs": kwargs, "timeout": timeout},
                       timeout + 5)
        if reply.get("offline"):
            raise Offline(name)
        if not reply.get("ok"):
            raise Failed(reply.get("error") or name)
        return reply.get("result")
    with _LOCK:
        sock = _HUB["sock"] if time.time() - _HUB["last"] < STALE_S else None
    if sock is None:
        raise Offline(name)
    cid = next(_IDS)
    slot = [threading.Event(), None]
    _PENDING[cid] = slot
    try:
        try:
            _send(sock, {"id": cid, "call": name, "args": list(args), "kwargs": kwargs})
        except OSError as e:
            _drop(sock, f"send: {e}")
            raise Offline(name) from e
        if not slot[0].wait(timeout):
            raise Failed(f"{name}: keine Antwort vom PC nach {timeout:.0f} s")
        reply = slot[1]
        if reply is None or reply.get("offline"):
            raise Offline(name)
        if not reply.get("ok"):
            raise Failed(f"{name}: {reply.get('error') or 'Fehler'}")
        return reply.get("result")
    finally:
        _PENDING.pop(cid, None)


def notify(name, *args, **kwargs):
    if not REMOTE:
        return
    if not _HUB["started"]:
        try:
            _relay("/api/pc/call", {"call": name, "args": list(args), "kwargs": kwargs, "notify": True}, 3)
        except (Offline, Failed):
            pass
        return
    with _LOCK:
        sock = _HUB["sock"]
    if sock is None:
        return
    try:
        _send(sock, {"call": name, "args": list(args), "kwargs": kwargs})
    except OSError as e:
        _drop(sock, f"send: {e}")


def _drop(sock, why=""):
    with _LOCK:
        if _HUB["sock"] is not sock:
            return
        _HUB.update(sock=None, state={})
    try:
        sock.close()
    except OSError:
        pass
    for slot in list(_PENDING.values()):       # whoever waits learns it at once
        slot[0].set()
    log.info("PC-Agent getrennt%s", f" ({why})" if why else "")


def _handshake_server(sock):
    nonce = secrets.token_hex(16)
    _send(sock, {"hello": nonce}, threading.Lock())
    msg = _recv(sock)
    theirs = str(msg.get("nonce") or "")
    if not theirs or not hmac.compare_digest(str(msg.get("mac") or ""), _mac("agent", nonce, theirs)):
        raise ConnectionError("falsches Token")
    _send(sock, {"mac": _mac("server", theirs, nonce)}, threading.Lock())
    return str(msg.get("host") or "")[:60]


def _serve_agent(sock, addr):
    try:
        sock.settimeout(8)
        host = _handshake_server(sock)
    except Exception as e:  # noqa: BLE001 — a stranger or a broken client: close, nothing else
        log.warning("PC-Link: Verbindung von %s abgelehnt: %s", addr[0], str(e)[:80])
        try:
            sock.close()
        except OSError:
            pass
        return
    sock.settimeout(STALE_S * 2)
    with _LOCK:
        old = _HUB["sock"]
        _HUB.update(sock=sock, last=time.time(), state={}, host=host or addr[0], since=time.time())
    if old is not None:
        try:
            old.close()
        except OSError:
            pass
    log.info("PC-Agent verbunden: %s (%s)", host, addr[0])
    for fn in list(ON_CONNECT):
        threading.Thread(target=fn, daemon=True, name="pc-link-connect").start()
    try:
        while True:
            msg = _recv(sock)
            _HUB["last"] = time.time()
            if "id" in msg:
                slot = _PENDING.get(msg["id"])
                if slot:
                    slot[1] = msg
                    slot[0].set()
            elif msg.get("event") == "state":
                _HUB["state"] = msg.get("data") or {}
    except Exception as e:  # noqa: BLE001 — socket closed, timeout, bad frame
        _drop(sock, str(e)[:80])


def start(port=None):
    """Accept the PC agent. Does nothing unless JARVIS_PC=remote and a token is set."""
    if not REMOTE or _HUB["started"]:
        return False
    if not _token():
        log.warning("PC-Link: JARVIS_PC=remote, aber JARVIS_PC_TOKEN fehlt — der PC bleibt 'aus'")
        return False
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((BIND, PORT if port is None else port))
    srv.listen(4)
    _HUB["started"] = True
    _HUB["port_bound"] = srv.getsockname()[1]

    def accept():
        while True:
            try:
                sock, addr = srv.accept()
            except OSError:
                return
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=_serve_agent, args=(sock, addr), daemon=True, name="pc-link").start()
    threading.Thread(target=accept, daemon=True, name="pc-link-accept").start()
    _HUB["server"] = srv
    return True


# ── agent side (runs on the PC) ──────────────────────────────

def _answer(sock, lock, msg):
    name = msg.get("call")
    fn = REGISTRY.get(name)
    reply = {"id": msg.get("id")}
    try:
        if fn is None:
            # an agent that does not offer it (the duck-only agent, 26.11.2026): for the server the PC is "off"
            # for this function, not broken — "Der PC ist aus" instead of an error
            reply.update(ok=False, offline=True, error=f"unbekannte Funktion {name}")
            if reply["id"] is not None:
                try:
                    _send(sock, reply, lock)
                except OSError:
                    pass
            return
        reply.update(ok=True, result=fn(*(msg.get("args") or []), **(msg.get("kwargs") or {})))
    except Exception as e:  # noqa: BLE001 — the server gets the reason, the agent lives on
        reply.update(ok=False, error=f"{type(e).__name__}: {e}"[:400])
        log.warning("PC-Agent: %s fehlgeschlagen: %s", name, str(e)[:200])
    if reply["id"] is None:
        return                                   # a notify: nobody waits
    try:
        _send(sock, reply, lock)
    except OSError:
        pass


def _session(addr, state_fn, pool):
    host, _, port = addr.rpartition(":")
    sock = socket.create_connection((host, int(port)), timeout=4)
    lock = threading.Lock()
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(8)
        hello = str(_recv(sock).get("hello") or "")
        mine = secrets.token_hex(16)
        _send(sock, {"nonce": mine, "mac": _mac("agent", hello, mine), "host": socket.gethostname()}, lock)
        if not hmac.compare_digest(str(_recv(sock).get("mac") or ""), _mac("server", mine, hello)):
            raise ConnectionError("Server kennt das Token nicht")
        log.info("PC-Agent: verbunden mit %s", addr)
        sock.settimeout(None)                    # the server only speaks when it wants something
        alive = threading.Event()

        def report():
            while not alive.wait(1.0):
                try:
                    _send(sock, {"event": "state", "data": state_fn() if state_fn else {}}, lock)
                except Exception:  # noqa: BLE001 — socket gone: wake the reader, the session ends
                    try:
                        sock.close()
                    except OSError:
                        pass
                    return
        threading.Thread(target=report, daemon=True, name="pc-agent-state").start()
        try:
            while True:
                msg = _recv(sock)
                if "call" in msg:
                    pool.submit(_answer, sock, lock, msg)
        finally:
            alive.set()
    finally:
        try:
            sock.close()
        except OSError:
            pass


def serve(addresses, state_fn=None, stop=None):
    """Agent main loop: try the addresses in order ("100.x.y.z:8740", "192.168.x.y:8740"), reconnect forever."""
    if not _token():
        raise RuntimeError("JARVIS_PC_TOKEN fehlt in .env")
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="pc-agent")
    wait = 1.0
    while not (stop and stop.is_set()):
        for addr in addresses:
            t0 = time.time()
            try:
                _session(addr, state_fn, pool)
            except Exception as e:  # noqa: BLE001 — server down, restarting, or the network: try again
                log.debug("PC-Agent: %s: %s", addr, str(e)[:120])
            if time.time() - t0 > 30:
                wait = 1.0                       # it was a real session: come back quickly
                break
        if stop and stop.is_set():
            break
        time.sleep(wait)
        wait = min(wait * 1.5, 10.0)
