"""Which model writes and reviews each piece of work, on every card (docs/sessions.md,
"Which model"; the owner, 2026-12-02: "I want to know which models certain ghosts
are using on certain work"). What the store holds now shows at once (a run's
family and account, a job's model); the names fill in as the tick sends `writer`
on attempt.started and `model` on review.verdict. Some tests need a Postgres."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import waitwords as W  # noqa: E402
from test_sessions import DatabaseCase, fleet_event  # noqa: E402


class Words(unittest.TestCase):
    def test_a_writer_in_names_and_from_an_older_line(self):
        sent = {"writer": {"family": "gpt", "model": "gpt-6.2-sol", "harness": "Codex", "plan": "The GPT plan", "why": "second_try"}}
        self.assertEqual(W.writer_of(sent), {"family": "gpt", "model": "gpt-6.2-sol", "harness": "Codex", "plan": "The GPT plan",
                                             "why": "The first try failed, so the other writer tries once"})
        self.assertIsNone(W.writer_of({"writer": dict(sent["writer"], why="a_new_code")})["why"], "an unknown code is no reason")
        self.assertEqual([W.plan_words(p) for p in ("claude-account-2", "chatgpt-plan", "lab-model", "copilot-plan", "some-new-plan", "Max plan (Nick)")],
                         ["Claude, account 2", "ChatGPT plan", "the lab's own model", "Copilot plan", "some new plan", "Max plan (Nick)"])
        self.assertEqual(W.writer_of({"account": "2"}), {"family": "claude", "model": "Claude", "harness": "Claude Code", "plan": "Claude, account 2",
                                                         "why": None})

    def test_reviewers_and_jobs(self):
        self.assertEqual(W.reviewer_of("gate", {"model": "gpt-6.2-sol"}), {"seat": "gate", "family": "gpt", "model": "gpt-6.2-sol"})
        self.assertEqual(W.reviewer_of("second", {}), {"seat": "second", "family": "claude", "model": None})
        # The second seat says the family of the model that answered, never Claude by default (2026-12-16).
        for model, family in (("gpt-6.2-sol", "gpt"), ("copilot-gpt-6.2-sol", "gpt"), ("copilot-claude-sonnet-5.5", "claude"),
                              ("copilot-gemini-4-neon", "gemini"), ("qwen3.8-flash-next", "lab"), ("hive", "lab")):
            with self.subTest(model=model):
                self.assertEqual(W.reviewer_of("second", {"model": model}), {"seat": "second", "family": family, "model": model})
                self.assertEqual(W.reviewer_of("gate", {"model": model})["family"], family)
        self.assertEqual(W.reviewer_of("gate", {})["family"], None)
        self.assertEqual(W.job_model({"model_tier": "local", "model": "hive"}, None), {"model": "hive", "runs_on": "lab"})
        self.assertEqual(W.job_model({}, {"detail": {"model": "sonnet"}}), {"model": "sonnet", "runs_on": "plan"})


class Stored(DatabaseCase):
    def test_the_session_list_says_who_wrote_and_reviewed(self):
        writer = {"family": "gpt", "model": "gpt-6.2-sol", "harness": "Codex", "plan": "The GPT plan", "why": "weights"}
        start = fleet_event(key="1001/7001", payload={"repo": "app", "issue": 7, "mode": "new", "run_id": 555, "writer": writer})
        verdict = fleet_event(type_="review.verdict", key="1001/7002", payload={"repo": "app", "issue": 7, "reviewer": "gate", "verdict": "approve",
                                                                                "risk": "low", "model": "claude-sonnet"})
        status, answer = self.post([start, verdict])
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended", "appended"], answer)
        status, page = self.get("/v1/t/bromigos/sessions")
        (row,) = [r for r in page["sessions"] if r.get("writer")]
        self.assertEqual((row["writer"]["model"], row["writer"]["plan"], row["writer"]["why"]), ("gpt-6.2-sol", "The GPT plan",
                                                                                                 "The company's share of work between the writers"))
        self.assertEqual(row["reviewer"], [{"seat": "gate", "family": "claude", "model": "claude-sonnet"}])


if __name__ == "__main__":
    unittest.main()
