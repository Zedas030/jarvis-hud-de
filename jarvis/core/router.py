"""
Intent router — decides per message, before any LLM is involved:

  local   simple commands answered by code alone (0 tokens): routines, timers,
          alarms and reminders, shopping/to-do lists, switch devices, music keys,
          time/date, weather/golf, sunrise/sunset, solar, NAS, Pi.
  llm     everything else, with the smallest fitting setup: which tool groups
          the request needs and whether Haiku is enough or Sonnet is needed.

Rules are plain keyword patterns, so they cost nothing and are easy to tune.
When a local handler is unsure (ambiguous device, protected socket, data not
reachable) it returns None and the request goes to the LLM instead.
"""
import datetime as dt
import json
import os
import random
import re
import threading
import time
import urllib.request

MODEL_SIMPLE = os.environ.get("JARVIS_MODEL_SIMPLE", "haiku").strip()
MODEL_SMART = os.environ.get("JARVIS_MODEL_SMART", "sonnet").strip() or os.environ.get("JARVIS_MODEL", "sonnet")
LOCAL_ENABLED = os.environ.get("JARVIS_LOCAL_ROUTER", "1").strip() not in ("0", "false", "no", "off")

WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
          "Oktober", "November", "Dezember")


# "Schlafzimmerlicht aus" is one word to the matcher and went to Claude every time (~45k tokens).
# Only room + device compounds are split, so "Tageslicht" or "Leselampe" stay as they are.
_COMPOUND = re.compile(r"\b(\w+zimmer|küchen?|kuechen?|bad|flur|dielen?|büro|buero|keller|garten|balkon)"
                       r"(licht|lichter|lampe|lampen|leuchte|heizung|thermostat|steckdose|ventilator|"
                       r"luftreiniger|musik|fernseher|tv)\b")


def _split_compound(m):
    room = {"küchen": "küche", "kuechen": "kueche", "dielen": "diele"}.get(m.group(1), m.group(1))
    return f"{room} {m.group(2)}"


def _norm(text):
    return " " + _COMPOUND.sub(_split_compound, re.sub(r"[^\wäöüß%]+", " ", (text or "").lower()).strip()) + " "


def _has(n, *words):
    return any(re.search(r"\b" + w, n) for w in words)


def _sir():
    return random.choice(("Sir", "Sir", "Sir", ""))


def _say(*options):
    s = random.choice(options).strip()
    return s.replace(", .", ".").replace(" ,", ",")


# ── tool groups + model choice for the LLM path ──────────────
GROUP_RULES = [
    ("home", r"\b(licht|lampe|led\b|steckdose|schalt|kühlschrank|spülmaschine|waschmaschine|drucker|3d|filament|ams\b|bambu|zelt|bett\b|heizung|thermostat|temperatur im|grad im|luftreiniger|"
             r"ventilator|szene|wohnzimmer|schlafzimmer|gaming|küche|boiler|smart ?home|home ?assistant|"
             r"solar|akku|speicher|strom|watt|überschuss|energie-?coach|sensor|luft|feucht|echo|fire ?tv|fernseher|tv\b)"),
    ("mail", r"\b(mail|e-mail|postfach|posteingang|newsletter|nachricht von|geschrieben|gelesen)"),
    # "kam irgendwann was von Stadtwerke?" — no word for mail in it, but it means the mailbox
    ("mail", r"\b(kam|kommt|gekommen|bekommen|erhalten)\b.{0,30}\b(was|etwas|post|rechnung|schreiben|brief)\b.{0,15}\bvon\b"),
    ("mail", r"\b(irgendwann|jemals|schon mal|schonmal)\b.{0,15}\b(was|etwas|post|rechnung|schreiben|brief)\s+von\b"),
    ("calendar", r"\b(termin|kalender|eintragen|trag\w* .*ein|erinner|verabredung|meeting|wann (ist|habe))"),
    # "Was steht heute noch an?" got memory only, and Jarvis said he could not see the calendar
    ("calendar", r"\b(was steht .{0,25}\ban\b|(hab|habe) ich .{0,25}\b(vor|geplant|frei|zeit)\b|vorhaben|"
                 r"tagesplan|wochenplan|was ist (heute|morgen|am \w+) los)"),
    # bookings in the inbox that belong in the calendar: both tool groups at once
    ("mail", r"\b(buchung|buchungen|gebucht|reservier|bestätigung|tee ?time|startzeit|startzeiten)"),
    ("mail", r"\b(paket\w*|päckchen|lieferung\w*|sendung\w*|versand|zustell\w*|tracking|bestellt|bestellung)"),
    ("calendar", r"\b(buchung|buchungen|gebucht|reservier|bestätigung|tee ?time|startzeit|startzeiten)"),
    ("calendar", r"\b(rückgängig|wieder raus|wieder (heraus|rausnehmen|löschen)|termine? .{0,20}(lösch|entfern))"),
    ("systems", r"\b(pi\b|raspi|raspberry|nas\b|synology|netzwerk|wlan|router|fritz|gerät|server|pi-hole|pihole|ip\b|"
                r"internet|dns|backup|grafikkarte|gpu|vram|cpu|prozessor|arbeitsspeicher|ram\b|festplatte|"
                r"speicherplatz|laufwerk|ausgefallen|ausfall|prognose|wann voll|voll sein)"),
    ("homelab", r"\b(pi-?hole|werbung|blockier|grafana|prometheus|homelab|internet|geschwindigkeit|bandbreite|mbit|"
                r"download|upload|datenvolumen|daten (heute|verbraucht)|wlan|mesh|auslastung|cpu|verlauf|spitze|"
                r"am höchsten|am meisten)"),
    ("homelab", r"\b(lagebericht|uptime|kuma|sicherheitszentrale|sicherheitsbefund|sicherheitslage|nulleinspeisung|"
                r"energie-?kreislauf)"),
    ("homelab", r"\b(ausfällt|ausfallen|abstürzt|abhängig|abhängigkeit|hängt .{0,30}\bab\b|single point|spof|"
                r"blast.?radius|was fällt .{0,20}aus)"),
    ("homelab", r"\b(restore[ -]?probe|wiederherstell|backup[ -]?test|update[ -]?schleuse|container[ -]?update|"
                r"stromfresser[ -]?detektiv|detektiv|auffällig|platzberater|zigbee|homelab[ -]?werkzeug)"),
    ("health", r"\b(schlaf|geschlafen|schritte|puls|garmin|body ?battery|stress|fitness|training|lauf|"
               r"gegessen|abendessen|alkohol|bier\b|wein\b|rückblick|wochenrückblick|monatsrückblick|gesundheit|"
               r"ruhepuls|hrv|herzfrequenzvariabilit|tiefschlaf|erholung)"),
    ("music", r"\b(musik|spotify|song|lied|playlist|album|abspielen)"),
    ("weather", r"\b(wetter|vorhersage|sonne|sonnig|sonnen|uv\b|uv-|regen|regnet|schirm|schnee|schneit|gewitter|"
                r"sturm|wind\b|windig|nebel|frost|glatt|temperatur(?! im)|grad draußen|wie warm|wie kalt|"
                r"wird es hell|hell wird|wird es dunkel|dunkel wird|wie lange (ist|bleibt) es .{0,25}\bhell|tageslicht)"),
    ("web", r"\b(such|recherch|google|ergoogel|internet|online|website|webseite|seite|öffne|news|nachrichten|aktuell|"
            r"finde? .{0,30}heraus|herausfinden|schau (mal )?nach|guck (mal )?nach|nachschlagen|nachschauen|"
            r"preis|kostet|wer ist|wer war|was ist|wie viel kostet|bundesliga|spiel|ergebnis|kurs|aktie)"),
    ("pc", r"\b(programm|starte|befehl|powershell|kommandozeile|datei|ordner|installier|bildschirm|screenshot|"
           r"fenster|desktop|computer|rechner)"),
    ("timers", r"\b(timer|wecker|weck|erinner|schlummer|alarm|countdown)"),
    ("lists", r"\b(einkauf|to-?do|aufgabenliste|erledigungsliste)"),
    ("routines", r"\b(routine|wenn ich .{1,40} sage|sobald ich .{1,40} sage|immer wenn ich)"),
    ("proposals", r"\b(vorschl|regel|übernimm|übernehmen|lernprotokoll|gelernt|formulierung|entwurf|entwürfe)"),
    ("memory_admin", r"\b(vergiss|vergessen|lösch|warum hast du|weshalb hast du|was weißt du über mich|widerspr|doppelt|"
                     r"prüf (mein|dein) gedächtnis|aufräumen|"
                     r"was hast du (über mich )?gespeichert|gespeichert|korrigier|stimmt nicht mehr|exportier|backup)"),
    ("windows", r"\b(fenster|nebeneinander|anordnen|arbeitsbereich|monitor \d|linke seite|rechte seite)"),
    ("files", r"\b(datei|dateien|dokument|dokumente|ordner|word-?datei|textdatei|downloads|anleitung|"
              r"handbuch|bedienungsanleitung|in meinen (unterlagen|notizen|dokumenten)|pdf)"),
    ("clipboard", r"\b(zwischenablage|kopiert|clipboard)"),
    ("screen", r"\b(bildschirm|screen|was siehst du|fehlermeldung|dieses fenster|auf meinem monitor|was steht da)"),
    ("scripts", r"\b(skript|script)"),
    ("mail", r"\b(entwurf|mail an|schreib .{0,40}(mail|nachricht)|antwort an)"),
    ("dayprep", r"\b(was muss ich (für|fuer) .{0,20}wissen|bereite? .{0,20}(vor|termin)|vorbereitung|"
                r"wie sieht (mein|der) (tag|morgen)|was steht (morgen|übermorgen|heute) an)"),
    ("research", r"\b(recherchier|gründlich|quellen|fakten ?check|sag bescheid,? wenn|beobacht|"
                 r"halt mich auf dem laufenden|was gibt es neues)"),
    ("plans", r"\b(plan(e|en)? .{0,30}(über|bis|für die)|über (mehrere|zwei|drei|\d+) (tage|wochen)|"
              r"mein(en)? plan|schritt .{0,20}erledigt|abhaken|projektplan)"),
    ("phone", r"\b(aufs handy|ans handy|aufs telefon|push(-nachricht)?|schick mir .{0,30}handy)"),
    ("tasks", r"\b(prüf\w*|check|diagnose|bericht|prüfung)"),
    ("updates", r"\b(update|upgrade|aktualisier|firmware|neue version|auf dem neuesten stand|veraltet)"),
    ("audit", r"\b(was hast du (heute|gestern)? ?(alles )?(gemacht|getan|geschaltet)|protokoll deiner|audit|"
              r"was hast du ausgeführt)"),
    # looking back: the conversation log, Garmin days, notices and incidents joined by date
    ("episodes", r"\b(letzte woche|vorletzte woche|neulich|kürzlich|letztens|weißt du noch|damals|vor \w+ (tagen|wochen)|"
                 r"als ich .{0,40}\b(war|hatte|lag)\b|worüber haben wir|was (habe|hab) ich dich .{0,30}gefragt|"
                 r"wie war .{0,30}(schlaf|verbrauch|stress|puls|nacht|tag) .{0,30}\b(als|am|letzte|vor)\b)"),
    ("paperless", r"\b(paperless|archiv|unterlagen|rechnung|vertrag|versicherung|police|kündigung|bescheid|steuer|"
                  r"gescannt|was zahle ich für|wann läuft .{0,30}(vertrag|versicherung|abo)|vertragsnummer|kundennummer)"),
    ("unifi", r"\b(unifi|wer ist .{0,20}(im|in meinem) (wlan|netz)|welche geräte .{0,20}(im|am) (wlan|netz)|access ?point|"
              r"wlan[- ]?clients?|empfang .{0,20}(wlan|gerät))"),
    ("media", r"\b(jellyfin|plex|mediathek|serie|film|folge|staffel|weiter ?(schauen|gucken|sehen)|zuletzt (geschaut|gesehen|geguckt)|"
              r"bibliothek|was gibt es neues (zum|an) (schauen|filmen|serien))"),
]
# A short yes/no while a proposal is open: bring the proposal tools along.
PROPOSAL_REPLY = re.compile(r"^\W*(ja|jo|klar|gerne?|ok(ay)?|mach( das)?|einverstanden|passt|nein|nee|lieber nicht|"
                            r"nicht nötig|später)\b", re.I)
