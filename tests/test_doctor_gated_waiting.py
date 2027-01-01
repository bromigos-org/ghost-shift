"""The shift doctor's `gated_waiting` check: an approved, green change only a
person may merge, waiting over an hour, is named (agentlib/stall.py puts it on
the coordinator's lane at once; docs/how-it-works.md, "Work that stalls")."""

import unittest
from datetime import timedelta
from types import SimpleNamespace

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, SHA, SHA2

import doctor as collector
from agentlib import doctor, schedules, stall


def waiting(number=12, hours=2.0, **more):
    return {"repo": "app", "number": number, "title": "Broker: one thing", "url": f"https://github.com/example/app/pull/{number}", "head_sha": SHA,
            "since": (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"), "queued": False, **more}


def found(*pulls):
    return doctor.check_gated_waiting({"taken_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "gated_waiting": list(pulls)})


class Check(unittest.TestCase):
    def test_over_an_hour_is_named_under_it_is_not(self):
        (one,) = found(waiting())
        self.assertEqual((one.check, one.action, one.title), ("gated_waiting", "none", "app#12 has waited 2.0 h for a person to merge it"))
        self.assertIn("pull/12", one.evidence[0])
        self.assertEqual(found(waiting(hours=0.9)), [])

    def test_one_in_the_merge_queue_is_moving(self):
        self.assertEqual(found(waiting(queued=True)), [])

    def test_several_are_one_finding_the_longest_first(self):
        (one,) = found(waiting(12, 2), waiting(13, 9), waiting(14, 0.5))
        self.assertEqual(one.title, "2 approved changes wait for a person to merge them, the longest for 9.0 h")
        self.assertIn("app#13", one.evidence[0])
        self.assertEqual(one.facts, {"pulls": ["app#12", "app#13"]})

    def test_it_is_listed_wherever_checks_are(self):
        self.assertIn("gated_waiting", dict(doctor.CHECKS))
        self.assertIn("gated_waiting", schedules.DOCTOR_CHECKS)


class Collected(unittest.TestCase):
    def test_from_the_ledger_and_the_open_lists_at_the_same_head(self):
        def line(pr, sha=SHA, shape="gate", hours=3):
            return fx.comment(stall.comment(("app", 7), pr, sha, shape, "lane", 0, fx.TICK_RUN, "approved and green"), user=ACTIONS_BOT, at=fx.ago(hours=hours))

        def pull(number, sha=SHA, labels=()):
            return {"number": number, "title": "t", "html_url": "u", "head": {"sha": sha}, "labels": [{"name": name} for name in labels]}

        lines = [line(12), line(12, hours=1), line(13, sha=SHA2), line(14, shape="pending"), line(15), line(16)]
        snapshot = SimpleNamespace(control_repo="agents", repos=[{"name": "app"}], ledger=lambda title: lines if title == stall.TITLE else [],
                                   open_pulls=lambda name: [pull(12), pull(13), pull(14), pull(16, labels=("merge-queue",))])
        rows = next(c for c in vars(collector).values() if isinstance(c, type) and "gated_waiting" in vars(c)).gated_waiting(snapshot)
        self.assertEqual([(r["number"], r["queued"]) for r in rows], [(12, False), (16, True)], "13 has another head, 14 waits for something else, 15 is closed")
        self.assertEqual(rows[0]["since"][:13], fx.ago(hours=3)[:13], "since it was first ready")


if __name__ == "__main__":
    unittest.main()
