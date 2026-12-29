"""The second seat's routing when its preferred reviewer's plan is spent
(control#7023, ticket 7135; company rules CR-97 and CR-205).

In the week to 2026-12-26 work waited at review 10,433.9 hours; the Reviews
ledger's unanswered lines were all `error=plans_spent`: the Copilot plan, the
ChatGPT plan and the paid Gemini API's budget, each in turn. What this holds:

- when the preferred second reviewer's plan is spent, the next model of
  `review.second_models` whose plan has room gives the review, so a plan
  with room is not left idle while the change waits (CR-97);
- that model is of another family than both the change's writer and its
  gate, and nothing outside the configured list is asked (no new budget, no
  lab model standing in for a company's review: CR-205);
- when every eligible reviewer's plan is spent, no review is given and the
  change stays pending, held until a plan resets (agentlib/spentplans.py).

The gateway is the repository's own HTTP stand-in (test_review_and_schedule
`Gateway`). Its refusals are the shapes the real gateway sent, as recorded in
scripts/agentlib/responses.py:245-256: the ChatGPT plan's 429 "The usage
limit has been reached", the Copilot plan's 402 "You have exceeded your
monthly quota" (2026-12-23), and the gateway's own budget's "No deployments
available - crossed budget" for the paid Gemini routes (docs/gemini.md). A
route the test does not list answers 404, as the gateway does for a model it
does not serve, so a model asked that should not be fails the test.
"""

from __future__ import annotations

import dataclasses
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, SHA, TIP
from test_review_and_schedule import Gateway, finished, stream

import review  # scripts/review.py
from agentlib import config, markers, responses, spentplans, verdict

KEY = "key-123456789"

# business.yml's own families and second seat, in its order (2026-12-27).
FAMILIES = {
    "qwen3.8-flash-next": "lab", "hive": "lab",
    "gpt-6.3-astra": "gpt", "gpt-6.2-sol": "gpt", "copilot-gpt-6.2-sol": "gpt",
    "copilot-gemini-4-neon": "gemini", "gemini-4-neon-second": "gemini", "gemini-4-carbon": "gemini",
    "copilot-claude-sonnet-5.5": "claude",
}
SECOND = ("copilot-gemini-4-neon", "copilot-claude-sonnet-5.5", "gpt-6.2-sol", "copilot-gpt-6.2-sol", "gemini-4-neon-second")
GATE_FALLBACKS = ("gpt-6.2-sol", "copilot-gpt-6.2-sol", "copilot-gemini-4-neon", "gemini-4-carbon", "qwen3.8-flash-next")

APPROVE = '{"verdict":"approve","reasons":["the change does what the ticket asks"],"risk":"low"}'
CHATGPT_SPENT = (429, {"error": {"message": "The usage limit has been reached", "type": "usage_limit_reached"}})
COPILOT_SPENT = (402, {"error": {"message": "You have exceeded your monthly quota", "code": "quota_exceeded"}})
GEMINI_SPENT = (500, {"error": {"message": "No deployments available - crossed budget"}})
NOT_SERVED = (404, {"error": {"message": "model not found"}})


