"""
The PC agent: what is left of Jarvis on the Windows PC once Jarvis himself lives on the server.

    .venv\\Scripts\\pythonw.exe agent\\pc_agent.py        (start-pc-agent.bat, autostart: scripts/install-pc-agent.ps1)

It does three things, all outbound — the PC opens no port to the network:

1. An SSH tunnel to the server (JARVIS_SERVER_SSH, the user's own key):
     localhost:8720 / :8724 on the PC  ->  the server's HUD and voice engine. The browser on the PC keeps
                                           using http://localhost:8720 exactly as before the move.
     localhost:8740 on the PC          ->  the server's PC link (jarvis/core/pc_link.py)
     server's localhost:8730           ->  the GPU voice on this PC (Chatterbox, .venv-tts)
     server's localhost:11434          ->  Ollama on this PC (the stand-in model of last resort)
2. Through the PC link it runs what only this PC can do, with the very code Jarvis used here before:
   volume, mute, ducking, opening apps and pages, lock, windows, clipboard, screen text and screenshot,
   files and the document index, scripts, PowerShell commands (card on the server first), media keys,
   and Whisper on the graphics card. Once a second it reports whether the PC plays sound, who holds
   the microphone, and the graphics card's figures.
3. It keeps the GPU voice running and manages the graphics memory (resources.py), as the server did here.

The server decides and asks; the agent never decides anything. Is the PC off or asleep, the tunnel
is gone and the server says "Der PC ist aus" or uses its own CPU for voice and Whisper.

Settings (this PC's .env): JARVIS_SERVER_SSH=user@host[,user@host2]  JARVIS_PC_TOKEN  JARVIS_PC_LINK_PORT (8740)
JARVIS_OPEN=1 opens the HUD once after the tunnel is up (JARVIS_BROWSER as before).

    .venv\\Scripts\\pythonw.exe agent\\pc_agent.py --nur-leiser     (scripts/install-pc-agent.ps1 -NurLeiser)

Only the ducking (Nutzer, 26.11.2026: everything for Jarvis was taken off the PC that morning, and then the satellite
heard the PC's YouTube again): the tunnel carries the PC link alone, the agent turns this PC's apps down while a
living-room satellite listens (listen_duck.py) and reports whether the PC plays sound (pc_audio.py, the wake-word
filters use it). No HUD, no browser, no graphics card, no voice; every other PC function answers "Der PC ist aus".
"""
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import paths  # noqa: E402,F401

_env = ROOT / ".env"
if _env.exists():
    for _line in _env.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
os.environ["JARVIS_PC"] = "local"            # on this PC the marked functions are the real ones
os.environ.setdefault("JARVIS_HEARTBEAT", "0")

if sys.stdout is None or sys.stderr is None:  # pythonw: no console — keep what modules print
    (ROOT / "logs").mkdir(exist_ok=True)
    sys.stdout = sys.stderr = open(ROOT / "logs" / "pc-agent.out", "a", encoding="utf-8", buffering=1)

import jarvis_log  # noqa: E402
jarvis_log.setup("pc-agent")
log = jarvis_log.get("pc_agent")

import hostos  # noqa: E402
import pc_link  # noqa: E402

SERVERS = [s.strip() for s in os.environ.get("JARVIS_SERVER_SSH", "").split(",") if s.strip()]
LINK_PORT = pc_link.PORT
HUD_PORT = int(os.environ.get("JARVIS_PORT", "8720"))
VOICE_PORT = int(os.environ.get("JARVIS_VOICE_PORT", "8724"))
TTS_PORT = int(os.environ.get("LOCAL_TTS_PORT", "8730"))
OLLAMA_PORT = int(os.environ.get("JARVIS_OLLAMA_PORT", "11434"))
LOCK_PORT = int(os.environ.get("JARVIS_PC_AGENT_LOCK_PORT", "8741"))
DUCK_ONLY = "--nur-leiser" in sys.argv or os.environ.get("JARVIS_AGENT_DUCK_ONLY", "").strip() == "1"
_TUNNEL = {"proc": None, "server": "", "up": False}
_OPENED = {"done": False}


