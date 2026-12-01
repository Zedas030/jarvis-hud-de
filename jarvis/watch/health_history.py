"""
The long memory for health: months and years of Garmin days, and what follows from them (Nutzer, 22.11.2026).

  "Er soll sich das über Monate und Monate merken, um dann daraus irgendwas abzuleiten später."

weekly_review.py already keeps every fetched day in logs/health_daily.json and never deletes one, but only ever
looked at 7 days (the review) and 42 days (the patterns), its weekly notes expire after a year, and logs/ is not
part of the NAS backup. This module adds the long view:

  monthly notes   Erinnerungen/Gesundheit/Monatsrückblick YYYY-MM.md, written once a month for the month before,
                  never expiring: the month's averages, against the month before and the same month a year
                  earlier, patterns over everything known, and the month's days as a table (so the raw numbers
                  are in the vault, which is zipped to the NAS every day)
  mirror          the daily file is copied to vault/Daten/gesundheit_tageswerte.json after every fetch (same reason)
  history_text()  the tool health_history: one line per month, trends (the last 30 days against the 90 before)
                  and the long patterns — computed here, the model only phrases them

Patterns over the whole store need more days on each side than the weekly ones (LONG_MIN_EACH), and every one
carries its counts: a hint, never a diagnosis.

  JARVIS_HEALTH_MONTHLY   1 (default) / 0 = no monthly notes
"""
import datetime as dt
import os
import pathlib
import shutil
import statistics

import jarvis_log
import memory
import weekly_review as wr

log = jarvis_log.get(__name__)

ENABLED = os.environ.get("JARVIS_HEALTH_MONTHLY", "1").strip().lower() not in ("0", "false", "no", "off", "aus")
MIRROR = memory.VAULT / "Daten" / "gesundheit_tageswerte.json"
LONG_MIN_EACH = 8
MONTHS_DE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
             "November", "Dezember"]
# what is compared month by month: (label, value of a day, unit, digits, change worth naming, higher is better)
METRICS = [
    ("Schlafdauer", lambda r: r["sleep_s"] / 3600 if r.get("sleep_s") else None, " h", 1, 0.3, True),
    ("Schlafscore", lambda r: r.get("sleep_score"), "", 0, 4, True),
    ("Tiefschlaf", lambda r: r["deep_s"] / 60 if r.get("deep_s") else None, " min", 0, 10, True),
    ("Ruhepuls", lambda r: r.get("rhr"), " Schläge", 0, 2, False),
    ("HRV", lambda r: r.get("hrv"), " ms", 0, 4, True),
    ("Schritte", lambda r: r.get("steps"), "", 0, 1000, True),
    ("Stress", lambda r: r.get("stress") if (r.get("stress") or 0) >= 0 else None, "", 0, 3, False),   # -1 = no data
    ("Body Battery morgens", lambda r: r.get("bb_high"), "", 0, 5, True),
    ("Intensitätsminuten", lambda r: r.get("intensity_min"), " min", 0, 10, True),
]


def _num(v, nd=0, unit=""):
    if v is None:
        return "–"
    return (f"{v:.{nd}f}" if nd else f"{round(v)}").replace(".", ",") + unit


def _month_keys(d, year, month):
    return sorted(k for k in d if k.startswith(f"{year:04d}-{month:02d}-"))


def stats(recs):
    """{label: mean or None} plus "days" (days with any Garmin number)."""
    out = {"days": sum(1 for r in recs if r.get("steps") is not None or r.get("sleep_s"))}
    for label, get, *_ in METRICS:
        vals = [v for v in (get(r) for r in recs) if isinstance(v, (int, float))]
        out[label] = statistics.mean(vals) if vals else None
    out["golf"] = sum((r.get("golf") or {}).get("rounds", 0) for r in recs)
    return out


def month_stats(d, year, month):
    return stats([d[k] for k in _month_keys(d, year, month)])


def _prev(year, month, back=1):
    m = year * 12 + (month - 1) - back
    return m // 12, m % 12 + 1


