"""GPT's work reviewed by Claude on our own accounts (`work_gpt.merge:
after_claude`), the Copilot plan's Claude when none has had room for
`work_gpt.claude_wait_minutes` (agentlib/claudewait.py), and the gate route
with a budget a day (`review.gpt_gate_daily`); 2026-12-16."""

from __future__ import annotations

import dataclasses
import json
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, SHA

import test_act_and_work as A
import test_review_and_schedule as T
from agentlib import claudewait, config, markers
from agentlib.github import GitHubError
from test_planner import actions, plan, waiting
import review

NEON, DAILY, SONNET = "copilot-gemini-4-neon", "copilot-gemini-4-neon-daily", "copilot-claude-sonnet-5.5"


def cfg(**more):
    families = {**fx.cfg().review_model_families, "hive": "lab"}
    return dataclasses.replace(fx.cfg(), **{**dict(
        work_gpt_model="gpt-6.2-sol", work_gpt_merge="after_claude", work_gpt_claude_wait_minutes=120, review_second="gateway",
        review_second_models=(NEON, SONNET, "gpt-6.2-sol"), review_model_families=families, review_prefilter_model="hive",
        review_gate_model="gpt-6.2-sol", review_gate_fallback_models=(NEON, "gemini-4-carbon"), review_gpt_gate="frontier_first",
        review_gpt_gate_daily=DAILY, review_second_not_writer=True), **more})


class TheGate(unittest.TestCase):
    def test_an_ordinary_change_has_the_route_with_the_days_budget_then_the_lab_and_never_a_bill(self):
        self.assertEqual(review.gate_models(cfg(), "gpt"), (DAILY, "hive"))

    def test_a_high_risk_change_is_in_the_days_budget_only_while_claude_reviews_it_after(self):
        """2026-12-17: overnight the route without a budget cost as much as the one with it, most of it these."""
        self.assertEqual(review.gate_models(cfg(), "gpt", True), (DAILY, "hive"))
        for merge in ("after_review", "on_gate"):
            self.assertEqual(review.gate_models(cfg(work_gpt_merge=merge), "gpt", True), (NEON, "hive"), "the lab's model is never alone on one, and no paid route")

    def test_without_the_daily_route_and_for_other_writers_nothing_changes(self):
        self.assertEqual(review.gate_models(cfg(review_gpt_gate_daily=""), "gpt"), (NEON, "gemini-4-carbon", "hive"))
        self.assertEqual(review.gate_models(cfg(), "claude", True), review.gate_models(cfg(review_gpt_gate_daily=""), "claude"))


class TheConfig(unittest.TestCase):
    def text(self, review_more="", work_more=""):
        return (fx.BUSINESS.replace("review:\n", "review:\n" + review_more, 1)
                + "work_gpt:\n  model: gpt-6.2-sol\n  merge: after_claude\n" + work_more)

    def test_the_wait_is_bounded_and_only_for_after_claude(self):
        self.assertEqual(config.parse(self.text(work_more="  claude_wait_minutes: 120\n")).work_gpt_claude_wait_minutes, 120)
        for bad in ("5", "9999", "soon"):
            with self.assertRaises(config.ConfigError):
                config.parse(self.text(work_more=f"  claude_wait_minutes: {bad}\n"))
        with self.assertRaises(config.ConfigError):
            config.parse(self.text(work_more="  claude_wait_minutes: 120\n").replace("merge: after_claude", "merge: on_gate"))

    def test_lab_first_does_not_read_the_daily_route_so_going_back_is_one_word(self):
        self.assertEqual(review.gate_models(cfg(review_gpt_gate="lab_first"), "gpt"), ("hive", NEON, "gemini-4-carbon"))


