"""
Mishearings that sent a simple command to Claude, found at night and offered as a line for config/heard.json.

Nutzer, 26.11.2026: "Lern-Schleife bauen". Until then the mishearing rounds were done by hand: read the short
requests in logs/usage.jsonl that went to Claude, guess what he meant, add the word to heard.json
(heard_fix.py). "Musik am." took Claude 4.7 s for what the router does in milliseconds as "Musik an.".

Once a night (JARVIS_HEARD_LEARN_HOUR) the last JARVIS_HEARD_LEARN_DAYS days of usage.jsonl are read:

  misses    short requests (≤ MAX_WORDS words) Claude had to answer
  targets   sentences the local router answered before ("Musik an.", "Lieblingssongs an.") —
            proof that the corrected wording runs locally, without trying anything out
  match     a miss that sounds like a target (spelling and Kölner Phonetik; a little less alike is
            enough when he repeated it within RETRY_S seconds and the repetition ran locally) becomes
            a candidate fix: the words that differ, with a neighbour word when the differing part is
            short ("musik am" → "Musik an", never "am" → "an")

Targets count only when the router answered them at least twice (one lucky mishearing proves nothing). A
candidate is dropped when its words appear in anything else he said (he may mean them literally), when it would
change a sentence the router already understands, when it swaps a word that decides the command ("an" → "aus")
or drops words, or when heard.json already has it. What is left becomes
a proposal (proposals.py, kind "heard", at most MAX_PER_RUN a night); only his yes on the card writes heard.json
(apply, with a backup next to it). Each wording is asked once (state file), never again after a no.
Work topics never get in (privacy.py). Plain counting, 0 tokens.

  find(days)        the candidates, best first — also `python scripts/heard_learn_probe.py` for a dry run
  propose()         the night's proposals
  apply(payload)    an accepted proposal → one line in heard.json

  JARVIS_HEARD_LEARN=0         off
  JARVIS_HEARD_LEARN_STATE     what was asked already (default logs/heard_learn.json)
"""
import datetime as dt
import difflib
import json
import os
import pathlib
import re
import shutil
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
ENABLED = os.environ.get("JARVIS_HEARD_LEARN", "1").strip().lower() not in ("0", "false", "no", "off", "aus")
STATE = pathlib.Path(os.environ.get("JARVIS_HEARD_LEARN_STATE", ROOT / "logs" / "heard_learn.json"))
USAGE = pathlib.Path(os.environ.get("JARVIS_HEARD_LEARN_USAGE")
                     or os.environ.get("JARVIS_USAGE_LOG", ROOT / "logs" / "usage.jsonl"))
HOUR = int(os.environ.get("JARVIS_HEARD_LEARN_HOUR", "3") or 3)
DAYS = int(os.environ.get("JARVIS_HEARD_LEARN_DAYS", "14") or 14)
MAX_WORDS = int(os.environ.get("JARVIS_HEARD_LEARN_WORDS", "6") or 6)
MAX_PER_RUN = int(os.environ.get("JARVIS_HEARD_LEARN_MAX", "3") or 3)
MIN_SCORE = float(os.environ.get("JARVIS_HEARD_LEARN_SCORE", "0.78") or 0.78)
MIN_TARGET_SEEN = int(os.environ.get("JARVIS_HEARD_LEARN_TARGET_SEEN", "2") or 2)
# a local repetition right after lowers the bar a little — not more: what he says next is often another command
# ("Ausgabe stoppen." and then "Musik an.")
RETRY_SCORE = 0.7
RETRY_S = 45
MAX_KEY_WORDS = 3
# words that decide what a command does: a fix that swaps one of them changes the command, it fixes no hearing
# ("Schlafzimmerlicht an" is no mishearing of "Schlafzimmerlichter aus")
_POLAR = {"an", "aus", "ein", "auf", "zu", "ab", "lauter", "leiser", "heller", "dunkler", "wärmer", "kälter",
          "kühler", "hoch", "runter", "weiter", "zurück", "pause", "stopp", "start", "starte", "nicht", "kein", "keine"}
