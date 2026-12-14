"""
Stand-in brains when Claude is not available: a chain of free providers.

Used by the lean path in server.py when
  - the Claude CLI cannot be started (offline, not logged in),
  - the subscription limit is reached (rate limit "rejected" until its reset),
  - or a Claude call fails before it said a single word.

Chain (JARVIS_FALLBACK, in this order, default "groq,gemini,ollama"):
  groq    Groq free tier, gpt-oss-120b — fast, no training on your data.   GROQ_API_KEY
  gemini  Google AI Studio free tier, Gemini Flash.                      GEMINI_API_KEY
          The free tier may use prompts for training, so it never sees
          turns that touch mail, calendar or health (see PRIVATE below).
  ollama  local model, works offline.  ollama pull qwen2.5:7b-instruct

All three speak the OpenAI chat format with tool calls, so the stand-ins get
the same Jarvis tools as Claude: the tool groups the router picked, served by
jarvis_mcp.py and guarded by the same confirmation cards. A provider that hits
its own limit (HTTP 429) is skipped until its retry time; a bad key for hours.
Local commands (lights, timers, lists, weather ...) never needed an LLM anyway.

GROQ_MODEL and GEMINI_MODEL take a comma list: each model is a slot of its own.
Groq's free tier allows 8000 tokens a minute per model and one Jarvis turn sends
about 6500, so a single model managed one call a minute and a tool loop's second
round always hit 429 (09.12.2026). Limits, slow answers and overload cool down
only that model; the next model of the same provider takes over.

A handover after a tool already changed something used to end the turn (the next
provider would repeat it). Now the next slot gets the tools that ran, with their
results, and is told not to repeat them. Only a turn that already spoke stops.

JARVIS_FALLBACK=groq,gemini,ollama | ollama | off
JARVIS_FALLBACK_PRIVATE  providers allowed to see private turns (default groq,ollama)
GROQ_API_KEY · GROQ_MODEL · GROQ_REASONING · GEMINI_API_KEY · GEMINI_MODEL · GEMINI_REASONING
OLLAMA_URL · OLLAMA_MODEL · JARVIS_FALLBACK_TIMEOUT
"""
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import hostos

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repository
_raw = os.environ.get("JARVIS_FALLBACK", "groq,gemini,ollama").strip().lower()
ORDER = [] if _raw in ("", "off", "0", "no", "false") else [p.strip() for p in _raw.split(",") if p.strip()]
MODE = ",".join(ORDER) or "off"
MAX_TOKENS = int(os.environ.get("OLLAMA_MAX_TOKENS", os.environ.get("JARVIS_FALLBACK_MAX_TOKENS", "400")))
MAX_ROUNDS = int(os.environ.get("JARVIS_FALLBACK_TOOL_ROUNDS", "4"))
# Groups whose data must not reach a provider that may train on it.
PRIVATE_GROUPS = {"mail", "calendar", "health"}
PRIVATE_OK = {p.strip() for p in os.environ.get("JARVIS_FALLBACK_PRIVATE", "groq,ollama").lower().split(",")}
# Groups the stand-ins cannot serve: they need Claude Code built-ins or the HA MCP server.
UNSUPPORTED_GROUPS = {"pc", "ha_full"}
# Tools that change something. After one of these ran, the next provider is told
# what already happened (_handover) so it does not do it twice.
import policy  # noqa: E402
import jarvis_log

log = jarvis_log.get(__name__)
ACTING_TOOLS = policy.acting()
# Typographic spaces and hyphens some models emit; the voice chain reads them oddly.
_PLAIN = str.maketrans({" ": " ", " ": " ", " ": " ", "‑": "-", "‐": "-"})

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").strip().rstrip("/")
# Cloud answers slower than this count as overload: Gemini Flash took 22-40 s or ended in 503 on 09.12.2026.
TIMEOUT = float(os.environ.get("JARVIS_FALLBACK_TIMEOUT", "20"))