SMART_HINTS = re.compile(
    r"\b(erklär|warum|wieso|analys|vergleich|plan|schreib|formulier|zusammenfass|recherch|überleg|hilf mir|"
    r"code|programm|berechne|strategie|optimier|bewert|was meinst du|ausführlich|genau)", re.I)


def _his_words(n):
    """His own words replaced by the ones the rules know ("Mucke" → "Musik"), see learning.apply_words."""
    try:
        import learning
        return learning.apply_words(n)
    except Exception:  # noqa: BLE001 — better his words as said than no answer
        return n


def llm_route(message, ha_full=False):
    n = _his_words(_norm(message))
    groups = ["memory"]                     # remembering works in every turn
    for name, pat in GROUP_RULES:
        if re.search(pat, n):
            groups.append(name)
    if ha_full:
        groups.append("ha_full")
    groups = list(dict.fromkeys(groups))       # one group can match several patterns
    if "proposals" not in groups and PROPOSAL_REPLY.search(n):
        import proposals
        if proposals.pending():
            groups.append("proposals")
    smart = (bool(SMART_HINTS.search(message)) or len(message) > 220
             or any(g in groups for g in ("web", "pc", "ha_full")) or len(groups) > 3)
    return {"kind": "llm", "groups": groups, "model": MODEL_SMART if smart else MODEL_SIMPLE,
            "reason": "smart" if smart else "simple"}


# ── local handlers ───────────────────────────────────────────
def _dash(key, ttl, fn):
    """Dashboard data: the HUD keeps this cache warm; if it is still empty, fetch now."""
    import dashboard
    val = dashboard._cached(key, ttl, fn)
    return val if val is not None else fn()


def _time(n):
    if not _has(n, "wie spät", "uhrzeit", "wieviel uhr", "wie viel uhr", "welche zeit"):
        return None
    now = dt.datetime.now()
    return _say(f"Es ist {now.hour} Uhr {now.minute:02d}, {_sir()}.", f"{now:%H:%M} Uhr, {_sir()}.")


def _date(n):
    if not (_has(n, "welcher tag", "welches datum", "der wievielte", "welchen tag", "datum") and not _has(n, "termin")):
        return None
    d = dt.date.today()
    return f"Heute ist {WEEKDAYS[d.weekday()]}, der {d.day}. {MONTHS[d.month - 1]}, {_sir()}."


_WX = {}


def _forecast():
    if _WX.get("at", 0) > time.time() - 900:
        return _WX["d"]
    import briefing
    d = briefing._get("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&timezone=%s"
                      "&forecast_days=3&current=temperature_2m,weather_code"
                      "&daily=weather_code,temperature_2m_max,temperature_2m_min,"
                      "precipitation_probability_max,wind_speed_10m_max,sunrise,sunset"
                      % (briefing.LAT, briefing.LON, briefing.TZ_Q))
    _WX.update(at=time.time(), d=d)
    return d


def _sun(n):
    rise = _has(n, "sonnenaufgang", "sonne auf", "wird es hell", "hell wird")
    sets = _has(n, "sonnenuntergang", "sonne unter", "wird es dunkel", "dunkel wird")
    both = _has(n, "sonnenzeiten", r"wie lange (ist|bleibt) es .{0,25}\bhell", "tageslicht")
    if not (rise or sets or both) or _has(n, "woche", "wochenende", "nächste") or _has(n, "golf"):
        return None
    try:
        day = _forecast()["daily"]
    except Exception:  # noqa: BLE001
        return None
    i = 2 if _has(n, "übermorgen") else 1 if _has(n, "morgen") and not _has(n, "heute morgen") else 0
    up, down = day["sunrise"][i][-5:], day["sunset"][i][-5:]
    when = ("heute", "morgen", "übermorgen")[i]
    if both or (rise and sets):
        a, b = (dt.datetime.fromisoformat(day[k][i]) for k in ("sunrise", "sunset"))
        h, m = divmod(round((b - a).total_seconds() / 60), 60)
        return f"Die Sonne geht {when} um {up} auf und um {down} unter, {h} Stunden {m} Minuten Tageslicht, {_sir()}."
    if rise:
        return _say(f"Sonnenaufgang {when} um {up} Uhr, {_sir()}.", f"Die Sonne geht {when} um {up} auf, {_sir()}.")
    return _say(f"Sonnenuntergang {when} um {down} Uhr, {_sir()}.", f"Die Sonne geht {when} um {down} unter, {_sir()}.")


def _room_temp(n):
    """"Wie warm ist es im Wohnzimmer?" got the weather outside (found 25.11.2026): with a room (or "drinnen",
    "hier") the thermostats of that room answer — the room's temperature and what the heating is set to."""
    if not _has(n, "wie warm", "wie kalt", "temperatur", "wie viel grad", "wieviel grad"):
        return None
    if _has(n, "draußen", "außen", "wetter", "morgen", "regen", "stell", "mach", "auf \\d"):
        return None
    import jarvis_profile
    groups = jarvis_profile._load_home().get("climate_groups") or {}
    room = next((r for r in groups if re.search(r"\b" + re.escape(r.lower()) + r"\b", n)), None)
    if not room and _has(n, "drinnen", "hier", "zimmer", "wohnung", "bei mir"):
        import whereabouts
        here = whereabouts.room() or ""
        room = next((r for r in groups if r.lower() == here.lower()), None)
    if not room:
        return None
    import jarvis_mcp
    temps, targets, heating = [], [], False
    for eid in groups[room]:
        try:
            s = jarvis_mcp._ha(f"/api/states/{eid}") or {}
        except Exception:  # noqa: BLE001
            continue
        a = s.get("attributes") or {}
        if a.get("current_temperature") is not None:
            temps.append(float(a["current_temperature"]))
        if a.get("temperature") is not None and s.get("state") not in ("off", "unavailable"):
            targets.append(float(a["temperature"]))
        heating = heating or a.get("hvac_action") == "heating"
    if not temps:
        return None

    def de(x):
        return f"{x:.1f}".replace(".", ",").replace(",0", "")
    article = "in der" if room.lower().endswith("e") else "im"
    text = f"{article.capitalize()} {room} sind es {de(sum(temps) / len(temps))} Grad"
    if targets:
        text += f", die Heizung steht auf {de(max(targets))}" + (" und heizt gerade" if heating else "")
    else:
        text += ", die Heizung ist aus"
    return text + ", Sir."


def _weather(n):
    # Golf only as a weather question ("Kann ich morgen golfen?"); "Ich habe morgen eine Trainerstunde
    # zum Golfen, was empfiehlst du?" or a question about new clubs is a conversation for the LLM.
    golf = _has(n, "golf") and len(n.split()) <= 14 and not _has(n, "trainer", "stunde", "schläger", "empf",
                                                                   "hältst", "tipp", "technik", "schwung", "handicap")
    if not (_has(n, "wetter", "regnet", "regen", "temperatur draußen", "wie warm", "wie kalt", "sonne scheint")
            or (golf and (_has(n, "kann ich", "taugt", "wetter", "golfwetter", "lohnt", "passt")
                          or (_has(n, "geht", "spielen") and len(n.split()) <= 7)
                          or (_has(n, "heute", "morgen") and len(n.split()) <= 4)))):
        return None
    if _has(n, "woche", "wochenende", "übermorgen", "nächste"):
        return None                              # longer outlook: let the LLM do it
    import briefing
    import dashboard
    try:
        d = _forecast()
    except Exception:  # noqa: BLE001
        return None
    i = 1 if _has(n, "morgen") and not _has(n, "heute morgen") else 0
    day = d["daily"]
    sky = briefing.WEATHER_CODES.get(day["weather_code"][i], "wechselhaft")
    tmax, tmin = round(day["temperature_2m_max"][i]), round(day["temperature_2m_min"][i])
    rain, wind = day["precipitation_probability_max"][i] or 0, round(day["wind_speed_10m_max"][i] or 0)
    when = "Morgen" if i else "Heute"
    now = ""
    if i == 0 and d.get("current", {}).get("temperature_2m") is not None:
        now = f" Gerade sind es {round(d['current']['temperature_2m'])} Grad."
    text = (f"{when} {sky}, {tmin} bis {tmax} Grad, Regenrisiko {rain} Prozent, Wind bis {wind} km/h.{now}")
    if golf:
        try:
            w = _dash("weather", 1800, dashboard._weather)
            verdict = {"ja": "passt es", "mit Jacke": "geht es, aber mit Jacke", "nein": "lieber nicht"}
            v = verdict.get(w.get("golf"), "schwer zu sagen")
            gday = w.get("golf_day", "heute")
            if gday == "heute":
                text += f" Golf heute: {v}, {_sir()}."
            elif i == 0:
                text += f" Für eine Runde heute reicht das Tageslicht nicht mehr. {gday.capitalize()} {v}, {_sir()}."
            else:
                text += f" Golf {gday}: {v}, {_sir()}."
        except Exception:  # noqa: BLE001
            pass
    elif rain >= 60:
        text += f" Schirm empfohlen, {_sir()}."
    return text.replace(" ,", ",").replace(", .", ".")


def _solar(n):
    if not (_has(n, "solar", "photovoltaik", "pv\\b", "balkonkraftwerk", "akku", "speicher", "batterie")
            # thresholds and "when" are questions about the setup, not the current reading
            and not _has(n, "warum", "erklär", "verlauf", "gestern", "woche", "monat", "automati", "wann", "ab wie",
                         "schutz", "grenze", "schwelle", "aufhör", "einstell", "falsch", "doppel")):
        return None
    import dashboard
    try:
        h = _dash("house", 30, dashboard._house)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(h, dict) or h.get("error"):
        return None
    parts = [f"Die Solaranlage liefert gerade {h.get('solar_w', 0)} Watt"]
    if h.get("soc") is not None:
        parts.append(f"der Akku steht bei {round(h['soc'])} Prozent")
    if h.get("gen_kwh") is not None:
        parts.append(f"heute erzeugt: {str(h['gen_kwh']).replace('.', ',')} Kilowattstunden")
    return ", ".join(parts) + f", {_sir()}."


# Updates are a question for Claude with the update tools, never the quick status line
# ("Mach ein Update vom NAS" used to get "Das NAS: alles in Ordnung …").
_UPDATE_WORDS = ("update", "upgrade", "aktualis", "neuesten stand", "version", "firmware", "dsm", "software",
                 "installier", "pakete?\\b", "apps?\\b")


def _nas(n):
    if not (_has(n, "nas\\b", "synology") and not _has(n, "datei", "ordner", "freigabe", "backup", "warum", *_UPDATE_WORDS)):
        return None
    import dashboard
    try:
        s = _dash("nas", 300, dashboard._nas)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(s, dict) or s.get("error"):
        return None
    if s.get("asleep"):
        return f"Das NAS schläft gerade, um Strom zu sparen. Für die Sicherungen weckt der Pi es nachts auf, {_sir()}."
    ok = "alles in Ordnung" if s.get("ok") else "mindestens eine Platte oder ein Volume meldet ein Problem"
    used = f"{s.get('used_pct')} Prozent belegt ({str(s.get('used_tb')).replace('.', ',')} von " \
           f"{str(s.get('total_tb')).replace('.', ',')} Terabyte)" if s.get("used_pct") is not None else ""
    temp = f", {round(s['temp'])} Grad" if s.get("temp") is not None else ""
    return f"Das NAS: {ok}{temp}, {used}, {_sir()}.".replace(", ,", ",")


