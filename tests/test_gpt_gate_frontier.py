"""A GPT-written change's gate and second seat (2026-12-16, the Dossier
"Which model for which job"; business.yml `review.gpt_gate`).

Over 2026-12-08..16 the lab's hive gated every GPT-written change (it
approved 84% of them, and 58% of those it passed on were then sent back), and the second seat, GPT-6.2 Sol, was the writer's own
family. Now:
- `review.gpt_gate: frontier_first` asks the gate models of another family
  first and the lab's prefilter last; `lab_first` is the old order;
- the second seat never asks a model of the writer's family
  (`second_without_writer`), whatever the gate was;
- the design judge and the user session know the writer's real model, so a
  GPT-written visual change is judged by another family than GPT."""

from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

import fake_github as fx

import review  # scripts/review.py
import work  # scripts/work.py
from agentlib import config, visionjudge

KEY = "gateway-key-0123456789"
FAMILIES = {"hive": "lab", "qwen-lab": "lab", "neon": "gemini", "served-claude": "claude"}


def cfg(gpt_gate="frontier_first", fallbacks=("gpt-5.6-sol", "neon", "served-claude", "qwen-lab"),
        second=("gpt-6.2-sol", "gpt-5.6-sol", "neon", "served-claude")):
    return dataclasses.replace(fx.cfg(), review_prefilter_model="hive", review_gate_model="gpt-6.2-sol",
                               review_gate_fallback_models=tuple(fallbacks), review_model_families=dict(FAMILIES),
                               review_gpt_gate=gpt_gate, review_second="gateway", review_second_models=tuple(second),
                               work_gpt_model="gpt-6.2-sol", work_local_model="qwen-lab", agent_model="opus",
                               review_second_not_writer=True)


class GptGateOrder(unittest.TestCase):
    def test_frontier_first_puts_other_families_before_the_lab(self):
        self.assertEqual(review.gate_models(cfg(), "gpt"), ("neon", "served-claude", "qwen-lab", "hive"))

    def test_lab_first_is_the_old_order(self):
        self.assertEqual(review.gate_models(cfg("lab_first"), "gpt"), ("hive", "neon", "served-claude", "qwen-lab"))

    def test_never_the_writers_family_either_way(self):
        for gate in ("frontier_first", "lab_first"):
            with self.subTest(gate=gate):
                self.assertFalse([m for m in review.gate_models(cfg(gate), "gpt") if m.startswith("gpt-")])

    def test_other_writers_are_unchanged(self):
        for writer in ("claude", "lab"):
            with self.subTest(writer=writer):
                self.assertEqual(review.gate_models(cfg(), writer), review.gate_models(cfg("lab_first"), writer))

    def test_frontier_first_reads_the_prefilters_notes_like_any_writer(self):
        asked, noted = [], []

        def ask_gate(c, prompt_text, key, models=None):
            asked.append(models)
            review.LAST_MODEL = models[0]
            return "ok", "", fx.answer()

        with mock.patch.object(review, "ask_gate", ask_gate), \
                mock.patch.object(review, "ask_prefilter", lambda *a: noted.append(a[0].review_prefilter_model) or ""):
            review.gate_review(cfg(), "THE BASE PROMPT", KEY, "gpt")
        self.assertEqual(asked, [("neon", "served-claude", "qwen-lab", "hive")])
        self.assertEqual(noted, ["hive"], "the prefilter writes its notes for the frontier gate")

    def test_lab_first_skips_the_prefilter_notes_as_before(self):
        noted = []

        def ask_gate(c, prompt_text, key, models=None):
            review.LAST_MODEL = models[0]
            return "ok", "", fx.answer()

        with mock.patch.object(review, "ask_gate", ask_gate), \
                mock.patch.object(review, "ask_prefilter", lambda *a: noted.append(1) or ""):
            review.gate_review(cfg("lab_first"), "THE BASE PROMPT", KEY, "gpt")
        self.assertEqual(noted, [])


