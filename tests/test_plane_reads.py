"""The shift doctor's `plane_reads` (docs/shift-doctor.md): the tick's reads
of the ready Plane items that got no fresh list. 2026-12-22: three of the
first five reads after a restart failed, and nothing said so."""

import unittest

import fake_github as fx  # noqa: F401  (sets up the import path)

import test_groom as tg  # noqa: E402
import test_plane as tp  # noqa: E402
from agentlib import doctor  # noqa: E402

GITHUB = {"taken_at": "2026-12-22T17:00:00Z", "control_repo": "agents"}


def reads(fresh=0, cut=0, stale=0, failed=0, newest=(), most=0):
    return {"plane_reads": {"schema": 1, "since": "2026-12-21T17:00:00Z", "day": {"fresh": fresh, "cut": cut, "stale": stale, "failed": failed}, "most_in_a_row": most,
                            "newest": [{"at": "2026-12-22T16:57:05Z", "outcome": o, "seconds": 61.0, "why": "deadline"} for o in newest]}}


class PlaneReads(unittest.TestCase):
    def test_two_in_a_row_without_a_fresh_list(self):
        (found,) = doctor.check_plane_reads(GITHUB, reads(fresh=60, stale=1, failed=1, newest=("failed", "stale", "fresh")))
        self.assertEqual((found.check, found.action, found.lane, found.key), ("plane_reads", "ticket", "coordinator", "plane_reads:2026-12-22"))
        self.assertIn("2 in a row at most", found.summary)
        self.assertIn("deadline", " ".join(found.evidence))
        self.assertIn("## Done when", found.ticket_body)

    def test_two_in_a_row_earlier_in_the_day(self):
        (found,) = doctor.check_plane_reads(GITHUB, reads(fresh=60, failed=3, newest=("fresh", "fresh"), most=3))
        self.assertIn("3 in a row at most", found.summary)
        self.assertEqual(doctor.check_plane_reads(GITHUB, reads(fresh=60, failed=3, newest=("fresh", "failed"), most=1)), [])

    def test_more_than_a_tenth_of_a_day(self):
        (found,) = doctor.check_plane_reads(GITHUB, reads(fresh=17, failed=3, newest=("fresh", "failed")))
        self.assertIn("3 of the last day's 20 reads", found.summary)
        self.assertEqual(doctor.check_plane_reads(GITHUB, reads(fresh=18, failed=2, newest=("fresh", "failed"))), [], "a tenth exactly: not more")
        self.assertEqual(doctor.check_plane_reads(GITHUB, reads(fresh=4, failed=2, newest=("fresh", "failed"))), [], "too few reads to tell a share")

    def test_a_cut_is_a_fresh_list(self):
        self.assertEqual(doctor.check_plane_reads(GITHUB, reads(fresh=10, cut=10, newest=("cut", "cut"))), [])

    def test_nothing_to_say_without_the_block_or_with_a_bad_one(self):
        for lab in (None, {}, {"plane_reads": {"schema": 2}}, {"plane_reads": {"schema": 1, "day": {"fresh": "x"}}},
                    {"plane_reads": {"schema": 1, "day": {"fresh": 1, "cut": 0, "stale": 0, "failed": True}}}):
            self.assertEqual(doctor.check_plane_reads(GITHUB, lab), [], lab)

    def test_registered(self):
        self.assertIn(("plane_reads", doctor.check_plane_reads), doctor.CHECKS)


class TheTickSaysSo(unittest.TestCase):
    def step(self, document):
        steps = tp.Steps("test_fetch_asks_for_the_configured_projects_and_leaves_the_file")
        steps.setUp()
        self.addCleanup(steps.doCleanups)
        steps.broker.queue(200, document)
        return steps.run_step("fetch", steps.file)

    def test_the_last_good_list_with_its_age(self):
        document = dict(tp.document(tp.item()), stale={"at": "2026-12-22T15:42:09Z", "age_seconds": 900, "why": "deadline", "kept": 1, "withheld": 2})
        printed = self.step(document)
        self.assertIn("1 ready Plane item(s) from the last good list, 15 min old (Plane did not answer this tick's read: deadline)", printed)
        self.assertIn("2 that changed since or could not be read again wait for the next tick", printed)

    def test_a_part_left_out(self):
        printed = self.step(dict(tp.document(tp.item()), cut=["backlog", "keep"]))
        self.assertIn("1 ready Plane item(s)", printed)
        self.assertIn("the broker left out the backlog and the owner's cards this tick", printed)


class ThePlan(tp.Base):
    plan = tg.Planned.plan
    def test_the_last_good_list_starts_its_ready_items_and_grooms_nothing(self):
        doc = dict(tg.document(tg.row(21), items=[tp.item(7)]), stale={"at": "2026-12-22T15:42:09Z", "age_seconds": 900, "why": "deadline",
                                                                      "kept": 1, "withheld": 0}, groom=False, keep=False)
        p = self.plan(doc=doc)
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-7"], "the ready item, not the backlog's")
        self.assertTrue(any("did not answer this tick's read; its ready items come from the last good list" in line for line in p["groom_report"]),
                        p["groom_report"])

    def test_a_cut_backlog_is_said(self):
        doc = dict(tg.document(tg.row(21), items=[tp.item(7)]), cut=["backlog"], groom=False)
        p = self.plan(doc=doc)
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-7"])
        self.assertTrue(any("too slow for the backlog this tick" in line for line in p["groom_report"]), p["groom_report"])


if __name__ == "__main__":
    unittest.main()
