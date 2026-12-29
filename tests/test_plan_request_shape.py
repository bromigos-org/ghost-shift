"""A plan's GPT route gets its fixed words where the provider can cache them,
and a moment's 429 is waited out before another plan is asked
(agentlib/responses.py `request_parts`, `moment_wait`; 2026-12-16)."""

from __future__ import annotations

import dataclasses
import json
import unittest
import urllib.error
from email.message import Message
from io import BytesIO
from unittest import mock

import fake_github as fx

import review
from agentlib import responses

PLAN_GPT = ("gpt-6.2-sol", "gpt-5.6-sol", "gpt-6.3-astra", "copilot-gpt-6.2-sol", "chatgpt-main", "plan-review", "lead-main", "vector-main")
OTHERS = ("hive", "qwen3.8-flash-next", "copilot-gemini-4-neon", "gemini-4-carbon", "")


def words(message: dict) -> str:
    return "".join(part["text"] for part in message["content"])


class Shape(unittest.TestCase):
    def test_a_plans_gpt_gets_the_fixed_words_as_one_opening_developer_message(self):
        for model in PLAN_GPT:
            with self.subTest(model=model):
                parts = responses.request_parts(model, "RULES", "FIXED theirs", 6)
                self.assertEqual([m["role"] for m in parts["input"]], ["developer", "user"])
                self.assertEqual([words(m) for m in parts["input"]], ["RULES\n\nFIXED ", "theirs"])
                self.assertNotIn("RULES", parts["instructions"], "what is in `instructions` is never cached")

    def test_the_same_opening_is_the_same_session_and_another_is_another(self):
        one, two = (responses.request_parts("gpt-6.2-sol", "RULES", f"FIXED {tail}", 6) for tail in ("a", "b"))
        other = responses.request_parts("gpt-6.2-sol", "OTHER", "FIXED a", 6)
        self.assertEqual(one["litellm_session_id"], two["litellm_session_id"])
        self.assertNotEqual(one["litellm_session_id"], other["litellm_session_id"])
        self.assertNotIn("litellm_session_id", responses.request_parts("copilot-gpt-6.2-sol", "RULES", "x"), "Copilot caches without one")

    def test_every_other_route_is_asked_as_before(self):
        for model in OTHERS:
            with self.subTest(model=model):
                self.assertEqual(responses.request_parts(model, "RULES", "FIXED theirs", 6), {
                    "instructions": "RULES", "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "FIXED theirs"}]}]})

    def test_copilots_claude_reads_the_rules_in_the_users_message(self):
        """Its routes drop `instructions`, system and developer messages (control#3603)."""
        parts = responses.request_parts("copilot-claude-sonnet-5.5", "RULES", "FIXED theirs", 6)
        (message,) = parts["input"]
        self.assertEqual((message["role"], "instructions" in parts), ("user", False))
        self.assertTrue(message["content"][0]["text"].endswith("RULES"))
        self.assertEqual(message["content"][1]["text"], "FIXED theirs")

    def test_nothing_somebody_else_wrote_reaches_the_developer_message(self):
        """The gate's opening ends before the data tag: the issue, the pull request and the diff stay the user's."""
        cfg = fx.cfg()
        prompt = review.build_prompt(cfg, "app", "s", "#7", "PR-TITLE-X", "PR-BODY-X", "ISSUE-TITLE-X", "ISSUE-BODY-X", "DIFF-X", [], changed=["a.py"],
                                     previous=["PREVIOUS-X"], delta="DELTA-X", round_no=2, rounds=2, decisions="RECORD-X")
        developer, user = review.gate_body(cfg, "gpt-6.2-sol", review.final_prompt(prompt, "NOTES-X"))["input"]
        for theirs in ("PR-TITLE-X", "PR-BODY-X", "ISSUE-TITLE-X", "ISSUE-BODY-X", "DIFF-X", "PREVIOUS-X", "DELTA-X", "NOTES-X"):
            self.assertNotIn(theirs, words(developer))
            self.assertIn(theirs, words(user))
        self.assertIn("RECORD-X", words(developer))

    def test_two_reviews_of_one_repository_open_with_the_same_bytes_and_lose_nothing(self):
        cfg = fx.cfg()
        prompts = [review.final_prompt(review.build_prompt(cfg, "app", "s", f"#{n}", "t", "b", "i", "x", f"diff {n}", [], changed=["a.py"], decisions="R")) for n in (7, 8)]
        bodies = [review.gate_body(cfg, "gpt-6.2-sol", p) for p in prompts]
        self.assertEqual(bodies[0]["input"][0], bodies[1]["input"][0])
        for prompt, body in zip(prompts, bodies):
            self.assertEqual(words(body["input"][0]) + words(body["input"][1]), review.SYSTEM_PROMPT + "\n\n" + prompt)


class Pause(unittest.TestCase):
    def test_a_moments_limit_is_waited_out_by_its_own_time(self):
        head = Message(); head["Retry-After"] = "20"
        self.assertTrue(20 <= responses.moment_wait(429, "slow down", head) <= 24)
        self.assertTrue(60 <= responses.moment_wait(429, "No deployments available for selected model, Try again in 60 seconds.", None, most=75) <= 72)
        self.assertTrue(5 <= responses.moment_wait(429, "rate limit") <= 6)

    def test_a_spent_plan_or_a_long_wait_is_not(self):
        self.assertIsNone(responses.moment_wait(429, "usage_limit_reached"))
        self.assertIsNone(responses.moment_wait(429, "The usage limit has been reached", None))
        self.assertIsNone(responses.moment_wait(429, '{"resets_in_seconds": 250000}'))
        self.assertIsNone(responses.moment_wait(429, "try again in 300 seconds"))
        self.assertIsNone(responses.moment_wait(429, "try again in 60 seconds", None, most=30), "no time left for it")
        self.assertIsNone(responses.moment_wait(503, "x"))

    def gate(self, *answers):
        slept, asked = [], []

        def urlopen(request, timeout=0):
            asked.append(json.loads(request.data)["model"])
            answer = answers[len(asked) - 1]
            if isinstance(answer, str):
                raise urllib.error.HTTPError(request.full_url, 429, "", Message(), BytesIO(answer.encode()))
            return answer
        cfg = dataclasses.replace(fx.cfg(), review_gateway_url="http://gw")
        review.SPENT.until.clear()
        self.addCleanup(review.SPENT.until.clear)
        with mock.patch.object(review.urllib.request, "urlopen", urlopen), mock.patch.object(review, "_sleep", slept.append), \
                mock.patch.object(review, "read_gate_answer", lambda *a: ("ok", "", "answer")):
            said = review.ask_gate_model(cfg, "gpt-6.2-sol", "p", "k", review._clock() + 900)
        return said[0], slept, len(asked)

    def test_the_gate_waits_once_then_gets_its_answer(self):
        class Answer(BytesIO):
            headers = Message()
        status, slept, asked = self.gate("rate limit: try again in 10 seconds", Answer())
        self.assertEqual((status, asked), ("ok", 2))
        self.assertTrue(10 <= slept[0] <= 12)

    def test_the_gate_asks_a_spent_plan_once_and_never_sleeps(self):
        self.assertEqual(self.gate('{"error":"usage_limit_reached","resets_in_seconds":250000}'), ("unavailable", [], 1))


if __name__ == "__main__":
    unittest.main()
