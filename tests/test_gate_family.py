"""The gate is never of the writer's family, for a Claude-written change too
(scripts/review.py `gate_models`, `gate_review`).

Until 2026-12-02 a change Claude wrote was gated by the whole list,
`review.gate_model` and every `review.gate_fallback_models` entry,
unfiltered: a fallback of Claude's own family (a Claude model served under
another name) would have gated it. Now every writer's gate is filtered, and
a model whose family is not known is never taken for another (fail closed,
as business.yml's `model_families` comment always said)."""

from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

import fake_github as fx

import review  # scripts/review.py

KEY = "gateway-key-0123456789"


def cfg(fallbacks=("gpt-5.6-sol", "claude-opus-4-8", "served-claude", "mystery-model"), families=None):
    return dataclasses.replace(fx.cfg(), review_prefilter_model="hive", review_gate_model="gpt-6.2-sol", review_gate_fallback_models=tuple(fallbacks),
                               review_model_families=families if families is not None else {"hive": "lab", "served-claude": "claude"})


class GateModels(unittest.TestCase):
    def test_a_claude_written_change_never_gets_a_claude_gate(self):
        self.assertEqual(review.gate_models(cfg(), "claude"), ("gpt-6.2-sol", "gpt-5.6-sol"))

    def test_a_model_of_unknown_family_is_never_the_gate(self):
        self.assertEqual(review.gate_models(cfg(fallbacks=("mystery-model",)), "claude"), ("gpt-6.2-sol",))
        only_unknown = dataclasses.replace(cfg(fallbacks=()), review_gate_model="mystery-model")
        self.assertEqual(review.gate_models(only_unknown, "claude"), (), "none left: the gate is not configured")

    def test_gpt_tries_the_prefilter_then_configured_models_of_other_known_families(self) -> None:
        self.assertEqual(review.gate_models(cfg(), "gpt"), ("hive", "claude-opus-4-8", "served-claude"))
        alternatives = dataclasses.replace(cfg(fallbacks=("hive", "served-gpt", "mystery-model", "served-claude", "hive")),
                                           review_gate_model="claude-opus-4-8",
                                           review_model_families={"hive": "lab", "served-gpt": "gpt", "served-claude": "claude"})
        self.assertEqual(review.gate_models(alternatives, "gpt"), ("hive", "claude-opus-4-8", "served-claude"))

    def test_gpt_never_uses_an_unknown_or_same_family_prefilter(self) -> None:
        for prefilter in ("mystery-model", "gpt-6.2-sol", ""):
            with self.subTest(prefilter=prefilter):
                self.assertEqual(review.gate_models(dataclasses.replace(cfg(), review_prefilter_model=prefilter), "gpt"),
                                 ("claude-opus-4-8", "served-claude"))
        self.assertEqual(review.gate_models(dataclasses.replace(cfg(fallbacks=()), review_prefilter_model="mystery-model"), "gpt"), ())

    def test_the_local_writers_are_as_before(self):
        self.assertEqual(review.gate_models(cfg(), "lab"), ("gpt-6.2-sol", "gpt-5.6-sol", "claude-opus-4-8", "served-claude"))


class GateReview(unittest.TestCase):
    def test_the_gate_of_a_claude_change_is_asked_with_the_filtered_list(self):
        asked = []

        def ask_gate(c, prompt_text, key, models=None):
            asked.append(models)
            review.LAST_MODEL = "gpt-6.2-sol"
            return "ok", "", fx.answer()

        with mock.patch.object(review, "ask_gate", ask_gate), mock.patch.object(review, "ask_prefilter", lambda *a: ""):
            review.gate_review(cfg(), "THE BASE PROMPT", KEY, "claude")
        self.assertEqual(asked, [("gpt-6.2-sol", "gpt-5.6-sol")], "never None, which meant every model, unfiltered")

    def test_with_no_model_of_another_family_nothing_is_asked(self):
        only_claude = dataclasses.replace(cfg(fallbacks=("served-claude",)), review_gate_model="claude-opus-4-8")
        opened = []
        with mock.patch.object(review.urllib.request, "urlopen", lambda *a, **k: opened.append(a)), \
                mock.patch.object(review, "ask_prefilter", lambda *a: ""):
            status, note, _answer = review.gate_review(only_claude, "THE BASE PROMPT", KEY, "claude")
        self.assertEqual((status, opened), ("not_configured", []))
        self.assertIn("no gate model of another family", note)


if __name__ == "__main__":
    unittest.main()
