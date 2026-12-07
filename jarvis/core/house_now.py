"""
"Haus jetzt": the states of the devices a person asks about, handed to the model with every house question.

Nutzer, 22.11.2026: answers take too long. Measured: every home_states call is one more model round trip,
about 2 s ("Wie warm ist es im Schlafzimmer?" looked twice, 5.6 s in all). The live copy of Home Assistant
(ha_events.py) is already in memory, so the states of lights, sockets, fans, thermostats, playing media and
the room climate go into the <kontext> block instead — read in microseconds, no tool call for the common
questions. home_states stays for everything else (solar, printer, history of a sensor ...).

  block()        the text for lean_prefix, "" when the live copy is down (then the model looks it up as before)

  JARVIS_HOUSE_NOW         1 (default) / 0 = off
  JARVIS_HOUSE_NOW_CHARS   1800 — the block never gets longer than this (input tokens cost time too)
"""
import os
import re

import jarvis_log

log = jarvis_log.get(__name__)

ENABLED = os.environ.get("JARVIS_HOUSE_NOW", "1").strip().lower() not in ("0", "false", "no", "off", "aus")
MAX_CHARS = int(os.environ.get("JARVIS_HOUSE_NOW_CHARS", "1800") or 0)
_DEVICES = ("light", "switch", "fan", "climate", "media_player", "cover", "humidifier")
_SENSOR_CLASSES = {"temperature": ("", "°C"), "humidity": ("Luftfeuchte ", "%"), "pm25": ("Feinstaub ", "µg/m³"),
                   "carbon_dioxide": ("CO₂ ", "ppm")}
# configuration switches, radio zones, satellites' own entities, network access toggles: nobody means them
_NOT_A_DEVICE = re.compile(
    r"_internet_?access|_internetzugang|_led$|_kindersicherung|_automatische_abschaltung|_automatisches_update|"
    r"_zone_|_uberblenden|_loudness|_tv_autoplay|_gruppierung|_display|sonos_alarm|_bitte_nicht_storen|"
    r"aufenthaltserkennung|respeaker|esp32|home_assistant_voice|_snooze|_alarm_on|_mic_mute|_mute$|_sound|"
    r"_kamera|_screen|wi_fi|this_device|spotify_|x1c_", re.I)
_KEEPS_ALIVE = re.compile(r"router|\bpc\b|pc_|raspi|\bpi\b|kühlschrank|kuhlschrank|smart.?hub|\bnas\b|fritz|noah", re.I)   # noah: solar inverter socket (02.12.2026)
# sensors without a room that still name one (the climate sensor of a room)
_PRINTER = re.compile(r"x1c_|druck|ams_|_duse|bat\d|noah|fritz|cpu|wechselrichter|0pvp", re.I)
_OFF = {"off": "aus", "on": "an", "idle": "bereit", "paused": "pausiert", "playing": "spielt", "heat": "heizt",
        "auto": "Automatik", "standby": "Standby", "open": "offen", "closed": "zu"}


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f"{f:.1f}".rstrip("0").rstrip(".").replace(".", ",")


def _device(s, meters, names=None):
    eid, st = s["entity_id"], s.get("state") or ""
    dom = eid.split(".", 1)[0]
    a = s.get("attributes") or {}
    name = (a.get("friendly_name") or eid).strip()
    if dom == "media_player" and st not in ("playing", "paused"):
        return ""                                     # idle speakers are noise; asked for, home_states has them
    parts = [_OFF.get(st, st)]
    if dom == "light" and st == "on" and a.get("brightness") is not None:
        parts.append(f"{round(int(a['brightness']) * 100 / 255)} %")
    elif dom == "fan" and st == "on":
        if a.get("preset_mode"):
            parts.append(f"Modus {a['preset_mode']}")
        elif a.get("percentage") is not None:
            parts.append(f"{a['percentage']} %")
    elif dom == "climate":
        if a.get("current_temperature") is not None:
            parts.append(f"am Heizkörper {_num(a['current_temperature'])} °C")   # the room's own sensor says more
        if st != "off" and a.get("temperature") is not None:
            parts.append(f"Soll {_num(a['temperature'])} °C")
    elif dom == "media_player":
        title = " – ".join(str(a[k]) for k in ("media_artist", "media_title") if a.get(k))
        if title:
            parts.append(title[:60])
    if eid in meters:
        parts.append("nur Messsteckdose, nie schalten" + (f", Gerät: {meters[eid]}" if meters[eid] else ""))
    also = (names or {}).get(eid)
    if also and also.lower() not in name.lower():
        name = f"{name} = {also}"                   # "Core 300S Series" is what he calls "Luftreiniger"
    return f"{name} ({eid}): {', '.join(parts)}"