# local answers that depend on what came before ("ja", "die zweite", "im Wohnzimmer") prove nothing about a wording
_NO_TARGET = {"choice", "followup", "room_answer", "wake_false", "teach_word", "emergency"}
_WORD = re.compile(r"[0-9A-Za-zÄÖÜäöüß]+(?:-[0-9A-Za-zÄÖÜäöüß]+)*")
_LOCK = threading.Lock()


# ── sound ───────────────────────────────────────────────────────
def phonetic(text):
    """Kölner Phonetik of a text: words that sound alike in German get the same digits ("Musik am" ~ "Musik an")."""
    out = []
    for word in re.findall(r"[a-zäöüß]+", (text or "").lower()):
        w = word.replace("ä", "a").replace("ö", "o").replace("ü", "u").replace("ß", "s")
        codes = []
        for i, c in enumerate(w):
            prev, nxt = (w[i - 1] if i else ""), (w[i + 1] if i + 1 < len(w) else "")
            if c in "aeijouy":
                code = "0"
            elif c == "h":
                code = ""
            elif c == "b" or (c == "p" and nxt != "h"):
                code = "1"
            elif c in "dt":
                code = "8" if nxt in ("c", "s", "z") else "2"
            elif c in "fvw" or c == "p":
                code = "3"
            elif c in "gkq":
                code = "4"
            elif c == "c":
                if i == 0:
                    code = "4" if nxt in "ahkloqrux" else "8"
                else:
                    code = "8" if prev in "sz" or nxt not in "ahkoqux" else "4"
            elif c == "x":
                code = "8" if prev in "ckq" else "48"
            elif c == "l":
                code = "5"
            elif c in "mn":
                code = "6"
            elif c == "r":
                code = "7"
            elif c in "sz":
                code = "8"
            else:
                code = ""
            codes.append(code)
        digits = "".join(codes)
        squeezed = "".join(d for j, d in enumerate(digits) if j == 0 or d != digits[j - 1])
        out.append(squeezed[:1] + squeezed[1:].replace("0", ""))
    return " ".join(o for o in out if o)


def _tokens(text):
    words = _WORD.findall(text or "")
    while words and words[0].lower() == "jarvis":
        words = words[1:]
    return words


def _norm(text):
    return " ".join(w.lower() for w in _tokens(text))


def score(heard, meant):
    """0..1: how alike the two sound and look."""
    a, b = _norm(heard), _norm(meant)
    if not a or not b:
        return 0.0
    spelled = difflib.SequenceMatcher(None, a, b).ratio()
    sounded = difflib.SequenceMatcher(None, phonetic(a), phonetic(b)).ratio()
    return round((spelled + sounded) / 2, 3)


def _pattern(heard):
    """The same match as heard_fix: whole words or phrases, case ignored."""
    return re.compile(r"(?<!\w)" + re.escape(heard).replace(r"\ ", r"\s+") + r"(?!\w)", re.I)


def fix_for(heard, meant):
    """(key, replacement) that turns the heard sentence into the meant one, or None.
    Only the words that differ, widened by one neighbour when that part is short, so a bare "am" never
    becomes "an" everywhere."""
    hw, mw = _tokens(heard), _tokens(meant)
    ops = [o for o in difflib.SequenceMatcher(None, [w.lower() for w in hw], [w.lower() for w in mw],
                                              autojunk=False).get_opcodes() if o[0] != "equal"]
    if not ops:
        return None
    i1, i2, j1, j2 = ops[0][1], ops[-1][2], ops[0][3], ops[-1][4]
    if i2 - i1 == 0 or len(" ".join(hw[i1:i2])) < 6:
        if i1 > 0 and j1 > 0:                # the word before is the same in both — take it along
            i1, j1 = i1 - 1, j1 - 1
        elif i2 < len(hw) and j2 < len(mw):
            i2, j2 = i2 + 1, j2 + 1
    key, repl = " ".join(hw[i1:i2]).lower(), " ".join(mw[j1:j2])
    if not key or not repl or key == repl.lower() or len(key) < 3:
        return None
    return key, repl


