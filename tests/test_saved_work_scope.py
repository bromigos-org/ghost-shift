"""A narrowed ticket's saved work goes on when its run's start was refunded.

On 23 Dec 2026, 16 narrowed tickets stood with finished work, 13 of them as
"saved work has no authenticated original attempt epoch". Their runs had
ended with nobody to review them (every reviewer's plan spent) or parked on a
question, so the start was given back to the count, and the planner looked
for the attempt's start only among those that count. No network."""

import unittest
from datetime import timedelta

import fake_github as fx
from agentlib import effectivescope, markers, planner, unstick
from agentlib.github import ACTIONS_BOT

import test_unstick as tu

HEAD, DIGEST, CONTRACT = "e" * 40, "d" * 64, "f" * 64


def at(hour, minute, second=0):
    """A time of lab-infra#2112's on 23 Dec 2026, moved so that its hold was seen at `fx.NOW` (19:28Z that day)."""
    return markers.iso(fx.NOW - timedelta(hours=19, minutes=28) + timedelta(hours=hour, minutes=minute, seconds=second))


class SavedWork(unittest.TestCase):
    def setUp(self):
        self.gh = fx.FakeGitHub()
        self.cfg = fx.cfg()
        for name in ("app", fx.CONTROL):
            self.gh.add_repo(name)
        self.gh.add_issue("app", 7, labeled_at=at(16, 27, 13))
        self.gh.items["app"][0].update(title="An issue", body="", comments=0)
        self.task = markers.task_hash("An issue", "")
        self.epoch = markers.epoch_of(markers.parse_time(at(16, 27, 13)))
        self.run = fx.work_run("app", 7)
        self.unstick = [self.decision("narrow", at(16, 27, 11))]
        # lab-infra#2112's own lines, in their order: narrowed, started, refunded by its run, kept to be reviewed.
        self.lines = [self.start(at(17, 11)), self.refund(at(18, 27, 55))]
        self.kept = [fx.comment(markers.kept_marker("app", 7, 1, self.run, 9001, DIGEST, HEAD, fx.TIP, CONTRACT, [self.run], False, pending_review=True),
                                user=ACTIONS_BOT, at=at(18, 28, 16))]

    def decision(self, move, when, why="Keep exact lookup"):
        return fx.comment(unstick.comment(("app", 7), "blocked", move, False, "issue", 0, "d" * 32, fx.TICK_RUN,
                                          {"why": why, "done_when": "Only exact paths match" if move == "narrow" else "",
                                           "task_card": "app#7", "task_hash": self.task, "task_at": when}, None), user=ACTIONS_BOT, at=when)

    def start(self, when, task=None, epoch=None):
        return fx.started("app", 7, epoch=epoch or self.epoch, task=self.task if task is None else task, at=when)

    def refund(self, when):
        return fx.comment(markers.run_marker("refund", "app", 7, self.epoch, run=self.run) + "\nnote", user=ACTIONS_BOT, at=when)

    def planner(self, now=fx.NOW):
        self.gh.control_issues.clear()
        self.gh.state_issue("Unstick", 90, self.unstick)
        self.gh.run_ledger(*self.lines)
        self.gh.state_issue("Reviews", 2, self.kept)
        return planner._Planner(self.cfg, self.gh, now, 2, (), ghost_policy={"policy": tu.pol(), "autostart": True},
                                lead={"requests": [], "policy": tu.pol(), "autostart": True})

    def plan(self, now=fx.NOW):
        plan = self.planner(now).run()
        return ([a for a in plan["actions"] if a["type"] == "work"], [w for w in plan["waiting"] if w["kind"] == "scope"],
                [e for e in plan["unstick_queue"] if e["card"] == "app#7"])

    def test_homelab_2112_goes_on_to_its_review_by_itself(self):
        (work,), held, _cards = self.plan()
        self.assertEqual(held, [])
        self.assertEqual((work["epoch"], work["mode"], work["reason"]), (self.epoch, "new", "resume"))
        self.assertEqual(work["resume"]["prior"], f"{self.run}.9001.{DIGEST}.{HEAD}.{fx.TIP}.{CONTRACT}")
        self.assertIn("awaiting review", work["why"], "to be reviewed, never as approved")

    def test_the_refunded_start_still_counts_for_nothing(self):
        me = self.planner()
        me.run()
        self.assertEqual(me.item("app", 7, self.epoch).starts, [])

    def test_a_ticket_whose_text_changed_since_that_start_is_still_held(self):
        self.lines[0] = self.start(at(17, 11), task="b" * 32)
        works, (held,), _cards = self.plan()
        self.assertEqual(works, [])
        self.assertIn("no longer matches the work's authenticated start", held["why"])

    def test_the_work_is_its_own_starts_not_a_later_ones(self):
        """The text changed, and a later start on it was refunded with nothing saved: the saved work is the earlier one's."""
        self.lines = [self.start(at(17, 11), task="b" * 32), self.refund(at(18, 27, 55)), self.start(at(18, 40)), self.refund(at(18, 50))]
        self.assertEqual(self.plan()[0], [])

    def test_a_cancelled_start_made_nothing(self):
        self.lines += [self.start(at(18, 28), task="b" * 32), fx.started("app", 7, epoch=self.epoch, kind="cancel", at=at(18, 28, 5))]
        me = self.planner()
        me.run()
        self.assertEqual(me.made_by("app", 7, markers.parse_time(self.kept[0]["created_at"]))["task"], self.task)

    def test_a_start_line_no_tick_wrote_proves_nothing(self):
        forged = self.start(at(17, 11), task="b" * 32)
        forged["body"] = forged["body"].replace(f"run={fx.TICK_RUN}", f"run={self.run}")
        self.lines = [forged]
        me = self.planner()
        me.run()
        self.assertIsNone(me.made_by("app", 7, fx.NOW))

    def test_with_no_start_on_record_it_goes_on_under_the_scope_of_now(self):
        """Never held for good. Whether the commits come along is the run's to say, from their archive (work.py `take_prior`)."""
        self.lines = []
        (work,), held, _cards = self.plan()
        self.assertEqual(held, [])
        self.assertEqual((work["epoch"], work["task_hash"]), (self.epoch, self.task))

    def test_no_approval_of_another_scope_counts_for_it(self):
        """An approval of these very commits under no scope, or another, is not one under the narrowing."""
        for scope in ("", " scope=" + "c" * 64):
            with self.subTest(scope=scope):
                row = fx.ledger("app", 7, HEAD, verdict="approve", risk="low", run=self.run)
                row["body"] = row["body"].replace(" -->", scope + " -->", 1)
                me = self.planner()
                self.gh.comment_map[(fx.CONTROL, 2)].append(row)
                me.run()
                self.assertEqual(me.verdicts("app", 7), [])

    def test_a_hold_nothing_moves_is_the_leads_after_a_full_round(self):
        """control#4404 and #4153, 24 Dec 2026: ruled on after they were narrowed, held for good, and on no list."""
        self.unstick.append(self.decision("rule", at(18, 30)))
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=at(18, 30, 5))]
        self.lines, self.kept = [], []
        early = fx.NOW - timedelta(minutes=20)
        works, (held,), cards = self.plan(early)
        self.assertEqual((works, cards), ([], []), "a round it may clear in")
        works, (held,), (card,) = self.plan(fx.NOW + timedelta(minutes=5))
        self.assertEqual(works, [])
        self.assertIn("requires explicit acceptance scope reconciliation", held["why"])
        self.assertEqual((card["class"], card["moves"][0]), ("cannot_pass", "narrow"))
        self.assertIn("acceptance scope is held", card["stop"])


if __name__ == "__main__":
    unittest.main()
