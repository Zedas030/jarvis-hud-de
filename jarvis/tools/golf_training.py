"""
Golf training from the Trackman coach: "Jarvis, wie war mein Training?" — answered locally, 0 tokens.

Nutzer, 27.11.2026 ("Nimm die nächste Idee von der Liste": "Golf: Trackman-Daten auswerten"). The coach lives on the
PC (smart-home/golf, a scheduled Claude task at 22 h: Trackman sync, analysis, coach page). Nothing for Jarvis runs
on the PC any more, so the coach sends one file after its run (jarvis_export.js --send → logs/trackman.json):
the last training days with the coach's target check (same numbers as the page), its Kurzfazit and its three
Baustellen. Nutzer chose that over a second Trackman login on the server. No new data when the PC stays off.

  handle(n)   "Wie war mein (letztes) Training?", "Wie lief das Golftraining am Montag?",
              "Was soll ich beim Golf üben?", "Was sagt der Golf-Coach?"
  sync_note() the same as the note Erinnerungen/Golfrunden/Trackman-Training.md (on demand, not in the system
              prompt; memory_search finds it, so Claude knows it for longer questions)

  JARVIS_TRACKMAN   path of the file (logs/trackman.json)
"""
import datetime as dt
import json
import os
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
PATH = pathlib.Path(os.environ.get("JARVIS_TRACKMAN", ROOT / "logs" / "trackman.json"))
NOTE = "Golfrunden/Trackman-Training.md"          # under Erinnerungen/, an on-demand folder (memory.ON_DEMAND_DIRS)
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")

_GOLF = r"(?:golf\w*|trackman|simulator|range|driving range|abschlag\w*)"
_OTHER_SPORT = re.compile(r"\b(fitness|gym|lauf\w*|jogg\w*|kraft\w*|schwimm\w*|rad\w*|fußball|tennis)\b")
_TRAIN = r"(?:golf ?training|training|trainingseinheit|trainerstunde|trackman\w*|simulator\w*)"
_HOW = re.compile(r"\b(?:(?:wie (?:war|lief|ging|liefs|sah)|was (?:kam|ist) .{0,20}raus|erzähl|zusammenfassung)\b"
                  r".{0,40}\b" + _TRAIN + r"\b|wie (?:ist|sind) .{0,30}\b" + _TRAIN + r"\b.{0,20}\bgelaufen\b)")
_PRACTICE = re.compile(r"\b(?:was soll ich .{0,40}(?:üben|trainieren|verbessern|machen)|woran soll ich .{0,30}arbeiten"
                       r"|(?:meine |die )?baustellen|was (?:sagt|meint) (?:der|mein) (?:golf ?)?coach)\b")


def load():
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if data.get("days") else None


def _label(day):
    d = dt.date.fromisoformat(day)
    return f"{WEEKDAYS[d.weekday()]}, {d.day}.{d.month}."


def _sentences(text, limit):
    out = ""
    for s in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
        if out and len(out) + len(s) > limit:
            break
        out = f"{out} {s}".strip()
    return out


def _pick(data, n):
    """The day asked about ("am Montag", "vorgestern"), else the newest."""
    days = data["days"]
    m = re.search(r"\b(\d{1,2}) (\d{1,2})\b", n)               # "am 29.10." (the dots are gone after _norm)
    if m:
        hit = [d for d in days if d["day"][5:] == f"{int(m.group(2)):02d}-{int(m.group(1)):02d}"]
        return hit[-1] if hit else None
    if "trainerstunde" in n:
        hit = [d for d in days if "trainerstunde" in (d.get("label") or "").lower()]
        if hit:
            return hit[-1]
    try:
        import episodes
        when = episodes.period(n)
    except Exception:  # noqa: BLE001
        when = None
    if when:
        hit = [d for d in days if when[0].isoformat() <= d["day"] <= when[1].isoformat()]
        return hit[-1] if hit else None
    return days[-1]


