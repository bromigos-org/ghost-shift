"""Retry accounting for preserved work (control#2788, narrowed in ticket 2471).

A ticket whose attempt stopped with work kept (markers.kept_marker; agentlib/
stoppedwork.py, docs/how-it-works.md "Kept work and the review cap") is carried
on by its next attempt. These fleet tests build whole plans against the fake
GitHub and check, from the run and review ledgers alone, that such a retry:

  * stays on the same ticket: the same issue and label epoch, attempt = the
    counted starts + 1, and the start line act.py writes for it counts on that
    ticket's work item and no other;
  * respects the attempt limit (`start_cap`, 4 with fx.cfg()): kept work is
    no way past it;
  * respects the review cap (`max_reviews_per_ticket`, 6), counted over every
    attempt;
  * respects the refund rules: a refunded start is not counted, at most
    markers.MAX_REFUNDS plain refunds and markers.MAX_RESTART_REFUNDS restart
    refunds.

Only the outcomes the planner already has are used (a kept line, start and
refund lines, review verdicts); nothing here depends on the stall pass
(agentlib/stall.py) or its timeouts, which tests/test_stall.py covers.

Not covered, on purpose: the review-only resume of kept work on an open pull
request (planner `fix_or_stuck`), which is dispatched before the attempt limit
and the review cap are read. It is filed on its own (Q-219).
"""

import dataclasses
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import EPOCH, SHA, TIP, FakeGitHub

import act
from agentlib import markers, planner
from agentlib.github import ACTIONS_BOT

KEPT_SHA = "e" * 64
# The bounds as scripts/agentlib/markers.py documents them (MAX_REFUNDS, MAX_RESTART_REFUNDS), written out so a
# change to either shows here rather than being followed silently.
PLAIN_REFUNDS, RESTART_REFUNDS = 3, 5
CONTRACT = "f" * 64
# The limits that would stop the ticket for other reasons are raised, so each test sees only the rule it is about.
LIMITS = dict(max_review_rounds=20, max_findings_rounds=20, max_no_progress_rounds=20)


def plan(gh, cfg=None):
    return planner.build_plan(cfg or fx.cfg(**LIMITS), gh, fx.NOW, 2, ())


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


