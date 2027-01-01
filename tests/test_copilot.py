"""The owner's Copilot plan through the gateway (docs/copilot.md): one switch,
never the only path, never the gate of its own family, a refusal that is the
plan's (allowance spent, sign-in refused) counts as "not there" and says so,
and the doctor counts the month against the allowance."""

from __future__ import annotations

import dataclasses
import io
import unittest
import urllib.error
from unittest import mock

import fake_github as fx

from agentlib import config, copilot, doctor, verdict

import review  # scripts/review.py
import schedule  # scripts/schedule.py

KEY = "gateway-key-0123456789"

WITH = fx.BUSINESS.replace("  second_reviewer: claude\n", "  second_reviewer: claude\n  gate_fallback_models:\n    - copilot-gpt-6.2-sol\n"
                           "    - copilot-gemini-4-neon\n    - copilot-claude-sonnet-5.5\n")


def parse(extra="", text=WITH):
    return config.parse(text + extra)


class Switch(unittest.TestCase):
    def test_on_keeps_them_as_fallbacks(self):
        cfg = parse("copilot:\n  on: true\n")
        self.assertEqual(cfg.review_gate_fallback_models, ("copilot-gpt-6.2-sol", "copilot-gemini-4-neon", "copilot-claude-sonnet-5.5"))
        self.assertTrue(cfg.copilot_on)
        self.assertEqual((cfg.copilot_plan_credits, cfg.copilot_engine_monthly_credits), (20000, 0), "no line of anyone's choosing but his")

    def test_off_or_absent_takes_every_copilot_model_out(self):
        for extra in ("copilot:\n  on: false\n", ""):
            with self.subTest(extra=extra):
                self.assertEqual(parse(extra).review_gate_fallback_models, ())

    def test_a_copilot_model_is_never_the_first_or_only_model(self):
        for old, new in (("  gate_model: big-model\n", "  gate_model: copilot-gpt-5.6-sol\n"),
                         ("  prefilter_model: hive\n", "  prefilter_model: copilot-gpt-5.4-nano\n")):
            with self.subTest(new=new), self.assertRaisesRegex(config.ConfigError, "only ever a fallback"):
                parse("copilot:\n  on: true\n", WITH.replace(old, new))

    def test_settings_are_checked(self):
        for bad in ("copilot:\n  on: yes please\n", "copilot:\n  plan_credits: -1\n", "copilot:\n  engine_monthly_credits: true\n",
                    "copilot:\n  cap: 5\n"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                parse(bad)

    def test_usable(self):
        on, off = parse("copilot:\n  on: true\n"), parse("copilot:\n  on: false\n")
        self.assertEqual(copilot.usable(on, ["gpt-6.2-sol", "copilot-gpt-6.2-sol"]), ("gpt-6.2-sol", "copilot-gpt-6.2-sol"))
        self.assertEqual(copilot.usable(off, ["gpt-6.2-sol", "copilot-gpt-6.2-sol"]), ("gpt-6.2-sol",))


class Families(unittest.TestCase):
    def test_the_name_after_the_prefix_says_the_family(self):
        for model, family in (("copilot-claude-sonnet-5.5", "claude"), ("copilot-claude-opus-4.8", "claude"), ("copilot-gpt-6.2-sol", "gpt"),
                              ("copilot-gpt-5.3-codex", "gpt"), ("copilot-gemini-4-neon", "gemini"), ("gemini-3.5-flash", "gemini"),
                              ("copilot-grok-4.7", "unknown"), ("copilot-kimi-k3", "unknown")):
            with self.subTest(model=model):
                self.assertEqual(verdict.model_family(model), family)

    def test_gemini_may_be_named_and_never_writes(self):
        cfg = parse("copilot:\n  on: true\n", WITH.replace("    spare-model: gpt\n", "    spare-model: gpt\n    other: gemini\n"))
        self.assertEqual(cfg.review_model_families["other"], "gemini")
        self.assertNotIn("gemini", verdict.FAMILIES, "a reviewer's family only")

    def test_a_copilot_served_claude_never_gates_a_claude_change(self):
        cfg = parse("copilot:\n  on: true\n")
        cfg = dataclasses.replace(cfg, review_model_families={**cfg.review_model_families, "hive": "lab"})
        self.assertEqual(review.gate_models(cfg, "claude"), ("big-model", "copilot-gpt-6.2-sol", "copilot-gemini-4-neon"))
        self.assertEqual(review.gate_models(cfg, "gpt"), ("hive", "copilot-gemini-4-neon", "copilot-claude-sonnet-5.5"))


class Refusals(unittest.TestCase):
    def test_what_each_answer_means(self):
        self.assertIn("allowance is spent", copilot.refusal(402))
        self.assertIn("allowance is spent", copilot.refusal(429, '{"error": "quota exceeded for premium requests"}'))
        self.assertIn("allowance is spent", copilot.refusal(500, "GithubCopilotException - monthly usage limit reached"))
        self.assertIn("sign-in was refused", copilot.refusal(401))
        self.assertIn("sign-in was refused", copilot.refusal(500, "Failed to authenticate: token expired"))
        self.assertIn("rate limit", copilot.refusal(429, "slow down"))
        for text in ("Rate limit exceeded, try again in 20 seconds", "Too Many Requests: rate-limit exceeded"):
            self.assertEqual(copilot.refusal(429, text), "the Copilot plan's rate limit answered", "too many at once is no spent month")
        self.assertIn("allowance is spent", copilot.refusal(429, "rate limited: you have exceeded your premium request allowance"))
        self.assertIn("refused the call", copilot.refusal(403, "key not allowed to access model"))
        self.assertEqual(copilot.refusal(400, "messages: field required"), "")
        self.assertEqual(copilot.refusal(502, "bad gateway"), "")
        self.assertEqual(copilot.status_words("http_402"), copilot.refusal(402))
        self.assertEqual(copilot.status_words("timeout"), "")

    def error(self, code, body):
        return urllib.error.HTTPError("http://gateway.example:4000/v1/responses", code, "x", {}, io.BytesIO(body.encode()))

    def test_the_gate_moves_on_and_the_note_says_why(self):
        cfg = parse("copilot:\n  on: true\n")
        for code, body, words in ((402, "", "allowance is spent"), (401, "", "sign-in was refused"), (429, "quota exceeded", "allowance is spent")):
            calls = []

            def urlopen(request, timeout=None, code=code, body=body):
                calls.append(1)
                raise self.error(code, body)

            with self.subTest(code=code), mock.patch.object(review.urllib.request, "urlopen", urlopen):
                status, note, _ = review.ask_gate_model(cfg, "copilot-gpt-6.2-sol", "p", KEY, review._clock() + 600)
                self.assertEqual(status, "unavailable")
                self.assertIn(words, note)
                self.assertTrue(note.endswith("(it cannot serve this model)"), "not asked again in a later pass")
                self.assertEqual(len(calls), 1, "no second try at a spent allowance")

    def test_a_request_error_on_a_copilot_route_is_still_an_error(self):
        cfg = parse("copilot:\n  on: true\n")
        with mock.patch.object(review.urllib.request, "urlopen", mock.Mock(side_effect=self.error(400, "messages: field required"))):
            self.assertEqual(review.ask_gate_model(cfg, "copilot-gpt-6.2-sol", "p", KEY, review._clock() + 600)[0], "error")

    def test_the_verdict_names_the_fallback_and_the_refusal_before_it(self):
        cfg = parse("copilot:\n  on: true\n")
        answers = {"big-model": ("unavailable", "the gateway answered HTTP 429", ""),
                   "copilot-gpt-6.2-sol": ("unavailable", "the gateway answered HTTP 402: the Copilot plan's allowance is spent (or its budget "
                                                          "refused the call) (it cannot serve this model)", ""),
                   "copilot-gemini-4-neon": ("ok", "", fx.answer())}
        with mock.patch.object(review, "ask_gate_model", lambda c, m, *a: answers[m]), mock.patch.object(review, "_sleep", lambda s: None):
            status, note, _ = review.ask_gate(cfg, "p", KEY, review.gate_models(cfg, "claude"))
        self.assertEqual(status, "ok")
        self.assertIn("the verdict is from the fallback model copilot-gemini-4-neon", note)
        self.assertIn("allowance is spent", note)


class Schedules(unittest.TestCase):
    def cfg(self, on=True):
        return dataclasses.replace(fx.cfg(), schedule_gateway_model="gpt-6.2-sol", schedule_gateway_fallback_models=("copilot-claude-sonnet-5.5",),
                                   schedule_context_tokens=262144, schedule_gateway_context_tokens=272000, copilot_on=on)

    def test_the_fallback_is_tried_only_with_the_switch_on_and_when_it_fits(self):
        self.assertEqual(schedule.gateway_fallbacks(self.cfg(), lambda m: True), ["copilot-claude-sonnet-5.5"])
        self.assertEqual(schedule.gateway_fallbacks(self.cfg(on=False), lambda m: True), [])
        self.assertEqual(schedule.gateway_fallbacks(self.cfg(), lambda m: False), [])

    def test_its_context_is_counted_on_the_safe_side(self):
        self.assertEqual(schedule.fit_for(self.cfg(), "copilot-claude-sonnet-5.5").context, schedule.FALLBACK_CONTEXT_TOKENS)
        self.assertEqual(schedule.fit_for(self.cfg(), "gpt-6.2-sol").context, 272000)

    def test_the_settings(self):
        text = fx.BUSINESS + ("schedule_local:\n  model: hive\n  gateway_model: gpt-6.2-sol\n  gateway_fallback_models:\n    - copilot-claude-sonnet-5.5\n"
                              "copilot:\n  on: true\n")
        self.assertEqual(config.parse(text).schedule_gateway_fallback_models, ("copilot-claude-sonnet-5.5",))
        self.assertEqual(config.parse(text.replace("  on: true", "  on: false")).schedule_gateway_fallback_models, ())
        for bad in (text.replace("  gateway_model: gpt-6.2-sol\n", ""), text.replace("copilot-claude-sonnet-5.5", "gpt-6.2-sol"),
                    text.replace("    - copilot-claude-sonnet-5.5\n", "    - a\n    - b\n    - c\n")):
            with self.assertRaises(config.ConfigError):
                config.parse(bad)


class Doctor(unittest.TestCase):
    def lab(self, *rows):
        return {"results": {"copilot_credits_month": {"status": "ok", "series": [
            {"labels": {"requested_model": m, "api_key_alias": k}, "value": v} for m, k, v in rows]}}}

    def github(self, **over):
        return {"control_repo": "agents", "copilot": {"on": True, "plan_credits": 20000, "engine_monthly_credits": 0, "month": "2026-12",
                                                      "engine_keys": ["bromigos-"], **over}}

    def test_nothing_under_half(self):
        self.assertEqual(doctor.check_copilot(self.github(), self.lab(("copilot-gpt-6.2-sol", "bromigos-review-gate", 9000.0))), [])

    def test_a_notice_at_half_and_at_four_fifths_once_a_month(self):
        (half,) = doctor.check_copilot(self.github(), self.lab(("copilot-gpt-6.2-sol", "bromigos-review-gate", 7000.0),
                                                                ("copilot-claude-sonnet-5.5", "sandbox-schedules", 3500.0)))
        self.assertEqual((half.key, half.severity, half.action, half.repo), ("copilot:2026-12:share50", "slow", "ticket", "agents"))
        self.assertIn("About 10,500 of 20,000", half.summary)
        self.assertIn("7,000 of them through the engine's keys", half.summary)
        self.assertIn("an estimate", half.summary)
        (late,) = doctor.check_copilot(self.github(), self.lab(("copilot-gpt-6.2-sol", "bromigos-review-gate", 16500.0)))
        self.assertEqual((late.key, late.severity), ("copilot:2026-12:share80", "block"))

    def test_the_owners_line_for_the_engine(self):
        found = doctor.check_copilot(self.github(engine_monthly_credits=2000), self.lab(("copilot-gpt-6.2-sol", "bromigos-review-gate", 2500.0)))
        self.assertEqual([f.key for f in found], ["copilot:2026-12:engine_line"])
        self.assertIn("Nothing is stopped by this notice", found[0].ticket_body, "the switch and the line are his")

    def test_other_routes_and_an_unread_lab_say_nothing(self):
        self.assertEqual(doctor.check_copilot(self.github(), self.lab(("gpt-6.2-sol", "bromigos-review-gate", 99999.0))), [])
        self.assertEqual(doctor.check_copilot(self.github(), None), [])
        self.assertEqual(doctor.check_copilot({}, self.lab(("copilot-gpt-6.2-sol", "x", 99999.0))), [])

    def test_the_check_is_known_everywhere(self):
        from agentlib import schedules
        self.assertIn("copilot", dict(doctor.CHECKS))
        self.assertIn("copilot", schedules.DOCTOR_CHECKS)
        self.assertIn("copilot_credits_month", doctor.OPTIONAL_LAB_QUERIES)


if __name__ == "__main__":
    unittest.main()