def _pi(n):
    if not (_has(n, "pi\\b", "raspi", "raspberry") and _has(n, "status", "wie geht", "läuft", "alles ok", "temperatur",
                                                             "zustand", "fit", "gesund")
            and not _has(n, *_UPDATE_WORDS)):
        return None
    import dashboard
    try:
        s = _dash("pi", 120, dashboard._pi)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(s, dict) or s.get("error"):
        return None
    cont = f", {s.get('up')} von {s.get('containers')} Containern laufen" if s.get("containers") else ""
    de = {"week": ("Woche", "Wochen"), "day": ("Tag", "Tagen"), "hour": ("Stunde", "Stunden")}
    parts = [f"{num} {de[unit][0] if num == '1' else de[unit][1]}"
             for num, unit in re.findall(r"(\d+) (week|day|hour)", s.get("uptime") or "")[:2]]
    since = " und ".join(parts) or "einer Weile"
    disk = f", Speicher zu {round(s['disk'])} Prozent voll" if s.get("disk") is not None else ""
    return f"Der Pi läuft seit {since}, {round(s.get('temp') or 0)} Grad{disk}{cont}, {_sir()}."


MUSIC = [
    (r"\b(pause|pausier|stopp|stop|anhalten|halt die musik|musik aus)", "pause", "Pausiert"),
    (r"\b(weiter ?spielen|fortsetzen|play|musik( \w+){0,3} (wieder|weiter) an)\b", "play", "Läuft"),
    (r"\b(nächste[nrs]?|skip|überspring)", "next", "Nächster Titel"),
    (r"\b(vorherige[nrs]?|zurück|letzte[nrs]? (lied|song|titel))", "previous", "Vorheriger Titel"),
    (r"\b(lauter)", "volume_up", "Lauter"),
    (r"\b(leiser)", "volume_down", "Leiser"),
]


# "Musik an", "mach die Musik im Wohnzimmer an", "Musik einschalten", "spiel mal Musik", "leg Musik auf"
_MUSIC_ON = re.compile(
    r"\bmusik(?: \w+){0,5} (?:an|ein|anmachen|anschalten|einschalten|starten|spielen|abspielen)\b"
    r"|\b(?:spiel\w*|start\w*|mach\w*|leg\w*)(?: (?:mal|bitte|doch|jetzt|uns|mir|die|etwas|ein|bisschen|was"
    r"|irgendwas|wieder|einfach))* musik(?: (?:an|ab|auf|ein|bitte|jetzt|im|in der|ins|aufm|auf dem|auf der) ?[\wäöüß]*)* $")


class _Quiet(str):
    """A reply that is shown and logged but not spoken: "Die Musik läuft jetzt im Wohnzimmer" is
    what he hears anyway (17.11.2026: "Ich höre die Musik, das muss sie mir nicht nochmal sagen").
    Failures stay plain strings, so they are still said."""


def _quiet_if_done(text, *ok_starts):
    return _Quiet(text) if text and text.startswith(ok_starts) else text


def music_heard(tool, text):
    """True when Claude's `music` tool call did something he hears anyway, so the answer around it is shown,
    not spoken — the same rule as _Quiet on the local route. "Musikant." went to Claude, it started the liked
    songs and said "Ihre Lieblingssongs laufen jetzt im Wohnzimmer, Sir." (27.11.2026: "Ich höre ja, dass die
    Musik läuft"). A stand-in speaker („Wohnzimmer“ ist nicht erreichbar …), a miss or a question stays spoken."""
    name = str(tool or "")
    if not (name == "music" or name.endswith("__music")):
        return False
    text = " ".join(str(text or "").split())
    if not text or text.startswith("„") or text.endswith("?"):
        return False
    if text.startswith(("Erledigt", "Pausiert", "Gestoppt")):
        return True
    return bool(re.search(r"\b(läuft|laufen)\b", text)) and not re.search(r"\bnicht\b", text)


def _music_target(n):
    """The room the music should go to, when a speaker room is named: "Musik vom Schlafzimmer ins Wohnzimmer",
    "mach die Musik aufm Schlafzimmer im Wohnzimmer an". The room after "vom / aus dem / aufm / auf dem" is
    where it plays now, so the other one is the target; with one room named, that is the target.
    Said as a situation, "es läuft im Schlafzimmer Musik und ich sitze im Wohnzimmer": the room where it
    "läuft" is the source, the room the user is in ("ich sitze / bin / hier im …") the target."""
    import speakers
    try:
        rooms = speakers.rooms()
    except Exception:  # noqa: BLE001
        return None
    found = sorted((m.start(), r) for r in rooms for m in re.finditer(r"\b" + re.escape(r.lower()) + r"\b", n))
    if not found:
        return None
    mine = [r for pos, r in found
            if re.search(r"\b(ich|bin|sitze?|steh\w*|lieg\w*|hier)\b[^.,]{0,20}\b(im|in der|ins) $", n[:pos])]
    if mine:
        return mine[0]
    targets = [r for pos, r in found
               if not re.search(r"\b(vom|von|aus|aufm|auf dem|auf der|von dem|von der|aus dem|aus der"
                                r"|(läuft|spielt|lief|kommt)( \w+)? (im|in der|aufm|auf dem|auf der)) $", n[:pos])]
    return targets[0] if targets else found[-1][1]


def _liked(n):
    """'Spiel meine Lieblingssongs im Wohnzimmer': the whole liked list. Before 16.11.2026 the room word made it
    a transfer of whatever played — a Sonos stream as one single track, over after the first song."""
    # Whisper hears "Lieblingssons", "Lieblingsongs", "Lieblings-Songs" (19.11.2026: missed, so Claude sent an
    # Alexa command to the Echo instead of the soundbar)
    if not re.search(r"\b(liebling[ -]?s?[ -]?(songs?|sons?|sounds?|lieder|titel|musik|playlist)"
                     r"|gespeicherten? (songs|lieder|titel)"
                     r"|meine playlist(?! \w+ (von|mit)\b))", n):
        return None
    if _has(n, "warum", "wieso", "weshalb", "welche", "was\\b", "wie viele", "hinzu", "füg", "speicher", "lösch",
            "entfern", "merk"):
        return None                               # a question about the list, or changing it: Claude
    if not re.search(r"\b(spiel\w*|spiegl\w*|abspiel\w*|hör\w*|start\w*|leg\w*|mach\w*|an|ab|auf)\b", n) \
            and not (_music_target(n) and len(n.split()) <= 4):
        return None                               # "Wohnzimmer, Lieblingssongs." is a wish too (22.11.2026)
    import jarvis_mcp
    try:
        text = jarvis_mcp._music({"action": "liked", "room": _music_target(n) or ""})
    except Exception:  # noqa: BLE001
        return None
    return _quiet_if_done(text, "Ihre Lieblingssongs laufen")


_ARTIST = re.compile(
    r"^ (?:(?:bitte|jarvis|hey|okay|ok|kannst du|könntest du)\s)*"
    # the verb may be missing: "Musik von Zerbauer." went to a cold Claude for 16 s (26.11.2026)
    r"(?:(?:spiel\w*|leg\w*|mach\w*|hör\w*|start\w*)(?:\s(?:mal|bitte|mir|uns|doch|jetzt))*\s)?"
    r"(?:(?:alle|ein paar|paar|die|ein|einen|eine|irgendwas|irgendwelche|was|etwas|mehr)\s)*"
    r"(?:songs?|lieder|musik|titel|tracks?|sachen|hits|zeug)\s(?:von|vom künstler|von der band|der band)"
    r"\s(?P<artist>.+?)"
    r"(?:\s(?:im|in der|ins|auf der|auf dem|aufm)\s(?P<room>[\wäöüß]+))?"
    r"(?:\s(?:an|ab|bitte|auf spotify|über spotify|spielen|abspielen|anmachen|auflegen|hören|laufen lassen))* $")


# "Musik von vorhin", "Lieder von Spotify", "Songs von meinem Handy" name no artist: Spotify would search for the word
_NOT_ARTIST = {"dem", "der", "meinem", "meiner", "hier", "vorhin", "eben", "gestern", "heute", "früher", "letzter",
               "letztem", "letzten", "neulich", "spotify", "youtube", "handy", "pc", "mir", "uns", "ihm", "ihr"}


def _artist(n):
    """"Spiel alle Songs von Linkin Park im Wohnzimmer": the artist on the room's speaker. Before 19.11.2026
    Jarvis only opened Spotify's search and told him to start it himself."""
    m = _ARTIST.match(n)
    if not m or _has(n, "warum", "wieso", "weshalb", "welche", "wie viele"):
        return None
    import speakers
    try:
        rooms = {r.lower(): r for r in speakers.rooms()}
    except Exception:  # noqa: BLE001
        rooms = {}
    artist, room = m.group("artist").strip(), (m.group("room") or "").strip()
    if artist in rooms or artist.split()[0] in _NOT_ARTIST:
        return None                               # "Musik von Schlafzimmer ins …", "Lieder von der Liste": Claude
    if room and room not in rooms:
        return None                               # "im Auto", "in der Küche" without a speaker: Claude decides
    import jarvis_mcp
    try:
        text = jarvis_mcp._music({"action": "artist", "query": artist, "room": rooms.get(room, "")})
    except Exception:  # noqa: BLE001
        return None
    # what he hears needs no announcement; a stand-in speaker ("„Wohnzimmer“ ist … nicht erreichbar") or a miss is said
    return _Quiet(text) if text and " läuft jetzt" in text and not text.startswith("„") else text


_MUSIC_STOP = re.compile(r"\b(pausier\w*|pause|stopp\w*|stop|anhalten|ausmachen|ausschalten|abschalten)\b"
                         r"|\baus\b(?!\s+(dem|der|den|vom)\b)")


def _music(n):
    if not _has(n, "musik", "spotify", "song", "lied", "titel", "track") and not re.search(
            r"\b(lauter|leiser)\b", n) or _has(n, "jarvis.*(lauter|leiser)", "stimme", "sprich"):
        return None
    if _has(n, "such", "spiel .* von", "spiele .* von", "playlist", "album"):
        return None                               # searching needs the LLM to pick the query
    # "Warum war die Musik gerade im Schlafzimmer? Guck mal nach." moved the music into the bedroom
    # (16.11.2026): a question about the music is for Claude and never moves or switches it.
    # "Kannst du die Musik leiser machen?" is still a request.
    if _has(n, "warum", "wieso", "weshalb") or (QUESTION.search(n) and not _has(n, "(kannst|könntest|würdest) du")):
        return None
    # "… du kannst die Musik gerade nicht ausmachen, wenn ich dir sage …" was taken as "Musik aus" (25.11.2026):
    # a sentence about the music with "nicht" in it is a complaint or a wish for Claude, no command
    if re.search(r"\bnichts?\b", n) and len(n.split()) > 5:
        return None
    # "Wohnzimmer, lauter" moved the music into the living room instead of turning it up (17.11.2026):
    # with lauter/leiser the room only says where it plays, it is no move.
    target = None if re.search(r"\b(lauter|leiser)\b", n) else _music_target(n)
    if target and _MUSIC_STOP.search(n) and not re.search(r"\b(ins|in die|in den|nach|zum|zur|rüber)\b", n):
        # "Schlafzimmer, Musik aus" / "Mach die Musik im Schlafzimmer aus" moved the music INTO the bedroom
        # (found 25.11.2026): with a stop word the room only says where it plays — it is a pause
        import jarvis_mcp
        try:
            result = jarvis_mcp._music({"action": "pause", "room": target})
        except Exception:  # noqa: BLE001
            return None
        return _Quiet("Pausiert.") if str(result).startswith("Erledigt") else result
    moving = target and re.search(r"\b(vom|von|aus|aufm|auf dem|auf der|ins)\b", n)  # "… aufm Schlafzimmer im Wohnzimmer an"
    if _MUSIC_ON.search(n) and not moving and not re.search(r"\b(lauter|leiser|aus|pause|stopp?|wieder|weiter)\b", n):
        # "Musik an" starts the liked songs (23.11.2026: only "Lieblingssongs an" did, "Musik an" pressed play
        # on whatever Spotify had last); what already plays keeps playing or moves to the named room
        import jarvis_mcp
        try:
            text = jarvis_mcp._music({"action": "on", "room": target or ""})
        except Exception:  # noqa: BLE001
            return None
        return _quiet_if_done(text, "Ihre Lieblingssongs laufen", "Die Musik läuft jetzt", "Die Musik läuft schon")
    if target:
        import jarvis_mcp
        try:
            text = jarvis_mcp._music({"action": "transfer", "room": target})
        except Exception:  # noqa: BLE001
            return None
        return _quiet_if_done(text, "Die Musik läuft jetzt", "Die Musik läuft schon")
    for pat, action, text in MUSIC:
        if re.search(pat, n):
            import jarvis_mcp
            try:
                result = jarvis_mcp._music({"action": action})
            except Exception:  # noqa: BLE001
                return None
            return _quiet_if_done(f"{text}.", f"{text}.") if str(result).startswith("Erledigt") else result
    return None


