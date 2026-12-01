[← Zurück zum README](../README.md)

# Gedächtnis und Lernen

Ressourcen, Kontext und Aufgaben, die lernfähigen Module und das dauerhafte Gedächtnis im Obsidian-Vault.

## Ressourcen, Kontext, Aufgaben und Gedächtnis

Weitere Ausbaustufen auf der bestehenden Architektur. Alle laufen ohne LLM, außer wo vermerkt, und lassen sich einzeln abschalten.

| Modul | Datei | Was es tut | Befehle |
|---|---|---|---|
| **Resource Manager** | `resources.py` | Misst VRAM, RAM, Ollama, GPU-Stimme und Whisper mit echten Werten. Hält eine Reserve frei (`JARVIS_VRAM_RESERVE_MB`). Wird es knapp, gibt er nur im Leerlauf Speicher ab: erst Ollama entladen, dann die GPU-Stimme pausieren (Piper spricht), dann Whisper auf die CPU. Später holt er alles wieder zurück. Ein Gespräch unterbricht er nie. | *„Wie voll ist die Grafikkarte?“* · HUD: Zeile „GPU-Budget“ |
| **Skill Factory** | `skill_factory.py` | Gelernte Formulierungen sind zuerst ein **Entwurf**. Löst Claude dieselbe Formulierung zum 2. Mal auf dieselben Geräte auf, gilt sie ab dann von selbst, nach der Prüfung (Gerät vorhanden und schaltbar, keine Kollision mit Routinen; seit 23.11.2026 ohne Karte, `JARVIS_SKILL_AUTO=0` holt die Karte zurück). Fällt die Prüfung durch, kommt eine Karte. *„Schlafzimmerlicht im Schlafzimmer“* und *„Schlafzimmerlicht“* zählen als dieselbe Formulierung. Jede Version wird gespeichert und lässt sich zurücknehmen. | *„Was hast du gelernt?“*, *„Nimm die Regel Leselampe zurück“* |
| **Eigene Wörter** | `learning.py` → `words` | Deine Wörter für das, was Jarvis kennt: *„Mucke“* heißt Musik (eingebaut), *„Gedudel heißt Musik“*, *„Wenn ich Geklimper sage, meine ich Musik“*, *„Mit Schlafzimmerlicht meine ich die Stehlampe“*. Sagst du es selbst, gilt es sofort; merkt Claude eine Umschreibung (`learn_word`), gilt sie ab dem 2. Mal. Der Router liest jede Bitte mit ersetzten Wörtern, an Claude geht sie, wie du sie gesagt hast. Nie gelernt werden Wörter wie „nicht“, „an“, „aus“. | *„Vergiss Gedudel“*, *„Was hast du gelernt?“* |
| **Context Engine** | `context.py` | Fragt Zeit, Kalender, Wetter, Timer, fällige Pläne, Warnungen, PC und Haus parallel ab, mit Zeitlimit und Cache. Veraltete oder fehlende Quellen werden markiert. Jede LLM-Anfrage bekommt eine kurze „Lage“. | *„Wie sieht mein Tag aus?“* (lokal) |
| **Task Engine** | `tasks.py` | Prüfungen in Schritten (NAS, Pi, Netzwerk, PC, Smart Home, alles). Jeder Schritt hat Zeitlimit, Wiederholung und eigene Ergebnisprüfung, Abbruch ist jederzeit möglich. Am Ende gibt es einen Bericht mit Wiederherstellungsplan. Repariert wird **nie** automatisch. | *„Prüf mein NAS“*, *„Systemcheck“*, *„Brich die Prüfung ab“* |
| **Memory Intelligence** | `memory_intel.py` | Doppeltes wird nicht gespeichert. Ein Widerspruch (z. B. ein anderer Wohnort, ein anderes Datum) wird **nie** überschrieben, Jarvis fragt nach. Namen von Personen, Projekten und Geräten werden zu Links im Graphen. Herkunft „vermutet“ und ein Ablaufdatum pro Eintrag sind möglich. | *„Prüf mein Gedächtnis“* |
| **Monitoring** | `monitoring.py` | Speicherprognose für NAS, Systemplatte und Pi-Karte mit Datenbasis und Sicherheit. Wiederkehrende Ausfälle werden benannt. Gleiche Meldungen aus mehreren Quellen werden zusammengefasst, höchstens 6 gesprochene Hinweise pro Stunde. | *„Wann ist das NAS voll?“* |
| **Dokumentensuche** | `docsearch.py` | Lokaler Volltext-Index (SQLite FTS5) über die freigegebenen Ordner und `JARVIS_DOC_ROOTS`, mit Fundstelle und Position (bei PDF die Seite). | *„Was steht im Handbuch zum Flusensieb?“* |
| **Vision** | `vision.py` | Beschreibt den Bildschirm mit Claude, wenn die lokale Texterkennung nicht reicht (Aufbau, wo ein Knopf ist). Nur auf Nachfrage, mit **Karte je Bild**. Gesperrt bei Passwort-, Bank- und Chat-Fenstern. Das Bild geht ohne Werkzeuge an Claude und wird danach gelöscht. Ohne Claude bleibt Vision aus. | *„Wo finde ich in diesem Fenster die Einstellung?“* |

