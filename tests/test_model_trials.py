"""A model on trial (business.yml `review.trial_models`; agentlib/modeltrial.py)
and the by-hand bench (scripts/model_bench.py)."""

from __future__ import annotations

import dataclasses
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
import make_copy

import model_bench
import replay
import review
import schedule
from agentlib import config, defects, modeltrial, routingwatch

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
PLANTED = {"kind": "inverted_condition", "file": "a.py", "line": 3, "before": "if x:", "after": "if not (x):", "what": "an inverted condition"}


def ledger(**answers) -> list[dict]:
    """reviewer (`trial_x` for `trial.x`) -> its statuses, one a case."""
    return [{"case": f"app#{n}", "reviewer": who.replace("trial_", "trial."), "status": status, "at": NOW - timedelta(days=1 + n % 20)}
            for who, statuses in answers.items() for n, status in enumerate(statuses)]


class Verdicts(unittest.TestCase):
    def outcome(self, trial, gate):
        (row,) = modeltrial.verdicts(ledger(gate=gate, trial_new=trial), NOW)
        return row["outcome"]

    def test_better_worse_even_and_early(self):
        hit, miss = ["caught"], ["missed"]
        self.assertEqual(self.outcome(hit * 24, hit * 18 + miss * 6), "better")
        self.assertEqual(self.outcome(hit * 18 + miss * 6, hit * 24), "worse")
        self.assertEqual(self.outcome(hit * 24, hit * 23 + miss), "even")
        self.assertEqual(self.outcome(hit * 19, miss * 19), "early", "nineteen say nothing yet")

    def test_only_changes_both_answered_are_compared(self):
        rows = modeltrial.verdicts(ledger(gate=["unavailable"] * 10 + ["caught"] * 20, trial_new=["missed"] * 10 + ["caught"] * 20), NOW)
        self.assertEqual((rows[0]["pairs"], rows[0]["found"], rows[0]["seat_found"]), (20, 1.0, 1.0))

    def test_flagged_for_something_else_is_not_found(self):
        self.assertEqual(self.outcome(["flagged"] * 24, ["caught"] * 24), "worse")

    def test_a_win_and_an_ended_trial_are_tickets_and_an_early_one_is_not(self):
        won = modeltrial.decided(modeltrial.verdicts(ledger(gate=["caught"] * 24, second=["missed"] * 24, trial_new=["caught"] * 24), NOW))
        self.assertEqual([(i["kind"], "second seat 0%" in i["said"]) for i in won], [("trial_won", True)])
        over = modeltrial.decided(modeltrial.verdicts(ledger(gate=["caught"] * 24, second=["caught"] * 24, trial_new=["caught"] * 24), NOW))
        self.assertEqual([i["kind"] for i in over], ["trial_over"])
        self.assertEqual(modeltrial.decided(modeltrial.verdicts(ledger(gate=["caught"] * 5, trial_new=["missed"] * 5), NOW)), [])

    def test_the_weekly_check_names_it(self):
        rows = modeltrial.verdicts(ledger(gate=["missed"] * 24, trial_new=["caught"] * 24), NOW)
        self.assertIn("trial_won", [i["kind"] for i in routingwatch.beaten({"trials": rows})])
        self.assertIn("On trial: new found 100%", "\n".join(routingwatch.summary_lines({"trials": rows})))