# Devices: friendly names from Home Assistant. Config switches (child lock,
# status LEDs of sockets, auto-update, FRITZ!Box internet access) are never
# targets; sockets that keep things alive are never switched off without
# Claude (and his confirmation rules). A *light* called "LED Wohnzimmer" is a
# real lamp, though — only switches named "... LED" are indicator lights.
_DEV = {"at": 0.0, "list": []}
_CONFIG_WORDS = re.compile(r"kindersicherung|automatisch|display|update|abschaltung|shuffle|wiederholen|"
                           r"nicht stören|stummschalt|internetzugang|internet access|autoplay|überblenden|loudness|"
                           r"gruppierung", re.I)    # the last four: Sonos settings HA shows as switches
_INDICATOR_LED = re.compile(r"\bled\b", re.I)
PROTECTED_OFF = re.compile(r"router|\bpc\b|raspi|\bpi\b|kühlschrank|smart hub|nas|fritz|wi-?fi|wlan|noah", re.I)   # noah: solar inverter socket (02.12.2026)
_DOMAIN_WORDS = {"licht": "light", "lampe": "light", "lampen": "light", "led": "light", "steckdose": "switch",
                 "ventilator": "fan", "szene": "scene"}
_FILLER = {"der", "die", "das", "den", "dem", "im", "in", "am", "an", "aus", "ein", "bitte", "mal", "mach", "mache",
           "schalte", "schalt", "jarvis", "und", "auf", "zu", "von", "sir", "kannst", "du", "die", "alle", "einschalten",
           "ausschalten", "anmachen", "ausmachen", "prozent", "%", "licht", "lampe", "steckdose", "lichter", "lampen"}


def _aliases():
    """Extra words per entity from config/home.json → "device_aliases": the lamp HA calls "LED" is also
    "Wohnzimmer", "Licht" or "Steckdose" to the user. Read with every device refresh, no restart needed."""
    import jarvis_profile
    return jarvis_profile._load_home().get("device_aliases") or {}


_SATELLITE = re.compile(r"home_assistant_voice|respeaker|esp32_s3_box|_led_ring|_screen$|x1c_", re.I)


def _devices():
    if _DEV["at"] > time.time() - 300:
        return _DEV["list"]
    import briefing
    aliases = _aliases()
    import jarvis_mcp
    meters = jarvis_mcp.metering_only()            # sockets that only measure: never a target ("Luftreiniger aus")
    out, dead = [], []
    for s in briefing._ha_states():
        eid = s["entity_id"]
        dom = eid.split(".")[0]
        if eid in meters:
            continue
        name = (s.get("attributes", {}).get("friendly_name") or eid).strip()
        if dom not in ("light", "switch", "fan", "scene") or _CONFIG_WORDS.search(name):
            continue
        if dom == "switch" and (_INDICATOR_LED.search(name) or eid.endswith("_led")):
            continue                               # the status LED of a socket, not a lamp
        if _SATELLITE.search(eid):
            continue                               # a satellite's LED ring or screen is no room light ("Licht heller")
        base = set(_norm(name).split())
        alias = set(_norm(" ".join(aliases.get(eid) or [])).split())
        d = {"eid": eid, "dom": dom, "name": name, "base": base, "words": base | alias, "alias": alias}
        # a dead lamp must not tie with the live one — but it is kept aside, see _dead_target
        (dead if s.get("state") == "unavailable" else out).append(d)
    _DEV.update(at=time.time(), list=out, dead=dead, dead_of=id(out))
    return out


def _dead_target(n, hint, prefer, alive_best):
    """The device n means when that one is offline right now, else None. "TV Schlafzimmer an" with the
    bedroom plug unavailable switched on the living-room "TV" — the only live device with "tv" in its
    name (25.11.2026, 23:27). Matched against all devices, dead ones included: if what wins is dead
    (or the dead one is the room's and the live winner is not), the command is about the dead one."""
    dead = (_DEV.get("dead") or []) if _DEV.get("dead_of") == id(_DEV["list"]) else []
    if not dead:
        return None
    full = _match_devices(n, hint, _DEV["list"] + dead, prefer)
    gone = [d for d in full if d in dead]
    if not gone or len(gone) > 4:
        return None
    alive = [d for d in full if d not in dead]
    if alive and alive == alive_best:
        return None                                # a live device wins as clearly as before: switch it
    return gone


QUESTION = re.compile(r"^\s*(ist|sind|läuft|laufen|brennt|brennen|hat|haben|wie|was|welche\w*|warum|wieso|"
                      r"steht|stehen|status|zustand|gibt es|weißt du)\b")


def _match_devices(n, hint=None, devs=None, prefer=None):
    """The devices meant by n. `prefer` (entity ids of the room the user is in) breaks a tie before
    the exact-name rule does: "TV an" in the bedroom is the bedroom TV, not the living-room one."""
    said = set(n.split())
    words = {w for w in said if w not in _FILLER and len(w) > 1}
    devs = _devices() if devs is None else devs
    if not any(d["words"] & words for d in devs):
        words = said                               # only generic words ("Licht aus"): an alias may claim them
        devs = [d for d in devs if d["alias"] & said]
    best, score = [], 0
    for d in devs:
        if hint and d["dom"] != hint and not (hint == "switch" and d["dom"] == "fan") \
                and not d["alias"] & said & _DOMAIN_WORDS.keys():
            continue                               # "Steckdose" for a lamp the user calls a socket is fine
        sc = len(d["words"] & words)
        if not sc:
            continue
        if sc > score:
            best, score = [d], sc
        elif sc == score:
            best.append(d)
    if len(best) > 1 and prefer:
        here = [d for d in best if d["eid"] in prefer]
        if len(here) > 1:                          # "TV Schlafzimmer" is the TV here, "Schlafzimmer TV-Autoplay" not
            plain = [d for d in here if {w for w in d["base"] if not _ROOM_WORD.fullmatch(w)} <= words]
            here = plain or here
        if here:
            best = here
    if len(best) > 1:
        exact = [d for d in best if d["base"] <= words]   # "TV" beats "TV Schlafzimmer" for "schalt das TV an"
        if len(exact) == 1:
            best = exact
    return best


# "Seit wann ist das Licht an?", "Wie lange läuft der Ventilator schon?" — the time comes from ha_since.
_SINCE = re.compile(r"\b(seit wann|seit wie viel\w*|wie lange?|wann (ist|sind|wurde|wurden|ging|gingen|hat|haben))\b")
_SINCE_END = re.compile(r"\b(an|aus|ein|eingeschaltet|ausgeschaltet|angeschaltet|angemacht|ausgemacht|angegangen|"
                        r"ausgegangen|aktiv|läuft|laufen)\s*$")


def _home_state(n):
    """'Ist der Luftreiniger an?' — answered from Home Assistant, nothing is switched.
    'Seit wann ist das Licht an?' adds when that state began (17.11.2026: he only heard "LED ist an")."""
    since = bool(_SINCE.search(n))
    if since:
        if not _SINCE_END.search(n.strip()):
            return None
    elif not (QUESTION.search(n) and re.search(r"\b(an|aus|ein|eingeschaltet|ausgeschaltet|läuft|laufen)\s*$", n.strip())):
        return None
    if _has(n, "warum", "wieso", "weshalb", "musik\\b", "spotify\\b"):
        return None                                # a why or a music question, not a switch state: Claude
    hint = next((d for w, d in _DOMAIN_WORDS.items() if re.search(r"\b" + w, n)), None)
    try:
        best = _match_devices(n, hint)
        if hint == "light" and (not best or _generic(n, _devices())):
            best = _lights_here(n, _devices()) or best   # "das Licht" = the lamp of the room he is in
        if not best or len(best) > 3:
            return None
        import briefing
        states = {s["entity_id"]: s for s in briefing._ha_states()}
    except Exception:  # noqa: BLE001
        return None
    word = {"on": "an", "off": "aus", "playing": "an", "idle": "aus"}
    parts = []
    for d in best:
        s = states.get(d["eid"]) or {}
        state = s.get("state")
        told = ""
        if since and state:
            try:
                import ha_since
                told = ha_since.phrase(d["eid"], state, s.get("last_changed"))
            except Exception:  # noqa: BLE001 — the state alone is still an answer
                told = ""
        parts.append(f"{d['name']} ist {told or word.get(state, state or 'unbekannt')}")
    if since and len(parts) == 1 and "seit" not in parts[0] and "gerade eben" not in parts[0]:
        parts[0] += ", seit wann sehe ich gerade nicht"
    return " und ".join(parts) + f", {_sir()}."


# ── the room a command without a room belongs to (room_scope.py) ──
# "Licht an", "wärmer", "TV an" name no room: they mean the room the presence sensors see the user in.
# A room word in the sentence always wins. When the sensors disagree (walking, a radar ghost) and the
# answer would change what is switched, Jarvis asks "Wohnzimmer oder Schlafzimmer?" and the reply runs
# the command for that room.
ROOM_ASK_S = 60
_ROOMQ = {"n": "", "rooms": [], "handler": None, "at": 0.0}


def _names_room(n):
    import room_scope
    names = [r.lower() for r in room_scope.rooms()]
    return bool(re.search(r"\b(" + _ROOM_WORD.pattern + r")\b", n)) or any(
        re.search(r"\b" + re.escape(r) + r"\b", n) for r in names)


def _scope(n, room=None):
    """None when the room plays no part (feature off, a room named, HA unreachable); else the
    room_scope.current() dict, with `room` forced when the user just answered the room question."""
    try:
        import room_scope
        if not room_scope.enabled():
            return None
        if room:
            return {"room": room, "sure": True, "candidates": [room], "status": "ok"}
        if _names_room(n):
            return None
        cur = room_scope.current()
    except Exception:  # noqa: BLE001 — never a reason to fail a command
        return None
    return cur if cur["status"] == "ok" and cur["candidates"] else None


def _ask_room(n, rooms, handler):
    _ROOMQ.update(n=n, rooms=list(rooms), handler=handler, at=time.time())
    return f"{', '.join(rooms[:-1])} oder {rooms[-1]}, {_sir()}?".replace(", ?", "?")


def _room_answer(n):
    """The reply to "Wohnzimmer oder Schlafzimmer?": a room name, maybe with "im"/"in der"."""
    if time.time() - _ROOMQ["at"] > ROOM_ASK_S or not _ROOMQ["rooms"]:
        return None
    s = re.sub(r"\b(bitte|jarvis|sir|im|in der|in|ich bin|bin im|hier|das|die|der)\b", " ", n)
    s = " ".join(s.split())
    picked = [r for r in _ROOMQ["rooms"] if r.lower() == s or (s and s in r.lower().split())]
    if len(picked) != 1:
        if re.fullmatch(r"(nein|nichts|egal|vergiss es|abbrechen|lass)( es)?", s):
            _ROOMQ.update(n="", rooms=[], handler=None, at=0.0)
            return f"Gut, dann nicht, {_sir()}."
        return None
    asked, handler = _ROOMQ["n"], _ROOMQ["handler"]
    _ROOMQ.update(n="", rooms=[], handler=None, at=0.0)
    return handler(asked, room=picked[0])