| Variable | Standard | Zweck |
|---|---|---|
| `JARVIS_RESOURCES`, `JARVIS_VRAM_RESERVE_MB`, `JARVIS_VRAM_HYSTERESIS_MB` | `1`, `1500`, `1000` | Resource Manager, freie Reserve, Abstand fürs Zurückholen |
| `JARVIS_TTS_VRAM_MB`, `JARVIS_WHISPER_VRAM_MB` | `4000`, `1800` | Bedarf der GPU-Stimme und von Whisper (Einstellung, keine Messung) |
| `JARVIS_OLLAMA_IDLE_S`, `JARVIS_OLLAMA_SMALL_MODEL` | `180`, leer | Ollama nach Leerlauf entladen; kleineres Modell bei knappem Speicher |
| `JARVIS_SKILL_MIN_SEEN` | `2` | Ab so vielen Wiederholungen wird ein Entwurf vorgeschlagen |
| `JARVIS_CONTEXT_TIMEOUT` | `4` | Zeitlimit je Kontextquelle in Sekunden |
| `JARVIS_TASK_STEP_TIMEOUT`, `JARVIS_TASK_MAX_RUNNING` | `45`, `2` | Zeitlimit je Prüfschritt, gleichzeitige Prüfungen |
| `JARVIS_FORECAST_WINDOW`, `JARVIS_FORECAST_WARN_DAYS` | `30`, `60` | Prognosezeitraum, Warnschwelle in Tagen |
| `JARVIS_DEDUP_SECONDS`, `JARVIS_SAY_PER_HOUR` | `1800`, `6` | Gleiche Meldung zusammenfassen, gesprochene Hinweise pro Stunde |
| `JARVIS_HOME_IGNORE` | Wechselrichter, Internet-Zugriffsschalter | Entities, die der Smart-Home-Check übergeht (Regex) |
| `JARVIS_DOCSEARCH`, `JARVIS_DOC_ROOTS`, `JARVIS_DOC_MAX_FILES`, `JARVIS_DOC_MAX_MB` | `1`, leer, `5000`, `20` | Dokumentensuche, weitere Ordner, Grenzen |
| `JARVIS_VISION`, `JARVIS_VISION_MODEL`, `JARVIS_VISION_MAX_WIDTH` | `1`, `sonnet`, `1600` | Bildbeschreibung an/aus, Modell, maximale Bildbreite |

Lokale Daten (in `.gitignore`): `logs/tasks.json`, `logs/metrics_daily.json`, `logs/docindex.sqlite`, `config/learned.history.jsonl`.