class Job(unittest.TestCase):
    def test_the_job_asks_the_seats_and_each_model_on_trial(self):
        cfg = dataclasses.replace(fx.cfg(), review_second_models=("x",), review_trial_models=("gpt-6.3-astra",))
        asked = []
        item = {"id": "app#7", "shown": {}, "planted": PLANTED}
        rows = replay.score_defects(cfg, [item], "k", ask=lambda c, case, found, who, key: asked.append(who) or ("request_changes", ["a.py: inverted"]))
        self.assertEqual(asked, ["gate", "second", "trial.gpt-6.3-astra"])
        self.assertEqual({r["status"] for r in rows}, {"caught"})

    def test_a_model_on_trial_is_asked_alone(self):
        seen = []
        with mock.patch.object(review, "ask_gate", lambda cfg, text, key, models: seen.append(models) or ("ok", "", fx.answer())), \
                mock.patch.object(review, "ask_prefilter", lambda *a: self.fail("no pre-filter")):
            replay.ask_reviewer(fx.cfg(), {"repo": "app", "id": "app#7", "issue": 7},
                                {"title": "t", "body": "b", "diff": "d", "changed": fx.CHANGED}, "trial.new-model", "k")
        self.assertEqual(seen, [("new-model",)])

    def test_its_line_is_written_and_read_back_and_a_made_up_one_is_not(self):
        text = defects.comment("app#7", PLANTED, "trial.gpt-6.3-astra", "caught", 5)
        (line,) = defects.lines([{"user": {"login": "bot"}, "body": text, "created_at": "2026-12-20T00:00:00Z"}], "bot")
        self.assertEqual((line["reviewer"], line["status"]), ("trial.gpt-6.3-astra", "caught"))
        self.assertIn("trial.gpt-6.3-astra: 0%", defects.render([line], NOW))
        for bad in ("boss", "trial.", "trial.a b", "trial.x status=caught"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                defects.comment("app#7", PLANTED, bad, "caught", 5)
            self.assertFalse(defects.is_reviewer(bad))
        wrote = schedule.file_defects(fx.cfg(), None, [{"reviewer": "boss", "status": "caught", "planted": PLANTED, "case": "app#7"}], 5, NOW)
        self.assertIn("was not written", wrote[0])

    def test_business_yml_names_at_most_three(self):
        with open(config.os.path.join(config.repo_root(), "business.yml"), encoding="utf-8") as handle:
            text = handle.read()
        found = config.parse(text).review_trial_models
        self.assertLessEqual(len(found), defects.MAX_TRIALS, "none since GPT-6.3 Astra took the gate (2026-12-17)")
        # Set here, whether this business's file names the setting or not, and however it is
        # written (2026-12-18: the sandbox's named none; 2026-12-23: a comment after `review:`).
        with self.assertRaisesRegex(config.ConfigError, "trial_models"):
            config.parse(make_copy._set(text, "review.trial_models", "[a-1, b-1, c-1, d-1]"))


class Bench(unittest.TestCase):
    DIFF = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,3 @@\n def f(x):\n+    if x > 3:\n+        return True\n"

    def test_every_run_plants_the_same_fault(self):
        shown = {"title": "t", "body": "b", "diff": self.DIFF, "changed": ["a.py"]}
        one, two = (model_bench.jobs([{"repo": "app", "pr": 7}], lambda case: shown) for _ in range(2))
        self.assertEqual(one, two)
        self.assertEqual([j["set"] for j in one], ["clean", "planted"])
        self.assertNotEqual(one[0]["shown"]["diff"], one[1]["shown"]["diff"])

    def test_the_score_keeps_the_last_answer_and_leaves_out_no_answer(self):
        row = {"model": "m", "seconds": 2.0}
        s = model_bench.score([{**row, "id": "a", "set": "clean", "verdict": "unavailable"}, {**row, "id": "a", "set": "clean", "verdict": "approve"},
                               {**row, "id": "a~planted", "set": "planted", "verdict": "approve", "fault": "missed"},
                               {**row, "id": "b~planted", "set": "planted", "verdict": "request_changes", "fault": "caught"},
                               {**row, "id": "c", "set": "clean", "verdict": "unavailable"}])["m"]
        self.assertEqual((s["clean"], s["passed"], s["planted"], s["named"], s["approved"], s["no_answer"]), (1, 1, 2, 1, 1, 1))

    @unittest.skipUnless(os.path.isfile(model_bench.CASES), "a copy of the engine without this business's data/")
    def test_the_cases_are_each_named_once(self):
        with open(model_bench.CASES, encoding="utf-8") as handle:
            cases = json.load(handle)["cases"]
        self.assertEqual(len({(c["repo"], c["pr"]) for c in cases}), len(cases))
        self.assertGreaterEqual(len(cases), 60)


if __name__ == "__main__":
    unittest.main()


class BenchThinkingBudget(unittest.TestCase):
    """`model@N` in the bench: the same model with a thinking budget of N (business.yml `review.lab_thinking_budget`)."""

    def test_each_arm_asks_with_its_own_budget_and_says_what_it_did(self):
        cfg = model_bench.config.parse(fx.BUSINESS)
        seen = []

        def asked(asked_cfg, model, prompt, key, give_up_at):
            seen.append((model, asked_cfg.review_lab_thinking_budget))
            review.LAST_ATTEMPT.update({"first": 4.2, "reasoning": 30, "answer": 5})
            return "ok", "", fx.answer("approve", "low", ["ok"])
        job = {"id": "app#7", "set": "clean", "repo": "app", "pr": 7, "shown": {"title": "t", "body": "b", "diff": "diff --git a/x b/x\n+y\n", "changed": ["x"]},
               "planted": None}
        with mock.patch.object(model_bench.review, "ask_gate_model", asked):
            rows = [model_bench.ask(cfg, model, job, "key") for model in ("lab-model@0", "lab-model@4000", "lab-model")]
        self.assertEqual(seen, [("lab-model", 0), ("lab-model", 4000), ("lab-model", 0)])
        self.assertEqual([r["model"] for r in rows], ["lab-model@0", "lab-model@4000", "lab-model"])
        self.assertEqual((rows[1]["end"], rows[1]["first"], rows[1]["pieces"]), ("completed", 4, {"reasoning": 30, "answer": 5}))