def day_text(d, newest=True):
    what = d.get("label") or "Training"
    head = (f"Ihr letztes Training war am {_label(d['day'])}" if newest else f"Am {_label(d['day'])}") \
        + f", {what}: {d.get('shots', 0)} Schläge"
    if d.get("driver_carry"):
        head += f", der Driver flog im Schnitt {d['driver_carry']} Meter"
    parts = [head + "."]
    rounds = d.get("rounds") or []
    if rounds:
        parts.append("Auf dem Platz: " + ", ".join(f"{r['course']} mit {r['gross']} Schlägen" for r in rounds[:3]) + ".")
    targets = d.get("targets") or []
    ok = [t for t in targets if t.get("ok")]
    if targets:
        line = f"Zielwerte erreicht: {len(ok)} von {len(targets)}"
        if ok:
            line += ", darunter " + " und ".join(t["label"].replace(" Ø", "") for t in ok[:2])
        parts.append(line + ".")
    return " ".join(parts)


def handle(n):
    n = f" {n.strip()} "
    practice = _PRACTICE.search(n) and (re.search(r"\b" + _GOLF, n) or "coach" in n or "baustelle" in n
                                        or re.search(r"\btraining\b", n))
    how = _HOW.search(n) and not _OTHER_SPORT.search(n)
    if not (practice or how):
        return None
    data = load()
    if not data:
        return ("Vom Golf-Coach habe ich noch keine Daten, Sir. Er schickt sie abends nach seiner Auswertung, "
                "wenn der PC läuft.")
    if practice and not how:
        b = data.get("baustellen") or []
        text = ("Der Coach sieht drei Baustellen: " + "; ".join(x.rstrip(".") for x in b) + ".") if b else ""
        fazit = _sentences(data.get("fazit"), 240)
        if fazit:
            text += f" Sein Fazit: „{fazit}“"
        return (text.strip() or "Der Coach hat noch kein Fazit geschrieben, Sir.") + " Details stehen auf der Coach-Seite."
    d = _pick(data, n)
    if not d:
        return "An dem Tag habe ich kein Training vom Trackman, Sir."
    text = day_text(d, newest=d is data["days"][-1])
    if d is data["days"][-1] and data.get("coach_date") == d["day"]:
        fazit = _sentences(data.get("fazit"), 160)
        if fazit:
            text += f" Der Coach meint: „{fazit}“"
    return text


def sync_note():
    """Writes the vault note when the file is newer than the note. Returns True when written."""
    import memory
    data = load()
    if not data:
        return False
    path = memory.MEMORY_DIR / NOTE
    try:
        if path.exists() and path.stat().st_mtime >= PATH.stat().st_mtime:
            return False
    except OSError:
        return False
    lines = ["---", "type: golfrunde", f"updated: {str(data.get('updated', ''))[:10]}",
             "quelle: Trackman-Coach am PC (jarvis_export.js)", "---", "", "# Trackman-Training", "",
             "Vom Golf-Coach am PC geschickt, jeden Abend nach seiner Auswertung. Gehört zu [[Golf]].", ""]
    if data.get("fazit"):
        lines += ["## Fazit des Coaches", "", data["fazit"], ""]
    if data.get("baustellen"):
        lines += ["## Baustellen", ""] + [f"- {b}" for b in data["baustellen"]] + [""]
    lines += ["## Trainingstage", ""]
    for d in reversed(data["days"]):
        lines.append(f"### {d['day']} · {d.get('label') or 'Training'} · {d.get('shots', 0)} Schläge")
        for r in d.get("rounds") or []:
            lines.append(f"- Runde {r['course']}: {r['gross']} Schläge ({r['to_par']:+d})")
        for t in d.get("targets") or []:
            lines.append(f"- {'erreicht' if t.get('ok') else 'nicht erreicht'}: {t['label']} {t['value']} "
                         f"(Ziel {t.get('goal', '?')})")
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)
    return True


def start():
    import background
    background.loop("golf_training", 600, sync_note, pausable=False)
