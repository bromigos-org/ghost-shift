"""Who writes a ticket that names no writer itself (business.yml `writers`;
docs/how-it-works.md, "Which model writes"): the company's shares between
Claude and GPT, the account a Claude start takes, the switch to GPT when the
Claude weeks run out, the second try on the other family, and scheduled jobs
kept off the coding accounts. Against the fake GitHub; no network."""

from __future__ import annotations

import dataclasses
import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import config, markers, planner


def cfg(**over):
    base = dict(work_gpt_model="gpt-6.2-sol", writers_weights={"claude": 7, "gpt": 3})
    base.update(over)
    return dataclasses.replace(fx.cfg(), **base)


def gpt_start(issue, mode="new"):
    return fx.comment(markers.run_marker("start", "app", issue, fx.EPOCH, mode, 1, run=fx.TICK_RUN, family="gpt") + "\nnote", user=fx.ACTIONS_BOT)


class Base(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, c=None, accounts=2):
        return planner.build_plan(c or cfg(), self.gh, NOW, accounts)

    def works(self, p):
        return {a["issue"]: a for a in p["actions"] if a["type"] == "work"}

    def planner_for(self, c=None, accounts=2):
        p = planner._Planner(c or cfg(), self.gh, NOW, accounts, ())
        p.load_runs()
        p.load_repos()
        p.load_ledgers()
        p.open_issues.setdefault("app", {}).update({i["number"]: i for i in self.gh.items.get("app", [])})
        return p


class Shares(Base):
    def test_even_shares_split_new_tickets_and_say_why(self):
        for n in range(1, 41):
            self.gh.add_issue("app", n, labels=("agent-ready",))
        p = self.planner_for(dataclasses.replace(cfg(), limits={**fx.cfg().limits, "max_parallel_work": 100, "max_new_work_per_tick": 100}))
        drawn = [p.share_family("app", n) for n in range(1, 41)]
        self.assertTrue(5 <= drawn.count("gpt") <= 20, drawn.count("gpt"))
        self.assertEqual(drawn, [p.share_family("app", n) for n in range(1, 41)], "fixed per ticket")

    def test_the_choice_is_on_the_start(self):
        gpt_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "gpt")
        claude_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "claude")
        self.gh.add_issue("app", gpt_issue, labels=("agent-ready",))
        self.gh.add_issue("app", claude_issue, labels=("agent-ready",))
        works = self.works(self.plan())
        self.assertEqual(works[gpt_issue]["family"], "gpt")
        self.assertIn("written by GPT, reviewed by the lab's model and then Claude: the company's writer shares (Claude 7 : GPT 3)", works[gpt_issue]["why"])
        self.assertEqual((works[gpt_issue]["why_code"], works[gpt_issue]["plan"]), ("weights", "chatgpt-plan"))
        self.assertEqual(works[claude_issue]["family"], "claude")
        self.assertIn("written by Claude, reviewed by GPT", works[claude_issue]["why"])

    def test_a_label_and_lore_still_win(self):
        gpt_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "gpt")
        self.gh.add_issue("app", gpt_issue, labels=("agent-ready", "model:claude"))
        self.assertEqual(self.works(self.plan())[gpt_issue]["family"], "claude")

    def test_no_gpt_share_is_the_old_rule(self):
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        work = self.works(self.plan(cfg(writers_weights={"claude": 1, "gpt": 0})))[7]
        self.assertEqual(work["family"], "claude")
        self.assertNotIn("written by", work["why"])

    def test_gpt_at_its_limit_hands_the_ticket_to_claude(self):
        gpt_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "gpt")
        self.gh.add_issue("app", gpt_issue, labels=("agent-ready",))
        p = self.planner_for()
        p.gpt_until = NOW + timedelta(hours=2)
        family, account, _ = p.writer_for("app", gpt_issue)
        self.assertEqual((family, account is not None), ("claude", True))
        self.assertIn("the shares gave it to GPT, but GPT has no room", p.choice)