def _models(var, default):
    return [m.strip() for m in os.environ.get(var, default).split(",") if m.strip()]


# Gemini thinks at length unless told otherwise (14-36 s for one short command, "minimal" 1-2 s);
# gpt-oss on Groq spends most of its tokens on reasoning, and tokens are what Groq's minute limit counts.
GEMINI_REASONING = os.environ.get("GEMINI_REASONING", "minimal").strip()
GROQ_REASONING = os.environ.get("GROQ_REASONING", "low").strip()
PROVIDERS = {
    "groq": dict(url="https://api.groq.com/openai/v1/chat/completions",
                 key=os.environ.get("GROQ_API_KEY", "").strip(),
                 models=_models("GROQ_MODEL", "openai/gpt-oss-120b,openai/gpt-oss-20b"), label="Groq"),
    "gemini": dict(url="https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                   key=os.environ.get("GEMINI_API_KEY", "").strip(),
                   # lite first: 0.6-1 s with tool calls, Flash 2-40 s or 503 under load (measured 09.12.2026)
                   models=_models("GEMINI_MODEL", "gemini-3.5-flash-lite,gemini-3.5-flash"), label="Gemini"),
    "ollama": dict(url=OLLAMA_URL + "/v1/chat/completions", key="",
                   models=_models("OLLAMA_MODEL", "qwen2.5:7b-instruct")[:1], label="Ollama"),
}
for _p in PROVIDERS.values():
    _p["model"] = _p["models"][0] if _p["models"] else ""
ORDER = [p for p in ORDER if p in PROVIDERS]
MODEL = PROVIDERS[ORDER[0]]["model"] if ORDER else ""     # first choice, for the startup banner


def _extra(name, model):
    """Provider-specific request fields."""
    if name == "gemini" and GEMINI_REASONING:
        return {"reasoning_effort": GEMINI_REASONING}
    if name == "groq" and GROQ_REASONING and model.startswith("openai/gpt-oss"):
        return {"reasoning_effort": GROQ_REASONING}
    return {}


# "groq" (whole provider: bad key, offline) or "groq:<model>" (one model: limit, overload)
# -> {"until": epoch, "why": text} while it is cooling down
_COOL = {}
_OLLAMA = {"at": 0.0, "ok": False, "why": ""}

NOTE = ("Gerade bist du im Notbetrieb auf {label} statt Claude. Nutze nur die angebotenen Werkzeuge. "
        "Kannst du etwas damit nicht nachsehen, sag das in einem Satz statt zu raten.")
NOTE_NO_TOOLS = ("Gerade bist du im Notbetrieb auf {label} statt Claude, ohne Werkzeuge: kein Web, keine Mails, "
                 "kein Kalender, kein Smart Home über dich. Licht, Timer, Listen und Wetter erledigt das System "
                 "selbst. Kannst du etwas nicht nachsehen, sag das in einem Satz statt zu raten.")


class ProviderError(Exception):
    """A provider failed before it said a word — the next one in the chain takes over."""


# ── availability ─────────────────────────────────────────────────────────────