class SecondSeatRouting(unittest.TestCase):
    def setUp(self):
        self.gateway = Gateway(self)
        base = config.parse(fx.BUSINESS.replace("http://gateway.example:4000", self.gateway.url))
        self.cfg = dataclasses.replace(base, review_second="gateway", review_second_models=SECOND, review_model_families=dict(FAMILIES),
                                       review_gate_model="gpt-6.3-astra", review_gate_fallback_models=GATE_FALLBACKS,
                                       review_prefilter_model="hive", review_second_not_writer=True)
        for name, value in (("SPENT", responses.SpentRoutes()), ("SPENT_NOTES", {}), ("_sleep", lambda seconds: None)):
            patch = mock.patch.object(review, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def plans(self, chatgpt="room", copilot="room", gemini="room"):
        """Every route the gateway knows, answering as its plan stands; the rest are not served."""
        def route(model, state, spent):
            return [spent] if state == "spent" else [stream(finished(APPROVE, model=model))]
        replies = {model: [NOT_SERVED] for model in (*FAMILIES, "gemini-4-carbon")}
        for model in ("gpt-6.3-astra", "gpt-6.2-sol"):
            replies[model] = route(model, chatgpt, CHATGPT_SPENT)
        for model in ("copilot-gemini-4-neon", "copilot-claude-sonnet-5.5", "copilot-gpt-6.2-sol"):
            replies[model] = route(model, copilot, COPILOT_SPENT)
        for model in ("gemini-4-neon-second", "gemini-4-carbon"):
            replies[model] = route(model, gemini, GEMINI_SPENT)
        replies["qwen3.8-flash-next"] = route("qwen3.8-flash-next", "room", None)
        self.gateway.replies = replies

    def second(self, writer, gate, gated=False):
        self.gateway.seen.clear()
        asked = review.second_without_writer(self.cfg, writer)
        answer, engine = review.gateway_second(asked, "the prompt", KEY, gate, gated=gated)
        return answer, engine, list(self.gateway.asked)

    def assert_independent(self, engine, writer, gate):
        model = engine["model"]
        self.assertIn(model, SECOND, "only a model the second seat lists, within the budgets it already has")
        self.assertNotIn(verdict.model_family(model, FAMILIES), (writer, verdict.model_family(gate, FAMILIES), "lab", "unknown"))

    def test_a_spent_preferred_reviewer_hands_the_review_to_the_next_eligible_one(self):
        # Claude wrote it, GPT-6.3 Astra approved it; the Copilot plan (Gemini, the preferred second) is spent.
        self.plans(copilot="spent")
        answer, engine, asked = self.second("claude", "gpt-6.3-astra")
        self.assertEqual(asked, ["copilot-gemini-4-neon", "gemini-4-neon-second"],
                         "never Claude (the writer) nor GPT (the gate); the paid Gemini route next")
        self.assertEqual((engine["status"], engine["model"], answer), ("ok", "gemini-4-neon-second", APPROVE))
        self.assertIn("copilot-gemini-4-neon: the gateway answered HTTP 402", engine["note"], "the note says why the preferred one did not")
        self.assert_independent(engine, "claude", "gpt-6.3-astra")

    def test_with_the_preferred_and_the_next_spent_the_third_eligible_one_reviews(self):
        # GPT wrote it, the lab gated it: Copilot's Gemini and Claude are on the spent Copilot plan, the paid Gemini route has room.
        self.plans(chatgpt="spent", copilot="spent")
        answer, engine, asked = self.second("gpt", "qwen3.8-flash-next")
        self.assertEqual(asked, ["copilot-gemini-4-neon", "copilot-claude-sonnet-5.5", "gemini-4-neon-second"])
        self.assertEqual((engine["status"], engine["model"]), ("ok", "gemini-4-neon-second"))
        self.assert_independent(engine, "gpt", "qwen3.8-flash-next")

    def test_a_gated_engine_path_keeps_its_stricter_rule_while_routing(self):
        # A gated path a Claude ghost wrote, gated by GPT: Copilot spent, so the paid Gemini route, never Claude.
        self.plans(copilot="spent")
        answer, engine, asked = self.second("claude", "gpt-6.3-astra", gated=True)
        self.assertEqual(engine["model"], "gemini-4-neon-second")
        self.assertNotIn("copilot-claude-sonnet-5.5", asked)
        self.assert_independent(engine, "claude", "gpt-6.3-astra")

    def test_pending_when_every_eligible_reviewer_is_spent(self):
        # The ledger's case of 2026-12-24: Claude wrote it, the lab's model gated it, and every plan was out.
        self.plans(chatgpt="spent", copilot="spent", gemini="spent")
        answer, engine, asked = self.second("claude", "qwen3.8-flash-next")
        self.assertEqual(answer, "", "no review stands in")
        self.assertNotIn("copilot-claude-sonnet-5.5", asked, "the writer's own family is never asked, not even as a last resort")
        self.assertNotIn("qwen3.8-flash-next", asked, "nor the gate's, nor any model the seat does not list")
        self.assertEqual(set(asked), {"copilot-gemini-4-neon", "gpt-6.2-sol", "copilot-gpt-6.2-sol", "gemini-4-neon-second"}, "each eligible one once")
        result = verdict.evaluate(answer, engine["status"], engine["note"])
        self.assertEqual((result["verdict"], result["error"]), ("unavailable", spentplans.CODE))
        self.assertEqual(set(spentplans.read(engine["note"])["plans"]), {"chatgpt", "copilot", "gemini"})
        # Written to the Reviews ledger as the second seat's line, the planner holds the commit: it stays pending.
        body = verdict.render_ledger_comment(result, "app", 7, SHA, "second", base=TIP, run=11, round_=1)
        now = datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc)
        (entry,) = markers.ledger_entries([{"user": {"login": ACTIONS_BOT}, "body": body, "created_at": markers.iso(now)}], ACTIONS_BOT)
        held = spentplans.hold([entry], self.cfg.review_lists, None, lambda plan, since: False, now + timedelta(minutes=45), timedelta(minutes=30))
        self.assertIsNotNone(held.until)
        self.assertGreater(held.until, now + timedelta(minutes=45), "still pending: no plan has reset")
        self.assertTrue(held.second, "it is the second reviewer's place that waits")

    def test_pending_when_the_only_room_is_on_an_ineligible_family(self):
        # Claude wrote it, GPT gated it; GPT's ChatGPT routes have room, the Copilot plan and the Gemini budget are spent.
        self.plans(copilot="spent", gemini="spent")
        answer, engine, asked = self.second("claude", "gpt-6.3-astra")
        self.assertEqual(answer, "")
        self.assertEqual(asked, ["copilot-gemini-4-neon", "gemini-4-neon-second"], "GPT has room, but it gated the change: never its second")
        self.assertEqual(verdict.evaluate(answer, engine["status"], engine["note"])["error"], spentplans.CODE)


if __name__ == "__main__":
    unittest.main()