CLIMATE_STEP = float(os.environ.get("JARVIS_CLIMATE_STEP", "1"))
CLIMATE_DEFAULT = float(os.environ.get("JARVIS_CLIMATE_DEFAULT", "20"))
_RELATIVE = re.compile(r"\s*(?:(?:mach|machs|mach es|es|bitte|etwas|ein bisschen|ein wenig|noch|die|heizung|"
                       r"die heizung|stell|stelle|dreh|drehe)\s+)*(wärmer|kälter|kühler)"
                       r"(?:\s+(?:bitte|machen|stellen|drehen))*(?:\s+(?:im|in der)\s+[a-zäöüß ]+?)?\s*")


def _climate_rooms(groups, n, room=None):
    """[(name, entities)] — the room named in n, or the one the user is in (room_scope)."""
    rooms = []
    for name, entities in groups.items():
        if not isinstance(entities, list):
            continue
        alias = _norm(str(name)).strip()
        pattern = r"(?<!\w)" + re.escape(alias) + r"(?:heizung|thermostat(?:e)?)?(?!\w)"
        if (room and alias == _norm(room).strip()) or (not room and alias and re.search(pattern, n)):
            rooms.append((str(name), [str(eid) for eid in entities if str(eid).startswith("climate.")]))
    return rooms


def _climate_step(name, entities, warmer):
    """"wärmer" / "kälter": one CLIMATE_STEP from the current target. An off thermostat (or one at its
    5-7 degree frost guard) goes on at CLIMATE_DEFAULT for "wärmer"; "kälter" leaves it off."""
    import jarvis_mcp
    targets, off = [], True
    for eid in entities:
        st = jarvis_mcp._ha(f"/api/states/{eid}") or {}
        t = (st.get("attributes") or {}).get("temperature")
        if st.get("state") not in ("off", "unavailable") and isinstance(t, (int, float)) and t > 7:
            targets.append(float(t))
            off = False
    if off and not warmer:
        return f"Die Heizung {_in(name)} ist schon aus, {_sir()}."
    goal = CLIMATE_DEFAULT if off else max(targets) + (CLIMATE_STEP if warmer else -CLIMATE_STEP)
    goal = max(5.0, min(30.0, round(goal * 2) / 2))
    for eid in entities:
        if off:
            res = jarvis_mcp._home("home_control", {"entity_id": eid, "service": "set_hvac_mode",
                                                    "data": {"hvac_mode": "heat"}})
            if not res or not res.startswith("Erledigt"):
                return f"{name}: {res or 'Keine Rückmeldung von Home Assistant.'}"
        res = jarvis_mcp._home("home_control", {"entity_id": eid, "service": "set_temperature",
                                                "data": {"temperature": goal}})
        if not res or not res.startswith("Erledigt"):
            return f"{name}: {res or 'Keine Rückmeldung von Home Assistant.'}"
    return f"Heizung {_in(name)} {'an, ' if off else 'auf '}{goal:g} Grad, {_sir()}."


def _in(room):
    return ("in der " if room.lower().endswith("e") else "im ") + room


CLIMATE_NIGHT_FLAG = os.environ.get("JARVIS_CLIMATE_NIGHT_FLAG", "input_boolean.jarvis_heizung_nacht_an")
CLIMATE_NIGHT_ROOM = "Schlafzimmer"
_NIGHT_KEEP = re.compile(r"\b(an ?lassen|anbleiben|an bleiben|bleibt an|laufen lassen|durchlaufen|nicht aus\w*|"
                         r"lass\w*\b.*\ban)\b")
_NIGHT_NORMAL = re.compile(r"\b(aus|ausschalten|ausmachen|abschalten|normal|wie immer)\b")


def _climate_night(n):
    """"Heizung heute Nacht anlassen": the HA rule "Heizung folgt mir" switches the bedroom off when the
    user lies in bed and at 1 o'clock; this flag skips both for one night (HA drops it at 10 o'clock).
    Asked for on 08.12.2026 after Jarvis could only answer that he cannot set up a schedule."""
    if not re.search(r"\bnacht\w*|\bnachts\b", n) or not re.search(r"heiz\w*", n):
        return None
    keep = _NIGHT_KEEP.search(n)
    if not keep and not _NIGHT_NORMAL.search(n):
        return None
    import jarvis_mcp
    try:
        jarvis_mcp._ha(f"/api/services/input_boolean/turn_{'on' if keep else 'off'}",
                       {"entity_id": CLIMATE_NIGHT_FLAG})
    except Exception as e:  # noqa: BLE001
        return f"Home Assistant hat den Schalter nicht angenommen, {_sir()}: {e}"
    if not keep:
        return (f"Gut, {_sir()}, heute Nacht gilt wieder die normale Regel: "
                f"Das Schlafzimmer geht aus, sobald Sie im Bett liegen, spätestens um 1 Uhr.")
    try:
        import jarvis_profile
        entities = jarvis_profile._load_home().get("climate_groups", {}).get(CLIMATE_NIGHT_ROOM, [])
    except Exception:  # noqa: BLE001
        entities = []
    started = []
    for eid in entities:                           # off now: on, so there is something to keep
        if (jarvis_mcp._ha(f"/api/states/{eid}") or {}).get("state") == "off":
            res = jarvis_mcp._home("home_control", {"entity_id": eid, "service": "set_hvac_mode",
                                                    "data": {"hvac_mode": "heat"}})
            started.append(bool(res and res.startswith("Erledigt")))
    now = "Ich habe sie eingeschaltet, sie" if started and all(started) else "Sie"
    return (f"Gut, {_sir()}, die Heizung {_in(CLIMATE_NIGHT_ROOM)} bleibt heute Nacht an. {now} geht weder "
            f"im Bett noch um 1 Uhr aus. Ab 10 Uhr morgen gilt wieder die normale Regel.")


def _climate(n, room=None):
    """Handle clear room-thermostat commands locally so the read-only HA MCP is never used for them."""
    if QUESTION.search(n) or not re.search(r"heiz\w*|thermostat|temperatur|wärme|grad|kälter|kühler", n):
        return None
    night = _climate_night(n)
    if night:
        return night
    raw = _raw()
    temperature = re.search(r"\bauf\s+(\d{1,2}(?:[.,]\d)?)\b|(\d{1,2}(?:[.,]\d)?)\s*(?:°\s*C|grad)\b", raw, re.I)
    off = re.search(r"\b(aus|ausschalten|ausmachen|abschalten)\b", n)
    on = re.search(r"\b(an|einschalten|anmachen|anschalten)\b", n)
    relative = _RELATIVE.fullmatch(n)
    if sum((bool(off), bool(on), bool(temperature), bool(relative))) != 1:
        return None
    try:
        import jarvis_profile
        groups = jarvis_profile._load_home().get("climate_groups", {})
    except Exception:  # noqa: BLE001
        return None
    rooms = _climate_rooms(groups, n, room)
    if not rooms:
        scope = _scope(n)                          # no room named: the room the user is in
        if scope:
            known = {_norm(str(g)).strip() for g in groups}
            cands = [r for r in scope["candidates"] if _norm(r).strip() in known]
            if len(cands) > 1:
                return _ask_room(n, cands, _climate)
            if cands:
                rooms = _climate_rooms(groups, n, cands[0])
    if len(rooms) != 1 or not rooms[0][1]:
        return None
    name, entities = rooms[0]
    if relative:
        return _climate_step(name, entities, relative.group(1) == "wärmer")
    if temperature:
        raw_value = temperature.group(1) or temperature.group(2)
        data = {"temperature": float(raw_value.replace(",", "."))}
        service = "set_temperature"
    else:
        data = {"hvac_mode": "off" if off else "heat"}
        service = "set_hvac_mode"
    import jarvis_mcp
    results = []
    for eid in entities:
        result = jarvis_mcp._home("home_control", {"entity_id": eid, "service": service, "data": data})
        if not result or not result.startswith("Erledigt"):
            done = "; ".join(results)
            prefix = f"{done}. " if done else ""
            return f"{prefix}{name}: {result or 'Keine Rückmeldung von Home Assistant.'}"
        results.append(result)
    return " ".join(results)


def _home(n, room=None, force=None):
    """Switch what n names. `room` comes from the answer to "Wohnzimmer oder Schlafzimmer?",
    `force` (devices) from the "ja" to "Soll ich das im Wohnzimmer anmachen?"."""
    if QUESTION.search(n):
        return None                                # a question never switches anything
    on = re.search(r"\b(an|ein|einschalten|anmachen|anschalten|aktivier\w*)\s*$|\b(schalt\w* .* an|mach\w* .* an)\b", n.strip())
    off = re.search(r"\b(aus|ausschalten|ausmachen|abschalten|deaktivier\w*)\s*$|\b(schalt\w* .* aus|mach\w* .* aus)\b", n.strip())
    pct = re.search(r"\bauf (\d{1,3}) ?(%|prozent)", n)
    scene = re.search(r"\b(szene|stimmung)\s+(\w[\w ]*)", n)
    if not (on or off or pct or scene):
        return None
    if _has(n, "wenn", "automati", "jeden", "täglich", "um \\d", "timer", "später", "warum", "ob ",
            "in \\w+ (sekunden?|minuten?|stunden?)\\b"):
        return None                                # schedules/conditions: scheduler or LLM
    if _has(n, "musik\\b", "spotify\\b") and _music_target(n):
        return None                                # "mach die Musik im Wohnzimmer an": the music, not a switch
    try:
        devs = _devices()
    except Exception:  # noqa: BLE001
        return None
    hint = next((d for w, d in _DOMAIN_WORDS.items() if re.search(r"\b" + w, n)), None)
    scope = None if force is not None else _scope(n, room)
    import room_scope
    prefer = room_scope.eids(scope["room"]) if scope and scope["sure"] else None
    best = list(force) if force is not None else _match_devices(n, hint, devs, prefer)
    import learning
    learned = None if force is not None else learning.alias(n)   # a wording Claude once resolved for us
    if learned:
        by_eid = {d["eid"]: d for d in devs}
        best = [by_eid.get(e) or {"eid": e, "dom": e.split(".")[0], "name": e.split(".", 1)[1].replace("_", " "),
                                  "words": set()} for e in learned]
        hint = hint or best[0]["dom"]
    if scope and scope["sure"] and hint == "light" and not re.search(r"\balle\b", n) \
            and _generic(n, devs) and not any(d["eid"] in prefer for d in best):
        # "Licht an" in the bedroom is the bedroom's lamp, even when its name ("Hue Schlafzimmer")
        # has no "Licht" in it; before, only the living-room LED (alias "Licht", and a learned
        # "licht an" -> light.licht) matched and Jarvis offered the living room (17.11.2026).
        here = [d for d in devs if d["dom"] == "light" and d["eid"] in prefer]
        if here:
            best = here
    if force is None and not learned:
        gone = _dead_target(n, hint, prefer, best)
        if gone:
            what = " und ".join(d["name"] for d in gone)
            verb = "sind" if len(gone) > 1 else "ist"
            return f"{what} {verb} gerade nicht erreichbar, {_sir()}. Home Assistant bekommt keine Verbindung."
    lights = [d for d in devs if d["dom"] == "light"]
    if not best and hint == "light" and re.search(r"\balle\b", n) and lights and not pct:
        best = lights                              # "mach alle Lichter aus"
    elif not best or len(best) > 4:
        return None
    service = "turn_on" if (on or pct or scene) and not off else "turn_off"
    if scope and not re.search(r"\balle\b", n):
        if not scope["sure"]:
            # walking, or a radar ghost: ask only when the two rooms would mean different devices
            # (a learned wording means fixed devices: there the room changes nothing)
            # — except a bare "Licht an": the learned "licht" -> LED dates from when the LED was the only lamp,
            # and walking into the bedroom it switched the living room (acceptance 27.11.2026)
            room_lamps = service == "turn_on" and hint == "light" and _generic(n, devs)

            def pick(r):
                here = room_scope.eids(r)
                lamps = [d["eid"] for d in devs if d["dom"] == "light" and d["eid"] in here] if room_lamps else []
                return tuple(sorted(lamps or (d["eid"] for d in _match_devices(n, hint, devs, here))))
            picks = set() if learned and not room_lamps else {pick(r) for r in scope["candidates"]}
            if len(picks - {()}) > 1:
                return _ask_room(n, scope["candidates"], _home)
        elif service == "turn_on" and _generic(n, devs) and not any(d["eid"] in prefer for d in best):
            # "Licht an" where there is none: ask before switching on another room. "Licht aus" just
            # goes ahead — switching off what is on elsewhere is what is meant, and harmless.
            where = sorted({room_scope.room_of(d["eid"]) for d in best})
            if "" not in where:
                return _ask_elsewhere(n, scope["room"], best, where, hint)
    if len(best) > 1 and not hint and not all(d["dom"] == "light" for d in best):
        # "mach Wohnzimmer an" with a lamp and a socket: an answer the user gave once is kept
        # (learning.choice); otherwise ask back locally and remember the answer — no model needed
        chosen = learning.choice(n)
        picked = [d for d in best if d["eid"] in chosen]
        if not picked:
            return _ask_choice(n, best)
        best = picked
    # Only what keeps things alive is protected — a lamp called "LED PC" is just a lamp.
    if service == "turn_off" and any(d["dom"] != "light" and (PROTECTED_OFF.search(d["name"])
                                                               or PROTECTED_OFF.search(d["eid"])) for d in best):
        return None
    if service == "turn_off" and any("drucker" in (d["name"] + d["eid"]).lower() for d in best) and _printing():
        return None                                # a print running: cutting its power is not a quick command
    import jarvis_mcp
    done = []
    for d in best:
        data = {"brightness_pct": max(1, min(100, int(pct.group(1))))} if pct and d["dom"] == "light" else None
        svc = "turn_on" if d["dom"] == "scene" else service
        res = jarvis_mcp._home("home_control", {"entity_id": d["eid"], "service": svc, "data": data or {}})
        if res.startswith("Gesendet"):              # sent, but the state did not follow: say so
            return f"{d['name']} reagiert nicht, {_sir()}: der Befehl ging raus, aber der Zustand ist unverändert."
        if not res.startswith("Erledigt"):
            return None
        done.append(d["name"])
    _SWITCHED.update(devs=best, service=service, at=time.time())
    what = " und ".join(done)
    state = f"auf {pct.group(1)} Prozent" if pct else ("aktiviert" if best[0]["dom"] == "scene"
                                                         else "an" if service == "turn_on" else "aus")
    return _say(f"{what} ist {state}, {_sir()}.", f"Erledigt, {_sir()}. {what} {state}.") \
        .replace(" ist", " sind", 1 if len(done) > 1 else 0)