def _ollama_ready(force=False):
    """Ollama running and the model pulled? Checked at most once a minute."""
    if not force and time.time() - _OLLAMA["at"] < 60:
        return _OLLAMA["ok"], _OLLAMA["why"]
    model, ok, why = PROVIDERS["ollama"]["model"], False, ""
    try:
        with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=2) as r:
            names = [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
        # "qwen2.5" without a tag means "qwen2.5:latest" to Ollama
        ok = model in names or (":" not in model and any(n.split(":")[0] == model for n in names))
        why = "" if ok else f"Modell {model} fehlt (ollama pull {model})"
    except (urllib.error.URLError, OSError, ValueError) as e:
        why = f"Ollama nicht erreichbar ({e})"
    _OLLAMA.update(at=time.time(), ok=ok, why=why)
    return ok, why


def _cooling(key):
    cool = _COOL.get(key)
    if cool and cool["until"] > time.time():
        return f"{cool['why']} — wieder ab {time.strftime('%H:%M', time.localtime(cool['until']))}"
    return ""


def _ready(name, model=None):
    """(usable now?, reason if not) — for one model, or for the provider (any of its models)."""
    why = _cooling(name)
    if why:
        return False, why
    if name == "ollama":
        ok, why = _ollama_ready()
        if not ok:
            return ok, why
    elif not PROVIDERS[name]["key"]:
        return False, f"kein {name.upper()}_API_KEY in .env"
    models = [model] if model else PROVIDERS[name]["models"]
    whys = [_cooling(f"{name}:{m}") for m in models]
    if all(whys):
        return False, "; ".join(f"{m}: {w}" for m, w in zip(models, whys)) if len(models) > 1 else whys[0]
    return True, ""


def chain(groups=(), private=False):
    """(provider, model) slots to try for this turn, in order."""
    private = private or bool(PRIVATE_GROUPS & set(groups or ()))
    return [(p, m) for p in ORDER if not private or p in PRIVATE_OK
            for m in PROVIDERS[p]["models"] if _ready(p, m)[0]]


def available(force=False):
    if force:
        _ollama_ready(force=True)
    return any(_ready(p)[0] for p in ORDER)


def status():
    rows = []
    for p in ORDER:
        ok, why = _ready(p)
        model = next((m for m in PROVIDERS[p]["models"] if _ready(p, m)[0]), PROVIDERS[p]["model"])
        rows.append(dict(name=p, model=model, models=PROVIDERS[p]["models"], ok=ok, why=why))
    first = next((r for r in rows if r["ok"]), None)
    return {"mode": MODE, "model": first["model"] if first else MODEL, "ok": bool(first),
            "why": "" if first else "; ".join(f"{r['name']}: {r['why']}" for r in rows) or "aus",
            "chain": rows}


def _cool_down(key, seconds, why):
    _COOL[key] = {"until": time.time() + max(30, min(seconds, 6 * 3600)), "why": why}
    import metrics
    metrics.counter("fallback_cooldowns_total", provider=key.split(":", 1)[0], why=why.split(" ", 1)[0])
    log.warning("%s pausiert %d s: %s", key, int(_COOL[key]["until"] - time.time()), why)


def _retry_seconds(err, body):
    """How long a provider wants us to wait after a 429."""
    try:
        return float(err.headers.get("retry-after"))
    except (TypeError, ValueError, AttributeError):
        pass
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', body)                 # Gemini
    if m:
        return float(m.group(1))
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", body)  # Groq
    if m and any(m.groups()):
        h, mi, s = (float(x or 0) for x in m.groups())
        return h * 3600 + mi * 60 + s
    return 600


# ── tools: jarvis_mcp.py as a child, exactly like Claude Code runs it ────────

def _tool_names(groups):
    import jarvis_mcp
    names = set()
    for g in groups or ():
        names |= jarvis_mcp.GROUPS.get(g, set())
    return names


def tool_specs(groups):
    """OpenAI-style function definitions for the Jarvis tools of these groups."""
    import jarvis_mcp
    names = _tool_names(groups)
    specs = []
    for t in jarvis_mcp.TOOLS:
        if t["name"] not in names:
            continue
        fn = {"name": t["name"], "description": t["description"]}
        schema = t.get("inputSchema") or {}
        if schema.get("properties"):      # Gemini rejects an object schema without properties
            fn["parameters"] = schema
        specs.append({"type": "function", "function": fn})
    return specs


class McpClient:
    """Minimal stdio JSON-RPC client for jarvis_mcp.py."""

    def __init__(self, groups):
        port = os.environ.get("JARVIS_PORT", "8720")
        env = dict(os.environ, JARVIS_PERM_URL=f"http://127.0.0.1:{port}/api/permission/request",
                   JARVIS_TOOL_GROUPS=",".join(g for g in groups if g not in UNSUPPORTED_GROUPS) or "none")
        self.proc = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "jarvis", "tools", "jarvis_mcp.py")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=env, text=True, encoding="utf-8", bufsize=1,
                                     **hostos.QUIET)
        self.lines = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self.next_id = 0
        self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                "clientInfo": {"name": "jarvis-fallback", "version": "1.0"}})

    def _pump(self):
        try:
            for line in self.proc.stdout:
                self.lines.put(line)
        except (OSError, ValueError):     # pipe closed by close()
            pass
        self.lines.put(None)

    def rpc(self, method, params, timeout=30):
        self.next_id += 1
        mid = self.next_id
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        end = time.time() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.1, end - time.time()))
            except queue.Empty:
                raise TimeoutError(f"{method}: keine Antwort") from None
            if line is None:
                raise RuntimeError("Werkzeug-Server beendet")
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == mid:
                if msg.get("error"):
                    raise RuntimeError(msg["error"].get("message") or "Fehler")
                return msg.get("result") or {}

    def call(self, name, args, timeout=60):
        res = self.rpc("tools/call", {"name": name, "arguments": args}, timeout)
        return "".join(c.get("text", "") for c in res.get("content") or [] if isinstance(c, dict))

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            self.proc.kill()
        self.proc.stdout.close()