def _port_answers(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _ssh_args(server):
    if DUCK_ONLY:
        forwards = ["-L", f"127.0.0.1:{LINK_PORT}:127.0.0.1:{LINK_PORT}"]
    else:
        forwards = ["-L", f"127.0.0.1:{HUD_PORT}:127.0.0.1:{HUD_PORT}",
                    "-L", f"127.0.0.1:{VOICE_PORT}:127.0.0.1:{VOICE_PORT}",
                    "-L", f"127.0.0.1:{LINK_PORT}:127.0.0.1:{LINK_PORT}",
                    "-R", f"127.0.0.1:{TTS_PORT}:127.0.0.1:{TTS_PORT}",
                    "-R", f"127.0.0.1:{OLLAMA_PORT}:127.0.0.1:{OLLAMA_PORT}"]
    return ["ssh", "-N", "-T",
            "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes", "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2", "-o", "ConnectTimeout=6",
            "-o", "TCPKeepAlive=yes", *forwards, server]


def _stale_tunnels():
    """A tunnel left behind by an agent that was killed still holds the local ports: end it first."""
    try:
        import psutil
        mark = f"{LINK_PORT}:127.0.0.1:{LINK_PORT}"
        for p in psutil.process_iter(["name", "cmdline"]):
            if (p.info["name"] or "").lower().startswith("ssh") and mark in " ".join(p.info["cmdline"] or []):
                p.kill()
    except Exception as e:  # noqa: BLE001 — without psutil the port error in the log says what is wrong
        log.debug("alte Tunnel: %s", str(e)[:120])


def tunnel():
    """Keep one ssh process alive; try the servers in order, come back quickly after sleep or a server restart."""
    _stale_tunnels()
    wait = 1.0
    while True:
        for server in SERVERS:
            t0 = time.time()
            try:
                p = subprocess.Popen(_ssh_args(server), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, **hostos.QUIET)
            except OSError as e:
                log.error("ssh nicht startbar: %s", e)
                time.sleep(30)
                continue
            _TUNNEL.update(proc=p, server=server)
            err = (p.communicate()[1] or b"").decode("utf-8", "replace").strip()
            _TUNNEL.update(proc=None, up=False)
            lived = time.time() - t0
            if lived > 30:
                wait = 1.0
                log.info("Tunnel zu %s beendet nach %.0f s%s", server, lived, f": {err[-160:]}" if err else "")
                break
            if "Address already in use" in err or "cannot listen" in err.lower():
                log.warning("Tunnel: ein Port ist belegt (läuft der alte Jarvis noch auf diesem PC?): %s", err[-200:])
            else:
                log.debug("Tunnel zu %s: %s", server, err[-200:])
        time.sleep(wait)
        wait = min(wait * 1.5, 10.0)


# ── what the agent reports once a second ─────────────────────
_SLOW = {"at": 0.0, "mic": [], "gpu_at": 0.0, "gpu": []}


def _stt_gpu():
    import voice
    if voice.LOCAL_STT_DEVICE not in ("auto", "cuda") or not voice.local_stt_available():
        return False
    name = voice._WHISPER.get("name") or ""
    if name:
        return "Grafikkarte" in name          # loaded: where it really sits
    try:
        import resources
        return bool(resources.gpu_allowed("whisper"))
    except Exception:  # noqa: BLE001
        return True


def duck_state():
    import pc_audio
    return {"pc_audio": bool(pc_audio.playing()), "stt_gpu": False, "tts_ready": False, "at": time.time()}


def state():
    import infra
    import mic_use
    import pc_audio
    import tts_chain
    now = time.time()
    if now - _SLOW["at"] > 5:
        try:
            _SLOW.update(at=now, mic=mic_use._in_use())
        except Exception:  # noqa: BLE001
            _SLOW.update(at=now, mic=[])
    if now - _SLOW["gpu_at"] > 2:
        _SLOW.update(gpu_at=now, gpu=infra.gpu())
    return {"pc_audio": bool(pc_audio.playing()), "mic_use": _SLOW["mic"], "gpu": _SLOW["gpu"],
            "stt_gpu": _stt_gpu(), "tts_ready": bool(tts_chain._GPU.get("ready")), "at": now}


def open_hud():
    """The server asks for this when no HUD tab reported itself: open it once per agent start."""
    if _OPENED["done"] or os.environ.get("JARVIS_OPEN", "1") == "0":
        return False
    _OPENED["done"] = True
    url = f"http://127.0.0.1:{HUD_PORT}"
    browser = os.path.expandvars(os.environ.get("JARVIS_BROWSER", "").strip())
    if browser and os.path.exists(browser):
        subprocess.Popen([browser, "--autoplay-policy=no-user-gesture-required", url])
    else:
        import webbrowser
        webbrowser.open(url)
    return True


def main():
    if not SERVERS:
        sys.exit("JARVIS_SERVER_SSH fehlt in .env (z. B. nutzer@10.0.0.185)")
    guard = socket.socket()
    try:
        guard.bind(("127.0.0.1", LOCK_PORT))      # one agent per PC
    except OSError:
        sys.exit("Der PC-Agent läuft schon.")
    if DUCK_ONLY:
        # only these two modules are imported, so only their functions are on offer (pc_link.REGISTRY)
        import listen_duck  # noqa: F401  — this PC's apps down and up again
        import pc_audio
        pc_link.REGISTRY["agent.ping"] = lambda: "pong"
        log.info("Leiser-Dienst startet: %s, Server %s", ", ".join(sorted(pc_link.REGISTRY)), ", ".join(SERVERS))
        threading.Thread(target=tunnel, daemon=True, name="tunnel").start()
        pc_audio._start()
        pc_link.serve([f"127.0.0.1:{LINK_PORT}"], duck_state)
        return
    # importing these marks their functions for the link (pc_link.REGISTRY)
    import desktop  # noqa: F401
    import docsearch
    import infra  # noqa: F401
    import jarvis_mcp  # noqa: F401
    import listen_duck  # noqa: F401
    import pc  # noqa: F401
    import pc_audio
    import resources
    import tts_chain
    import vision  # noqa: F401
    import voice
    pc_link.REGISTRY["agent.open_hud"] = open_hud
    pc_link.REGISTRY["agent.ping"] = lambda: "pong"
    log.info("PC-Agent startet: %d Funktionen, Server %s", len(pc_link.REGISTRY), ", ".join(SERVERS))
    threading.Thread(target=tunnel, daemon=True, name="tunnel").start()
    pc_audio._start()                                             # is this PC playing sound
    threading.Thread(target=tts_chain._gpu_watch, daemon=True, name="gpu-voice").start()   # Chatterbox on :8730
    threading.Thread(target=voice.preload_local_stt, daemon=True, name="whisper").start()
    resources.start()                                             # graphics memory budget
    docsearch.start()                                             # index of the shared folders
    pc_link.serve([f"127.0.0.1:{LINK_PORT}"], state)


if __name__ == "__main__":
    main()
