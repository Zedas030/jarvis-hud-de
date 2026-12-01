"""health_history: months of Garmin days are kept, summed up per month for good, and handed to the model."""
import datetime as dt
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import health_history as hh  # noqa: E402
import jarvis_mcp  # noqa: E402
import memory  # noqa: E402
import policy  # noqa: E402
import router  # noqa: E402
import weekly_review as wr  # noqa: E402


def day(score, steps, rhr=60, hrv=None, late=False):
    r = {"sleep_s": 7 * 3600, "sleep_score": score, "deep_s": 3600, "steps": steps, "rhr": rhr, "stress": 40,
         "bb_high": 70, "golf": {"rounds": 0, "minutes": 0}}
    if hrv is not None:
        r["hrv"] = hrv
    r["log"] = [{"kind": "essen", "what": "Pizza", "at": "22:30"}] if late else         [{"kind": "essen", "what": "Abendessen", "at": "19:00"}]
    return r


def store(start, n, fn):
    return {(start + dt.timedelta(days=i)).isoformat(): fn(i) for i in range(n)}


class Months(unittest.TestCase):
    def setUp(self):
        # October bad, November better; late dinners every third day spoil the night after
        self.d = store(dt.date(2026, 10, 1), 31, lambda i: day(60, 6000, rhr=63, hrv=40, late=i % 3 == 0))
        self.d.update(store(dt.date(2026, 11, 1), 30, lambda i: day(72, 9000, rhr=59, hrv=48, late=i % 3 == 0)))
        for k in list(self.d):                    # the night after a late dinner is 12 points worse
            prev = (dt.date.fromisoformat(k) - dt.timedelta(days=1)).isoformat()
            if any(e["at"] >= "21:00" for e in (self.d.get(prev) or {}).get("log") or []):
                self.d[k]["sleep_score"] -= 12

    def test_month_against_the_month_before(self):
        _, text = hh.month_facts(self.d, 2026, 11)
        self.assertIn("November 2026: Garmin-Daten an 30 Tagen.", text)
        self.assertIn("Ruhepuls 59 Schläge statt 63 Schläge im Oktober (besser)", text)
        self.assertIn("HRV 48 ms statt 40 ms im Oktober (besser)", text)
        self.assertIn("Schritte 9000 statt 6000 im Oktober (besser)", text)
        self.assertIn("Nach Tagen mit spätes Essen", text)          # the pattern, with its counts
        self.assertRegex(text, r"\(\d+ gegen \d+ Nächte\)")

    def test_same_month_last_year(self):
        self.d.update(store(dt.date(2025, 11, 1), 30, lambda i: day(80, 12000)))
        _, text = hh.month_facts(self.d, 2026, 11)
        self.assertIn("im November 2025 (schlechter)", text)

    def test_notes_never_expire_and_are_written_once(self):
        for f in (memory.MEMORY_DIR / "Gesundheit").glob("Monatsrückblick*"):
            f.unlink()
        done = hh.catch_up(dt.date(2026, 12, 2), self.d)
        self.assertEqual(done, ["2026-10", "2026-11"])
        note = hh.note_path(2026, 11).read_text(encoding="utf-8")
        self.assertNotIn("ablauf:", note)
        self.assertIn("| 15. | 7,0 |", note)                         # the raw days are in the vault
        self.assertIn("Pizza 22:30", note)
        self.assertEqual(hh.catch_up(dt.date(2026, 12, 2), self.d), [])
        self.assertNotIn("2026-12", hh.catch_up(dt.date(2026, 12, 20), dict(self.d, **{"2026-12-01": day(70, 8000)})))

    def test_the_tool(self):
        text = hh.history_text(3, dt.date(2026, 12, 1), self.d)
        self.assertIn("Gespeichert: 61 Tage seit 01.10.2026", text)
        self.assertIn("- November 2026, 30 Tage:", text)
        self.assertLess(text.index("November 2026"), text.index("Oktober 2026"))
        self.assertIn("Letzte 30 Tage gegenüber den 90 davor", text)
        self.assertIn("health_history", jarvis_mcp.GROUPS["health"])
        self.assertEqual(policy.ACTIONS["health_history"] if hasattr(policy, "ACTIONS") else "READ", "READ")

    def test_too_little_for_a_trend(self):
        d = store(dt.date(2026, 11, 20), 5, lambda i: day(70, 8000))
        self.assertIn("noch zu kurz", hh.trends(d, dt.date(2026, 11, 25)))

    def test_mirror_into_the_vault(self):
        wr.DATA.write_text(json.dumps({"2026-11-01": day(70, 8000)}), encoding="utf-8")
        self.assertTrue(hh.mirror())
        self.assertEqual(json.loads(hh.MIRROR.read_text(encoding="utf-8")), {"2026-11-01": day(70, 8000)})


class Fetch(unittest.TestCase):
    def test_hrv_and_intensity_minutes(self):
        g = unittest.mock.Mock()
        g.get_sleep_data.return_value = {}
        g.get_stats.return_value = {"totalSteps": 9000, "moderateIntensityMinutes": 20, "vigorousIntensityMinutes": 10}
        g.get_activities_by_date.return_value = []
        g.get_hrv_data.return_value = {"hrvSummary": {"lastNightAvg": 47}}
        rec = wr.fetch_day(g, "2026-11-21")
        self.assertEqual((rec["hrv"], rec["intensity_min"], rec["steps"]), (47, 40, 9000))
        g.get_hrv_data.side_effect = RuntimeError("no HRV on this watch")
        self.assertNotIn("hrv", wr.fetch_day(g, "2026-11-21"))

    def test_daily_step_runs_the_long_view(self):
        with unittest.mock.patch.object(wr, "fetch"), unittest.mock.patch.object(hh, "after_fetch") as after, \
                unittest.mock.patch.object(wr.background, "claim", side_effect=lambda job, key: job == "health-fetch"):
            wr.step(dt.datetime(2026, 12, 1, 10, 0))
        after.assert_called_once_with(dt.date(2026, 12, 1))

    def test_month_questions_reach_the_health_tools(self):
        self.assertIn("health", router.route("Wie hat sich meine Gesundheit seit dem Sommer entwickelt?")["groups"])
        self.assertIn("health", router.route("Wie war mein Ruhepuls im Oktober?")["groups"])


if __name__ == "__main__":
    unittest.main()