def run_tool(mcp, name, args):
    """One tool call; anything Claude would have to confirm goes through the same card."""
    import runtime
    if name not in runtime.NO_CONFIRM:
        perm_timeout = int(os.environ.get("JARVIS_PERM_TIMEOUT", "75")) + 30
        try:
            verdict = json.loads(mcp.call("approve", {"tool_name": f"mcp__jarvis__{name}", "input": args},
                                          timeout=perm_timeout) or "{}")
        except (ValueError, TimeoutError, RuntimeError) as e:
            return f"Bestätigung nicht möglich ({e}). Abgelehnt."
        if verdict.get("behavior") != "allow":
            return verdict.get("message") or "Der User hat diese Aktion nicht bestätigt."
    try:
        return mcp.call(name, args)
    except (TimeoutError, RuntimeError, OSError) as e:
        return f"Werkzeugfehler: {e}"


# ── one provider ─────────────────────────────────────────────────────────────

def _post(p, body, timeout=60):
    # Groq sits behind Cloudflare, which blocks the default "Python-urllib" agent (error 1010)
    headers = {"content-type": "application/json", "user-agent": "jarvis-hud/1.0"}
    if p["key"]:
        headers["authorization"] = "Bearer " + p["key"]
    req = urllib.request.Request(p["url"], data=json.dumps(body).encode(), method="POST", headers=headers)
    return urllib.request.urlopen(req, timeout=timeout)


def _request(name, model, body, stream=False):
    """POST with error classification: a bad key or no network cools the provider down,
    a limit, overload or a missing model only this model."""
    p = PROVIDERS[name]
    slot, who = f"{name}:{model}", f"{p['label']} {model}"
    try:
        return _post(p, dict(body, model=model, stream=stream, **_extra(name, model)),
                     timeout=120 if name == "ollama" else TIMEOUT)
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")[:2000]
        if e.code == 429:
            _cool_down(slot, _retry_seconds(e, text), "Limit erreicht")
            raise ProviderError(f"{who}: Limit erreicht") from None
        why = {401: "API-Key ungültig",
               403: "Zugriff gesperrt (Cloudflare)" if "1010" in text else "Zugriff verweigert"}.get(e.code)
        if why:
            _cool_down(name, 6 * 3600, why)
            raise ProviderError(f"{p['label']}: {why}") from None
        if e.code == 404:
            why = f"Modell {model} nicht verfügbar ({name.upper()}_MODEL anpassen)"
            _cool_down(slot, 6 * 3600, why)
            raise ProviderError(f"{p['label']}: {why}") from None
        detail = " ".join(text.split())[:160]
        if e.code >= 500:
            _cool_down(slot, 120, f"Serverfehler {e.code}")
        raise ProviderError(f"{who}: HTTP {e.code} {detail}") from None
    except (urllib.error.URLError, OSError) as e:
        if isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError):
            _cool_down(slot, 120, "zu langsam")
            raise ProviderError(f"{who}: keine Antwort nach {TIMEOUT:.0f} s") from None
        _cool_down(name, 60, "nicht erreichbar")
        raise ProviderError(f"{p['label']}: nicht erreichbar ({e})") from None