class Accounts(Base):
    def test_the_account_with_the_most_room_under_its_pace_line(self):
        """Account 2 (46%) resets 11 hours before account 1 (10%), but 1 has
        used 19% of its pace line and 2 80%: 1 takes the start (until
        2026-12-12 the soonest reset went first, and account 1 took every
        start while accounts 3 and 4 sat idle)."""
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10, resets=NOW + timedelta(days=3, hours=18)),
                                            fx.usage(2, 0.46, resets=NOW + timedelta(days=3, hours=7))])
        self.assertEqual(self.planner_for().pick_account(), 1)
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.50, resets=NOW + timedelta(days=3, hours=18)),
                                            fx.usage(2, 0.46, resets=NOW + timedelta(days=3, hours=7))])
        self.assertEqual(self.planner_for().pick_account(), 2)
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10, resets=NOW + timedelta(days=3, hours=18)),
                                            fx.usage(2, 0.86, resets=NOW + timedelta(days=3, hours=7))])
        self.assertEqual(self.planner_for().pick_account(), 1, "past 85% of its week: no new attempt")

    def test_an_old_reading_over_the_cap_is_its_last_known_value(self):
        """2026-12-14: account 2's last reading, 93% of its week at 12-12 16:14
        UTC (cap 85%), was over a day old; it counted as unread, went first
        ("read it now") and took new attempts. Now an old reading is the
        account's last known value until its window resets: it takes no new
        attempt, says when it takes work again, and a fix round still may."""
        resets = NOW + timedelta(days=1, hours=1)
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.30, resets=NOW + timedelta(days=3)),
                                            fx.usage(2, 0.93, resets=resets, when=fx.ago(days=2))])
        p = self.planner_for()
        self.assertEqual(p.pick_account(), 1)
        self.assertEqual(p.account_reasons[2], f"account 2: 93% of its week (new attempts stop at 85%; it takes new work again at its reset, {markers.iso(resets)})")
        self.assertNotIn(2, p.reading_now)
        self.assertIsNotNone(self.planner_for().pick_account(fix=True))
        # At its reset the window is no reading: the account is read again at once.
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.30, resets=NOW + timedelta(days=3)),
                                            fx.usage(2, 0.93, resets=NOW - timedelta(minutes=1), when=fx.ago(days=2))])
        p = self.planner_for()
        self.assertEqual(p.pick_account(), 2)
        self.assertIn(2, p.reading_now)

    def test_an_old_reading_under_its_line_ranks_by_its_value_not_first(self):
        """An old reading is no longer "unread" (tier 0, read now): it ranks by
        its share of its pace line like any reading. Account 2, last read two
        days ago at 50% of a week half gone (0.91 of its line), comes after
        account 1 at 10% (0.18)."""
        resets = NOW + timedelta(days=3, hours=12)
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10, resets=resets), fx.usage(2, 0.50, resets=resets, when=fx.ago(days=2))])
        p = self.planner_for()
        self.assertEqual(p.pick_account(), 1)
        self.assertEqual(p.reading_now, set())
        # Over its line, an old reading benches it by pace as a new one would.
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10, resets=resets), fx.usage(2, 0.70, resets=resets, when=fx.ago(days=2))])
        p = self.planner_for()
        self.assertEqual(p.pick_account(), 1)
        self.assertIn("over its pace line", p.account_reasons[2])

    def test_an_account_over_its_pace_line_takes_no_new_attempt(self):
        """ticket 1544, the readings of 2026-12-06: an account that used 46%
        of its week a day into it (14% gone, line 19%) would run out days
        before its reset. The start goes to the one under its line, and the
        plan names the paced account and why."""
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.46, resets=NOW + timedelta(days=6)),
                                            fx.usage(2, 0.15, resets=NOW + timedelta(days=6, hours=2))])
        p = self.planner_for()
        self.assertEqual(p.pick_account(), 2)
        self.assertIn("account 1: 46% of its week, over its pace line of 19% (14% of the week gone", p.account_reasons[1])
        self.assertEqual(set(p.paced_out), {1})
        self.assertIsNotNone(p.pick_account(fix=True), "a fix round of an attempt already on it goes on")

    def test_every_account_over_its_pace_line_sends_new_work_to_gpt(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.46, resets=NOW + timedelta(days=6)),
                                            fx.usage(2, 0.40, resets=NOW + timedelta(days=6))])
        claude_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "claude")
        p = self.planner_for()
        self.assertEqual(p.writer_for("app", claude_issue)[0], "gpt")
        self.assertIn("over its pace line", p.choice)

    def test_the_pace_line_follows_the_week_and_can_be_turned_off(self):
        p = self.planner_for()
        self.assertAlmostEqual(p.pace_line({"resets_at": NOW + timedelta(days=7)}), 0.05)
        self.assertAlmostEqual(p.pace_line({"resets_at": NOW + timedelta(days=3, hours=12)}), 0.55)
        self.assertAlmostEqual(p.pace_line({"resets_at": NOW}), 1.0)
        self.assertIsNone(p.pace_line({}))
        off = self.planner_for(cfg(writers_account_pace_margin_pct=100))
        self.assertIsNone(off.pace_line({"resets_at": NOW + timedelta(days=7)}))
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.46, resets=NOW + timedelta(days=6)), fx.usage(2, 0.46, resets=NOW + timedelta(days=6))])
        self.assertIsNotNone(self.planner_for(cfg(writers_account_pace_margin_pct=100)).pick_account(), "100: the old rule")

    def test_a_fix_round_keeps_its_account_past_the_line(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.90), fx.usage(2, 0.90)])
        p = self.planner_for()
        self.assertIsNone(p.pick_account())
        self.assertIsNotNone(p.pick_account(fix=True))

    def test_no_new_start_past_the_lines(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.86), fx.usage(2, 0.85, window="five_hour", resets=NOW + timedelta(hours=2)),
                                            fx.usage(2, 0.20)])
        p = self.planner_for()
        self.assertIsNone(p.pick_account())
        self.assertIn("86% of its week (new attempts stop at 85%; it takes new work again at its reset", p.account_reasons[1])
        self.assertIn("85% of its five-hour window (new attempts stop at 80%)", p.account_reasons[2])

    def test_with_no_claude_room_gpt_writes_and_says_why(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.97), fx.usage(2, 0.99)])
        claude_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "claude")
        p = self.planner_for()
        self.assertEqual(p.writer_for("app", claude_issue)[0], "gpt")
        self.assertIn("no Claude account may take a new attempt", p.choice)
        self.assertEqual(p.choice_code, "plan_room")

    def test_a_fix_round_stays_on_its_attempts_family(self):
        claude_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "claude")
        p = self.planner_for()
        self.assertEqual(p.writer_for("app", claude_issue, keep="gpt", fix=True)[0], "gpt")
        self.assertEqual(p.choice_code, "keep")
        gpt_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "gpt")
        self.assertEqual(p.writer_for("app", gpt_issue, keep="claude", fix=True)[0], "claude")
        self.assertEqual(p.choice_code, "keep")

    def test_only_a_fix_round_may_pass_the_lines(self):
        """Kept work carried on (a resume) is a new attempt: it keeps its
        family but respects the lines (one went to an account at 99%
        on 2026-12-02)."""
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.90), fx.usage(2, 0.99)])
        p = self.planner_for()
        family, account, why = p.writer_for("app", 7, keep="claude", fix=False)
        self.assertEqual((family, account), ("claude", None))
        self.assertTrue(why)
        self.assertIsNotNone(p.writer_for("app", 7, keep="claude", fix=True)[1], "a fix round may")

    def test_engine_work_is_shared_unless_it_opens_a_stricter_path(self):
        """Decision 20261202-160000: engine tickets go into the share; one
        whose `agent-may-edit:` names a control file closed or gated to
        ghosts stays Claude's."""
        self.gh.add_repo("control")
        c = cfg(control_repo="control")
        p = self.planner_for(c)
        gpt_issue = next(n for n in range(1, 80) if p.share_family("control", n) == "gpt")
        p.open_issues.setdefault("control", {})[gpt_issue] = {"number": gpt_issue, "labels": [], "body": "Fix the docs.\n"}
        self.assertEqual(p.writer_for("control", gpt_issue)[0], "gpt")
        self.assertEqual(p.choice_code, "weights")
        for body in ("agent-may-edit: scripts/agentlib/planner.py\n", "Do it.\n\nagent-may-edit: `scripts/review.py`, docs/x.md\n"):
            with self.subTest(body=body):
                p.open_issues["control"][gpt_issue] = {"number": gpt_issue, "labels": [], "body": body}
                self.assertEqual(p.writer_for("control", gpt_issue)[0], "claude")
                self.assertEqual(p.choice_code, "project")
        p.open_issues["control"][gpt_issue] = {"number": gpt_issue, "labels": [], "body": "agent-may-edit: docs/how-it-works.md\n"}
        self.assertEqual(p.writer_for("control", gpt_issue)[0], "gpt", "an ordinary path opens nothing stricter")


