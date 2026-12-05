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
    def test_the_account_whose_week_resets_soonest(self):
        """The readings of 2026-12-02: account 2 (46%) resets 11 hours before
        account 1 (10%), so it is spent first, until its line."""
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10, resets=NOW + timedelta(days=6, hours=18)),
                                            fx.usage(2, 0.46, resets=NOW + timedelta(days=6, hours=7))])
        self.assertEqual(self.planner_for().pick_account(), 2)
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10, resets=NOW + timedelta(days=6, hours=18)),
                                            fx.usage(2, 0.86, resets=NOW + timedelta(days=6, hours=7))])
        self.assertEqual(self.planner_for().pick_account(), 1, "past 85% of its week: no new attempt")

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
        self.assertIn("86% of its week (new attempts stop at 85%)", p.account_reasons[1])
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


if __name__ == "__main__":
    unittest.main()
