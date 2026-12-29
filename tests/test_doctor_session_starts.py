"""The shift doctor's `session_starts` check: what the ghosts start does not
reach the session store. From 2026-12-24 every start was left out for a day
and each run that sent the rest ended green.

Run: python3 -m unittest discover -s tests
"""

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import doctor as doctor_steps  # noqa: E402
from agentlib import doctor, schedules  # noqa: E402


def github(*times, **more) -> dict:
    return {"taken_at": "2026-12-25T19:00:00Z", "control_repo": "example/agents",
            "starts_written": [{"at": f"2026-12-25T{at}:00Z", "ticket": f"app#{n}"} for n, at in enumerate(times, 1)], **more}


def lab(**block) -> dict:
    return {"session_starts": {"schema": 1, "now": "2026-12-25T19:00:00Z", "since": "2026-12-24T08:00:00Z", "told_to": "2026-12-25T18:28:00Z",
                               "start_at": "2026-12-25T16:00:00Z", "left_out": None, **block}}


def left(lines, at="2026-12-25T18:58:00Z", **why) -> dict:
    return {"lines": lines, "why": why, "at": at}


class SessionStarts(unittest.TestCase):
    LATE = ("15:50", "16:30", "17:05", "18:10", "18:40")          # the first the store took; the last is after the tick

    def test_starts_on_no_session_are_one_ticket(self):
        (found,) = doctor.check_session_starts(github(*self.LATE), lab())
        self.assertEqual((found.key, found.check, found.severity, found.action, found.lane, found.repo),
                         ("session_starts", "session_starts", "block", "ticket", "lead", "example/agents"))
        self.assertTrue(found.evidence[0].startswith("3 starts since 2026-12-25T16:30:00Z"), found.evidence)
        self.assertIn("app#2, app#3, app#4", found.evidence[0])
        self.assertIn("2026-12-25T16:00:00Z", found.evidence[1])
        self.assertIn("## Done when", found.ticket_body)
        (never,) = doctor.check_session_starts(github(*self.LATE), lab(start_at=None))
        self.assertTrue(never.evidence[0].startswith("4 starts since 2026-12-25T15:50:00Z"), "since the broker began")
        self.assertEqual(never.facts, found.facts, "the same ticket")

    def test_a_start_on_its_way_is_no_finding(self):
        for said, block in ((self.LATE, {"start_at": "2026-12-25T18:10:00Z"}),            # the store has them all
                            (self.LATE, {"told_to": "2026-12-25T17:20:00Z"}),             # the tick that brings the third is not told yet
                            (("17:40", "17:50", "18:10"), {}),                            # not an hour yet
                            (self.LATE, {"told_to": None}), (self.LATE, {"since": "2026-12-25T18:20:00Z", "start_at": None}),
                            ((), {}), (self.LATE, {"schema": 2}), (self.LATE, {"now": "soon"})):
            self.assertEqual(doctor.check_session_starts(github(*said), lab(**block)), [], (said, block))
        for nothing in (None, {}, {"session_starts": None}):
            self.assertEqual(doctor.check_session_starts(github(*self.LATE), nothing), [], "the lab does not answer, or a broker from before it")

    def test_lines_the_tick_left_out_are_said_with_their_reasons(self):
        (found,) = doctor.check_session_starts(github(), lab(left_out=left(64, no_key=60, not_checked=4, no_ticket=2)))
        self.assertIn("64 ledger lines of one hour", found.evidence[0])
        self.assertIn("60: nothing to tell them apart by", found.evidence[0])
        self.assertIn("4: the run that wrote them did not check out", found.evidence[0])
        for few in (left(5, no_key=5), left(64, at="2026-12-25T16:30:00Z", no_key=64), left(True), left("64"), {}):
            self.assertEqual(doctor.check_session_starts(github(), lab(left_out=few)), [], few)
        (odd,) = doctor.check_session_starts(github(), lab(left_out={**left(9), "why": {"<b>": 9}}))
        self.assertNotIn("<b>", odd.ticket_body)

    def test_the_starts_are_read_off_the_runs_ledger(self):
        """As the collector does it, with a line only the store holds beside one on GitHub."""
        def line(at, kind="start", issue=3, login=doctor_steps.ACTIONS_BOT, **more):
            return {"id": 10 ** 15 + issue, "user": {"login": login}, "created_at": at, **more,
                    "body": f"<!-- agent-run kind={kind} repo=app issue={issue} epoch=0 mode=standard engine=claude account=main -->\nStarted."}

        reads = []

        class Collector(doctor_steps.Collector):
            def ledger(self, title, since, *_, **__):
                reads.append((title, since))
                if answer is None:
                    self.problems.append("Runs ledger: 502")
                return answer or []

        now = datetime(2026, 12, 25, 19, tzinfo=timezone.utc)
        answer = [line("2026-12-25T15:50:00Z", id=5, issue=1), line("2026-12-25T16:30:00Z", issue=2, key="st-" + "a" * 32),
                  line("2026-12-25T16:40:00Z", kind="cancel", issue=4), line("2026-12-25T16:50:00Z", login="someone", issue=6),
                  line("2026-12-24T18:00:00Z", issue=7)]
        collector = Collector(None, "acme", [], now, lab_repo="lab", control_repo="acme/agents")
        self.assertEqual(collector.starts_written(), github("15:50", "16:30")["starts_written"])
        self.assertEqual(reads, [("Runs", datetime(2026, 12, 24, 19, tzinfo=timezone.utc))])
        answer = None
        self.assertIsNone(collector.starts_written(), "a ledger that could not be read proves nothing")
        self.assertEqual(Collector(None, "acme", [], now, lab_repo="lab", control_repo=None).starts_written(), [])

    def test_it_is_a_check_of_the_shift_doctor(self):
        self.assertIn("session_starts", [name for name, _ in doctor.CHECKS])
        for names in (doctor.LAB_CHECKS, doctor.CONTROL_REPO_CHECKS, schedules.DOCTOR_CHECKS):
            self.assertIn("session_starts", names)
        self.assertEqual(doctor.DATA_CHECKS["session_starts"], "starts_written", "a ledger that could not be read proves nothing")


if __name__ == "__main__":
    unittest.main()
