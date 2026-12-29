"""A ready Linear issue whose GitHub issue closed and that nobody handed over
again (agentlib/lineargroom.py; docs/linear.md, "A ready issue whose GitHub
issue closed"). Before 9 Dec 2026 such an issue sat ready in Linear forever,
counted "not handed over again" every tick (NORTHWIND had 5): Linear has no
grooming. Now it is closed as done, cancelled with the reason, or handed to a
ghost again once."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW

from agentlib import lineargroom, markers, planner
from agentlib.github import ACTIONS_BOT
from test_linear import MEMBER, TEAM, Base, item, ledger_line, uid

BOTS = {BOT, ACTIONS_BOT}


def closed(by=BOT, reason="not_planned", hours=30):
    return {"number": 501, "state": "closed", "closed_at": fx.ago(hours=hours), "state_reason": reason, "labels": [], "body": "",
            "closed_by": {"login": by}}


class Step(unittest.TestCase):
    def test_a_day_to_hand_it_over_again(self):
        self.assertEqual(lineargroom.step(closed(hours=3), NOW, BOTS), ("wait", ""))
        self.assertEqual(lineargroom.step({"closed_at": None}, NOW, BOTS), ("wait", ""))

    def test_merged_work_is_done(self):
        kind, why = lineargroom.step(closed(), NOW, BOTS, merged_pr=13)
        self.assertEqual((kind, why), ("done", "its work merged in pull request #13"))

    def test_a_persons_close_is_their_decision(self):
        self.assertEqual(lineargroom.step(closed(by="nick", reason="completed"), NOW, BOTS)[0], "done")
        kind, why = lineargroom.step(closed(by="nick"), NOW, BOTS)
        self.assertEqual(kind, "cancel")
        self.assertIn("nick closed issue #501 on GitHub as not planned", why)

    def test_the_systems_close_reads_its_words_first(self):
        self.assertEqual(lineargroom.step(closed(), NOW, BOTS), ("read", ""))
        kind, why = lineargroom.step(closed(), NOW, BOTS, words="The lead dropped this run: it looped.")
        self.assertEqual(kind, "again")
        self.assertIn("The lead dropped this run: it looped.", why)

    def test_the_owners_drop_and_a_second_close_cancel(self):
        self.assertEqual(lineargroom.step(closed(), NOW, BOTS, words="Dropped by the owner: closed, and nothing more is tried.")[0], "cancel")
        kind, why = lineargroom.step(closed(), NOW, BOTS, filings=2, words="")
        self.assertEqual(kind, "cancel")
        self.assertIn("second try", why)

    def test_closing_words_are_the_systems_last_before_the_close(self):
        at = closed()["closed_at"]
        comments = [fx.comment("First stop.", user=BOT, at=fx.ago(hours=40)), fx.comment("Closed: too large. <!-- marker -->\n\nmore", user=BOT, at=at),
                    fx.comment("A person's word.", user="nick", at=at), fx.comment("Later.", user=BOT, at=fx.ago(hours=1))]
        self.assertEqual(lineargroom.closing_words(comments, BOTS, at), "Closed: too large.")
        self.assertEqual(lineargroom.closing_words([], BOTS, at), "")


class Planned(Base):
    def setUp(self):
        super().setUp()
        self.gh.items["app"] = []
        self.ready = item(ready_by={"id": MEMBER, "name": "nick", "role": 15, "at": fx.ago(hours=40)})

    def run_with(self, issue, *lines):
        self.ledger(*(lines or (ledger_line(at=fx.ago(hours=48)),)))
        with mock.patch.object(self.gh, "issue", lambda owner, name, number: dict(issue)):
            return self.plan(self.ready)

    def ours(self, p):
        """The updates of this step, not the follow-back's own "closed without a merge"."""
        return [u for u in p["linear_updates"] if not u["key"].startswith("closed/")]

    def test_closed_within_a_day_waits_as_before(self):
        p = self.run_with(closed(hours=2))
        self.assertEqual((self.filed(p), self.ours(p)), ([], []))

    def test_a_person_closed_it_not_planned_it_is_cancelled_with_the_reason(self):
        p = self.run_with(closed(by="nick"))
        self.assertEqual(self.filed(p), [])
        (update,) = self.ours(p)
        self.assertEqual((update["key"], update["state"], update["item"], update["project"]), ("stale/app/501", "group:cancelled", uid(7), TEAM))
        self.assertTrue(update["text"].startswith("Cancelled: nick closed issue #501 on GitHub as not planned"))
        self.assertIn("take the label `ghost-ready` off and put it back on", update["text"])
        self.assertTrue(any(n["ref"] == "ENG-7" and n["why"].startswith("cancelled:") for n in p["linear_notes"]))

    def test_merged_work_is_the_follow_backs_then_closed_as_done(self):
        self.gh.run_ledger(fx.comment(markers.merged_marker("app", 501, 13, fx.SHA, fx.TICK_RUN, "tick"), user=ACTIONS_BOT))
        p = self.run_with(closed())
        self.assertEqual([u["key"] for u in p["linear_updates"]], ["merged/app/13"], "followed: shipping, then live, then done")
        old = ledger_line(at=fx.ago(hours=48))
        with mock.patch.object(planner, "PLANE_FOLLOW", timedelta(hours=40)):
            (update,) = self.ours(self.run_with(closed(), old))
        self.assertEqual((update["key"], update["state"]), ("stale/app/501", "group:completed"))
        self.assertIn("pull request #13", update["text"])
        self.assertTrue(update["text"].startswith("Closed as done"))

    def test_the_systems_close_hands_it_to_a_ghost_again_once(self):
        self.gh.comment_map[("app", 501)] = [fx.comment("The lead dropped this run: it looped on a red base.", user=BOT, at=fx.ago(hours=30))]
        p = self.run_with(closed())
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["issue"], action["item"]["ref"]), ("app", 0, "ENG-7"))
        (update,) = self.ours(p)
        self.assertEqual(update["key"], "again/app/501")
        self.assertIn("Handed to a ghost again", update["text"])
        self.assertIn("looped on a red base", update["text"])

    def test_a_second_close_by_the_system_is_cancelled(self):
        self.gh.comment_map[("app", 501)] = [fx.comment("Closed again.", user=BOT, at=fx.ago(hours=30))]
        p = self.run_with(closed(), ledger_line(issue=400, at=fx.ago(hours=47)), ledger_line(at=fx.ago(hours=46)))
        self.assertEqual(self.filed(p), [])
        (update,) = self.ours(p)
        self.assertEqual((update["key"], update["state"]), ("stale/app/501", "group:cancelled"))
        self.assertIn("second try", update["text"])

    def test_handed_over_again_after_the_close_is_taken_as_before(self):
        self.ready = item(ready_by={"id": MEMBER, "name": "nick", "role": 15, "at": fx.ago(hours=1)})
        p = self.run_with(closed(by="nick"))
        self.assertEqual(len(self.filed(p)), 1)
        self.assertFalse([u for u in p["linear_updates"] if u["key"].startswith("stale/")])

    def test_comment_reads_are_capped(self):
        many = [item(n, ready_by={"id": MEMBER, "name": "nick", "role": 15, "at": fx.ago(hours=40)}) for n in range(1, 6)]
        self.ledger(*[ledger_line(issue=500 + n, n=n, at=fx.ago(hours=48)) for n in range(1, 6)])
        reads = []
        real = self.gh.comments
        self.gh.comments = lambda *a, **k: reads.append(a) or real(*a, **k)
        with mock.patch.object(self.gh, "issue", lambda owner, name, number: dict(closed(), number=number)):
            self.plan(*many)
        self.assertLessEqual(len([r for r in reads if r[1] == "app" and 501 <= r[2] <= 505]), lineargroom.READS_PER_TICK)


if __name__ == "__main__":
    unittest.main()