def _plausible(key, repl):
    """A short fix that keeps the command's meaning words: "musik am" → "Musik an" yes, "licht an" → "Licht aus" no."""
    kw, rw = key.split(), [w.lower() for w in repl.split()]
    # dropping words is no hearing fix: "wetter am" → "Wetter" would also break "Wetter am Wochenende"
    if len(kw) > MAX_KEY_WORDS or len(rw) < len(kw) or len(rw) - len(kw) > 2:
        return False
    polar = _POLAR & set(kw)
    return not polar or polar == _POLAR & set(rw)


# ── reading the log ─────────────────────────────────────────────
def _rows(days, now):
    since = dt.datetime.fromtimestamp(now - days * 86400).strftime("%Y-%m-%d %H:%M:%S")
    out = []
    try:
        with USAGE.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if str(r.get("at", "")) >= since and r.get("message"):
                    out.append(r)
    except OSError:
        pass
    return out


def _ts(at):
    try:
        return dt.datetime.strptime(at, "%Y-%m-%d %H:%M:%S").timestamp()
    except (TypeError, ValueError):
        return 0.0


def _known_fixes():
    import heard_fix
    try:
        return {k.lower() for k in (json.loads(heard_fix.PATH.read_text(encoding="utf-8")) or {}).get("fixes", {})}
    except (OSError, ValueError, AttributeError):
        return set()


def find(days=DAYS, now=None):
    """Candidate fixes, best first: [{key, meant, target, examples, count, retry, score}]."""
    import heard_fix
    import privacy
    now = time.time() if now is None else now
    rows = _rows(days, now)
    targets, seen = {}, {}                              # normalised sentence -> original text / how often
    for r in rows:
        route = str(r.get("route", ""))
        if route.startswith("local:") and route.split(":", 1)[1] not in _NO_TARGET and len(r["message"]) < 80:
            n = _norm(r["message"])
            targets.setdefault(n, r["message"].strip())
            seen[n] = seen.get(n, 0) + 1
    # a sentence the router answered once may itself have been a lucky mishearing ("Regen übernehmen")
    targets = {n: t for n, t in targets.items() if n and seen[n] >= MIN_TARGET_SEEN}
    if not targets:
        return []
    misses = []
    for i, r in enumerate(rows):
        msg = str(r["message"]).strip()
        n = _norm(msg)
        if not str(r.get("route", "")).startswith("llm") or not n or n in targets:
            continue
        if len(n.split()) > MAX_WORDS or privacy.is_work(msg) or heard_fix.fix(msg) != msg:
            continue
        at = _ts(r.get("at"))
        retry = None                                   # what he said next, if it ran locally soon after
        for later in rows[i + 1:i + 4]:
            if _ts(later.get("at")) - at > RETRY_S:
                break
            if str(later.get("route", "")).startswith("local:") and _norm(later["message"]) in targets:
                retry = _norm(later["message"])
                break
        best, best_score = None, 0.0
        for t in targets:
            if abs(len(t.split()) - len(n.split())) > 2:
                continue
            s = score(n, t)
            need = RETRY_SCORE if t == retry else MIN_SCORE
            if s >= need and (s + (0.2 if t == retry else 0)) > best_score:
                best, best_score = t, s + (0.2 if t == retry else 0)
        if not best:
            continue
        fx = fix_for(msg, targets[best])
        if fx and _plausible(*fx):
            misses.append(dict(key=fx[0], meant=fx[1], target=targets[best], message=msg, at=r.get("at"),
                               ms=r.get("ms"), retry=best == retry, score=score(n, best)))
    known, out = _known_fixes(), {}
    miss_norms = {_norm(m["message"]) for m in misses}
    for m in misses:
        if m["key"] in known:
            continue
        pat = _pattern(m["key"])
        # never touch a sentence the router understands, nor anything else he said with these words
        if any(pat.search(t) for t in targets) or any(
                pat.search(str(r["message"])) and _norm(r["message"]) not in miss_norms for r in rows):
            continue
        c = out.setdefault(m["key"], dict(key=m["key"], meant=m["meant"], target=m["target"], examples=[],
                                          count=0, retry=False, score=0.0))
        c["count"] += 1
        c["retry"] = c["retry"] or m["retry"]
        c["score"] = max(c["score"], m["score"])
        c["examples"].append({k: m[k] for k in ("message", "at", "ms")})
    return sorted(out.values(), key=lambda c: (c["retry"], c["count"], c["score"]), reverse=True)