## Lernfähige Module

Vier Module laufen im Hintergrund, jedes in einer eigenen Datei. Für alle gilt:
- **Keine Arbeitsthemen:** Was nach Arbeit aussieht, wird weder protokolliert noch ausgewertet oder gespeichert (`privacy.py`, eigene Begriffe in `JARVIS_WORK_TERMS`). Das gilt auch für das Gesprächsprotokoll und für `memory_save`.
- **Änderungen nur mit Karte:** Hintergrundjobs ändern nichts selbst. Sie legen einen Vorschlag ab (`proposals.py`), Jarvis erwähnt ihn im nächsten Gespräch, erklärt auf Deutsch, was passiert und warum, und erst die Bestätigungskarte (`proposal_accept`) führt ihn aus. Die Erklärung steht auch auf der Karte.
- **Erst der Kalender, dann der Vorschlag:** Bevor Jarvis einen Termin zum Eintragen vorschlägt oder selbst einträgt (`calendar_add`, Termine aus Mails, Lieferungen), liest der Code den Kalender für diesen Tag (`icloud_calendar.check`). Steht dort schon ein Termin mit ähnlichem Titel, kommt kein Vorschlag und keine Karte; überschneidet er sich mit einem anderen, steht das auf der Karte und in der Ansage.

| Modul | Datei | Was es tut | Wann |
|---|---|---|---|
| **Lernschleife** | `reflection.py` | Bewertet nach jedem Gespräch, was gut lief und was korrigiert wurde, und schreibt das in die Notiz **Lernprotokoll**. Verdichtet die Woche zu Regeln; bestätigte Regeln stehen in **Vorlieben** unter „Gelernte Regeln“ und gelten ab dann in jedem Gespräch. *„Streich die Regel …“* entfernt eine wieder. | 30 min nach dem letzten Wortwechsel; Regeln sonntags ab 19 Uhr |
| **Wochenrückblick** | `weekly_review.py` | Holt täglich Schlaf, Schritte, Stress, Body Battery und Golfrunden von Garmin, sonntags Rückblick mit Vergleich zur Vorwoche und Mustern (im Code berechnet, mit Anzahl der Tage). Essenszeiten, Alkohol und Kaffee notiert Jarvis, wenn man sie sagt (*„Hab um 22 Uhr gegessen“*). Notiz: **Gesundheit/Wochenrückblick JJJJ-KWnn** | Abruf ab 9 Uhr; Rückblick sonntags ab 18 Uhr |
| **Gesundheit über Monate** (seit 22.11.2026) | `health_history.py` | Jeder Garmin-Tag bleibt für immer in `logs/health_daily.json` (seit 22.11. auch Ruhepuls-Variabilität HRV und Intensitätsminuten), täglich gespiegelt nach `vault/Daten/gesundheit_tageswerte.json`, damit er mit dem Vault auf die NAS geht. Für jeden abgeschlossenen Monat eine Notiz, die nie verfällt: Monatsschnitt, Vergleich mit Vormonat und Vorjahresmonat, Muster über alle bisherigen Daten (je mindestens 8 Tage mit und ohne, mit Anzahl), dazu alle Tageswerte als Tabelle. Werkzeug `health_history` für Fragen wie *„Wie hat sich mein Schlaf seit dem Sommer entwickelt?“* oder *„Was fällt dir an meinen Werten auf?“*: Monatswerte, Trend der letzten 30 gegen die 90 Tage davor, Muster. Nur Häufungen, keine Diagnose. Notiz: **Gesundheit/Monatsrückblick JJJJ-MM** | täglich nach dem Abruf; Notiz ab dem 1. für den Vormonat |
| **Homelab-Beobachter** | `homelab_watch.py` | Home Assistant, Pi (Dienste, Container, Temperatur, Speicherkarte, Last), NAS und wichtige Geräte aus `config/homelab.json`. Meldet Ausfälle erst nach zwei Prüfungen, einmal pro Vorfall plus Entwarnung, nachts nur Kritisches, auffällige Werte nach festen Grenzen und nach einer Lernwoche auch gegen die eigenen Normalwerte. Neue WLAN-Geräte meldet weiterhin der bestehende Wächter. 0 Tokens. | alle 5 Minuten |
| **Vorschläge** | `suggestions.py` | Schlägt eine neue Fähigkeit vor, die zu den Gewohnheiten der letzten zwei Wochen passt, mit Begründung. Routinen und Erinnerungen richtet er nach der Karte selbst ein; was neuen Code bräuchte, wird nur notiert. Liste mit Status in der Notiz **Vorschläge**. | dienstags und freitags 18:30 |

