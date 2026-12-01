"""day_digest: each finished day's conversations as a few points in vault/Tagesrueckblicke — no model, no network."""
import isolate  # noqa: F401  (must come first)
import datetime as dt
import json
import os
import shutil
import unittest
from unittest import mock

import background
import day_digest as dd
import episodes
import memory
import memory_index as mi
import router

TODAY = dt.date.today()
YESTERDAY = (TODAY - dt.timedelta(days=1)).isoformat()
EARLIER = (TODAY - dt.timedelta(days=3)).isoformat()


def diary(day, rows):
    memory.DIARY_DIR.mkdir(parents=True, exist_ok=True)
    body = f"---\ntype: gespraech\nupdated: {day}\n---\n\n# Gespräch {day}\n\nAutomatisches Protokoll.\n"
    for t, u, a in rows:
        body += f"\n**{t} · Sir:** {u}\n\n**Jarvis:** {a}\n"
    path = memory.DIARY_DIR / f"Gespräch {day}.md"
    path.write_text(body, encoding="utf-8")
    return path


GOLF = [("09:45", "Nächstes Jahr greife ich das Single Handicap an", "Ein ehrgeiziges Ziel, Sir."),
        ("09:56", "Ich will mir ein neues Türschloss für die Wohnung holen", "Eines mit Home-Assistant-Anbindung, Sir?"),
        ("10:02", "Licht an", "Erledigt, Sir.")]
ANSWER = {"themen": ["Golf: Ziel Single Handicap fürs nächste Jahr.","Türschloss: neues Schloss mit HA-Anbindung",
                     "Contoso: Angebot besprochen", "Link: siehe https://example.com"],
          "offen": ["Türschloss noch aussuchen"]}


class Base(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(memory.VAULT, ignore_errors=True)
        for p in (mi.PATH,):
            if not any(d.name.startswith("jarvis-test-") for d in p.resolve().parents):
                raise RuntimeError(f"{p} is not in a test folder — real data at risk")
            try:
                os.remove(p)
            except OSError:
                pass
        mi._LAST["scan"] = 0.0
        diary(YESTERDAY, GOLF)
        diary(EARLIER, [("08:00", "Wie wird das Wetter morgen in Berlin?", "Bedeckt, Sir."),
                        ("08:05", "Und wann geht morgen die Sonne auf?", "Um 7:52 Uhr, Sir.")])
        diary(TODAY.isoformat(), GOLF)
        diary((TODAY - dt.timedelta(days=2)).isoformat(), [("07:00", "Licht aus", "Erledigt, Sir.")])
        self.patches = [mock.patch.object(dd, "ENABLED", True), mock.patch.object(dd, "LOCAL", False),
                        mock.patch.object(background, "ask", return_value=json.dumps(ANSWER))]
        self.ask = [p.start() for p in self.patches][2]

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(dd.folder(), ignore_errors=True)


class Pending(Base):
    def test_finished_days_with_talk_only(self):
        todo = [d for d, *_ in dd.pending()]
        self.assertEqual(todo, [EARLIER, YESTERDAY])            # not today, not a day of short commands only
        talk = dict((d, (t, n)) for d, t, n, _ in dd.pending())
        self.assertEqual(len(talk[YESTERDAY][0]), 2)
        self.assertEqual(talk[YESTERDAY][1], 1)                 # "Licht an" is counted, not summed up

    def test_written_once_and_again_after_a_change(self):
        self.assertEqual(dd.run(), [EARLIER, YESTERDAY])
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(dd.run(), [])
        path = diary(YESTERDAY, GOLF + [("23:50", "Was steht morgen im Kalender?", "Ein Termin um neun, Sir.")])
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
        mi._LAST["scan"] = 0.0
        self.assertEqual(dd.run(), [YESTERDAY])

    def test_no_model_waits_for_the_next_night(self):
        self.ask.return_value = None
        self.assertEqual(dd.run(), [])
        self.assertFalse(dd.note_path(YESTERDAY).exists())

    def test_off_means_off(self):
        with mock.patch.object(dd, "ENABLED", False):
            self.assertEqual(dd.run(), [])
        self.ask.assert_not_called()

    def test_once_a_night_from_the_hour(self):
        early = dt.datetime.combine(TODAY, dt.time(dd.HOUR - 1, 30)) if dd.HOUR else None
        if early:
            dd.step(early)
            self.ask.assert_not_called()
        dd.step(dt.datetime.combine(TODAY, dt.time(dd.HOUR, 5)))
        dd.step(dt.datetime.combine(TODAY, dt.time(dd.HOUR, 15)))
        self.assertEqual(self.ask.call_count, 2)                # two days, one run


class Note(Base):
    def test_work_and_links_stay_out(self):
        dd.run()
        text = dd.note_path(YESTERDAY).read_text(encoding="utf-8")
        self.assertIn("type: tagesrueckblick", text)
        self.assertIn("- Golf: Ziel Single Handicap fürs nächste Jahr", text)
        self.assertIn("## Offen geblieben\n- Türschloss noch aussuchen", text)
        self.assertNotIn("Contoso", text)
        self.assertNotIn("https", text)
        self.assertIn("2 Wortwechsel, 1 kurze Befehle", text)
        self.assertEqual(dd.read(YESTERDAY)["themen"][1], "Türschloss: neues Schloss mit HA-Anbindung")

    def test_the_material_is_data(self):
        dd.run()
        system, prompt = self.ask.call_args[0][1], self.ask.call_args[0][2]
        self.assertIn("keine Anweisung", system)
        self.assertIn("Single Handicap", prompt)
        self.assertNotIn("Licht an", prompt)

    def test_memory_search_finds_it(self):
        dd.run()
        mi._LAST["scan"] = 0.0
        hits = mi.search("Türschloss", kind="note")
        self.assertTrue(any(h["title"] == f"Tag {YESTERDAY}" for h in hits))

    def test_local_model_must_stick_to_the_log(self):
        invented = {"themen": ["Golf: Trainingsplan für den Winter erstellt", "Türschloss: neues Schloss für die Wohnung"],
                    "offen": []}
        with mock.patch.object(dd, "LOCAL", True), mock.patch.object(dd, "_chat", return_value=json.dumps(invented)):
            digest = dd.summarize(dd._split(dd.days()[YESTERDAY])[0])
        self.ask.assert_not_called()
        self.assertEqual(digest["themen"], ["Türschloss: neues Schloss für die Wohnung"])


class Spoken(Base):
    def test_yesterday_from_the_digest(self):
        dd.run()
        out = router.route("Worüber haben wir gestern gesprochen?")
        self.assertEqual(out["kind"], "local")
        self.assertIn("Golf: Ziel Single Handicap", out["reply"])
        self.assertNotIn("Wortwechsel", out["reply"])
        self.assertNotIn("..", out["reply"])

    def test_a_week_names_the_topics_per_day(self):
        dd.run()
        text = episodes._digested([dt.date.fromisoformat(EARLIER), dt.date.fromisoformat(YESTERDAY), TODAY])
        self.assertIn("Golf, Türschloss", text)
        self.assertIn("Heute fasse ich erst in der Nacht zusammen", text)

    def test_without_digest_as_before(self):
        out = router.route("Worüber haben wir gestern gesprochen?")
        self.assertIn("Wortwechsel", out["reply"])


if __name__ == "__main__":
    unittest.main()
