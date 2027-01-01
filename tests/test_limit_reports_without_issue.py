"""An account's limit line from a run with no GitHub issue counts for its
account (ticket 5046, control#5724).

A run of a tracker item with no issue is named `work app#0 plane:ticket 7 new a1`
(markers.work_run_name) and writes its limit line with the item's reference,
`work app#ticket 7` (scripts/work.py `source_key`). The planner must compare the
line with that key, not with `app#0`, for the Claude accounts (`reports`) and
for the ChatGPT plan (account 0, `gpt_until`). Uses the existing fakes as they are."""

from __future__ import annotations

import dataclasses
import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import markers, planner

# A work.yml run of a Plane item with no issue, named the way work.yml names it.
ITEM_RUN = fx.register(2_950_001, "work.yml", markers.work_run_name("app", 0, "new", 1, subject="plane:ticket 7"))


def gpt_cfg():
    return dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol")


class Base(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def loaded(self, lines, cfg=None):
        self.gh.state_issue("Accounts", 1, [fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=4)) for line in lines])
        p = planner._Planner(cfg or gpt_cfg(), self.gh, NOW, 2, ())
        p.load_runs()
        p.load_repos()
        p.load_ledgers()
        return p

    def claude_line(self, source, run):
        return markers.account_line(1, NOW - timedelta(minutes=5), source, run)

    def gpt_line(self, source, run):
        return markers.account_line(0, NOW - timedelta(minutes=5), source, run, until=NOW + timedelta(minutes=50))


class WithoutAnIssue(Base):
    def test_a_claude_accounts_limit_counts(self):
        p = self.loaded([self.claude_line("work app#ticket 7", ITEM_RUN)])
        self.assertEqual([(r["account"], r["key"]) for r in p.reports], [(1, "app#ticket 7")], "the item's own line is kept")
        self.assertIn(1, p.limited, "account 1 is benched")

    def test_the_chatgpt_plans_limit_counts(self):
        p = self.loaded([self.gpt_line("work app#ticket 7", ITEM_RUN)])
        self.assertEqual(p.gpt_until, NOW + timedelta(minutes=50), "GPT starts pause until the plan's reset")

    def test_a_line_naming_another_item_counts_for_nothing(self):
        for source in ("work app#ticket 8", "work app#0", "work other#ticket 7"):
            with self.subTest(source=source):
                p = self.loaded([self.claude_line(source, ITEM_RUN), self.gpt_line(source, ITEM_RUN)])
                self.assertEqual(p.reports, [])
                self.assertNotIn(1, p.limited)
                self.assertIsNone(p.gpt_until)


class WithAnIssue(Base):
    def test_its_own_line_counts_as_before(self):
        run = fx.work_run("app", 7)
        p = self.loaded([self.claude_line("work app#7", run), self.gpt_line("work app#7", run)])
        self.assertEqual([(r["account"], r["key"]) for r in p.reports], [(1, "app#7")])
        self.assertIn(1, p.limited)
        self.assertEqual(p.gpt_until, NOW + timedelta(minutes=50))

    def test_another_issues_line_counts_for_nothing(self):
        run = fx.work_run("app", 7)
        for source in ("work app#8", "work app#ticket 7"):
            with self.subTest(source=source):
                p = self.loaded([self.claude_line(source, run), self.gpt_line(source, run)])
                self.assertEqual(p.reports, [])
                self.assertIsNone(p.gpt_until)


if __name__ == "__main__":
    unittest.main()
