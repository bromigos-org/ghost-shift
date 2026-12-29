"""An important ticket's second try on GPT
(docs/how-it-works.md, "Which model writes"): when an attempt at a ticket
labelled `important` failed, the next attempt is written by GPT through
Codex instead of Claude, once, and goes through the same checks and
reviewers as any run GPT writes. Against the fake GitHub; no network."""

from __future__ import annotations

import dataclasses
import json
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, SHA, FakeGitHub

from agentlib import markers, planner


def gpt_cfg():
    """`writers.second_try: important`, the rule these tests pin (the default
    since 2026-12-02 is `other_family`: tests/test_writer_shares.py)."""
    return dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol", writers_second_try="important")


def gpt_start(issue=7, mode="new"):
    """A start line of the run ledger that names GPT as the writer."""
    return fx.comment(markers.run_marker("start", "app", issue, fx.EPOCH, mode, 1, run=fx.TICK_RUN, family="gpt") + "\nnote", user=fx.ACTIONS_BOT)


class SecondTryOnGPT(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, cfg=None, accounts=2):
        return planner.build_plan(cfg or gpt_cfg(), self.gh, NOW, accounts)

    def works(self, p):
        return [a for a in p["actions"] if a["type"] == "work"]

    def failed_once(self, labels=("agent-ready", "important")):
        """The ticket, and one attempt at it that published nothing."""
        self.gh.add_issue("app", 7, labels=labels)
        self.gh.run_ledger(fx.started("app", 7))

    def test_the_first_attempt_is_claudes_as_before(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "important"))
        (work,) = self.works(self.plan())
        self.assertEqual((work["attempt"], work["family"]), (1, "claude"))

    def test_after_a_failed_attempt_an_important_ticket_goes_to_gpt(self):
        self.failed_once()
        (work,) = self.works(self.plan())
        self.assertEqual((work["mode"], work["attempt"], work["family"]), ("new", 2, "gpt"), "Claude has room, still GPT")
        self.assertIn("this one is on GPT (Codex), once", work["why"])
        # The same run as Claude's second attempt would be: the same limits,
        # task, runners and ledger mode; only the writer differs.
        self.gh.items["app"][0]["labels"] = [{"name": "agent-ready"}]
        (claude,) = self.works(self.plan())
        self.assertEqual(claude["family"], "claude", "without the label: the usual choice")
        same = ("type", "repo", "issue", "mode", "pr", "attempt", "reason", "runner", "review_runner", "tries", "timeout_minutes",
                "label_number", "epoch", "task_hash", "ledger_mode")
        self.assertEqual({k: work.get(k) for k in same}, {k: claude.get(k) for k in same})

    def test_only_once(self):
        """GPT gets one try: when an earlier start was GPT's, the usual choice."""
        self.gh.add_issue("app", 7, labels=("agent-ready", "important"))
        self.gh.run_ledger(fx.started("app", 7), gpt_start())
        (work,) = self.works(self.plan())
        self.assertEqual((work["attempt"], work["family"]), (3, "claude"))

    def test_a_cancelled_start_is_no_failed_attempt(self):
        """A start whose dispatch failed was taken back: nothing ran."""
        self.gh.add_issue("app", 7, labels=("agent-ready", "important"))
        self.gh.run_ledger(fx.started("app", 7), fx.started("app", 7, kind="cancel"))
        (work,) = self.works(self.plan())
        self.assertEqual((work["attempt"], work["family"]), (1, "claude"))

    def test_an_earlier_label_period_does_not_count(self):
        """The start label went on again since: a fresh count, Claude first."""
        self.gh.add_issue("app", 7, labels=("agent-ready", "important"))
        self.gh.run_ledger(fx.started("app", 7, epoch="20261120T090000Z", at=fx.ago(days=7)))
        (work,) = self.works(self.plan())
        self.assertEqual((work["attempt"], work["family"]), (1, "claude"))

    def test_a_persons_choice_still_wins(self):
        self.failed_once(("agent-ready", "important", "model:claude"))
        self.assertEqual(self.works(self.plan())[0]["family"], "claude", "model:claude")
        self.gh.items["app"] = []
        self.gh.add_issue("app", 7, labels=("agent-ready", "important", "lore"))
        self.assertEqual(self.works(self.plan())[0]["family"], "claude", "lore, canon and art are Claude's unless a person says model:gpt")
        self.gh.items["app"] = []
        self.gh.add_issue("app", 7, labels=("agent-ready", "important", "model:lab"))
        self.assertEqual(self.works(self.plan(dataclasses.replace(gpt_cfg(), work_local_model="hive")))[0]["family"], "lab")

    def test_the_retry_comes_before_the_repositorys_default(self):
        """A projects.yml `model: claude` is a default, not a person's choice
        for this ticket: the second try still goes to GPT."""
        self.failed_once()
        with mock.patch.object(planner.lanes_mod.Lanes, "model", lambda _self, _repo: "claude"):
            (work,) = self.works(self.plan())
            self.assertEqual((work["attempt"], work["family"]), (2, "gpt"))
            self.assertIn("this one is on GPT (Codex), once", work["why"])
            # Its first attempt keeps the repository's default.
            self.gh.run_ledger()
            self.assertEqual(self.works(self.plan())[0]["family"], "claude")

    def test_a_model_gpt_label_needs_no_retry_explanation(self):
        """The label alone chose GPT: the retry rule chose nothing, and the
        start's reason does not say it did."""
        self.failed_once(("agent-ready", "important", "model:gpt"))
        (work,) = self.works(self.plan())
        self.assertEqual((work["attempt"], work["family"]), (2, "gpt"))
        self.assertNotIn("GPT (Codex), once", work["why"])

    def test_a_business_without_gpt_keeps_claude(self):
        self.failed_once()
        (work,) = self.works(self.plan(fx.cfg()))
        self.assertEqual((work["attempt"], work["family"]), (2, "claude"), "no work_gpt: as before")
        self.assertNotIn("GPT (Codex)", work["why"])

    def test_gpt_at_its_plans_limit_hands_it_to_claude_with_room(self):
        """The other family is a preference, never a wait while a plan has
        room (2026-12-10: 16 second tries held for a resting ChatGPT plan
        while three Claude accounts had room)."""
        self.failed_once()
        line = markers.account_line(0, NOW - timedelta(minutes=5), "work app#6", fx.work_run("app", 6), until=NOW + timedelta(minutes=50))
        self.gh.state_issue("Accounts", 1, [fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=4))])
        (work,) = self.works(self.plan())
        self.assertEqual((work["attempt"], work["family"]), (2, "claude"))
        self.assertIn("its second try would go to GPT, but GPT has no room until", work["why"])
        self.assertNotIn("this one is on GPT (Codex), once", work["why"])

    def test_gpt_at_its_plans_limit_and_no_claude_account_waits_for_gpt(self):
        self.failed_once()
        line = markers.account_line(0, NOW - timedelta(minutes=5), "work app#6", fx.work_run("app", 6), until=NOW + timedelta(minutes=50))
        self.gh.state_issue("Accounts", 1, [fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=4))])
        p = self.plan(accounts=0)
        self.assertEqual(self.works(p), [])
        self.assertIn("GPT has no room until", json.dumps(p["waiting"]))
        self.assertIn("this one is on GPT (Codex), once", json.dumps(p["waiting"]))

    def test_kept_work_carried_on_stays_with_its_writer(self):
        """Converging kept work goes on in its own writer's session."""
        self.failed_once()
        kept = {"attempt": 1, "run": 4242, "archive": 99, "sha256": "a" * 64, "head": SHA, "base": "b" * 40, "contract": "c" * 64, "converging": True}
        with mock.patch.object(planner._Planner, "kept_for", lambda *_a: kept):
            (work,) = self.works(self.plan())
        self.assertEqual((work["reason"], work["family"]), ("resume", "claude"))

    def test_the_clean_restart_after_red_checks_goes_to_gpt(self):
        """The other failed attempt: a pull request whose checks stayed red
        through its fix rounds is closed and the ticket started again."""
        self.gh.add_issue("app", 7, labels=("agent-ready", "important"))
        pull = self.gh.add_pull("app", 12, 7)
        # As GitHub lists it: the open pull request from the agent branch.
        self.gh.branch_pulls[("app", "agent/issue-7")] = [dict(pull, state="open")]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.checks[("app", SHA)] = [fx.check("lint", conclusion="failure")]
        first, fix = fx.started("app", 7, task="f" * 32), fx.started("app", 7, mode="fix")
        self.gh.run_ledger(first, fix, fix)
        (work,) = self.works(self.plan())
        self.assertEqual((work["mode"], work["reason"], work["family"]), ("new", "restart", "gpt"))
        # A fix round of the same attempt is not a new attempt: the usual choice.
        self.gh.comment_map[(fx.CONTROL, 3)] = [first]
        (work,) = self.works(self.plan())
        self.assertEqual((work["mode"], work["family"]), ("fix", "claude"))

    def test_a_gpt_fix_run_inside_a_claude_attempt_is_not_gpts_try(self):
        """A Claude attempt whose pull request had a fix run on GPT, and whose
        checks stayed red: the clean restart is still GPT's one try."""
        self.gh.add_issue("app", 7, labels=("agent-ready", "important"))
        pull = self.gh.add_pull("app", 12, 7)
        self.gh.branch_pulls[("app", "agent/issue-7")] = [dict(pull, state="open")]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.checks[("app", SHA)] = [fx.check("lint", conclusion="failure")]
        first, fix = fx.started("app", 7, task="f" * 32), fx.started("app", 7, mode="fix")
        self.gh.run_ledger(first, fix, gpt_start(mode="fix"))
        (work,) = self.works(self.plan())
        self.assertEqual((work["mode"], work["reason"], work["family"]), ("new", "restart", "gpt"), "a fix run is not a new attempt")
        # A restart GPT already wrote does use it up: no new attempt on GPT
        # (its own fix round stays GPT's: a fix keeps its attempt's family).
        # The ledger is replaced, not added to: two issues of one number
        # used to be read twice and doubled every start.
        self.gh.control_issues[:] = [i for i in self.gh.control_issues if not i["title"].startswith("Runs ")]
        self.gh.run_ledger(first, fix, gpt_start(mode="restart"))
        self.assertEqual([w for w in self.works(self.plan()) if w["mode"] == "new" and w["family"] == "gpt"], [])
        (work,) = self.works(self.plan())
        self.assertEqual((work["mode"], work["reason"], work["pr"], work["attempt"], work["family"]), ("fix", "checks", 12, 4, "gpt"),
                         "the whole work list: one fix round on GPT's restart, no new attempt on either family")
        # With both red-check fix rounds spent before GPT's restart, that
        # restart was the last start (docs/how-it-works.md: "after 4 starts
        # (the first run, two fix rounds, one clean restart) the issue or its
        # pull request goes to a person"): no work at all, on any family, and
        # the pull request stops for a person.
        self.gh.control_issues[:] = [i for i in self.gh.control_issues if not i["title"].startswith("Runs ")]
        self.gh.run_ledger(first, fix, gpt_start(mode="fix"), gpt_start(mode="restart"))
        p = self.plan()
        self.assertEqual(self.works(p), [])
        (stuck,) = [a for a in p["actions"] if a["type"] == "stuck"]
        self.assertEqual((stuck["repo"], stuck["number"]), ("app", 12))
        self.assertIn("agents have been started on it 4 times (the limit is 4)", stuck["why"])

    def test_after_gpts_restart_the_last_start_is_the_usual_choice(self):
        """The rule VECTOR decided (Q-452 on control#5748): when
        GPT's clean restart also failed and a start is left (Claude's first
        run, one fix round, GPT's restart that published nothing: 3 of the
        4 starts), the next attempt is the usual choice, here Claude with
        room, under both `writers.second_try` modes. Exactly one start:
        neither GPT again nor no start at all (docs/how-it-works.md, "Which
        model writes")."""
        self.gh.add_issue("app", 7, labels=("agent-ready", "important"))
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        first, fix = fx.started("app", 7, task="f" * 32), fx.started("app", 7, mode="fix")
        self.gh.run_ledger(first, fix, gpt_start(mode="restart"))
        other_family = dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol")
        self.assertEqual(other_family.writers_second_try, "other_family", "the default since 2026-12-02")
        for cfg in (gpt_cfg(), other_family):
            p = self.plan(cfg)
            self.assertEqual([(w["type"], w["repo"], w["issue"], w["mode"], w["attempt"], w["family"]) for w in self.works(p)],
                             [("work", "app", 7, "new", 4, "claude")], cfg.writers_second_try)
            self.assertEqual([a for a in p["actions"] if a["type"] == "stuck"], [], "a start is left: not a person's yet")
        # The restart's pull request closed without merging (its checks red):
        # the same one start on the usual choice.
        self.gh.add_pull("app", 12, 7)
        for cfg in (gpt_cfg(), other_family):
            self.assertEqual([(w["mode"], w["attempt"], w["family"]) for w in self.works(self.plan(cfg))], [("new", 4, "claude")],
                             cfg.writers_second_try)

    def test_the_review_of_its_change_is_by_another_family(self):
        """Its change is GPT's like any other. The run ledger's start line is
        the one act.py writes for the planned retry (scripts/act.py, the
        `run_marker("start", ...)` of a work action: family from the action),
        and the review is then planned from that ledger: the gate is told the
        writer was GPT (so another family reviews it), and with
        `work_gpt.merge: after_claude` the gate's approval alone does not
        merge it: a Claude review is asked for, and only that one merges."""
        self.failed_once()
        (work,) = self.works(self.plan())
        self.assertEqual(work["family"], "gpt")
        line = markers.run_marker("start", "app", 7, work["epoch"], work["mode"], work["account"], work["task_hash"], run=fx.TICK_RUN,
                                  family=work["family"])
        self.gh.run_ledger(fx.started("app", 7), fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=30)))
        # The retry's pull request, green.
        pull = self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        cfg = gpt_cfg()
        self.assertEqual(cfg.work_gpt_merge, "after_claude", "the default")
        # No verdict yet: the review run is told GPT wrote it.
        p = self.plan(cfg)
        (review,) = [a for a in p["actions"] if a["type"] == "review"]
        self.assertEqual(review["author_family"], "gpt", "the gate is of another family than the writer's")
        # The gate (another family) approved: not merged, a Claude review is asked for.
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "approve", "low", engine="gate")])
        p = self.plan(cfg)
        self.assertEqual([a for a in p["actions"] if a["type"] == "merge"], [])
        (again,) = [a for a in p["actions"] if a["type"] == "review"]
        self.assertEqual(again["author_family"], "gpt")
        self.assertGreaterEqual(again["account"], 1, "with a Claude account: Claude's seat")
        self.assertIn("it merges after a Claude review", again["why"])
        # Claude's review passed it: now it merges.
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "approve", "low", engine="gate"),
                                           fx.ledger("app", 7, SHA, "approve", "low", engine="second")])
        self.assertEqual(len([a for a in self.plan(cfg)["actions"] if a["type"] == "merge"]), 1)

if __name__ == "__main__":
    unittest.main()