def _stream_text(resp):
    """Text pieces from an OpenAI-style SSE stream."""
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            ev = json.loads(data)
        except ValueError:
            continue
        for ch in ev.get("choices") or []:
            piece = (ch.get("delta") or {}).get("content")
            if piece:
                yield piece


def _turn(name, model, messages, tools, mcp, usage):
    """Runs the tool loop on one provider model. Yields events like runtime.run_lean."""
    body = {"messages": messages, "max_tokens": MAX_TOKENS, "temperature": 0.6}
    if not tools:
        resp = _request(name, model, body, stream=True)
        with resp:
            yield from (dict(t="delta", text=piece.translate(_PLAIN)) for piece in _stream_text(resp))
        usage["api_calls"] += 1
        return
    for rnd in range(MAX_ROUNDS + 1):
        last = rnd == MAX_ROUNDS
        req = dict(body, tools=tools, tool_choice="none" if last else "auto")
        with _request(name, model, req) as resp:
            data = json.loads(resp.read())
        usage["api_calls"] += 1
        u = data.get("usage") or {}
        usage["input_tokens"] += u.get("prompt_tokens") or 0
        usage["output_tokens"] += u.get("completion_tokens") or 0
        msg = ((data.get("choices") or [{}])[0]).get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls or last:
            text = msg.get("content") or ""
            if text:
                yield dict(t="delta", text=text.translate(_PLAIN))
            return
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        allowed = {t["function"]["name"] for t in tools}
        for i, c in enumerate(calls):
            fn = c.get("function") or {}
            tname = fn.get("name") or ""
            try:
                args = fn.get("arguments") or {}
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                args = {}
            yield dict(t="tool", phase="use", name=f"mcp__jarvis__{tname}", input=json.dumps(args)[:90],
                       args=args if isinstance(args, dict) else None)
            result = run_tool(mcp, tname, args) if tname in allowed else f"Unbekanntes Werkzeug {tname}."
            usage["tool_result_chars"] += len(result)
            yield dict(t="tool", phase="result", ok=not result.startswith(("Werkzeugfehler", "Bestätigung")),
                       name=f"mcp__jarvis__{tname}", text=str(result)[:300])
            messages.append({"role": "tool", "tool_call_id": c.get("id") or f"call_{rnd}_{i}",
                             "name": tname, "content": result})