def _sensor(s):
    """'Schlafzimmer Temperatur 18,5 °C' — with its own name: the grow tent's sensor stands in the gaming room,
    and the thermostats' own reading (near the radiator) is not the room's (17,3 against 18,5 °C on 22.11.2026)."""
    a = s.get("attributes") or {}
    label, unit = _SENSOR_CLASSES.get(a.get("device_class"), (None, None))
    v = _num(s.get("state"))
    if label is None or v is None or _PRINTER.search(s["entity_id"]):
        return ""
    name = str(a.get("friendly_name") or label.strip() or s["entity_id"]).strip()
    return f"{name} {v} {a.get('unit_of_measurement') or unit}".strip()


def _room_in_name(name, known):
    low = name.lower()
    return next((r for r in known if r and r.lower() in low), "")


def lines(states, room_of, meters=None, keeps_alive_ok=False):
    """states (HA state dicts), room_of(eid) -> room or "" -> ["Raum: Gerät (id): Zustand; ...", ...]."""
    meters = meters or {}
    # the device behind a metering socket carries the socket's name: the socket is named after what he calls it
    by_id = {str(x.get("entity_id")): str((x.get("attributes") or {}).get("friendly_name") or "") for x in states or []}
    names = {dev: by_id.get(plug, "") for plug, dev in meters.items() if dev}
    rooms = {}
    known = sorted({room_of(str(x.get("entity_id") or "")) for x in states or []} - {""}, key=len, reverse=True)
    for s in states or []:
        eid = str(s.get("entity_id") or "")
        dom = eid.split(".", 1)[0]
        if s.get("state") in ("unavailable", "unknown", None) or _NOT_A_DEVICE.search(eid):
            continue
        name = str((s.get("attributes") or {}).get("friendly_name") or eid)
        if dom == "sensor":
            text = _sensor(s)
            room = room_of(eid) or (_room_in_name(name, known) if text else "")
            if text and room:
                rooms.setdefault(room, {"climate": [], "devices": []})["climate"].append(text)
            continue
        if dom not in _DEVICES:
            continue
        if dom == "switch" and _KEEPS_ALIVE.search(name + " " + eid) and not keeps_alive_ok:
            continue                                  # never a target of "aus"; home_states still shows them
        text = _device(s, meters, names)
        if text:
            rooms.setdefault(room_of(eid) or "ohne Raum", {"climate": [], "devices": []})["devices"].append(text)
    out = []
    for room in sorted(rooms, key=lambda r: (r == "ohne Raum", r)):
        r = rooms[room]
        head = f"{room}" + (f" (Sensoren: {', '.join(dict.fromkeys(r['climate']))})" if r["climate"] else "")
        if r["devices"] or r["climate"]:
            out.append(head + ": " + ("; ".join(sorted(r["devices"])) or "keine schaltbaren Geräte"))
    return out


def block():
    if not ENABLED:
        return ""
    try:
        import ha_events
        states = ha_events.states()
        if states is None:
            return ""                                 # no live copy: a REST fetch here would cost the time we save
        import jarvis_mcp
        import room_scope
        rows = lines(states, room_scope.room_of, jarvis_mcp.metering_only())
    except Exception as e:  # noqa: BLE001 — a bonus, never a reason to fail a turn
        log.debug("house_now: %s", str(e)[:120])
        return ""
    if not rows:
        return ""
    text = "Haus jetzt (live aus Home Assistant):\n" + "\n".join(rows)
    if MAX_CHARS and len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit("\n", 1)[0] + "\n…"
    return text