# An ambiguous target ("mach Wohnzimmer an": a lamp and a socket) is asked back once; the
# answer names one of them ("die Lampe", "beide") and is kept for that wording (learning.choice).
CHOICE_S = 60
_CHOICE = {"n": "", "devs": [], "at": 0.0, "yes": False}
_KIND = {"light": "kein Licht", "switch": "keine passende Steckdose", "fan": "keinen Ventilator"}


def _ask_choice(n, devs):
    _CHOICE.update(n=n, devs=devs, at=time.time(), yes=False)
    names = [d["name"] for d in devs]
    return f"Meinen Sie {', '.join(names[:-1])} oder {names[-1]}, {_sir()}? Oder beide?".replace(", ?", "?")


def _printing():
    """The 3D printer is busy (or its state unknown): then its socket is left to Claude and the user."""
    try:
        import briefing
        import printer
        p = printer.find(briefing._ha_states())
    except Exception:  # noqa: BLE001
        return True
    return bool(p) and p.get("status") in printer.BUSY


def _lights_here(n, devs):
    """The lamps meant by a bare "Licht": the room named, else the room he is in (if sure), else the one lamp on."""
    lights = [d for d in devs if d["dom"] == "light"]
    named = [d for d in lights if d["words"] & {w for w in n.split() if w not in _FILLER and len(w) > 1}
             - set(_DOMAIN_WORDS)]
    if named:
        return named
    scope = _scope(n)
    if scope and scope["sure"]:
        import room_scope
        here = room_scope.eids(scope["room"])
        return [d for d in lights if d["eid"] in here]
    return []


# "Licht heller", "Mach das Licht dunkler" without a lamp switched just before (22.11.2026: Claude, 4 calls, 11 s)
_BRIGHT = re.compile(r"^ (?:(?:jarvis|bitte|mach|mache|machs|das|die|den|etwas|ein|bisschen|wenig|noch|viel|im|in|der) )*"
                     r"(?:licht|lichter|lampe|lampen)(?: (?:im|in der) \w+)?(?: (?:etwas|ein|bisschen|wenig|noch|viel))* "
                     r"(heller|dunkler)(?: (?:machen|bitte|jarvis|stellen))* $")


def _brightness(n):
    m = _BRIGHT.match(n)
    if not m:
        return None
    try:
        lights = _lights_here(n, _devices())
    except Exception:  # noqa: BLE001
        return None
    if not lights or len(lights) > 3:
        return None                                # nobody knows which lamp: Claude asks
    import jarvis_mcp
    step = STEP_PCT if m.group(1) == "heller" else -STEP_PCT
    for d in lights:
        res = jarvis_mcp._home("home_control", {"entity_id": d["eid"], "service": "turn_on",
                                                "data": {"brightness_step_pct": step}})
        if not res.startswith(("Erledigt", "Gesendet")):
            return None
    _SWITCHED.update(devs=lights, service="turn_on", at=time.time())
    what = " und ".join(d["name"] for d in lights)
    return _say(f"{m.group(1).capitalize()}, {_sir()}.", f"{what} ist {m.group(1)}, {_sir()}.")


def _generic(n, devs):
    """Only generic words ("Licht an"), no device's own name: then the room decides what is meant."""
    words = {w for w in n.split() if w not in _FILLER and len(w) > 1}
    return not any(d["words"] & words for d in devs)


def _ask_elsewhere(n, here, devs, where, hint):
    """"Licht an" in a room without a lamp: offer the one in the other room; "ja" switches it."""
    _CHOICE.update(n=n, devs=devs, at=time.time(), yes=True)
    return (f"{_in(here)[0].upper()}{_in(here)[1:]} habe ich {_KIND.get(hint, 'nichts Passendes')}, {_sir()}. "
            f"Soll ich das {' und '.join(_in(w) for w in where)} anmachen?").replace(", .", ".")


def _choice(n):
    if time.time() - _CHOICE["at"] > CHOICE_S or not _CHOICE["devs"]:
        return None
    s = re.sub(r"\b(bitte|jarvis|sir|die|der|das|den|meine|ich meine|meinte)\b", " ", n).strip()
    devs = _CHOICE["devs"]
    if _CHOICE.get("yes"):
        asked = _CHOICE["n"]
        if re.fullmatch(r"(ja|jo|jep|gerne|gern|genau|okay|ok|mach|mach das|mach mal|ja mach|ja gerne)( es)?", s):
            _CHOICE.update(n="", devs=[], at=0.0, yes=False)
            return _home(asked, force=devs)
        if re.fullmatch(r"(nein|nee|ne|lass|lass es|nicht|egal|vergiss es)", s):
            _CHOICE.update(n="", devs=[], at=0.0, yes=False)
            return f"Gut, dann nicht, {_sir()}."
        return None
    if re.fullmatch(r"\s*(beide|alle|beides|alle beide)\s*", s):
        picked = devs
    else:
        words = set(s.split())
        picked = [d for d in devs if d["words"] & words]
        if len(picked) != 1:
            picked = [d for d in devs if _norm(d["name"]).strip() in s] or picked
        if len(picked) != 1:
            return None                            # not an answer to the question: on to the other handlers
    import learning
    learning.remember_choice(_CHOICE["n"], [d["eid"] for d in picked])
    asked = _CHOICE["n"]
    _CHOICE.update(n="", devs=[], at=0.0)
    return _home(asked)


# Follow-ups to the last switching, within FOLLOW_S: "heller", "dunkler", "auf 30 Prozent",
# "wieder aus", "und im Schlafzimmer auch". Short words with no device in them, so they only
# count right after Jarvis switched something; otherwise they go on to the LLM as before.
FOLLOW_S = 120
STEP_PCT = 25
_SWITCHED = {"devs": [], "service": "", "at": 0.0}
_ROOM_WORD = re.compile(r"\w*zimmer|küche|kueche|bad|flur|diele|büro|buero|keller|garten|balkon|links|rechts")
_LEAD = r"(?:(?:und|jetzt|dann|doch|noch|bitte|mach|machs|mach es|mach sie|das|die|den|es|sie)\s+)*"


def _followup(n):
    s = re.sub(r"\s+(bitte|sir|jarvis)\b", "", n.strip())
    if time.time() - _SWITCHED["at"] > FOLLOW_S or not _SWITCHED["devs"] or len(s.split()) > 6:
        return None
    devs = _SWITCHED["devs"]
    lights = [d for d in devs if d["dom"] == "light"]
    import jarvis_mcp

    def send(targets, service, data=None):
        for d in targets:
            res = jarvis_mcp._home("home_control", {"entity_id": d["eid"], "service": service, "data": data or {}})
            if not res.startswith(("Erledigt", "Gesendet")):
                return False
        _SWITCHED["at"] = time.time()
        return True

    what = " und ".join(d["name"] for d in (lights or devs))
    m = re.fullmatch(_LEAD + r"(?:etwas|ein bisschen|ein wenig|viel|noch)?\s*(heller|dunkler)", s)
    if m and lights:
        step = STEP_PCT if m.group(1) == "heller" else -STEP_PCT
        if send(lights, "turn_on", {"brightness_step_pct": step}):
            return _say(f"{m.group(1).capitalize()}, {_sir()}.", f"{what} ist {m.group(1)}, {_sir()}.")
        return None
    m = re.fullmatch(_LEAD + r"(?:auf )?(\d{1,3}) ?(?:%|prozent)", s)
    if m and lights:
        pct = max(1, min(100, int(m.group(1))))
        if send(lights, "turn_on", {"brightness_pct": pct}):
            return f"{what} auf {pct} Prozent, {_sir()}."
        return None
    m = re.fullmatch(_LEAD + r"(?:wieder |doch )?(an|aus|ein)(?: machen| schalten)?", s)
    if m:
        service = "turn_off" if m.group(1) == "aus" else "turn_on"
        if service == "turn_off" and any(d["dom"] != "light" and PROTECTED_OFF.search(d["name"] + " " + d["eid"])
                                         for d in devs):
            return None
        if send(devs, service):
            _SWITCHED["service"] = service
            state = "an" if service == "turn_on" else "aus"
            return f"{' und '.join(d['name'] for d in devs)} {'sind' if len(devs) > 1 else 'ist'} {state}, {_sir()}."
        return None
    m = re.fullmatch(_LEAD + r"(?:auch )?(?:im|in der|in|am|beim) ([a-zäöüß]+(?: [a-zäöüß]+)?) auch", s) \
        or re.fullmatch(_LEAD + r"auch (?:im|in der|in|am|beim) ([a-zäöüß]+(?: [a-zäöüß]+)?)", s)
    if m:
        # the same kind of thing in the other room: "TV Schlafzimmer" -> "tv", then the new room
        thing = " ".join(w for w in _norm(devs[0]["name"]).split() if not _ROOM_WORD.fullmatch(w))
        state = "an" if _SWITCHED["service"] == "turn_on" else "aus"
        return _home(f"{thing} {m.group(1)} {state}".strip())
    return None


# Some handlers need the original wording (what to remind of, what goes on the
# shopping list); the normalised text has lost case and punctuation.
# Per thread: the scheduler runs planned commands from its own thread.
_RAW = threading.local()


def _raw():
    return getattr(_RAW, "text", "")


