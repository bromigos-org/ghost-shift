"""A plan's GPT route names its prompt cache: `prompt_cache_key`
(agentlib/responses.py `request_parts`; control#5461).

The gate read 0.0% of its input from cache on gpt-6.2-sol and Copilot's
gpt-6.2-sol (Reviews ledger, Dec 3-16), though its opening is the same from
review to review. OpenAI's Responses API takes `prompt_cache_key`, a string,
to route requests that share a prefix to the same cache
(https://platform.openai.com/docs/api-reference/responses/create, API v1,
"prompt_cache_key"). LiteLLM 1.115.0 passes it on as it is on the Copilot
route (litellm/llms/github_copilot/responses/transformation.py
`map_openai_params`) and makes the ChatGPT route's session header from it
(litellm/llms/chatgpt/common_utils.py `get_chatgpt_session_id`), read from
the wheel on 2026-12-23. No network.
"""

from __future__ import annotations

import unittest

import fake_github as fx

import review
from agentlib import responses

PLAN_GPT = ("gpt-6.2-sol", "copilot-gpt-6.2-sol", "gpt-6.3-astra", "chatgpt-main", "plan-review")
OTHERS = ("hive", "qwen3.8-flash-next", "copilot-gemini-4-neon", "copilot-claude-sonnet-5.5", "gemini-4-carbon", "")


DECISIONS = "## 20261130-214345 — Scheduled jobs run often on local models\nStatus: accepted (the owner, 2026-11-30)\nThe body.\n"


def prompt(cfg, issue: str, diff: str) -> str:
    return review.build_prompt(cfg, "app", f"Proposed change for issue {issue}.", issue, "A title", "A body", "Issue title", "Issue body",
                               diff, [], acceptance="Done when: it works.", changed=["a.py"], decisions=DECISIONS, ci="")


class CacheKey(unittest.TestCase):
    def test_every_plan_gpt_route_names_its_cache_by_the_opening(self):
        for model in PLAN_GPT:
            with self.subTest(model=model):
                one, two = (responses.request_parts(model, "RULES", f"FIXED {tail}", 6) for tail in ("a", "b"))
                other = responses.request_parts(model, "OTHER RULES", "FIXED a", 6)
                self.assertIsInstance(one.get("prompt_cache_key"), str)
                self.assertTrue(one["prompt_cache_key"])
                self.assertEqual(one["prompt_cache_key"], two["prompt_cache_key"], "the same opening is the same cache")
                self.assertNotEqual(one["prompt_cache_key"], other["prompt_cache_key"], "another opening is another cache")

    def test_the_chatgpt_session_and_the_cache_key_are_one(self):
        parts = responses.request_parts("gpt-6.2-sol", "RULES", "FIXED a", 6)
        self.assertEqual(parts["prompt_cache_key"], parts["litellm_session_id"])

    def test_no_other_route_gets_a_key(self):
        for model in OTHERS:
            with self.subTest(model=model):
                self.assertNotIn("prompt_cache_key", responses.request_parts(model, "RULES", "FIXED theirs", 6))

    def test_two_gate_reviews_of_one_repository_share_the_key(self):
        """The gate's own body: the rubric and records are the same, the change after the data tag is not."""
        cfg = fx.cfg()
        for model in ("gpt-6.2-sol", "copilot-gpt-6.2-sol"):
            with self.subTest(model=model):
                first, second = (review.gate_body(cfg, model, prompt(cfg, issue, diff))
                                 for issue, diff in (("#1", "+x = 1\n"), ("#2", "+y = 2\n")))
                self.assertNotEqual(first["input"][-1], second["input"][-1], "the changes differ")
                self.assertEqual(first["prompt_cache_key"], second["prompt_cache_key"])


class StandIn(unittest.TestCase):
    """The gateway stand-in in test_first_pass_shadow takes the key only as the real API types it, a string."""

    def body(self, **extra):
        parts = responses.request_parts("copilot-gpt-6.2-sol", "RULES", "FIXED a", 6)
        return {"model": "copilot-gpt-6.2-sol", **parts, "stream": True, "store": False, **extra}

    def test_the_request_as_sent_is_accepted(self):
        import test_first_pass_shadow as shadow
        self.assertEqual(shadow.responses_error(self.body()), "")

    def test_a_key_that_is_not_a_string_or_is_empty_is_refused(self):
        import test_first_pass_shadow as shadow
        for bad in (123, ["open-a"], {"k": "v"}, True, ""):
            with self.subTest(value=bad):
                self.assertIn("prompt_cache_key", shadow.responses_error(self.body(prompt_cache_key=bad)))
        self.assertIn("litellm_session_id", shadow.responses_error(self.body(litellm_session_id=7)))

    def test_a_field_the_api_does_not_name_is_still_refused(self):
        import test_first_pass_shadow as shadow
        self.assertIn("Unrecognized request argument", shadow.responses_error(self.body(cache_key="open-a")))


if __name__ == "__main__":
    unittest.main()
