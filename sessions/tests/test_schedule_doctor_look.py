"""A missed run the shift doctor is handling is not a look (sessions/schedboard.py
`look_of`, `doctor_found`; control#2142). On 2 December 2026 the
owner saw two jobs under "Needs a look" with the shift doctor already on them:
"I think this is supposed to be for one of our agents to fix itself, right?
Not me." A miss stands there only when the doctor's latest check of the job
found nothing it can rerun or fix. No database."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import schedboard as B  # noqa: E402

MISSED_AT = "2026-12-01T15:00:00Z"


def run(outcome, at=MISSED_AT, **more):
    return {"outcome": outcome, "at": at, **more}


# A miss the system cannot clear by itself: without the doctor, a look.
STRIP = [run("nothing", "2026-11-30T15:00:00Z"), run("missed", missed_reason="no_account", summary="No account was free in its window")]


def look(doctor=None, strip=STRIP):
    return B.look_of("missed", "Last run missed", strip, doctor=doctor)


class DoctorHandling(unittest.TestCase):
    def test_a_miss_the_doctor_can_rerun_or_fix_is_not_a_look(self):
        for found, words in (("rerun", "it runs it again"), ("fix", "it fixes the cause")):
            got = look({"at": "2026-12-01T16:10:00Z", "found": found})
            self.assertEqual((got["needs"], got["who"], got["since"]), (False, "doctor", MISSED_AT), found)
            self.assertEqual(got["why"], f"No account was free in its window: the shift doctor is on it ({words})")

    def test_the_same_job_is_a_look_once_the_doctor_could_not_clear_it(self):
        handling = look({"at": "2026-12-01T16:10:00Z", "found": "rerun"})
        cleared_nothing = look({"at": "2026-12-01T17:10:00Z", "found": "nothing"})
        self.assertFalse(handling["needs"])
        self.assertEqual((cleared_nothing["needs"], cleared_nothing["who"], cleared_nothing["since"]), (True, "vector", MISSED_AT))
        self.assertEqual(cleared_nothing["why"], "No account was free in its window: the shift doctor found nothing it can rerun or fix")
        self.assertIn(cleared_nothing["who"], B.LOOK_WHO)

    def test_the_doctors_word_holds_over_the_one_off_rule(self):
        # One miss while the system was off, after a good run, is not a look by itself;
        # once the doctor's check says it found nothing it can rerun or fix, it is.
        off = [run("found", "2026-11-30T15:00:00Z"), run("missed", missed_reason="system_off", summary="The system was off")]
        self.assertFalse(look(None, off)["needs"])
        self.assertTrue(look({"at": "2026-12-01T16:00:00Z", "found": "nothing"}, off)["needs"])
        self.assertFalse(look({"at": "2026-12-01T16:00:00Z", "found": "fix"}, off)["needs"])

    def test_a_miss_counts_only_on_the_doctors_nothing(self):
        # No check, one from before the miss, or one the store does not know:
        # the doctor has not judged this miss, so it is the doctor's, not a look.
        stale = [{"at": "2026-12-01T14:59:59Z", "found": found} for found in B.DOCTOR_FOUND]
        odd = [{}, {"at": "2026-12-01T16:00:00Z"}, {"at": "2026-12-01T16:00:00Z", "found": "maybe"}, {"found": "nothing"},
               {"at": "not a time", "found": "nothing"}, {"at": "2026-12-01T16:00:00", "found": "nothing"}, "nothing", ["nothing"]]
        for check in [None] + stale + odd:
            got = look(check)
            self.assertEqual((got["needs"], got["who"], got["since"]), (False, "doctor", MISSED_AT), check)
            self.assertEqual(got["why"], "No account was free in its window: the shift doctor is on it (its check of this miss is to come)")
        # Of every check the doctor can give after the miss, only "nothing" makes it a look.
        after = {found: look({"at": "2026-12-01T16:00:00Z", "found": found})["needs"] for found in B.DOCTOR_FOUND}
        self.assertEqual(after, {"rerun": False, "fix": False, "nothing": True})
        # The same instant in another offset is after the miss, not before it.
        self.assertTrue(look({"at": "2026-12-01T08:30:00-08:00", "found": "nothing"})["needs"])
        self.assertIsNone(B.doctor_found({"at": "2026-12-01T16:00:00Z", "found": "nothing"}, None))

    def test_a_caller_that_did_not_read_the_doctors_checks_keeps_the_rule_before_them(self):
        # The roster today: the store does not receive the doctor's checks yet.
        before = B.look_of("missed", "Last run missed", STRIP)
        self.assertEqual((before["needs"], before["who"]), (True, "doctor"))
        self.assertEqual(B.look_of("missed", "Last run missed", STRIP, doctor=B.DOCTOR_UNREAD), before)
        self.assertIn("the shift doctor finds why", before["why"])

    def test_only_a_miss_is_the_doctors_to_hold_back(self):
        # A failure, a silent job, one that never ran or one not read stays a look whatever the doctor said.
        for state in ("failing", "silent", "never_ran", "not_known"):
            got = B.look_of(state, "Last run failed", [run("failed")], doctor={"at": "2026-12-02T00:00:00Z", "found": "rerun"})
            self.assertTrue(got["needs"], state)
        self.assertIn("missed", B.NEEDS_A_LOOK)


if __name__ == "__main__":
    unittest.main()