def _timers(n):
    import scheduler
    return scheduler.handle(n, _raw())


def _lists(n):
    import lists
    return lists.handle(n, _raw())


def _routine(n):
    import routines
    if re.search(r"\b(welche|was für|zeig\w*|liste?)\b.*\broutinen\b", n):
        return routines.describe()
    dry = routines.explain_request(_raw())
    if dry:
        return dry                                 # "Was passiert, wenn ich Gute Nacht sage?" — nothing runs
    r = routines.find(_raw())
    if not r:
        return None
    reply = routines.run(r, run_local)
    try:                                           # proactive mode: the evening check follows "Gute Nacht"
        import proactive
        import proactive_config
        cfg = proactive_config.load()
        if proactive.owns("evening") and r.get("name", "").lower() == str(cfg.triggers.evening.get("routine") or "").lower():
            reply = f"{reply} {proactive.evening(cfg)}".strip()
    except Exception:  # noqa: BLE001 — the routine itself has run; the check is a bonus
        pass
    return reply


GOOD_NIGHT = re.compile(r"^\s*(jarvis )?gute nacht( jarvis)?\s*$")


def _good_night(n):
    import routines
    return bool(GOOD_NIGHT.match(n)) or routines.loose(n, "gute nacht")   # misheard: "Ciao, was ist gute Nacht"


def _proactive(n):
    import proactive
    if _good_night(n) and proactive.owns("evening"):
        import routines
        if not routines.find(_raw()):
            return proactive.evening()             # no routine of that name: the check alone
        return None                                # _routine runs it and appends the check
    return proactive.handle(n, _raw())


def _pronounce(n):
    import pronounce
    return pronounce.handle(n, _raw())


def _pc(n):
    import pc
    return pc.handle(n, _raw())


def _commute(n):
    import commute
    return commute.handle(n, _raw())


def _parcels(n):
    import parcels
    return parcels.handle(n, _raw())


def _printer(n):
    import printer
    return printer.handle(n, _raw())


# "Was passiert, wenn der Pi abstürzt?" — Blast-Radius on the Pi knows the dependencies. Unknown device or
# Blast-Radius unreachable: None, and the question goes to Claude (who has the outage_impact tool).
OUTAGE = re.compile(r"\b(was (passiert|ist|geht|fällt|funktioniert|bleibt)\b.{0,40}\b(wenn|falls|sobald)\b.{0,60}"
                    r"\b(ausfällt|ausfallen|ausfall|abstürzt|abstürzen|abschmiert|kaputt|stirbt|offline|down|"
                    r"keinen strom|ausgeht|weg ist)|was fällt (alles )?aus\b.{0,30}\b(wenn|falls|ohne)|"
                    r"was hängt (alles )?(am|an der|an dem|vom|von der)\b)")


def _outage(n):
    if not OUTAGE.search(n):
        return None
    import outage_map
    try:
        return outage_map.spoken(outage_map.ask(_raw() or n.strip()))
    except Exception:  # noqa: BLE001
        return None


# Status of the homelab tools on the Pi (Restore Probe, Update-Schleuse, Stromfresser-Detektiv, Zigbee-Platzberater).
# Narrow on purpose: plain "Stromfresser" stays with power_costs' standby report, "Updates?" with updates_check.
PI_REPORTS = (
    ("backups", re.compile(r"\b(restore[ -]?probe|wiederherstellungstest|(sind|ist|waren|war) (die |das |meine? )?"
                           r"(backups?|sicherung(en)?)\b.{0,25}\b(ok|okay|in ordnung|gut|wiederherstellbar|heil|"
                           r"brauchbar|sauber)|backup[ -]?test|lassen sich (die )?backups)")),
    ("updates", re.compile(r"\b(update[ -]?schleuse|container[ -]?updates?|(warum|wieso) (wurde|wird|hast du) .{0,30}nicht "
                           r"(aktualisiert|geupdatet|upgedatet)|was (macht|sagt) die schleuse)")),
    ("strom", re.compile(r"\b(stromfresser[ -]?detektiv|detektiv|(ist|gibt es) .{0,20}beim strom .{0,20}auffällig|"
                         r"strom.{0,15}auffälligkeit|auffällig\w* .{0,15}(strom|verbrauch)|"
                         r"(steckdosen?|geräte?) .{0,20}(keine werte|auffällig))")),
    ("zigbee", re.compile(r"\b(platzberater|zigbee[ -]?(router|netz|empfang|verbindung|kanal|signal)|"
                          r"wo (soll|sollte|kann) .{0,40}zigbee|zigbee .{0,30}(stabil|schwach|gut))")),
    ("akku", re.compile(r"\b(akku[ -]?doktor|(wie )?(gesund|fit) (ist|sind) (der |die |mein\w* )?(akku|speicher|batterie)\w*|"
                        r"(akku|speicher|batterie)\w* .{0,30}(gesundheit|gesund|verschlei\w*|soh\b|(rest)?kapazität|"
                        r"vollzyklen|zyklen|garantie)|(gesundheit|kapazität|verschlei\w*) .{0,20}(akkus?|speichers?|batterie))")),
    ("automationen", re.compile(r"\b(automations?[ -]?pr(ü|ue)fer|(kaputte|fehlerhafte|defekte) (automationen|automatisierungen)|"
                                r"(sind|gibt es|habe ich|hab ich) .{0,25}(automationen|automatisierungen) .{0,25}"
                                r"(kaputt|fehler\w*|defekt|probleme?|konflikt\w*|schleifen?)|"
                                r"(laufen|funktionieren) (alle |meine |die )?(automationen|automatisierungen))")),
    ("drift", re.compile(r"\b(homelab[ -]?drift|drift|(hat sich|was hat sich|wurde) .{0,30}(im (heim)?netz|auf dem pi|im homelab|"
                         r"an der fritzbox) .{0,20}(verändert|geändert))")),
    ("alles", re.compile(r"\b(homelab[ -]?werkzeuge|pi[ -]?werkzeuge|was sagen (die )?werkzeuge|werkzeuge auf dem pi)")),
)


def _pi_reports(n):
    topic = next((t for t, rx in PI_REPORTS if rx.search(n)), None)
    if not topic or _has(n, "warum", "erklär", "wie behebe", "repar"):
        return None                                # why/fix questions need Claude (he has pi_reports too)
    import pi_reports
    return pi_reports.spoken(topic)


def _report(n):
    if not re.search(r"\b(verbrauchsbericht|tokenbericht|token bericht|was hast du (dazu)?gelernt|"
                     r"wie viele? tokens?|wie viel hab\w* ich verbraucht|token.?budget)\b", n):
        return None
    import learning
    return learning.spoken_report(7)


def _data_flows(n):
    if not re.search(r"\b(welche|was für) daten\b.{0,40}\b(cloud|internet|außer haus|nach außen|nach draußen|raus)\b|"
                     r"\b(wohin|wo) gehen (meine|die|unsere) daten\b|\bwer bekommt (meine|welche|die) daten\b|"
                     r"\bdatenfl[uü]ss\w*|\bwas (geht|schickst du|sendest du) (alles )?(in|an) die cloud\b", n):
        return None
    import data_flows
    return data_flows.spoken()


_SHIFT = r"(spülmaschine|geschirrspüler|waschmaschine|trockner|boiler|drucker|druck|wäsche)"


def _coach(n):
    usage = re.search(r"\b(?:den|die|das)\s+(\w[\w-]*)\s+(?:nutze|benutze|brauche)\s+ich\s+(?:\w+\s+)?"
                      r"(oft|häufig|regelmäßig|ständig|täglich|selten|kaum|nie)\b|"
                      r"\b(?:ich\s+)?(?:nutze|benutze|brauche)\s+(?:ich\s+)?(?:den|die|das)\s+(\w[\w-]*)\s+(?:\w+\s+)?"
                      r"(oft|häufig|regelmäßig|ständig|täglich|selten|kaum|nie)\b", n)
    if usage:
        word, how = (usage.group(1), usage.group(2)) if usage.group(1) else (usage.group(3), usage.group(4))
        import energy_coach
        return energy_coach.set_usage(word, how not in ("selten", "kaum", "nie"))
    if not re.search(r"\b(energie-?coach|energie ?tipp|strom ?tipp|sonnenüberschuss|überschuss|sonnenstrom|"
                     r"wann (soll|sollte|kann|könnte) ich .{0,40}" + _SHIFT + r"|"
                     r"lohnt (es )?sich .{0,30}(" + _SHIFT[1:-1] + r"|strom|sonne)|"
                     r"(" + _SHIFT[1:-1] + r") .{0,30}(jetzt|gerade|heute) .{0,15}(starten|anmachen|einschalten|laufen))", n):
        return None
    import energy_coach
    return energy_coach.report()


def _announce(n):
    m = re.match(r"^\s*(?:jarvis[,\s]+)?(?:sag|sage|mach eine durchsage|durchsage)\s+(?:bitte\s+)?"
                 r"(?:im|in der|ins|in die|in den)\s+([\wäöüß]+)\s*[:,]?\s*(?:dass\s+)?(.+?)\s*$", _raw(), re.I)
    if not m:
        return None
    import speakers
    if m.group(1).lower() not in (r.lower() for r in speakers.rooms()):
        return None                                # not a room with a speaker: Claude decides
    return speakers.announce(m.group(1), m.group(2))


_TV_DO = [("pause", r"pause|anhalten|stopp"), ("weiter", r"weiter|fortsetzen|abspielen"),
          ("lauter", r"lauter"), ("leiser", r"leiser"), ("stumm", r"stumm|ton aus"), ("laut", r"ton an|ton wieder"),
          ("home", r"startseite|startbildschirm|home"), ("zurueck", r"zurück")]


def _tv(n):
    if not re.search(r"\b(fernseher|fire ?tv|glotze)\b", n):
        return None
    on_tv = r"\s+(?:auf|am)\s+(?:dem\s+)?(?:fernseher|fire ?tv)"
    app = (re.search(r"\b(?:öffne|starte|zeig mir|mach)\s+(?:mal\s+)?([\wäöüß+.-]+(?: [\wäöüß+.-]+)?)" + on_tv, n)
           or re.match(r"^\s*(?:jarvis\s+)?([\wäöüß+.-]+)" + on_tv + r"\s*$", n))
    import speakers
    if app and not re.fullmatch(r"(den|die|das|ton|es|was|etwas|\w+ (an|aus|lauter|leiser))", app.group(1)):
        word = app.group(1)
        raw = re.search(re.escape(word), _raw(), re.I)
        return speakers.tv("app", raw.group(0) if raw else word)
    for cmd, pat in _TV_DO:
        if re.search(r"\b(" + pat + r")\b", n):
            return speakers.tv(cmd)
    return None                                    # "Fernseher an/aus" stays with the plug (_home)


def _alerts(n):
    if not re.search(r"\b(unwetter|wetterwarnung|sturmwarnung|gewitterwarnung|glättewarnung|hitzewarnung|"
                     r"warnungen? (des|vom) (dwd|wetterdienst)|dwd)", n):
        return None
    import weather_alerts
    return weather_alerts.current()


def _costs(n):
    if not re.search(r"\b(stromkosten|stromfresser|standby|leerlauf ?verbrauch|was kostet (mich )?.{0,30}(strom|im monat|pro monat|im jahr)|"
                     r"wie ?viel strom (verbraucht|braucht|zieht|frisst)|stromverbrauch|strom ?budget|"
                     r"(liege|bin|bleibe) ich .{0,20}(im|unter|über) .{0,10}(budget|rahmen|plan))", n):
        return None
    import power_costs
    if _has(n, "standby", "leerlauf", "stromfresser"):
        return power_costs.report(standby=True)
    if _has(n, "budget", "im rahmen", "im plan"):
        return power_costs.report(budget=True)
    m = re.search(r"\b(?:kostet (?:mich )?|verbraucht |braucht |zieht |frisst )(?:der|die|das|mein\w*)\s+(\w[\w-]*)", n)
    return power_costs.report(m.group(1) if m and m.group(1) not in ("strom", "haus", "wohnung") else "")


