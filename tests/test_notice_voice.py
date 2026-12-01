"""A notice no HUD tab read out is said by the server in the user's room — once, by one speaker."""
import isolate  # noqa: F401 — first: moves state, vault, logs and config into a temp folder

import time
import unittest
from unittest import mock

import events
import notice_voice


class NoticeVoice(unittest.TestCase):
    def setUp(self):
        with events._COND:
            events._LOG.clear()
            del events._SPOKEN[:]
        events.LOCAL[0] = 0
        notice_voice._TOLD.clear()
        self.said = []
        self.target = "notify.alexa_media_echo"
        for p in (mock.patch.object(events, "quiet_now", lambda now=None: False),
                  mock.patch.object(notice_voice, "GRACE_S", 8.0),
                  mock.patch.object(notice_voice, "_busy", lambda: False),
                  mock.patch.object(notice_voice.sonos, "configured", lambda: True),
                  mock.patch.object(notice_voice.sonos, "resolve", lambda eid: self.target),
                  mock.patch.object(notice_voice.sonos, "label", lambda eid: "Echo Wohnzimmer"),
                  mock.patch.object(notice_voice, "_say", lambda target, text: self.said.append((target, text)))):
            p.start()
            self.addCleanup(p.stop)

    def publish(self, text="Sir, der 3D-Druck ist fertig.", etype="say", **extra):
        ev = events.publish(etype, text, **extra)
        return ev["at"]

    def test_unclaimed_notice_is_said_in_the_room_after_the_grace(self):
        at = self.publish()
        self.assertEqual(notice_voice.check(at + 3), [])                 # the HUD still has its chance
        self.assertEqual(notice_voice.check(at + 9), ["Sir, der 3D-Druck ist fertig."])
        self.assertEqual(self.said, [("notify.alexa_media_echo", "Sir, der 3D-Druck ist fertig.")])
        self.assertEqual(notice_voice.check(at + 12), [])                # once

    def test_hud_that_spoke_it_keeps_the_server_quiet(self):
        at = self.publish()
        self.assertTrue(events.spoken("Sir, der 3D-Druck ist fertig.", "hud"))
        self.assertEqual(notice_voice.check(at + 9), [])
        self.assertEqual(self.said, [])

    def test_late_hud_is_told_it_was_said_already(self):
        at = self.publish()
        notice_voice.check(at + 9)
        self.assertFalse(events.spoken("Sir, der 3D-Druck ist fertig.", "hud"))
        self.assertTrue(events.spoken("Eine ganz normale Antwort.", "hud"))      # no notice: never held back

    def test_shown_only_notices_stay_silent(self):
        at = self.publish(silent=True)
        self.assertEqual(notice_voice.check(at + 9), [])

    def test_no_room_speaker_leaves_it_to_a_hud(self):
        self.target = ""
        at = self.publish()
        self.assertEqual(notice_voice.check(at + 9), [])
        self.assertTrue(events.spoken("Sir, der 3D-Druck ist fertig.", "hud"))   # the PC may still say it

    def test_conversation_at_the_hud_makes_it_wait(self):
        at = self.publish()
        with mock.patch.object(notice_voice, "_busy", lambda: True):
            self.assertEqual(notice_voice.check(at + 9), [])
        self.assertEqual(len(notice_voice.check(at + 20)), 1)

    def test_stale_notice_is_not_said(self):
        at = self.publish()
        self.assertEqual(notice_voice.check(at + 600), [])

    def test_alarm_waits_for_the_ringing_hud_but_not_without_one(self):
        at = self.publish("Sir, Ihr Timer ist abgelaufen.", etype="alarm", priority="alarm")
        events.LOCAL[0] = 1
        self.assertEqual(notice_voice.check(at + 30), [])                # the tab on the PC is still ringing
        self.assertEqual(len(notice_voice.check(at + 61)), 1)
        at = self.publish("Sir, Ihr Wecker.", etype="alarm", priority="alarm")
        events.LOCAL[0] = 0
        self.assertEqual(len(notice_voice.check(at + 9)), 1)

    def test_off_switch(self):
        at = self.publish()
        with mock.patch.object(notice_voice, "GRACE_S", 0.0):
            self.assertEqual(notice_voice.check(at + 9), [])

    def test_failing_speaker_never_raises(self):
        at = self.publish()
        with mock.patch.object(notice_voice, "_say", mock.Mock(side_effect=OSError("weg"))):
            self.assertEqual(notice_voice.check(at + 9), [])


if __name__ == "__main__":
    unittest.main()