class CountedRetryOfKeptWork(unittest.TestCase):

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        self.gh.add_issue("app", 8)
        self.run = fx.work_run("app", 7)

    def refund(self, minutes=50, **fields):
        return fx.comment(markers.run_marker("refund", "app", 7, EPOCH, run=self.run, **fields) + "\nnote", user=ACTIONS_BOT, at=fx.ago(minutes=minutes))

    def ticket(self, starts, *more, reviews=1, split=None):
        """`starts` starts of app#7 before its attempt kept converging work
        (40 minutes ago), `more` run lines after them, and `reviews` gate
        verdicts of earlier attempts. With `split`, the first `split`
        verdicts are attempt 1's (its own work run) and the rest attempt 2's,
        whose start line comes between them."""
        lines = [fx.started("app", 7, at=fx.ago(minutes=58 - n / 10)) for n in range(starts)]
        runs = [self.run] * reviews
        if split is not None:
            second = fx.register(2_990_001, "work.yml", "work app#7 new a2")
            runs = [self.run] * split + [second] * (reviews - split)
            lines.append(fx.started("app", 7, at=fx.ago(minutes=48 - split + 0.5)))
        self.gh.run_ledger(*lines, *more)
        kept = markers.kept_marker("app", 7, 1, self.run, 9001, KEPT_SHA, SHA, TIP, CONTRACT, [self.run], True)
        verdicts = [fx.ledger("app", 7, chr(ord("a") + n) * 40, "request_changes", "medium", at=fx.ago(minutes=48 - n), run=runs[n]) for n in range(reviews)]
        self.gh.state_issue("Reviews", 2, verdicts + [fx.comment(kept + "\napp#7: kept", user=ACTIONS_BOT, at=fx.ago(minutes=40))])

    def act_writes(self, work: dict) -> list:
        """Carry out the planner's work action with act.py's own Actor, as the
        tick does (tests/test_act_and_work.py `Act` runs it the same way), and
        return the bodies of the comments it wrote to the control repository's
        ledger."""
        write, control = FakeGitHub(), FakeGitHub()
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor = act.Actor(fx.cfg(), write, control, "main")
            actor.run({"actions": [work]})
        self.assertEqual(actor.failed, 0, "act carried out the planner's resume")
        self.assertEqual(len(control.did("dispatch")), 1, "and dispatched it once")
        return [entry[3] for entry in control.did("comment")]

    def resumed(self, p):
        works = [w for w in actions(p, "work") if w["issue"] == 7]
        self.assertEqual(len(works), 1, p["actions"])
        work = works[0]
        self.assertEqual(work["reason"], "resume")
        self.assertEqual(work["resume"], {"prior": f"{self.run}.9001.{KEPT_SHA}.{SHA}.{TIP}.{CONTRACT}"})
        return work

    def stopped(self, p, why):
        self.assertEqual([w for w in actions(p, "work") if w["issue"] == 7], [], "no retry is dispatched")
        (stuck,) = [s for s in actions(p, "stuck") if s["number"] == 7]
        self.assertIn(why, stuck["why"])

    # ------------------------------------------------------------ same ticket

    def test_the_retry_of_kept_work_is_the_same_tickets_next_counted_start(self):
        self.ticket(1)
        work = self.resumed(plan(self.gh))
        self.assertEqual((work["repo"], work["issue"], work["label_number"], work["epoch"], work["mode"], work["ledger_mode"], work["attempt"]),
                         ("app", 7, 7, EPOCH, "new", "new", 2))
        self.assertIn("start 2 of 4", work["why"])
        # The start line the dispatch writes counts on app#7's work item of this label, nowhere else.
        written = self.act_writes(work)
        (line,) = markers.run_entries([{"body": body, "user": {"login": ACTIONS_BOT}} for body in written], ACTIONS_BOT)
        self.assertEqual((line["kind"], line["repo"], line["issue"], line["epoch"], line["mode"], line["run"]), ("start", "app", 7, EPOCH, "new", fx.TICK_RUN))
        # The ledger as the next tick reads it: the earlier lines and what act wrote, 20 minutes ago.
        self.ticket(1, *[fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=20)) for body in written])
        p = plan(self.gh)
        entries = markers.run_entries(self.gh.comment_map[(fx.CONTROL, 3)], ACTIONS_BOT)
        self.assertEqual(len(markers.work_item(entries, "app", 7, EPOCH).starts), 2)
        self.assertEqual(len(markers.work_item(entries, "app", 8, EPOCH).starts), 0)
        later = markers.epoch_of(fx.NOW - timedelta(minutes=10))
        self.assertEqual(len(markers.work_item(entries, "app", 7, later).starts), 0, "another labelling's count is its own")
        # The next attempt is the third of the same count, and the kept work, used, is not handed out again.
        (third,) = [w for w in actions(p, "work") if w["issue"] == 7]
        self.assertEqual((third["epoch"], third["attempt"], third.get("resume")), (EPOCH, 3, None))
        self.assertIn("start 3 of 4", third["why"])
        # app#8, with no line of its own, starts at one.
        (other,) = [w for w in actions(p, "work") if w["issue"] == 8]
        self.assertEqual(other["attempt"], 1)

    # ---------------------------------------------------------- attempt limit

    def test_kept_work_resumes_on_the_last_start_but_not_past_the_attempt_limit(self):
        self.ticket(3)
        work = self.resumed(plan(self.gh))
        self.assertEqual(work["attempt"], 4)
        self.assertIn("start 4 of 4", work["why"])
        self.setUp()
        self.ticket(4)
        self.stopped(plan(self.gh), "4 of 4 starts used and no pull request")

    def test_the_attempt_limit_follows_the_business_s_fix_attempts(self):
        # start_cap is max_fix_attempts + 2 (agentlib/config.py).
        self.ticket(4)
        work = self.resumed(plan(self.gh, cfg=fx.cfg(max_fix_attempts=3, **LIMITS)))
        self.assertIn("start 5 of 5", work["why"])
        self.stopped(plan(self.gh, cfg=fx.cfg(max_fix_attempts=1, **LIMITS)), "4 of 3 starts used")

    def test_a_fresh_count_is_still_not_a_first_start(self):
        """business.yml `fix_rounds.while_findings_shrink`: every start is before the latest new low, so none counts toward the limit, and the
        retry still carries the first start's task: it is held to what the ticket said then, not to what it says now."""
        self.gh.run_ledger(*[fx.started("app", 7, at=fx.ago(minutes=58 - n), task="a" * 32) for n in range(4)])
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, chr(ord("a") + n) * 40, "request_changes", "medium", at=fx.ago(minutes=48 - n), run=self.run,
                                                     reasons=[f"[new] finding {i}" for i in range(3 - n)]) for n in range(2)])
        cfg = fx.cfg(**LIMITS)
        self.stopped(plan(self.gh, cfg=cfg), "4 of 4 starts used and no pull request")
        (work,) = [w for w in actions(plan(self.gh, cfg=dataclasses.replace(cfg, fix_rounds_while_findings_shrink=True)), "work") if w["issue"] == 7]
        self.assertEqual((work["attempt"], work["task_hash"]), (5, "a" * 32))
        self.assertIn("start 5, its findings shrink", work["why"])

    def test_a_pull_request_s_fresh_count_keeps_the_attempts_own_number(self):
        """Kept work is stored under the attempt's number and never overwritten, so no two attempts may share one."""
        self.gh.items["app"].clear()
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-working"))
        self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", SHA)] = [fx.check()]
        self.gh.run_ledger(*[fx.started("app", 7, at=fx.ago(minutes=58 - n), mode="new" if n == 0 else "fix", task="a" * 32) for n in range(3)])
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, sha, "request_changes", "medium", at=fx.ago(minutes=48 - n), run=self.run,
                                                     reasons=[f"[new] finding {i}" for i in range(3 - n)]) for n, sha in enumerate(("a" * 40, SHA))])
        cfg = dataclasses.replace(fx.cfg(**LIMITS), fix_rounds_while_findings_shrink=True)
        (work,) = [w for w in actions(plan(self.gh, cfg=cfg), "work") if w["issue"] == 7]
        self.assertEqual((work["mode"], work["pr"], work["attempt"]), ("fix", 12, 4))
        self.assertIn("start 4 of 4", work["why"])

    # ------------------------------------------------------------- review cap

    def test_reviews_of_earlier_attempts_count_toward_the_retry_s_review_cap(self):
        # Two earlier attempts, each with its own work run and verdicts: the retry counts both, not only the latest's.
        self.ticket(1, reviews=5, split=3)
        work = self.resumed(plan(self.gh))
        self.assertIn("start 3 of 4", work["why"])
        self.assertIn("review 6 of 6", work["why"])
        self.setUp()
        self.ticket(1, reviews=6, split=3)
        self.stopped(plan(self.gh), "6 reviews, the review cap")
        # Either attempt's verdicts alone stay under the cap: the stop comes from the sum.
        self.setUp()
        self.ticket(1, reviews=3)
        self.assertIn("review 4 of 6", self.resumed(plan(self.gh))["why"])

    def test_a_reviewer_that_could_not_answer_uses_none_of_the_review_cap(self):
        self.ticket(1, reviews=5, split=2)
        unavailable = fx.ledger("app", 7, "9" * 40, "unavailable", "unknown", at=fx.ago(minutes=42))
        self.gh.comment_map[(fx.CONTROL, 2)].insert(-1, unavailable)
        work = self.resumed(plan(self.gh))
        self.assertIn("review 6 of 6", work["why"])

    # ---------------------------------------------------------------- refunds

    def test_the_refund_bounds_tested_here_are_the_engine_s_own(self):
        # The tests below count refunds with these literals; this ties them to what WorkItem reads
        # (scripts/agentlib/markers.py MAX_REFUNDS, MAX_RESTART_REFUNDS), so a change to either is seen here.
        self.assertEqual((markers.MAX_REFUNDS, markers.MAX_RESTART_REFUNDS), (PLAIN_REFUNDS, RESTART_REFUNDS))
        # And WorkItem takes back exactly that many of each kind, no more, on a ledger of nothing but starts and refunds.
        restart = fx.NOW - timedelta(minutes=52)
        lines = ([fx.started("app", 7, at=fx.ago(minutes=58)) for _ in range(20)]     # each before the refunds, as a start is
                 + [self.refund() for _ in range(PLAIN_REFUNDS + 2)]
                 + [self.refund(restart=restart, cause="crash") for _ in range(RESTART_REFUNDS + 2)])
        item = markers.work_item(markers.run_entries(lines, ACTIONS_BOT), "app", 7, EPOCH)
        self.assertEqual((item.refunds, len(item.starts)), (PLAIN_REFUNDS + RESTART_REFUNDS, 20 - PLAIN_REFUNDS - RESTART_REFUNDS))

    def test_a_refunded_start_is_not_counted_so_the_retry_still_resumes(self):
        self.ticket(4, self.refund())
        work = self.resumed(plan(self.gh))
        self.assertEqual(work["attempt"], 4)
        self.assertIn("start 4 of 4", work["why"])

    def test_plain_refunds_count_at_most_max_refunds(self):
        extra = 4 + PLAIN_REFUNDS - 1
        self.ticket(extra, *[self.refund() for _ in range(PLAIN_REFUNDS)])
        self.assertEqual(self.resumed(plan(self.gh))["attempt"], 4)
        # One more refund than the bound takes back nothing more: the ticket is at its limit.
        self.setUp()
        self.ticket(extra + 1, *[self.refund() for _ in range(PLAIN_REFUNDS + 1)])
        self.stopped(plan(self.gh), "4 of 4 starts used")

    def test_restart_refunds_have_their_own_bound(self):
        restart = fx.NOW - timedelta(minutes=52)
        plain = [self.refund() for _ in range(PLAIN_REFUNDS)]
        restarts = [self.refund(restart=restart, cause="crash") for _ in range(RESTART_REFUNDS)]
        counted = 3
        self.ticket(counted + len(plain) + len(restarts), *plain, *restarts)
        work = self.resumed(plan(self.gh))
        self.assertEqual(work["attempt"], counted + 1, "both kinds of refund taken back in full")
        # Past the restart bound, a further restart refund takes back nothing.
        self.setUp()
        restarts.append(self.refund(restart=restart, cause="crash"))
        self.ticket(counted + len(plain) + len(restarts), *plain, *restarts)
        self.stopped(plan(self.gh), "4 of 4 starts used")


