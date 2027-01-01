"""The Lead's readings on its ChatGPT plan route carry the plan's prompt-cache key (agentlib/responses.py
`request_parts`, 2026-12-26).

`lead-main` is chatgpt/gpt-6.3-astra at the gateway (lab-infra helm/litellm-wrapper). Until 2026-12-26 request_parts did
not count it as a plan route, so the Lead's requests carried no `prompt_cache_key` and its fixed words (the notebook,
the purpose's prompt and about 24,000 tokens of the company's rules) were read from scratch every time: 631 readings,
16.2M input tokens, none of them cached. Measured that day on three real tickets with the triage prompt and the rules:
as before 0 of 26,250 input tokens from cache; with the key 23,680 of 26,270 from the second reading on (90%).

    cd lead/tests && python3 -m unittest test_lead_plan_cache
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
import lead  # noqa: E402
from test_lead import Base, reading  # noqa: E402


class PlanCache(Base):
    def setUp(self):
        super().setUp()
        self.bodies = []

        def frontier(model, body):
            self.bodies.append((model, body))
            return 200, json.dumps(reading())
        self.frontier = frontier
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(frontier_models=["lead-main"])))
        self.lead = self.make()

    def sent(self):
        return [json.loads(s["body"]) for s in self.gateway.seen if s["path"] == "/v1/responses"]

    def test_a_reading_on_lead_main_opens_with_its_fixed_words_under_a_cache_key(self):
        for ticket in ("TICKET one", "TICKET two"):
            self.lead.gateway.respond("FIXED triage words", ticket, purpose="triage")
        one, two = self.sent()
        for body, ticket in ((one, "TICKET one"), (two, "TICKET two")):
            self.assertEqual([m["role"] for m in body["input"]], ["developer", "user"])
            self.assertIn("FIXED triage words", body["input"][0]["content"][0]["text"])
            self.assertEqual(body["input"][1]["content"][0]["text"], ticket, "the ticket comes last, as the user's")
            self.assertNotIn("FIXED triage words", body.get("instructions") or "")
        self.assertTrue(one["prompt_cache_key"].startswith("open-"))
        self.assertEqual(one["prompt_cache_key"], two["prompt_cache_key"], "the same fixed words: the same cache")
        self.assertEqual(one["litellm_session_id"], one["prompt_cache_key"])

    def test_another_purposes_words_are_another_cache(self):
        self.lead.gateway.respond("FIXED triage words", "TICKET", purpose="triage")
        self.lead.gateway.respond("FIXED unstick words", "TICKET", purpose="unstick")
        first, second = self.sent()
        self.assertNotEqual(first["prompt_cache_key"], second["prompt_cache_key"])


if __name__ == "__main__":
    unittest.main()