Hintergrundjobs nutzen Claude Haiku (`JARVIS_BACKGROUND_MODEL`) als eigenen kurzen Aufruf, ohne Werkzeuge und ohne den Gesprächsablauf zu blockieren; ist Claude am Limit, nur Groq oder Ollama (nie Gemini). Verbrauch steht in `logs/usage.jsonl` als `background:…`, geschätzt 30–60k Tokens pro Woche.

| Variable | Standard | Zweck |
|---|---|---|
| `JARVIS_WORK_TERMS` | leer | Eigene Arbeitsbegriffe (Firma, Kollegen, Kunden, Projekte), kommagetrennt |
| `JARVIS_REFLECT`, `JARVIS_REVIEW`, `JARVIS_HOMELAB`, `JARVIS_SUGGEST` | `1` | Modul an/aus |
| `JARVIS_REFLECT_IDLE_MIN`, `JARVIS_REFLECT_WEEK_HOUR`, `JARVIS_MAX_RULES` | `30`, `19`, `20` | Lernschleife |
| `JARVIS_HEALTH_MONTHLY`, `JARVIS_HEALTH_BACKFILL` | `1`, `30` | Monatsrückblicke an/aus; so viele Tage holt Jarvis rückwirkend nach, wenn er länger aus war |
| `JARVIS_REVIEW_HOUR`, `JARVIS_LATE_MEAL`, `JARVIS_PATTERN_DAYS` | `18`, `21:00`, `42` | Wochenrückblick |
| `JARVIS_HOMELAB_SECONDS`, `JARVIS_HOMELAB_CONFIRM`, `JARVIS_HOMELAB_MAX_PER_DAY` | `300`, `2`, `2` | Beobachter; Geräte und Grenzen in `config/homelab.json` (Vorlage `config/homelab.example.json`) |
| `JARVIS_SUGGEST_DAYS`, `JARVIS_SUGGEST_TIME` | `1,4`, `18:30` | Vorschläge (Montag = 0) |
| `JARVIS_BACKGROUND_MODEL`, `JARVIS_PROPOSAL_DAYS` | `haiku`, `7` | Modell der Hintergrundjobs, Verfall offener Vorschläge |

Lokale Daten (alle in `.gitignore`): `logs/health_daily.json`, `logs/proposals.json`, `logs/homelab_baseline.json`, `config/homelab.json`.

## Gedächtnis

```
vault/
├─ Erinnerungen/     Profil · Befehle · Vorlieben · Websites · Wissen · Netzwerk · Smart Home
│  ├─ Personen/      eine Notiz pro Person
│  ├─ Projekte/      eine Notiz pro Vorhaben
│  └─ Netzwerk-Geräte/   automatisch vom Netzwerk-Wächter angelegt
├─ Gespraeche/       Tagesprotokolle (automatisch)
└─ Papierkorb/       abgelaufene Notizen, nach 30 Tagen gelöscht
```