class ARefundTakesBackItsOwnStart(unittest.TestCase):
    """lab-infra#2078, 2026-12-25: three starts of it were refunded, then the lead started it again. Its next three starts were
    taken back by those three refunds, so the limit of 4 gave seven."""

    def lines(self, *said):
        """(kind, the run that wrote it, more) for each line, a minute apart."""
        return markers.run_entries([fx.comment(markers.run_marker(kind, "app", 7, EPOCH, run=run, **more) + "\nnote", user=ACTIONS_BOT, at=fx.ago(minutes=600 - n))
                                    for n, (kind, run, more) in enumerate(said)], ACTIONS_BOT)

    @staticmethod
    def start(tick, work=0, mode="fix"):
        return [("start", tick, dict(mode=mode, account=1))] + ([("dispatched", tick, dict(work=work))] if work else [])

    def left(self, *said):
        return [e["run"] for e in markers.WorkItem(self.lines(*said)).starts]

    def test_starts_made_after_the_refunds_all_count(self):
        waited, lost = dict(waited=True), dict(infra="runner_lost")
        for name, works in (("named", (901, 902, 903)), ("no line names the run", (0, 0, 0))):
            before = [*self.start(1, works[0]), ("refund", works[0] or 901, waited), *self.start(2, works[1]), ("refund", works[1] or 902, lost),
                      *self.start(3, works[2]), ("refund", works[2] or 903, lost)]
            with self.subTest(name):
                self.assertEqual(self.left(*before), [])
                for made in range(1, 5):
                    after = [line for n in range(made) for line in self.start(10 + n, 910 + n if works[0] else 0)]
                    self.assertEqual(self.left(*before, *after), [10 + n for n in range(made)])

    def test_a_late_refund_takes_back_the_start_of_its_run_and_not_the_newest(self):
        two = [*self.start(1, 901), *self.start(2, 902)]
        self.assertEqual(self.left(*two, ("refund", 901, {})), [2])
        self.assertEqual(self.left(*two, ("refund", 902, {})), [1])
        self.assertEqual(self.left(*two, ("refund", 50, dict(parked=901))), [2], "the tick's refund of a parked attempt names the attempt")
        self.assertEqual(self.left(*two, ("refund", 777, {})), [1], "a run no line names: the newest before it")
        self.assertEqual(self.left(*two, ("refund", 777, {}), ("refund", 902, {})), [], "which is never one another refund names")
        self.assertEqual(self.left(("refund", 777, {}), *two), [1, 2])

    def test_one_start_is_taken_back_once(self):
        item = markers.WorkItem(self.lines(*self.start(1, 901), *self.start(2, 902), ("refund", 902, {}), ("refund", 902, dict(waited=True))))
        self.assertEqual([e["run"] for e in item.starts], [1])
        self.assertEqual(len(item.starts) + item.refunds, 2, "and explains one run, not two (planner, runs the ledger does not explain)")

    def test_a_cancel_takes_back_the_start_of_its_own_tick(self):
        self.assertEqual(self.left(*self.start(1), *self.start(2), ("cancel", 1, {})), [2])
        self.assertEqual(self.left(*self.start(1), ("cancel", 1, {}), *self.start(2)), [2])

    def test_the_bound_holds_and_the_newest_refunds_are_the_ones_that_count(self):
        said = [line for n in range(PLAIN_REFUNDS + 2) for line in [*self.start(1 + n, 901 + n), ("refund", 901 + n, {})]]
        self.assertEqual(self.left(*said), [1, 2])


if __name__ == "__main__":
    unittest.main()