class TheWait(unittest.TestCase):
    """The planner: when the review starts without a Claude account."""

    def setUp(self):
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        pull = self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, run=fx.TICK_RUN, family="gpt"), user=ACTIONS_BOT,
                                      at=fx.ago(hours=5)))

    def full(self):
        self.gh.state_issue("Accounts", 1, [fx.limit(n, "schedule morning", NOW - timedelta(hours=n)) for n in (1, 2)])

    def approved(self, minutes, *more):
        self.gh.state_issue("Reviews", 2, (fx.ledger("app", 7, SHA, "approve", "low", engine="gate", at=fx.ago(minutes=minutes)), *more))

    def test_with_room_claude_reviews_it_at_once_on_an_account(self):
        self.approved(1)
        (act,) = actions(plan(self.gh, cfg=cfg()), "review")
        self.assertGreaterEqual(act["account"], 1)
        self.assertEqual(act["author_family"], "gpt")

    def test_with_no_room_it_waits_two_hours_then_starts_without_an_account(self):
        self.full()
        self.approved(119)
        p = plan(self.gh, cfg=cfg())
        self.assertEqual(p["actions"], [])
        self.assertIn("waits for a Claude review", waiting(p, number=12)[0]["why"])
        self.approved(121)
        p = plan(self.gh, cfg=cfg())
        self.assertEqual([(a["type"], a["account"]) for a in p["actions"]], [("review", 0)])

    def test_a_change_that_said_it_waits_is_counted_from_then(self):
        self.full()
        for minutes, started in ((60, 0), (150, 1)):
            self.gh.state_issue("Reviews", 2, (fx.ledger("app", 7, SHA, "unavailable", "unknown", error="awaits_claude", engine="gate", at=fx.ago(minutes=minutes)),))
            self.assertEqual(len(actions(plan(self.gh, cfg=cfg()), "review")), started, minutes)

    def test_it_waits_on_with_no_wait_set_or_no_claude_route(self):
        self.full()
        self.approved(600)
        for one in (cfg(work_gpt_claude_wait_minutes=0), cfg(review_second_models=(NEON,))):
            self.assertEqual(plan(self.gh, cfg=one)["actions"], [])

    def test_only_a_claude_review_merges_it_never_neon_or_the_lab(self):
        for model, merges in ((SONNET, 1), ("claude-opus", 1), (NEON, 0), ("hive", 0), ("gpt-6.2-sol", 0)):
            second = fx.ledger("app", 7, SHA, "approve", "low", engine="second", at=fx.ago(minutes=5))
            second["body"] = second["body"].replace(" -->", f" model={model} gatemodel=hive context=fresh -->", 1)
            self.approved(200, second)
            found = actions(plan(self.gh, cfg=cfg()), "merge")
            self.assertEqual(len(found), merges, model)
            for act in found:
                self.assertIn({SONNET: "Claude Sonnet 5.5 decided this review**, on the Copilot plan", "claude-opus": "Claude Opus decided this review**, on one of our own"}[model],
                              act["decided"])
        self.approved(200)
        self.assertEqual(actions(plan(self.gh, cfg=cfg()), "merge"), [])