def _changes(cur, ref, words):
    """'Schlafscore 72 statt 66 (besser)' for every metric that moved by more than its threshold."""
    out = []
    for label, _, unit, nd, worth, higher in METRICS:
        a, b = cur.get(label), ref.get(label)
        if a is None or b is None or abs(a - b) < worth:
            continue
        better = (a > b) == higher
        out.append(f"{label} {_num(a, nd, unit)} statt {_num(b, nd, unit)} {words} ({'besser' if better else 'schlechter'})")
    return out


def long_patterns(d, end=None):
    """weekly_review.patterns over every day known, with more days needed on each side."""
    if not d:
        return []
    end = end or dt.date.fromisoformat(max(d))
    first = dt.date.fromisoformat(min(d))
    return wr.patterns(d, end, days=(end - first).days + 1, min_each=LONG_MIN_EACH)


def month_facts(d, year, month):
    cur = month_stats(d, year, month)
    name = f"{MONTHS_DE[month - 1]} {year}"
    lines = [f"{name}: Garmin-Daten an {cur['days']} Tagen."]
    if not cur["days"]:
        return cur, "\n".join(lines)
    lines.append("Schnitt: " + ", ".join(f"{label} {_num(cur[label], nd, unit)}" for label, _, unit, nd, *_ in METRICS
                                         if cur.get(label) is not None) + f", Golfrunden {cur['golf']}.")
    py, pm = _prev(year, month)
    prev = month_stats(d, py, pm)
    if prev["days"] >= 7:
        ch = _changes(cur, prev, f"im {MONTHS_DE[pm - 1]}")
        lines.append("Gegenüber dem Vormonat: " + ("; ".join(ch) if ch else "kaum Veränderung") + ".")
    last_year = month_stats(d, year - 1, month)
    if last_year["days"] >= 7:
        ch = _changes(cur, last_year, f"im {MONTHS_DE[month - 1]} {year - 1}")
        lines.append("Gegenüber dem Vorjahresmonat: " + ("; ".join(ch) if ch else "kaum Veränderung") + ".")
    end = dt.date(year, month, 1) + dt.timedelta(days=31)
    end = dt.date(end.year, end.month, 1) - dt.timedelta(days=1)
    found = long_patterns({k: v for k, v in d.items() if k <= end.isoformat()}, end)
    if found:
        lines.append("Muster über alle bisherigen Daten (Häufung, kein Beweis):\n" + "\n".join(f"- {p}" for p in found))
    return cur, "\n".join(lines)


def _table(d, year, month):
    rows = ["| Tag | Schlaf h | Score | Tief min | Ruhepuls | HRV | Schritte | Stress | BB morgens | Notizen |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for k in _month_keys(d, year, month):
        r = d[k]
        notes = ", ".join(f"{e.get('what')} {e.get('at')}" for e in r.get("log") or [])
        rows.append("| " + " | ".join([
            k[8:] + ".", _num(r["sleep_s"] / 3600, 1) if r.get("sleep_s") else "–", _num(r.get("sleep_score")),
            _num(r["deep_s"] / 60) if r.get("deep_s") else "–", _num(r.get("rhr")), _num(r.get("hrv")),
            _num(r.get("steps")), _num(r.get("stress") if (r.get("stress") or 0) >= 0 else None), _num(r.get("bb_high")), notes.replace("|", "/")]) + " |")
    return "\n".join(rows)


def note_path(year, month):
    return memory.MEMORY_DIR / "Gesundheit" / f"Monatsrückblick {year:04d}-{month:02d}.md"


def write_month(d, year, month, today=None):
    """The monthly note; it never expires (no ablauf). -> its path, or None without data."""
    cur, text = month_facts(d, year, month)
    if not cur["days"]:
        return None
    today = today or dt.date.today()
    path = note_path(year, month)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: gesundheit\nwichtigkeit: mittel\nupdated: {today.isoformat()}\n---\n\n"
        f"# Monatsrückblick {MONTHS_DE[month - 1]} {year}\n\nGehört zu [[Gesundheit]]. Zahlen von Garmin, "
        f"Notizen vom User (health_log). Muster sind Häufungen, kein Beweis.\n\n{text}\n\n## Tageswerte\n\n"
        f"{_table(d, year, month)}\n", encoding="utf-8")
    return path


