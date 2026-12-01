"""
What differs between Windows and Linux, in one place — feature modules never ask os.name.
Jarvis is built on Windows and moves to Ubuntu later (PORTING.md); on Windows every
function here does exactly what the modules did before.

  QUIET              subprocess keyword arguments: no console window on Windows
  DETACHED           subprocess keyword arguments for a program that outlives the call
  venv_python(root)  the Python of a virtual environment (.venv\\Scripts\\python.exe | .venv/bin/python)
  open_target(t)     a file, folder, URL or URI with the system's default program
  ping_args(addr)    one ping with a short timeout
  shell_tool()       the Claude Code tool for shell commands (PowerShell | Bash)
  default_gateway()  the router's address, or None
  neighbours()       devices this machine has seen on the LAN: text table "address  MAC  name"
  ping_times(out)    the reply times in ms from a ping's output (German or English)
"""
import math
import os
import pathlib
import re
import subprocess

IS_WIN = os.name == "nt"
QUIET = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}
DETACHED = {"creationflags": subprocess.DETACHED_PROCESS} if IS_WIN else {"start_new_session": True}


def venv_python(root, name=".venv"):
    root = pathlib.Path(root) / name
    return str(root / "Scripts" / "python.exe") if IS_WIN else str(root / "bin" / "python")


def open_target(target):
    if IS_WIN:
        os.startfile(target)
    else:
        subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **DETACHED)


def ping_args(addr, timeout_ms=1500):
    # Windows waits per reply in milliseconds; Linux takes a deadline in whole seconds
    if IS_WIN:
        return ["ping", "-n", "1", "-w", str(timeout_ms), addr]
    return ["ping", "-c", "1", "-w", str(max(1, math.ceil(timeout_ms / 1000))), addr]


def shell_tool():
    return "PowerShell" if IS_WIN else "Bash"


def _out(cmd, timeout=10):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, **QUIET)
        return p.returncode, p.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""


def default_gateway():
    if IS_WIN:
        code, out = _out(["powershell.exe", "-NoProfile", "-Command",
                          "(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Sort-Object RouteMetric | "
                          "Select-Object -First 1).NextHop"])
        gw = out.strip()
    else:
        code, out = _out(["ip", "-4", "route", "show", "default"])
        m = re.search(r"\bvia (\d+\.\d+\.\d+\.\d+)", out)
        gw = m.group(1) if m else ""
    return gw if code == 0 and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", gw) else None


def ping_count_args(host, count=3, timeout_ms=1500):
    """Several pings for a loss/latency figure."""
    if IS_WIN:
        return ["ping", "-n", str(count), "-w", str(timeout_ms), host]
    return ["ping", "-c", str(count), "-W", str(max(1, math.ceil(timeout_ms / 1000))), host]


def ping_times(out):
    # Windows: "Zeit=3ms" / "time<1ms"; Linux: "time=0.412 ms" / "Zeit=0,4 ms"
    return [float(t.replace(",", ".")) for t in re.findall(r"(?:Zeit|time)[=<]([\d.,]+)\s*ms", out or "", re.I)]


def neighbours():
    if IS_WIN:
        ps = ("Get-NetNeighbor -AddressFamily IPv4 | Where-Object { $_.State -ne 'Unreachable' -and "
              "$_.LinkLayerAddress -and $_.LinkLayerAddress -notmatch '^(00-00-00-00-00-00|FF-FF-FF-FF-FF-FF|01-00-5E)' } | "
              "ForEach-Object { $n = try { [System.Net.Dns]::GetHostEntry($_.IPAddress).HostName } catch { '' }; "
              "'{0,-16} {1,-18} {2}' -f $_.IPAddress, $_.LinkLayerAddress, $n }")
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                           timeout=60, **QUIET)
        return p.stdout.strip() or p.stderr.strip()
    import socket
    code, out = _out(["ip", "-4", "neigh", "show"])
    rows = []
    for line in out.splitlines():
        m = re.match(r"(\d+\.\d+\.\d+\.\d+) .*\blladdr ([0-9a-f:]{17})\b.*\b(\w+)$", line.strip(), re.I)
        if not m or m.group(3).upper() in ("FAILED", "INCOMPLETE"):
            continue
        try:
            name = socket.gethostbyaddr(m.group(1))[0]
        except OSError:
            name = ""
        rows.append((tuple(int(x) for x in m.group(1).split(".")),
                     f"{m.group(1):<16} {m.group(2).upper().replace(':', '-'):<18} {name}"))
    return "\n".join(r for _, r in sorted(rows))