def _situation(n):
    if re.search(r"\b(sicherheits(prüfung|check|scan)|sicherheitszentrale)\b.{0,25}\b(starten|start|laufen|neu|jetzt|durchlaufen)\b|"
                 r"\b(starte|mach) (eine |einen )?(neue |neuen )?sicherheits(prüfung|check|scan)", n):
        import situation
        return situation.run_scan()
    m = re.search(r"\b(lagebericht|lage im (haus|netz|homelab)|wie ist die lage|läuft alles|alles im grünen bereich|"
                  r"(uptime )?kuma|sicherheitszentrale|sicherheitslage|sicherheitsbefunde?|nulleinspeisung|"
                  r"energie-?kreislauf)", n)
    if not m or _has(n, "warum", "erklär", "einricht", "behe", "repar", "wie geht das"):
        return None                                # why/fix questions need Claude, not the status line
    word = m.group(1)
    topic = ("kuma" if "kuma" in word else "sicherheit" if "sicherheit" in word
             else "energie" if "nulleinspeisung" in word or "energie" in word else "alles")
    import situation
    return situation.report(topic)


def _emergency(n):
    import emergency
    return emergency.handle(n, deny_cards=EMERGENCY_HOOKS.get("deny"), cancel=EMERGENCY_HOOKS.get("cancel"))


EMERGENCY_HOOKS = {}     # the server sets deny (open cards) and cancel (running Claude process)

# "Jarvis, stopp" over a satellite went to Claude (19.11.2026), cost a call and could bring a new
# answer. The whole utterance must be the stop word: "Stopp die Musik" or "Timer stoppen" stay with
# their handlers, "Stopp alles" is the emergency stop above.
STOP_TALK = re.compile(r"^ (?:(?:jarvis|ok|okay|hey|bitte|danke|ja|nein|so|also|na) )*"
                       r"(?:stopp?|halt(?: stopp?)?|hör (?:auf|mal auf)|aufhören|sei (?:still|ruhig|leise)|"
                       r"ruhe|psst|pst|klappe|abbrechen|genug|schon gut|das reicht|reicht|"
                       # "Ausgabe stoppen" went to Claude (26.11.2026) and he only stopped talking after it
                       r"(?:die )?ausgabe (?:stoppen|stopp|beenden|abbrechen)|stopp?e? die ausgabe)"
                       r"(?: (?:jarvis|bitte|danke|jetzt|schon|sofort|mal))* $")


def _stop_talk(n):
    """'Stopp' / 'Hör auf' / 'Sei still' alone: whatever Jarvis is saying anywhere ends, nothing is said.
    Only the name ("Jarvis." — said a second time to stop a satellite that woke by mistake, 26.11.2026) does
    the same, like the satellites' firmware does with a second wake word."""
    import wake_learn
    if not STOP_TALK.match(n) and not wake_learn.NAME_ONLY.match(n):
        return None
    import satellite_quiet
    stopped = satellite_quiet.hush("Stopp")
    return _Quiet("Gestoppt." if stopped else "Ich war schon still.")


def _wake_false(n):
    import wake_learn
    return wake_learn.handle(n)


def _personality(n):
    import personality
    return personality.handle(n)


def _desktop(n):
    import desktop
    return desktop.handle(n)


def _context(n):
    import context
    return context.handle(n)


def _tasks(n):
    import tasks
    return tasks.handle(n)


def _focus(n):
    import focus
    return focus.handle(n)


def _daytime(n):
    import daytime
    return daytime.handle(n)


def _golf_training(n):
    import golf_training
    return golf_training.handle(n)


def _musikquiz(n):
    # second in line: during a game a guess ("Drake", "Stopp", "weiter") must not reach another handler
    import musikquiz
    return musikquiz.handle(n)


def _episodes(n):
    import episodes
    return episodes.handle(n)


def _wellbeing(n):
    import wellbeing
    return wellbeing.handle(n)


def _maintenance(n):
    import maintenance
    return maintenance.handle(n)


def _unifi(n):
    import unifi
    return unifi.handle(n)


def _media(n):
    import jellyfin
    return jellyfin.handle(n)


def _selfcheck(n):
    import selfcheck
    return selfcheck.handle(n)


def _tomorrow(n):
    import tomorrow
    return tomorrow.handle(n)


def _extras(n):
    """The additions of 10.11.2026 evening, each its own module and pattern; the first that answers wins."""
    import activity
    import airing
    import birthdays
    import ha_why
    import night_report
    import places
    import print_ideas
    for mod in (print_ideas, places, ha_why, birthdays, activity, night_report, airing):
        reply = mod.handle(n)
        if reply:
            return reply
    return None


# "Mucke heißt Musik", "Wenn ich Mucke sage, meine ich Musik", "Mit Schlafzimmerlicht meine ich die Stehlampe"
_TEACH_LEAD = r"^ (?:(?:jarvis|hey|ok|okay|also|merk dir|merke dir|hör mal|pass auf|übrigens)\s)*"
_TEACH = [re.compile(_TEACH_LEAD + r"(?:wenn ich|sage ich|sag ich) (?P<h>.{2,30}?) (?:sage? )?(?:dann )?mein\w* ich "
                             r"(?:damit )?(?:immer )?(?P<m>.{2,30}?) $"),
          re.compile(_TEACH_LEAD + r"mit (?P<h>.{2,30}?) mein\w* ich (?:immer )?(?P<m>.{2,30}?) $"),
          re.compile(_TEACH_LEAD + r"(?P<h>[\wäöüß]+(?: [\wäöüß]+)?) (?:heißt|bedeutet) (?:bei mir |für mich |dasselbe wie "
                             r"|das gleiche wie |so viel wie |einfach )*(?P<m>[\wäöüß]+(?: [\wäöüß]+){0,2}) $")]
_FORGET_WORD = re.compile(r"^ (?:jarvis )?vergiss (?:bitte )?(?:dass |das mit (?:dem wort |der |den |dem )?|das wort )?"
                          r"(?P<w>.{2,60}?)(?: wieder)? $")


def _teach_word(n):
    """He tells Jarvis his own word for something (23.11.2026: "dass er nach und nach lernt, wie ich Sachen
    umschreibe"). Read from the words as said, not with the learned ones already replaced."""
    raw = _norm(_raw() or "")
    if "?" in (_raw() or "") or not re.search(r"\b(heißt|bedeutet|mein\w*|vergiss)\b", raw):
        return None
    import learning
    m = _FORGET_WORD.match(raw)
    if m:
        return learning.forget_word(m.group("w"))     # None unless one of his learned words is in it: Claude
    for pat in _TEACH:
        m = pat.match(raw)
        if not m:
            continue
        heard, means = m.group("h").strip(), re.sub(r"^(?:die|den|das|der|dem) ", "", m.group("m").strip())
        if heard.split()[0] in ("mein", "meine", "meinen", "der", "die", "das", "ein", "eine", "dein", "sein", "es"):
            return None                               # "Mein Name heißt …", "Das heißt nein": no word of his
        state, text = learning.teach_word(heard, means, how="gesagt", example=_raw() or "")
        return text if state in ("active", "known") else None
    return None


def _memory_weekly(n):
    import memory_weekly
    return memory_weekly.handle(n)


def _habits(n):
    import user_habits
    return user_habits.handle(n)


LOCAL_HANDLERS = [_emergency, _musikquiz, _proactive, _choice, _stop_talk, _wake_false, _room_answer, _teach_word, _personality, _focus, _daytime, _tomorrow, _context, _tasks, _desktop, _routine, _timers, _memory_weekly, _extras, _lists, _pronounce,
                  _outage, _pi_reports, _report, _data_flows, _selfcheck, _habits, _golf_training, _episodes, _wellbeing, _maintenance, _situation, _coach, _costs, _announce, _tv, _alerts,
                  _unifi, _media, _pc, _commute, _parcels, _printer, _followup, _brightness, _liked, _artist, _home_state, _climate, _home,
                  _music, _time, _date, _sun, _room_temp, _weather, _solar, _nas, _pi]


def _local(text, handlers):
    n = _his_words(_norm(text))
    if text.rstrip().endswith("?") and not QUESTION.search(n):
        n = " ist" + n                             # "Luftreiniger an?" is a question too
    saved, _RAW.text = _raw(), text
    try:
        for h in handlers:
            try:
                reply = h(n)
            except Exception:  # noqa: BLE001
                reply = None
            if reply:
                quiet = isinstance(reply, _Quiet)
                reply = re.sub(r",\s*\.", ".", reply).replace(" ,", ",").replace("  ", " ")
                return (_Quiet(reply) if quiet else reply), h.__name__.strip("_")
    finally:
        _RAW.text = saved
    return None, None


def run_local(text):
    """Only the local path, for routine steps and scheduled commands: reply or None.
    Routines cannot call routines, so a loop is impossible."""
    reply, _ = _local((text or "").strip(), [h for h in LOCAL_HANDLERS if h is not _routine])
    return reply


# Follow-ups ("Also was?", "Dann nochmal alles", "Mach das") name no topic, so the
# keyword rules gave them memory only — and Jarvis, who still sees the conversation,
# said his tools were missing. A turn without a topic keeps the last turn's tools.
CARRY_S = 600
WEB_ALWAYS = os.environ.get("JARVIS_WEB_ALWAYS", "1").strip().lower() not in ("0", "off", "false", "no", "aus")
# A follow-up that does name a topic still belongs to the last question for a while:
# "Ab wie viel Prozent greift der Schutz?" after a question about the HA automation
# brought "home" of its own and lost the full HA server that reads automations.
JOIN_S = 180
_LAST = {"groups": [], "own": [], "model": None, "at": 0.0}


def route(message, ha_full=False):
    """{'kind': 'local', 'reply': ..., 'handler': ...} or the llm_route dict."""
    text = (message or "").strip()
    if LOCAL_ENABLED and text and len(text) < 160 and not text.startswith("/"):
        reply, handler = _local(text, LOCAL_HANDLERS)
        if reply:
            return {"kind": "local", "reply": str(reply), "handler": handler, "silent": isinstance(reply, _Quiet)}
    r = llm_route(text, ha_full)
    own = [g for g in r["groups"] if g != "memory"]
    age = time.time() - _LAST["at"]
    if not own and _LAST["groups"] and age < CARRY_S:
        r = dict(r, groups=list(dict.fromkeys(r["groups"] + _LAST["groups"])), reason="Folgefrage",
                 model=_LAST["model"] if _LAST["model"] == MODEL_SMART else r["model"])
    elif own and _LAST["own"] and age < JOIN_S:
        # only the last turn's own groups join, so a long conversation does not pile them up
        joined = list(dict.fromkeys(r["groups"] + _LAST["own"]))
        if joined != r["groups"]:
            r = dict(r, groups=joined, model=MODEL_SMART if _LAST["model"] == MODEL_SMART else r["model"])
    if [g for g in r["groups"] if g != "memory"]:
        _LAST.update(groups=r["groups"], own=own or _LAST["own"], model=r["model"], at=time.time())
    # Web search rides along in every turn: what he cannot find in notes or tools, he looks
    # up instead of saying he does not know. Added last and kept out of _LAST — it is no
    # topic, and it does not ask for the bigger model (only a search request does, above).
    if WEB_ALWAYS and "web" not in r["groups"]:
        r = dict(r, groups=r["groups"] + ["web"])
    return dict(r, groups=canonical_groups(r["groups"]))


def canonical_groups(groups):
    """One order per set of tool groups: the warm Claude processes are keyed by groups and system prompt,
    and "episodes, proposals" after "proposals, episodes" started a second process (26.11.2026)."""
    groups = list(dict.fromkeys(groups))
    return (["memory"] if "memory" in groups else []) + sorted(g for g in groups if g != "memory")


def forget_topic():
    """New conversation (or a test): the next vague turn carries nothing over."""
    _LAST.update(groups=[], own=[], model=None, at=0.0)