class SecondSeatWithoutWriter(unittest.TestCase):
    def test_a_gpt_written_change_never_gets_a_gpt_second(self):
        self.assertEqual(review.second_without_writer(cfg(), "gpt").review_second_models, ("neon", "served-claude"))

    def test_a_claude_written_change_never_gets_a_claude_second(self):
        self.assertEqual(review.second_without_writer(cfg(), "claude").review_second_models, ("gpt-6.2-sol", "gpt-5.6-sol", "neon"))

    def test_switched_off_it_is_the_old_rule(self):
        c = dataclasses.replace(cfg(), review_second_not_writer=False)
        self.assertIs(review.second_without_writer(c, "gpt"), c)

    def test_unchanged_when_nothing_is_of_the_writers_family(self):
        c = cfg(second=("neon",))
        self.assertIs(review.second_without_writer(c, "gpt"), c)

    def test_the_second_seat_asks_only_the_kept_models(self):
        asked = []

        def ask_gate(c, prompt_text, key, models=None):
            asked.append(tuple(models))
            return "ok", "", fx.answer()

        with mock.patch.object(review, "ask_gate", ask_gate):
            review.gateway_second(review.second_without_writer(cfg(), "gpt"), "PROMPT", KEY, "neon")
        self.assertTrue(asked and not [m for m in asked[0] if m.startswith("gpt-")], asked)


class JudgesKnowTheWriter(unittest.TestCase):
    def test_writer_model_by_family(self):
        c = cfg()
        self.assertEqual(work.writer_model(c, "gpt"), "gpt-6.2-sol")
        self.assertEqual(work.writer_model(c, "lab"), "qwen-lab")
        self.assertEqual(work.writer_model(c, "claude"), "opus")
        self.assertEqual(work.writer_model(c, ""), "opus")

    def test_a_gpt_written_visual_change_is_not_judged_by_gpt(self):
        c = dataclasses.replace(cfg(), review_vision_model="gpt-6.2-sol", review_vision_fallback_models=("neon",))
        seen = []
        with mock.patch.object(visionjudge, "judge_folder", lambda cfg_, area, result, key, author_model="", say=print: seen.append(author_model)), \
                mock.patch.object(visionjudge, "apply", lambda result, record: result):
            work.design_judgement(c, "/nonexistent", {"verdict": "approve"}, KEY, "gpt")
        self.assertEqual(seen, ["gpt-6.2-sol"])
        self.assertEqual(visionjudge.family(seen[0]), "openai", "so the judge passes over GPT-6.2 Sol and asks Gemini")


class TheSwitch(unittest.TestCase):
    def test_business_yml_takes_both_values_and_refuses_others(self):
        # Its own text: what a company chose in its business.yml is not this test's (a copy without the setting failed here).
        source = fx.BUSINESS.replace("review:\n", "review:\n  gpt_gate: frontier_first\n  second_not_writer: true\n", 1)
        self.assertEqual(config.parse(source).review_gpt_gate, "frontier_first")
        self.assertEqual(config.parse(source.replace("gpt_gate: frontier_first", "gpt_gate: lab_first")).review_gpt_gate, "lab_first")
        self.assertEqual(config.parse(source.replace("  gpt_gate: frontier_first\n", "")).review_gpt_gate, "lab_first", "absent: the old order")
        with self.assertRaises(config.ConfigError):
            config.parse(source.replace("gpt_gate: frontier_first", "gpt_gate: hive"))
        self.assertTrue(config.parse(source).review_second_not_writer)
        self.assertFalse(config.parse(source.replace("second_not_writer: true", "second_not_writer: false")).review_second_not_writer)
        self.assertFalse(config.parse(source.replace("  second_not_writer: true\n", "")).review_second_not_writer, "absent: the old rule")


if __name__ == "__main__":
    unittest.main()
