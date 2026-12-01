"""golf_training: the Trackman coach's summary from the PC, spoken locally — no PC, no network, no Claude."""
import isolate  # noqa: F401  (must come first)
import datetime as dt
import json
import os
import unittest

import golf_training as gt
import memory
import memory_index as mi
import router

TODAY = dt.date.today()
D1 = (TODAY - dt.timedelta(days=3)).isoformat()
D2 = (TODAY - dt.timedelta(days=1)).isoformat()


def target(label, value, ok, goal="mindestens 1"):
    return {"label": label, "area": "Kontakt", "value": value, "goal": goal, "ok": ok}


DATA = {
    "updated": f"{D2}T21:10:00Z", "coach_date": D2,
    "fazit": "Für Handicap 25 hast du viel Tempo. Schläge verlierst du durch den Kontakt. Der Rest ist Feinarbeit.",
    "baustellen": ["Kontakt vor Tempo: 80-Prozent-Schwung", "Eisen: von innen kommen", "Driver: kleines Tee"],
    "days": [
        {"day": D1, "label": "Trainerstunde Musterclub", "shots": 21, "rounds": [], "driver_carry": None,
         "targets": [target("Eisen Club Path Ø", "1,5°", True)]},
        {"day": D2, "label": "Simulator, 2 Runden", "shots": 161, "driver_carry": 221,
         "rounds": [{"course": "Bonnie Briar Country Club", "gross": 93, "to_par": 22}],
         "targets": [target("Driver Smash Ø", "1,41", False), target("Driver Abflug Ø", "11,7°", True),
                     target("Driver Spin Ø", "2.654 rpm", True)]},
    ],
}


class Base(unittest.TestCase):
    def setUp(self):
        if not any(d.name.startswith("jarvis-test-") for d in gt.PATH.resolve().parents):
            raise RuntimeError(f"{gt.PATH} is not in a test folder — real data at risk")
        gt.PATH.parent.mkdir(parents=True, exist_ok=True)
        gt.PATH.write_text(json.dumps(DATA), encoding="utf-8")

    def tearDown(self):
        gt.PATH.unlink(missing_ok=True)
        (memory.MEMORY_DIR / gt.NOTE).unlink(missing_ok=True)

    def say(self, text):
        out = router.route(text)
        self.assertEqual(out["kind"], "local", f"{text!r} ging ans LLM")
        return out["reply"]


class Spoken(Base):
    def test_last_training(self):
        reply = self.say("Wie war mein Training?")
        self.assertIn("Simulator, 2 Runden: 161 Schläge", reply)
        self.assertIn("221 Meter", reply)
        self.assertIn("Bonnie Briar Country Club mit 93 Schlägen", reply)
        self.assertIn("2 von 3", reply)
        self.assertIn("Driver Abflug und Driver Spin", reply)
        self.assertIn("Der Coach meint: „Für Handicap 25 hast du viel Tempo.", reply)

    def test_wordings(self):
        for text in ("Wie lief das Golftraining?", "Wie war das letzte Training im Simulator?",
                     "Jarvis, wie ist mein Training gelaufen?", "Wie war die Trainerstunde?"):
            self.assertIn("Schläge", self.say(text), text)

    def test_a_named_day(self):
        weekday = ("montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag")[
            dt.date.fromisoformat(D1).weekday()]
        reply = self.say(f"Wie war mein Training am {weekday}?")
        self.assertIn("Trainerstunde Musterclub: 21 Schläge", reply)
        self.assertNotIn("Coach meint", reply)               # the fazit belongs to the newest day
        self.assertIn("kein Training", gt.handle(router._norm("Wie war mein Training vor 20 Tagen?")))
        d = dt.date.fromisoformat(D1)
        self.assertIn("Trainerstunde Musterclub", self.say(f"Wie war das Training am {d.day}.{d.month}.?"))
        self.assertIn("Trainerstunde Musterclub", self.say("Wie war die letzte Trainerstunde?"))

    def test_what_to_practice(self):
        reply = self.say("Was soll ich beim Golf als Nächstes üben?")
        self.assertIn("Kontakt vor Tempo", reply)
        self.assertIn("Driver: kleines Tee", reply)
        self.assertIn("Sein Fazit", reply)
        self.assertIn("Kontakt vor Tempo", self.say("Was sagt der Golf-Coach?"))

    def test_other_things_stay_out(self):
        for text in ("Wie war mein Krafttraining?", "Wie wird das Golfwetter morgen?", "Was soll ich heute kochen?",
                     "Wie war das Wetter beim Laufen?"):
            self.assertIsNone(gt.handle(router._norm(text)), text)

    def test_no_file_yet(self):
        gt.PATH.unlink()
        self.assertIn("noch keine Daten", self.say("Wie war mein Training?"))


class Note(Base):
    def test_note_for_memory_search(self):
        self.assertTrue(gt.sync_note())
        self.assertFalse(gt.sync_note())                    # unchanged file: nothing to do
        text = (memory.MEMORY_DIR / gt.NOTE).read_text(encoding="utf-8")
        self.assertIn("- erreicht: Driver Abflug Ø 11,7° (Ziel mindestens 1)", text)
        self.assertIn("- Runde Bonnie Briar Country Club: 93 Schläge (+22)", text)
        self.assertLess(text.index(D2), text.index(D1))     # newest first
        self.assertNotIn("Driver Abflug", memory.core_memory())   # on demand: only its name in every prompt
        mi._LAST["scan"] = 0.0
        self.assertTrue(any("Trackman" in h["title"] for h in mi.search("Driver Abflug")))

    def test_new_file_rewrites_the_note(self):
        gt.sync_note()
        note = memory.MEMORY_DIR / gt.NOTE
        os.utime(note, (note.stat().st_atime, note.stat().st_mtime - 60))
        self.assertTrue(gt.sync_note())


if __name__ == "__main__":
    unittest.main()