class TheStandIn(T.Base):
    """The review itself, with no account."""
    module = review
    ledger_entries = T.Review.ledger_entries

    def setUp(self):
        super().setUp()
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=T.SHA, IN_ACCOUNT="0", IN_AUTHOR_FAMILY="gpt", REVIEW_GATEWAY_KEY="test-gateway-key", CONTROL_TOKEN="x")
        self.gh.pulls[("app", 12)] = fx.pull(12, 7)
        self.gateway = T.Gateway(self)
        self.cfg = cfg(review_gateway_url=self.gateway.url)
        patcher = mock.patch.object(review.config, "load", lambda path=None: self.cfg)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The fetch step's own client of the control repository: the fake, never the network.
        client = mock.patch.object(review, "GitHub", lambda *args, **kwargs: self.control)
        client.start()
        self.addCleanup(client.stop)
        # The review's token as review.yml mints it: `issues: read`, `pull-requests: write`. GitHub answers a comment on an issue with a 403; until
        # 2026-12-17 this fake took it, and no ticket ever said who decided.
        for name in ("comment", "update_comment"):
            real = getattr(self.gh, name)

            def held(owner, repo, number, body, real=real, name=name):
                if name == "comment" and (repo, number) not in self.gh.pulls:
                    raise GitHubError(403, "POST", "comments", "Resource not accessible by integration")
                return real(owner, repo, number, body)
            setattr(self.gh, name, held)
        for model in (DAILY, NEON, "hive", SONNET, "gpt-6.2-sol"):
            self.gateway.replies[model] = [T.stream(T.finished(fx.answer(), model=model))]

    def review(self, second=False, **meta):
        review.fetch()
        fetched = json.loads(self.get("agent-review", "meta.json"))
        self.put("agent-review", "meta.json", {"skip": "", "oversize": False, "issue": 7, "base": fx.TIP, "second": second, "changed": fx.CHANGED,
                                               "task_hash": self.outputs["task_hash"], **meta,
                                               **{k: fetched[k] for k in ("claude_stand_in",) if k in fetched}})
        self.put("agent-review", "prompt.md", "the prompt")
        self.gateway.seen.clear()
        review.gate()
        review.report()

    def test_in_time_it_waits_for_claude_and_asks_no_stand_in(self):
        self.review()
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.error), ("unavailable", "awaits_claude"))
        self.assertNotIn(SONNET, self.gateway.asked)

    def test_after_the_wait_the_copilot_plans_claude_reviews_it_and_the_ticket_says_so(self):
        with mock.patch.object(review, "claude_wait_over", lambda *a: True):
            self.review()
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.engine, entry.model), ("approve", "second", SONNET))
        self.assertEqual(self.gateway.asked[-1], SONNET, "Claude's family only: not Neon, not GPT")
        (said,) = [c for c in self.gh.did("comment") if "decided this review" in c[3]]
        self.assertEqual(said[2], 12, "on the pull request, in its one review comment")
        self.assertIn("**Claude Sonnet 5.5 decided this review**, on the Copilot plan: it approved it.", said[3])
        self.assertIn("Gemini 4 Neon only read the change first; its word alone merges nothing.", said[3])
        self.assertIn("no Claude account had room for 2 hours", said[3])

    def test_a_review_that_decides_nothing_claims_nothing(self):
        self.review()
        self.assertFalse([c for c in self.gh.did("comment") if "decided this review" in c[3]])

    def test_the_ticket_says_opus_decided_and_the_lab_only_read_it_first(self):
        said = claudewait.decided("claude-opus", "approve", "hive")
        self.assertIn("**Claude Opus decided this review**, on one of our own Claude accounts: it approved it.", said)
        self.assertIn("The lab's model (hive) only read the change first; its word alone merges nothing.", said)
        self.assertIn("asked for changes", claudewait.decided("claude-opus", "request_changes"))
        # Who read it first, when the Claude job's answer does not say: the ledger's approval of this commit.
        line = fx.ledger("app", 7, T.SHA, "approve", "low", engine="gate")
        line["body"] = line["body"].replace(" -->", " model=hive -->", 1)
        self.control.state_issue("Reviews", 2, [line])
        self.assertEqual(review.first_reader(self.control, self.cfg, "app", 7, T.SHA), "hive")
        self.assertEqual(review.first_reader(self.control, self.cfg, "app", 8, T.SHA), "")

    def test_a_high_risk_change_is_gated_on_the_route_with_the_days_budget_too(self):
        with mock.patch.object(review, "claude_wait_over", lambda *a: True):
            self.review(second=True)
        self.assertIn(DAILY, self.gateway.asked)
        self.assertNotIn(NEON, self.gateway.asked)

    def budget_spent(self, **kw):
        self.gateway.replies[DAILY] = [(429, {"error": {"message": "No deployments available - crossed budget"}})]
        self.review(**kw)
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.error), ("unavailable", "awaits_claude"), "nothing is approved on the lab's word")
        self.assertIn("hive", self.gateway.asked)
        self.assertNotIn("gemini-4-carbon", self.gateway.asked)

    def test_the_days_budget_spent_the_lab_reads_it_and_claude_still_decides(self):
        self.budget_spent()

    def test_the_days_budget_spent_on_a_high_risk_change_too(self):
        self.budget_spent(second=True)
        self.assertNotIn(NEON, self.gateway.asked)


class OnTheTicket(A.ActorFixture, unittest.TestCase):
    """The planning run says it on the ticket when the change merges: its token may write on issues."""
    merge_action = A.Act.merge_action

    def said(self):
        return [c for c in self.write.did("comment") if c[2] == 7 and c[3].startswith(claudewait.MARK)]

    def merge(self, **more):
        self.write.pulls[("app", 12)] = fx.pull(12, 7)
        self.actor.run({"actions": [self.merge_action(decided=claudewait.decided("claude-opus", "approve", "hive"), **more)]})

    def test_merged_or_queued_the_ticket_says_who_decided(self):
        self.merge()
        ((_, _, _, body),) = self.said()
        self.assertIn("**Claude Opus decided this review**, on one of our own Claude accounts: it approved it. The lab's model (hive) only read the change first", body)
        self.write.log.clear()
        self.merge(queue=True)
        self.assertEqual(len(self.said()), 1)

    def test_one_comment_edited_in_place(self):
        self.write.comment_map[("app", 7)] = [fx.comment(claudewait.MARK + "\nolder", user=self.actor.cfg.bot_login)]
        self.merge()
        self.assertEqual(self.said(), [])
        self.assertTrue([c for c in self.write.did("update_comment") if "Claude Opus decided" in str(c)])

    def test_another_writers_change_says_nothing(self):
        self.write.pulls[("app", 12)] = fx.pull(12, 7)
        self.actor.run({"actions": [self.merge_action()]})
        self.assertEqual(self.said(), [])


class TheAccountsModel(unittest.TestCase):
    def test_the_review_on_an_account_names_its_model(self):
        """Never the account's own default, which could be any model."""
        with open(review.__file__, encoding="utf-8") as handle:
            self.assertIn('system_prompt=SYSTEM_PROMPT, timeout=600, model=cfg.agent_model,', handle.read())


if __name__ == "__main__":
    unittest.main()