# ── proposing and applying ──────────────────────────────────────
def _state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(d):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE)


def _why(c):
    ex = c["examples"][-1]
    when = str(ex.get("at") or "")[5:16]
    day = f"{when[3:5]}.{when[0:2]}. {when[6:]}" if len(when) >= 11 else when
    secs = f" ({float(ex['ms']) / 1000:.0f} s)" if ex.get("ms") else ""
    more = f", insgesamt {c['count']}-mal" if c["count"] > 1 else ""
    again = " Sie haben es gleich danach so wiederholt." if c["retry"] else ""
    return (f"Am {day} habe ich „{ex['message']}“ verstanden{more}, das musste Claude beantworten{secs}. "
            f"Gemeint war vermutlich „{c['target']}“, das erledige ich sofort selbst.{again}")


def propose(now=None):
    """The night's proposals from find(); returns their ids. Each wording only once, ever."""
    import proposals
    now = time.time() if now is None else now
    with _LOCK:
        state = _state()
        asked = state.setdefault("asked", {})
        ids = []
        for c in find(DAYS, now):
            if len(ids) >= MAX_PER_RUN:
                break
            if c["key"] in asked:
                continue
            pid = proposals.add("heard", f"Verhörer „{c['key']}“ künftig als „{c['meant']}“ verstehen", _why(c),
                                {"heard": c["key"], "meant": c["meant"], "target": c["target"],
                                 "example": c["examples"][-1]["message"]}, source=f"heard_learn:{c['key']}")
            asked[c["key"]] = {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), "id": pid,
                               "meant": c["meant"]}
            ids.append(pid)
        if ids:
            _save_state(state)
    return ids


def describe(payload):
    heard, meant = payload.get("heard", "?"), payload.get("meant", "?")
    return (f"In die Verhörer-Tabelle (config/heard.json) aufnehmen: „{heard}“ wird künftig zu „{meant}“, bevor "
            f"jemand den Satz liest. Dann läuft „{payload.get('target', meant)}“ lokal, ohne Claude. "
            f"Nur annehmen, wenn Sie „{heard}“ nie wirklich so meinen.")


_SAFE = re.compile(r"^[0-9A-Za-zÄÖÜäöüß][0-9A-Za-zÄÖÜäöüß \-]{1,38}$")


def apply(payload):
    """An accepted proposal: one line in heard.json (backup first). heard_fix reads the file again by itself."""
    import heard_fix
    heard, meant = str(payload.get("heard") or "").strip().lower(), str(payload.get("meant") or "").strip()
    if not _SAFE.match(heard) or not _SAFE.match(meant) or heard == meant.lower():
        return "Das ist kein gültiger Verhörer-Eintrag."
    path = heard_fix.PATH
    with _LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8")) or {}
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as e:
            return f"Die Verhörer-Tabelle ist gerade nicht lesbar ({str(e)[:60]}), ich habe nichts geändert."
        fixes = data.setdefault("fixes", {})
        if any(k.lower() == heard for k in fixes):
            return f"„{heard}“ steht schon in der Verhörer-Tabelle, Sir."
        if path.exists():
            shutil.copy2(path, path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d')}-lernen"))
        fixes[heard] = meant
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        state = _state()
        state.setdefault("applied", []).append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "heard": heard,
                                                "meant": meant})
        _save_state(state)
    return f"Erledigt, Sir: „{heard}“ verstehe ich ab jetzt als „{meant}“."


def step(now=None):
    import background
    now = now or dt.datetime.now()
    if now.hour >= HOUR and background.claim("heard-learn", now.date().isoformat()):
        propose(now.timestamp())


def start():
    if ENABLED:
        import background
        background.loop("heard_learn", 600, step)