def plan_usage(utilization, window="seven_day", resets=None, when=None):
    """A ChatGPT plan reading (account 0): the gate's headers, written by a review run."""
    run = fx.register(7_000_000 + int(utilization * 100) + (1 if window == "five_hour" else 0), "review.yml", f"review app#80 {fx.SHA}")
    found = {"window": window, "utilization": utilization, "resets_at": resets or (NOW + timedelta(days=2))}
    return fx.comment(markers.usage_line(0, found, run), user=fx.ACTIONS_BOT, at=markers.iso(when) if when else None)


class PlanRoom(Base):
    """The ChatGPT plan's own reading (account 0) gives GPT the lines a Claude
    account has, ends a guessed rest at the plan's reset, and the family
    further under its pace line goes first (2026-12-10)."""

    def test_the_plan_at_its_week_hands_gpt_tickets_to_claude(self):
        resets = NOW + timedelta(hours=1)
        self.gh.state_issue("Accounts", 1, [plan_usage(1.0, resets=resets, when=NOW - timedelta(days=3))])
        p = self.planner_for()
        self.assertIn(f"GPT has no room until {markers.iso(resets)} (the plan at 100% of its week", p.gpt_ready())
        self.assertEqual(p.gpt_ready(fix=True), "", "a fix round already on GPT waits only for the plan's limit")
        gpt_issue = next(n for n in range(1, 50) if self.planner_for(cfg(writers_weights={"claude": 0, "gpt": 1})).share_family("app", n) == "gpt")
        self.gh.add_issue("app", gpt_issue, labels=("agent-ready",))
        p = self.planner_for(cfg(writers_weights={"claude": 0, "gpt": 1}))
        family, account, _ = p.writer_for("app", gpt_issue)
        self.assertEqual((family, account is not None), ("claude", True))

    def test_over_its_pace_line_gpt_takes_no_new_attempt(self):
        # A day into its week (14% gone, line 19%), the plan at 46%.
        self.gh.state_issue("Accounts", 1, [plan_usage(0.46, resets=NOW + timedelta(days=6))])
        self.assertIn("GPT is over its pace line: the plan at 46% of its week, its line 19%", self.planner_for().gpt_ready())
        self.gh.state_issue("Accounts", 1, [plan_usage(0.10, resets=NOW + timedelta(days=6))])
        self.assertEqual(self.planner_for().gpt_ready(), "")

    def test_a_guessed_rest_ends_at_the_plans_reset(self):
        """2026-12-10: the plan read 100% with its week resetting at 00:13Z; the
        refused runs' guess rested GPT 12 hours from each refusal."""
        resets = NOW + timedelta(minutes=50)
        self.gh.state_issue("Accounts", 1, [plan_usage(1.0, resets=resets, when=NOW - timedelta(days=2)),
                                            fx.limit(0, "work app#5", when=NOW - timedelta(minutes=10))])
        p = self.planner_for()
        self.assertEqual(p.gpt_until, resets)
        # No reading at its cap: the guess is all there is.
        self.gh.state_issue("Accounts", 1, [plan_usage(0.30, resets=resets), fx.limit(0, "work app#5", when=NOW - timedelta(minutes=10))])
        self.assertGreater(self.planner_for().gpt_until, resets)

    def test_a_reading_with_room_after_the_last_refusal_ends_the_rest(self):
        """2026-12-10: refusals at 23:39-00:13Z each guessed 12 hours, so the
        plan rested to 12:13Z the next day; its week reset at 00:14Z and the
        gate's readings said 0-1% from 00:27Z. A reading written after the
        last refusal, with room, ends the rest at once."""
        refusals = [fx.comment(markers.account_line(0, NOW - timedelta(minutes=m), "work app#5", fx.work_run("app", 5), until=NOW + timedelta(hours=11)),
                               user=fx.ACTIONS_BOT, at=fx.ago(minutes=m - 1)) for m in (50, 40)]
        week = NOW + timedelta(days=7)
        self.gh.state_issue("Accounts", 1, refusals + [plan_usage(0.01, resets=week, when=NOW - timedelta(minutes=20))])
        p = self.planner_for()
        self.assertIsNone(p.gpt_until)
        self.assertEqual(p.gpt_ready(), "")
        # A reading from before the last refusal says nothing of it: the rest stays.
        self.gh.state_issue("Accounts", 1, [plan_usage(0.01, resets=week, when=NOW - timedelta(minutes=45))] + refusals)
        self.assertEqual(self.planner_for().gpt_until, NOW + timedelta(hours=11))
        # A fresh reading at its cap: its reset, as before, never "room".
        self.gh.state_issue("Accounts", 1, refusals + [plan_usage(1.0, resets=NOW + timedelta(hours=2), when=NOW - timedelta(minutes=20))])
        self.assertEqual(self.planner_for().gpt_until, NOW + timedelta(hours=2))

    def test_the_rest_moves_only_with_a_new_line(self):
        """Two ticks over the same ledger give the same rest: no tick extends it."""
        line = fx.comment(markers.account_line(0, NOW - timedelta(minutes=10), "work app#5", fx.work_run("app", 5), until=NOW + timedelta(minutes=20)),
                          user=fx.ACTIONS_BOT, at=fx.ago(minutes=9))
        self.gh.state_issue("Accounts", 1, [line])
        first = self.planner_for().gpt_until
        later = planner._Planner(cfg(), self.gh, NOW + timedelta(minutes=5), 2, ())
        later.load_runs()
        later.load_repos()
        later.load_ledgers()
        self.assertEqual((first, later.gpt_until), (NOW + timedelta(minutes=20), NOW + timedelta(minutes=20)))

    def test_the_plans_reading_is_on_the_plan(self):
        resets = NOW + timedelta(days=6)
        self.gh.state_issue("Accounts", 1, [plan_usage(0.01, resets=resets, when=NOW - timedelta(minutes=20))])
        p = self.plan()
        self.assertEqual(p["accounts"]["gpt_usage"], {"seven_day": {"utilization": 0.01, "resets_at": markers.iso(resets),
                                                                    "as_of": markers.iso(NOW - timedelta(minutes=20))}})

    def test_the_family_further_under_its_pace_line_goes_first(self):
        resets = NOW + timedelta(days=3, hours=12)   # half the week gone: the line at 55%
        self.gh.state_issue("Accounts", 1, [plan_usage(0.20, resets=resets),
                                            fx.usage(1, 0.50, resets=resets), fx.usage(2, 0.52, resets=resets)])
        p = self.planner_for(cfg(writers_weights={"claude": 1, "gpt": 0}))
        self.assertEqual(p.room_family(), "gpt")
        drawn = {self.planner_for().share_family("app", n) for n in range(1, 30)}
        self.assertEqual(drawn, {"gpt"}, "by room, whatever the drawn share")
        self.gh.state_issue("Accounts", 1, [plan_usage(0.50, resets=resets),
                                            fx.usage(1, 0.10, resets=resets), fx.usage(2, 0.52, resets=resets)])
        p = self.planner_for()
        self.assertEqual(p.room_family(), "claude")
        self.assertEqual(p.account_reasons, {}, "asking the room is not a start's reason")

    def test_an_unread_account_is_read_now_then_the_plan_with_a_reading_goes_first(self):
        """An account with no reading takes the next start, which reads it
        (`pick_account`, `account_rank`); while that run is on it, it counts
        as full and the plan with a reading takes the shared ticket.
        2026-12-12: accounts 3 and 4 had no reading and were never started."""
        resets = NOW + timedelta(days=3, hours=12)
        self.gh.state_issue("Accounts", 1, [plan_usage(0.05, resets=resets), fx.usage(1, 0.50, resets=resets)])
        self.assertEqual(self.planner_for().room_family(), "claude", "account 2 has no reading: a start reads it now")
        self.gh.runs = [fx.run("work other#9 new a2", status="in_progress")]
        self.assertEqual(self.planner_for().room_family(), "gpt", "account 2 is being read; account 1 is further into its line than the plan")
        self.gh.runs = []
        self.gh.state_issue("Accounts", 1, [plan_usage(0.05, resets=resets)])
        self.assertEqual(self.planner_for().room_family(), "claude")

    def test_each_side_by_its_share_of_its_pace_line(self):
        """2026-12-12: the plan at 2% of a week a day old (line 19% here) and
        account 1 at 38% of a week half gone (line 55%): by points left (17
        against 17) the draw was Claude's; by share of the line (0.11 against
        0.69) the plan is further under."""
        self.gh.state_issue("Accounts", 1, [plan_usage(0.02, resets=NOW + timedelta(days=6)),
                                            fx.usage(1, 0.38, resets=NOW + timedelta(days=3, hours=12)),
                                            fx.usage(2, 0.93, resets=NOW + timedelta(days=3))])
        self.assertEqual(self.planner_for().room_family(), "gpt")
        self.gh.state_issue("Accounts", 1, [plan_usage(0.17, resets=NOW + timedelta(days=6)),
                                            fx.usage(1, 0.38, resets=NOW + timedelta(days=3, hours=12))])
        self.assertEqual(self.planner_for().room_family(), "claude", "the plan at 0.89 of its line, account 1 at 0.69")

    def test_with_no_plan_reading_the_drawn_share_decides(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        p = self.planner_for()
        self.assertEqual(p.room_family(), "")
        drawn = [p.share_family("app", n) for n in range(1, 41)]
        self.assertTrue(5 <= drawn.count("gpt") <= 20, drawn.count("gpt"))


    def test_an_old_plan_reading_is_its_last_known_value(self):
        """2026-12-14: the plan's last reading, 3% at 12-13 07:05 UTC, was over
        a day old, so the shared tickets fell back to the drawn shares
        (Claude 7 : GPT 3) while the plan sat nearly unused. A window's use
        only grows until it resets, so an old reading is a floor of it: the
        plan at 5% (line 76%) is further under its line than account 1 at
        10% (0.07 against 0.13), whatever the reading's age."""
        self.gh.state_issue("Accounts", 1, [plan_usage(0.05, when=NOW - timedelta(days=2)), fx.usage(1, 0.10), fx.usage(2, 0.10)])
        self.assertEqual(self.planner_for().room_family(), "gpt")
        # And an old one over its pace line still binds.
        self.gh.state_issue("Accounts", 1, [plan_usage(0.46, resets=NOW + timedelta(days=6), when=NOW - timedelta(days=2))])
        self.assertIn("GPT is over its pace line: the plan at 46% of its week", self.planner_for().gpt_ready())


class SecondTry(Base):
    def test_after_a_failed_claude_attempt_gpt_once(self):
        claude_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "claude")
        self.gh.add_issue("app", claude_issue, labels=("agent-ready",))
        self.gh.run_ledger(fx.started("app", claude_issue))
        work = self.works(self.plan())[claude_issue]
        self.assertEqual((work["attempt"], work["family"]), (2, "gpt"))
        self.assertIn("an earlier attempt failed on Claude: this one is on GPT (Codex), once", work["why"])
        self.assertEqual(work["why_code"], "second_try")

    def test_after_a_failed_gpt_attempt_claude_once(self):
        gpt_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "gpt")
        self.gh.add_issue("app", gpt_issue, labels=("agent-ready",))
        self.gh.run_ledger(gpt_start(gpt_issue))
        work = self.works(self.plan())[gpt_issue]
        self.assertEqual((work["attempt"], work["family"]), (2, "claude"))
        self.assertIn("an earlier attempt failed on GPT: this one is on Claude, once", work["why"])

    def test_only_once_then_the_share(self):
        gpt_issue = next(n for n in range(1, 50) if self.planner_for().share_family("app", n) == "gpt")
        self.gh.add_issue("app", gpt_issue, labels=("agent-ready",))
        self.gh.run_ledger(gpt_start(gpt_issue), fx.started("app", gpt_issue))
        work = self.works(self.plan())[gpt_issue]
        self.assertEqual((work["attempt"], work["family"]), (3, "gpt"), "both tried: the ticket's share again")

    def test_the_review_rounds_still_bound_both_families(self):
        """A cross-family gate can loop and drain two plans: the fix rounds
        and the per-ticket review cap hold whatever family writes, and no
        `writers` setting reaches them (docs/how-it-works.md, "Fix rounds")."""
        c = cfg()
        self.assertEqual((c.limit("review_fix_rounds"), c.limit("max_reviews_per_ticket")), (2, 6))
        self.assertFalse([k for k in c.limits if "writer" in k])