- **Obsidian-kompatibel:** Frontmatter mit `type`, `wichtigkeit` und optional `ablauf`, Verknüpfungen per `[[Wikilink]]`. Daraus entsteht der 3D-Graph im HUD.
- **Gezielter Abruf statt Komplett-Kontext:** Im Prompt stehen nur Profil und Befehle. Alles andere holt Jarvis über `memory_search` (Volltext, gewichtet) und `memory_read`.
- **Selbstständiges Merken** über `memory_save`, ohne dass man „merk dir“ sagen muss.
- **Merken nach dem Gespräch (seit 10.11.2026):** Die Lernschleife (`reflection.py`) sucht 30 Minuten nach dem letzten Wortwechsel im selben Aufruf bis zu drei dauerhafte Fakten heraus, die **du selbst** gesagt hast (Menschen, Vorlieben, Termine, Hobbys), und speichert sie ohne Karte über denselben Weg wie `memory_save`: Doppeltes wird übersprungen, ein Widerspruch nie überschrieben, Arbeitsthemen bleiben draußen, Herkunft „abgeleitet“ mit Datum. Erlaubte Notizen: Profil, Vorlieben, Termine, Wissen, Golf, Gesundheit, Personen/…, Projekte/… (nie Befehle, Websites oder Smart Home). Fernsehton (englische Sätze) zählt nicht als Gespräch. Jeder Eintrag steht im **Lernprotokoll** als „Gemerkt“ oder „Nicht gemerkt“; *„Vergiss, dass …“* nimmt ihn wieder heraus. Abschalten: `JARVIS_REMEMBER=0`.
- **Suchindex (seit 10.11.2026):** `memory_index.py` hält einen SQLite-FTS5-Index (`logs/memory_index.sqlite`) über alle Notizen und **jeden einzelnen Wortwechsel** mit Datum. `memory_search` fragt zuerst den Index (bm25, Fakten vor Gesprächen, neuere Gespräche vor älteren, Umlaute und Wortanfänge passen). Wortwechsel bleiben im Index, auch wenn das Tagesprotokoll nach 30 + 30 Tagen gelöscht wird; so findet *„Was hab ich dir mal zu … gesagt?“* auch Monate Altes.
- **Suche nach Bedeutung (seit 26.11.2026):** `memory_vec.py` legt neben den Wortindex für jede Notiz (in Absätzen von etwa 700 Zeichen) und jeden Wortwechsel einen Vektor (`logs/memory_vec.sqlite`). Das Modell `embeddinggemma` (622 MB, Google) läuft lokal in Ollama auf dem Server, nichts verlässt das Haus. `memory_search` mischt seitdem die Wort- und die Bedeutungstreffer gleichberechtigt (Reciprocal Rank Fusion), Claude wählt daraus aus. So findet *„Wie lief mein letztes Golftraining?“* die Notiz Golf und eine Scorekarte statt „letztes Update“, und Namen wie „Fritzbox“ findet weiter die Wortsuche. Eine Suche dauert etwa 0,1 s. Neues wird alle 10 Minuten nachgezogen (rund 0,1 s Rechenzeit pro Abschnitt, der erste Aufbau mit 1452 Abschnitten dauerte 2 Minuten). Ein anderes Modell (`JARVIS_EMBED_MODEL`) bettet alles von selbst neu ein. Ist Ollama weg, sucht Jarvis wie vorher nur nach Wörtern. Bewusst nicht automatisch in jeder Antwort: Wiederholte Befehle passen am besten zu ihren alten Kopien („Wie wird das Wetter morgen?“ 0,58 zur Vorhersage von letzter Woche), echte Themen liegen niedriger (0,38–0,46). Ein automatisches Einblenden würde also vor allem alte Antworten wiederholen. Vergleich beider Suchen: `.venv/bin/python scripts/memory_vec_probe.py "Frage" …`. Aus: `JARVIS_MEMORY_VEC=0`.
- **Tagesrückblick (seit 27.11.2026):** `day_digest.py` fasst ab 4 Uhr nachts die Gespräche jedes fertigen Tages in 2 bis 6 Punkten zusammen, dazu höchstens 3 Dinge, die offen geblieben sind. Das Ergebnis ist eine eigene Notiz `vault/Tagesrueckblicke/Tag <Datum>.md`. Grundlage sind die Wortwechsel im Index, also auch Tage, deren Protokoll schon gelöscht ist. Kurze Befehle wie „Licht an“ werden nur gezählt, Arbeitsthemen und Links kommen nicht hinein. Die Notizen bleiben dauerhaft. `memory_search` findet sie nach Wort und Bedeutung, und *„Worüber haben wir gestern gesprochen?“* liest jetzt die Themen vor statt der ersten Wörter jedes Wortwechsels. Es ist eine Zusammenfassung, keine gesagte Tatsache, darum landet sie nicht in `Erinnerungen/` und nicht im Systemprompt. Modell: Claude Haiku über `background.ask`, wie beim Lernen aus Gesprächen, also ein Aufruf pro Nacht. Gemessen am 27.11.2026: Das lokale qwen2.5:7b brauchte auf der Server-CPU eine Minute pro Tag, übersah die eigentlichen Themen und schrieb das Beispiel aus der Anweisung ab. Haiku brauchte 10 bis 17 s und traf die Themen. `JARVIS_DIGEST_LOCAL=1` fasst trotzdem nur lokal zusammen; dann bleibt jeder Punkt nur, wenn seine Wörter im Protokoll stehen. Ändern sich die Wortwechsel eines Tages, wird er neu zusammengefasst. Probelauf: `.venv/bin/python scripts/day_digest_probe.py --pending 2026-11-26`. Aus: `JARVIS_DAY_DIGEST=0`.
- **Speicher auf dem NAS (seit 10.11.2026):** Einmal am Tag legt `memory_nas.py` den ganzen Vault als `vault-JJJJ-MM-TT.zip` und den Index auf das NAS (`JARVIS_MEMORY_NAS_DIR`, Standard `/home/Jarvis-Gedaechtnis`, über die File-Station-API mit `SYNOLOGY_URL`/`SYNOLOGY_USER`/`SYNOLOGY_PASSWORD`), 90 Tagesstände bleiben. Die Arbeitskopie bleibt auf dem PC: SQLite über eine Netzwerkfreigabe geht kaputt, und Jarvis soll sich auch erinnern, wenn das NAS schläft. Ist das NAS nicht erreichbar, versucht er es stündlich neu.
- **Wochenrückblick des Gemerkten:** Sonntags ab 18:30 zählt Jarvis auf, was er sich in der Woche selbst gemerkt hat (`memory_weekly.py`, nur wenn es etwas gibt). Zwei Tage lang reicht *„passt“* oder *„streich Nummer 2“* bzw. *„streich das mit Anna“*; der Eintrag wandert in den Papierkorb. *„Was hast du dir diese Woche gemerkt?“* geht jeden Tag. Gestrichen werden kann so nur, was er selbst gespeichert hat; alles andere bleibt bei *„Vergiss …“* mit Karte.
- **Prüfung der NAS-Ablage:** Mittwochs lädt Jarvis das neueste Zip und den Index wieder herunter und öffnet beide (Zip-Test, SQLite-Integritätsprüfung, Erinnerungen vorhanden, Index nicht leer). Schlägt das fehl oder ist die letzte Sicherung älter als 48 Stunden (`JARVIS_MEMORY_NAS_STALE_H`), meldet der Homelab-Wächter das wie einen Ausfall, einmal plus Entwarnung.
- **Wiederherstellen:** `memory_index.sqlite` vom NAS nach `logs/` kopieren und das neueste `vault-….zip` nach `vault/` entpacken, dann Jarvis neu starten.
- **Vergessen mit System:** Ablaufdaten, dann der Papierkorb, dann die Löschung.