def run(system, prefix, message, groups=(), private=False):
    """Tries the chain until one provider answers. Yields:
    provider (who answers), tool, delta, usage — or error if all failed."""
    groups = [g for g in (groups or ()) if g not in UNSUPPORTED_GROUPS]
    candidates = chain(groups, private)
    if not candidates:
        yield dict(t="error", message="Kein Ersatz-Modell verfügbar: " + status()["why"])
        return
    tools = tool_specs(groups)
    mcp = None
    errors = []
    done = []         # tools that already ran this turn: (name, args, result), handed to the next slot
    usage = dict(input_tokens=0, output_tokens=0, api_calls=0, tool_result_chars=0)   # summed over slots
    try:
        for name, model in candidates:
            p = PROVIDERS[name]
            if _cooling(name) or _cooling(f"{name}:{model}"):
                continue                         # an earlier slot of this turn just cooled it down
            if name == "ollama":                 # the resource manager may pick a smaller model
                try:
                    import resources
                    model, why = resources.choose_ollama_model(model)
                    if why:
                        yield dict(t="note", message=f"Ollama: {why}")
                except Exception:  # noqa: BLE001
                    pass
            note = (NOTE if tools else NOTE_NO_TOOLS).format(label=f"{p['label']} ({model})")
            # providers that may train on prompts get no profile, no name, no notes from memory
            sys_text, pre_text = (system, prefix) if name in PRIVATE_OK else redact(system, prefix)
            user = (pre_text + "\n\n" + message) if pre_text else message
            if _handover(done):
                user += "\n\n" + _handover(done)
            messages = [{"role": "system", "content": sys_text + "\n\n" + note},
                        {"role": "user", "content": user}]
            if tools and mcp is None:
                mcp = McpClient(groups)
            spoke = False     # words already reached the user: a second slot would say them again
            pending = {}
            yield dict(t="provider", name=name, model=model, label=p["label"])
            try:
                for ev in _turn(name, model, messages, tools, mcp, usage):
                    spoke = spoke or ev.get("t") == "delta"
                    if ev.get("t") == "tool" and ev.get("phase") == "use":
                        pending = dict(name=ev["name"].rsplit("__", 1)[-1], args=ev.get("args") or {})
                    elif ev.get("t") == "tool" and ev.get("phase") == "result" and pending:
                        done.append((pending["name"], pending["args"], ev.get("text") or ""))
                        pending = {}
                    yield ev
            except (ProviderError, ValueError, KeyError, TypeError) as e:
                if spoke:
                    yield dict(t="error", message=f"{p['label']} brach mitten in der Antwort ab: {e}"[:300])
                    return
                errors.append(str(e))
                yield dict(t="note", message=f"{e} — nächster Ersatz")
                continue
            yield dict(t="usage", **usage)
            return
        yield dict(t="error", message="Alle Ersatz-Modelle fehlgeschlagen: " + "; ".join(errors))
    finally:
        if mcp:
            mcp.close()


def _handover(done):
    """What an earlier slot already did this turn, so the next one finishes instead of repeating it."""
    # Read results are not carried over: they may hold untrusted text (mail, web), and cut short its
    # wrapper would no longer close. The next slot reads again if it needs to; only changes must not repeat.
    acted = [(n, a, r) for n, a, r in done if n in ACTING_TOOLS]
    if not acted:
        return ""
    lines = [f"- {n} {json.dumps(a, ensure_ascii=False)[:300]} → {' '.join(r.split())[:200] or 'ok'}"
             for n, a, r in acted]
    return ("(Systemhinweis: Ein anderes Modell hat diese Anfrage begonnen und wurde unterbrochen. "
            "Diese Aktionen sind schon ausgeführt — wiederhole keine davon:\n" + "\n".join(lines) +
            "\nErledige nur noch, was fehlt, und antworte dann kurz.)")


def redact(system, prefix):
    """For providers that may train on prompts (Gemini free tier): no profile, no name, no notes from memory."""
    system = re.sub(r"Was du über den User weißt:.*?Weitere Notizen \(memory_read\):[^\n]*\n?", "", system, flags=re.S)
    system = re.sub(r"Was du über den User weißt:.*?(?=\n\n[^-\n]|\Z)", "", system, flags=re.S)
    system = re.sub(r"(?m)^Der User heißt .*$", "", system)
    prefix = re.sub(r"Passende Notizen:.*?(?=\n\n|</kontext>)", "", prefix or "", flags=re.S)
    return system, prefix


def claude_blocked(usage):
    """True while the last rate-limit event said 'rejected' and its reset is still ahead."""
    u = usage or {}
    if u.get("status") != "rejected":
        return False
    reset = u.get("resets") or 0
    return (reset and reset > time.time()) or (not reset and time.time() - (u.get("at") or 0) < 1800)