class Schedules(Base):
    def test_frontier_jobs_leave_the_claude_accounts_to_writing(self):
        c = cfg(writers_schedules_on_claude=False, accounts_source="broker", schedule_gateway_model="gpt-6.2-sol")
        p = self.planner_for(c)
        frontier = type("S", (), {"id": "weekly-recap", "model": "frontier"})()
        self.assertEqual(p.schedule_account(frontier)[1], "writing_first")
        self.assertIn("kept for the ghosts' writing", planner.FALLBACK_WHY["writing_first"])

    def test_the_old_order_when_the_company_keeps_them_on_claude(self):
        c = cfg(writers_schedules_on_claude=True, accounts_source="broker", schedule_gateway_model="gpt-6.2-sol")
        frontier = type("S", (), {"id": "weekly-recap", "model": "frontier"})()
        self.assertNotEqual(self.planner_for(c).schedule_account(frontier)[1], "writing_first")


class StartLine(unittest.TestCase):
    def test_why_and_plan_on_the_start_line(self):
        line = markers.run_marker("start", "app", 7, fx.EPOCH, "new", 2, why="weights", plan="claude-account-2")
        self.assertIn(" why=weights plan=claude-account-2", line)
        self.assertIn(" why=keep", markers.run_marker("start", "app", 7, fx.EPOCH, "fix", 2, why="keep", plan="claude-account-2"))
        self.assertEqual(markers.plan_name("gpt", 1), "chatgpt-plan")
        self.assertEqual(markers.plan_name("claude", 2), "claude-account-2")
        for bad in (dict(why="because"), dict(plan="someone's plan")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                markers.run_marker("start", "app", 7, fx.EPOCH, "new", 2, **bad)
        with self.assertRaises(ValueError):
            markers.run_marker("round", "app", 7, fx.EPOCH, "new", 2, round_=2, why="weights")


class Settings(unittest.TestCase):
    def test_parsed_and_checked(self):
        text = fx.BUSINESS + "work_gpt:\n  model: gpt-6.2-sol\nwriters:\n  weights:\n    claude: 1\n    gpt: 1\n  schedules_on_claude: false\n"
        c = config.parse(text)
        self.assertEqual((c.writers_weights, c.writers_schedules_on_claude, c.writers_account_week_pct), ({"claude": 1, "gpt": 1}, False, 85))
        for bad in (text.replace("    gpt: 1\n", "    gpt: -1\n"), text.replace("    gpt: 1\n", "    lab: 1\n"),
                    text.replace("work_gpt:\n  model: gpt-6.2-sol\n", ""), text + "  second_try: sometimes\n",
                    text.replace("    claude: 1\n    gpt: 1\n", "    claude: 0\n    gpt: 0\n")):
            with self.subTest(bad=bad[-60:]), self.assertRaises(config.ConfigError):
                config.parse(bad)
        self.assertEqual(config.parse(fx.BUSINESS).writers_weights, {"claude": 1, "gpt": 0}, "a business that says nothing: as before")
        self.assertEqual(config.parse(fx.BUSINESS).writers_account_pace_margin_pct, 5)
        self.assertEqual(config.parse(text + "  account_pace_margin_pct: 10\n").writers_account_pace_margin_pct, 10)
        for bad in ("-1", "101", "true", "'5'"):
            with self.subTest(margin=bad), self.assertRaises(config.ConfigError):
                config.parse(text + f"  account_pace_margin_pct: {bad}\n")


if __name__ == "__main__":
    unittest.main()