def catch_up(today=None, d=None):
    """Every finished month with data but without a note gets one (Jarvis may have been off on the 1st).
    -> list of the months written."""
    if not ENABLED:
        return []
    today = today or dt.date.today()
    d = wr.load() if d is None else d
    done = []
    for ym in sorted({k[:7] for k in d}):
        y, m = int(ym[:4]), int(ym[5:7])
        if (y, m) >= (today.year, today.month) or note_path(y, m).exists():
            continue
        if write_month(d, y, m, today):
            done.append(ym)
    if done:
        log.info("Gesundheit: Monatsrückblick %s geschrieben", ", ".join(done))
    return done


def mirror():
    """The daily numbers into the vault, which goes to the NAS every day; logs/ does not."""
    try:
        if wr.DATA.exists():
            MIRROR.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wr.DATA, MIRROR)
            return True
    except OSError as e:
        log.warning("Gesundheitsdaten nicht gespiegelt: %s", e)
    return False


def after_fetch(today=None):
    """weekly_review.step calls this once a day after the Garmin fetch."""
    mirror()
    try:
        catch_up(today)
    except Exception as e:  # noqa: BLE001 — a note less, never a reason to stop the review
        log.warning("Monatsrückblick: %s", str(e)[:160])


# ── the tool ─────────────────────────────────────────────────

def trends(d, today=None):
    """The last 30 days against the 90 before them: what clearly moved."""
    today = today or dt.date.today()
    recent = [d[k] for k in d if (today - dt.timedelta(days=30)).isoformat() <= k < today.isoformat()]
    base = [d[k] for k in d if (today - dt.timedelta(days=120)).isoformat() <= k < (today - dt.timedelta(days=30)).isoformat()]
    a, b = stats(recent), stats(base)
    if a["days"] < 10 or b["days"] < 20:
        return f"Trend: noch zu kurz ({a['days']} Tage im letzten Monat, {b['days']} in den drei Monaten davor; ab 20 dort)."
    ch = _changes(a, b, "in den drei Monaten davor")
    return "Letzte 30 Tage gegenüber den 90 davor: " + ("; ".join(ch) if ch else "nichts Auffälliges") + "."


def history_text(months=12, today=None, d=None):
    today = today or dt.date.today()
    d = wr.load() if d is None else d
    if not d:
        return "Noch keine Gesundheitsdaten gespeichert."
    first = min(d)
    lines = [f"Gespeichert: {len(d)} Tage seit {dt.date.fromisoformat(first).strftime('%d.%m.%Y')} (nichts wird gelöscht)."]
    y, m = today.year, today.month
    rows = []
    for back in range(max(1, min(int(months or 12), 60))):
        yy, mm = _prev(y, m, back)
        s = month_stats(d, yy, mm)
        if not s["days"]:
            continue
        label = f"{MONTHS_DE[mm - 1]} {yy}" + (" (laufend)" if back == 0 else "")
        rows.append(f"- {label}, {s['days']} Tage: " + ", ".join(
            f"{name} {_num(s[name], nd, unit)}" for name, _, unit, nd, *_ in METRICS if s.get(name) is not None))
    lines += ["Monate (neueste zuerst):"] + (rows or ["- keine"])
    lines.append(trends(d, today))
    found = long_patterns(d)
    lines.append("Muster über alle Daten:\n" + "\n".join(f"- {p}" for p in found) if found else
                 f"Muster über alle Daten: noch keine belastbaren (je mindestens {LONG_MIN_EACH} Tage mit und ohne).")
    return "\n".join(lines)
