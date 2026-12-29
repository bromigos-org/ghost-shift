"""A pull request stopped at the review cap is requeued and reviewed afresh
under the normal review limits (control#3426).

A ticket that reaches `max_reviews_per_ticket` (6) stops. Its stop climbs the
hand-off ladder (decision 20261202-210000; agentlib/ladder.py): the first
rung, "the same writer once more", is the requeue. Its Unstick line carries
the reset (`reset=True`, planner `ladder_step`), and the review count starts
again from it (planner `reviews_used`, `unstick_reset_at`). These tests build
whole plans against the fake GitHub the planner's own tests use
(tests/fake_github.py), carry out the planner's move with act.py's own Actor,
and read its line back as the next tick does:

  * at the cap the pull request stops and the ladder requeues it, resetting
    the count (rung 1, class `review_cap`);
  * on the next tick its fix run goes out at "review 1 of 6";
  * the fix's new head gets a fresh review;
  * the normal limits still hold after the requeue: the review cap counts
    the reviews since it (5 go on, 6 stop again), and so does the count of
    rejections (`max_review_rounds`).

tests/test_retry_accounting.py's cap test (no ladder: it stops and rests) is
unchanged. No network."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, SHA, FakeGitHub

import act
import test_unstick as tu
from agentlib import ladder, markers, planner, unstick
from agentlib.github import ACTIONS_BOT

CAP = 6
NEW = "b" * 40
# Every other limit far off, so the review cap is what stops it.
LIMITS = dict(max_review_rounds=20, max_findings_rounds=20, max_no_progress_rounds=20)


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


def sha(n: int) -> str:
    return f"{n:040x}"


class RequeuedAtTheReviewCap(unittest.TestCase):
    """app#7's pull request #12: one start, CAP reviews that sent it back,
    the last of them for its head, and green checks."""

    def setUp(self):
        self.cfg = fx.cfg(**LIMITS)
        self.policy = tu.pol(tu.LADDER)
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.add_pull("app", 12, 7)
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.checks[("app", SHA)] = [fx.check("tests")]
        self.starts = [fx.started("app", 7, at=fx.ago(minutes=55))]
        self.gh.run_ledger(*self.starts)
        self.before = self.reviews(CAP, 50, SHA, "Finding")
        self.gh.state_issue("Reviews", 2, self.before)
        # The fixture's clock is 27 Nov 2026: the ladder's lines count from a day before it here.
        patcher = mock.patch.object(ladder, "LADDER_FROM", NOW - timedelta(days=1))
        patcher.start()
        self.addCleanup(patcher.stop)

    def reviews(self, count: int, first_minute: float, head: str, words: str, verdict="request_changes"):
        """`count` gate verdicts on app#7, a minute apart, the last for `head`."""
        return [fx.ledger("app", 7, head if n == count - 1 else sha(first_minute * 100 + n + 1), verdict, "low",
                          reasons=(f"{words} {n}: something",), at=fx.ago(minutes=first_minute - n)) for n in range(count)]

    def plan(self, cfg=None):
        return planner.build_plan(cfg or self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": self.policy, "autostart": True},
                                  lead={"requests": [], "policy": self.policy, "autostart": True})

    def act_unstick(self, move: dict) -> list:
        """Carry out the planner's move with act.py's own Actor, as the tick
        does, and return the comments it wrote to the control repository."""
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor = act.Actor(self.cfg, write, control, "main")
            actor.run({"actions": [move]})
        self.assertEqual(actor.failed, 0, "act carried out the ladder's move")
        return [entry[3] for entry in control.did("comment")]

    def requeue(self, minutes=10) -> dict:
        """The first tick at the cap: the stop climbs rung 1, written by
        Act into the Unstick ledger as the next tick reads it."""
        p = self.plan()
        self.assertEqual([w for w in actions(p, "work") if w["issue"] == 7], [], "no fix round past the cap")
        self.assertEqual(actions(p, "stuck"), [], "the stop does not rest under the stuck label")
        (move,) = actions(p, "unstick")
        bodies = self.act_unstick(move)
        lines = [b for b in bodies if b.startswith("<!-- agent-unstick ")]
        self.assertEqual(len(lines), 1, bodies)
        self.gh.state_issue("Unstick", 88, [fx.comment(lines[0], user=ACTIONS_BOT, at=fx.ago(minutes=minutes))])
        return move

    def stop_classes(self, p) -> list:
        """The class of each stop the plan makes on app#7, as the ladder
        reads it (`ladder_or_stuck`: unstick.classify of the stop's
        comment; a rung's move carries it as `klass`)."""
        return ([unstick.classify(s["comment"]) for s in actions(p, "stuck") if s["number"] in (7, 12)]
                + [m["klass"] for m in actions(p, "unstick") if m["issue"] == 7])

    # ------------------------------------------------------------ the requeue

    def test_the_cap_stops_it_and_the_ladder_requeues_it_with_the_count_reset(self):
        move = self.requeue()
        self.assertEqual((move["move"], move["reset"], move["klass"], move["where"], move["pr"], move["issue"]),
                         ("again", True, "review_cap", "pr", 12, 7))
        self.assertIn(f"it has had {CAP} reviews, the cap", move["line"])
        self.assertIn("Rung 1 of 4: the same writer tries once more", move["line"])
        # Act's line, read back as the tick reads the ledger: the requeue carries the reset.
        (line,) = unstick.lines(self.gh.comment_map[(fx.CONTROL, 88)], ACTIONS_BOT)
        self.assertEqual((line["repo"], line["issue"], line["move"], line["reset"], line["class"]), ("app", 7, "again", True, "review_cap"))

    def test_the_next_tick_starts_its_fix_round_at_review_one(self):
        self.requeue()
        (work,) = [w for w in actions(self.plan(), "work") if w["issue"] == 7]
        self.assertEqual((work["mode"], work["pr"], work["reason"]), ("fix", 12, "review"))
        self.assertIn(f"review 1 of {CAP}", work["why"])

    def test_its_new_head_gets_a_fresh_review(self):
        self.requeue(minutes=20)
        # The requeued fix run pushed a new head, and its checks are green.
        self.gh.pulls[("app", 12)]["head"]["sha"] = NEW
        self.gh.checks[("app", NEW)] = [fx.check("tests")]
        self.gh.run_ledger(*self.starts, fx.started("app", 7, mode="fix", at=fx.ago(minutes=15)))
        p = self.plan()
        (review,) = [r for r in actions(p, "review") if r["pr"] == 12]
        self.assertEqual(review["sha"], NEW)
        self.assertEqual([w for w in actions(p, "work") if w["issue"] == 7], [])

    # ------------------------------------------------------ the normal limits

    def test_the_review_cap_counts_from_the_requeue_and_stops_it_again(self):
        self.requeue(minutes=20)
        self.gh.pulls[("app", 12)]["head"]["sha"] = NEW
        self.gh.checks[("app", NEW)] = [fx.check("tests")]
        self.gh.run_ledger(*self.starts, fx.started("app", 7, mode="fix", at=fx.ago(minutes=15)))
        # Five reviews since the requeue: one more is still within the cap.
        self.gh.state_issue("Reviews", 2, self.before + self.reviews(CAP - 1, 12, NEW, "Later"))
        (work,) = [w for w in actions(self.plan(), "work") if w["issue"] == 7]
        self.assertIn(f"review {CAP} of {CAP}", work["why"])
        # Six since the requeue: the cap again. No fix round; the stop climbs on, never a second rung 1.
        self.gh.state_issue("Reviews", 2, self.before + self.reviews(CAP, 12, NEW, "Later"))
        p = self.plan()
        self.assertEqual([w for w in actions(p, "work") if w["issue"] == 7], [])
        self.assertEqual([m for m in actions(p, "unstick") if m["move"] == "again"], [], "rung 1 is taken once")
        # What stopped it, as the ladder itself reads a stop (unstick.classify): the review cap, not another rule.
        self.assertEqual(self.stop_classes(p), ["review_cap"], p["actions"])

    def test_rejections_count_from_the_requeue_under_the_normal_round_limit(self):
        rounds = 3
        self.requeue(minutes=20)
        cfg = fx.cfg(max_review_rounds=rounds, max_findings_rounds=20, max_no_progress_rounds=20)
        self.gh.pulls[("app", 12)]["head"]["sha"] = NEW
        self.gh.checks[("app", NEW)] = [fx.check("tests")]
        self.gh.run_ledger(*self.starts, fx.started("app", 7, mode="fix", at=fx.ago(minutes=15)))
        # The six rejections before the requeue do not count: two since leave it under the limit.
        self.gh.state_issue("Reviews", 2, self.before + self.reviews(rounds - 1, 12, NEW, "Later"))
        (work,) = [w for w in actions(self.plan(cfg), "work") if w["issue"] == 7]
        self.assertIn(f"review {rounds} of {CAP}", work["why"])
        # The limit's worth since the requeue stops it again.
        self.gh.state_issue("Reviews", 2, self.before + self.reviews(rounds, 12, NEW, "Later"))
        p = self.plan(cfg)
        self.assertEqual([w for w in actions(p, "work") if w["issue"] == 7], [])
        self.assertEqual(self.stop_classes(p), ["turned_down"], p["actions"])


if __name__ == "__main__":
    unittest.main()
