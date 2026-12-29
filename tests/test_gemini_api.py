"""The paid Gemini API through the gateway (docs/gemini.md): one switch, off;
a cap that must be set before it can be on; never anything's first model and
never a writer; a refusal that is its budget's or its key's counts as "not
there" and says so; a 1M-token reader for the schedules; and the doctor's
notices at 75%, 90% and the cap. No key is needed: nothing here calls out."""

from __future__ import annotations

import dataclasses
import io
import unittest
import urllib.error
from unittest import mock

import fake_github as fx

from agentlib import config, doctor, geminiapi, schedules, visionjudge

import review  # scripts/review.py
import schedule  # scripts/schedule.py

KEY = "gateway-key-0123456789"

WITH = fx.BUSINESS.replace("  second_reviewer: claude\n", "  second_reviewer: claude\n  gate_fallback_models:\n    - spare-model\n"
                           "    - gemini-4-carbon\n  vision_fallback_models:\n    - gemini-4-neon\n")
ON = "gemini:\n  on: true\n  monthly_cap_usd: 100\n"


def parse(extra="", text=WITH):
    return config.parse(text + extra)


class Switch(unittest.TestCase):
    def test_off_or_absent_takes_every_paid_route_out(self):
        for extra in ("gemini:\n  on: false\n  monthly_cap_usd: 100\n", ""):
            with self.subTest(extra=extra):
                cfg = parse(extra)
                self.assertFalse(cfg.gemini_on)
                self.assertEqual(cfg.review_gate_fallback_models, ("spare-model",))
                self.assertEqual(cfg.review_vision_fallback_models, ())

    def test_on_keeps_them_after_the_others(self):
        cfg = parse(ON)
        self.assertEqual(cfg.review_gate_fallback_models, ("spare-model", "gemini-4-carbon"))
        self.assertEqual(cfg.review_vision_fallback_models, ("gemini-4-neon",))
        self.assertEqual((cfg.gemini_monthly_cap_usd, cfg.gemini_warn_pct, cfg.gemini_fallback_pct), (100.0, 75, 90))

    def test_never_on_without_a_cap(self):
        with self.assertRaisesRegex(config.ConfigError, "never runs without a cap"):
            parse("gemini:\n  on: true\n")

    def test_never_a_first_model_or_a_writer(self):
        for old, new in (("  gate_model: big-model\n", "  gate_model: gemini-4-hydrogen\n"),
                         ("  prefilter_model: hive\n", "  prefilter_model: gemini-3.5-flash-lite\n")):
            with self.subTest(new=new), self.assertRaisesRegex(config.ConfigError, "paid Gemini route"):
                parse(ON, WITH.replace(old, new))
        with self.assertRaisesRegex(config.ConfigError, "GPT-family"):
            parse(ON + "work_gpt:\n  model: gpt-6.2-sol\n  fallback_models: [gemini-4-neon]\n  merge: after_review\n")

    def test_settings_are_checked(self):
        for bad in ("gemini:\n  on: yes\n", "gemini:\n  monthly_cap_usd: -5\n", "gemini:\n  monthly_cap_usd: true\n",
                    "gemini:\n  warn_pct: 90\n  fallback_pct: 75\n", "gemini:\n  fallback_pct: 101\n", "gemini:\n  cap: 5\n"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                parse(bad)

    def test_usable_and_names(self):
        on, off = parse(ON), parse()
        models = ["gpt-6.2-sol", "copilot-gemini-4-neon", "gemini-4-neon"]
        self.assertEqual(geminiapi.usable(on, models), tuple(models))
        self.assertEqual(geminiapi.usable(off, models), ("gpt-6.2-sol", "copilot-gemini-4-neon"), "the Copilot plan's Gemini is not the paid API")
        self.assertFalse(geminiapi.is_paid("gemini-3.1-pro"), "the older key's routes are not the paid ones")
        self.assertEqual(geminiapi.context_tokens("gemini-4-hydrogen"), 1_048_576)
        self.assertEqual(geminiapi.context_tokens("gpt-6.2-sol"), 0)


class Refusals(unittest.TestCase):
    def test_what_each_answer_means(self):
        self.assertIn("monthly budget", geminiapi.refusal(500, "No deployments available - crossed budget: gemini-4-neon"))
        self.assertIn("monthly budget", geminiapi.refusal(429, '{"error": {"status": "RESOURCE_EXHAUSTED"}}'))
        self.assertIn("monthly budget", geminiapi.refusal(402))
        self.assertIn("no working paid Gemini key", geminiapi.refusal(400, "API key not valid. Please pass a valid API key."))
        self.assertIn("no working paid Gemini key", geminiapi.refusal(401))
        self.assertIn("rate limit", geminiapi.refusal(429, "slow down"))
        self.assertEqual(geminiapi.refusal(400, "contents: field required"), "")
        self.assertEqual(geminiapi.refusal(502, "bad gateway"), "")
        self.assertEqual(geminiapi.status_words("http_402"), geminiapi.refusal(402))

    def error(self, code, body):
        return urllib.error.HTTPError("http://gateway.example:4000/v1/responses", code, "x", {}, io.BytesIO(body.encode()))

    def test_the_gate_moves_on_at_once_and_says_why(self):
        cfg = parse(ON)
        for code, body, words in ((500, "No deployments available - crossed budget", "monthly budget"),
                                  (400, "API key not valid", "no working paid Gemini key")):
            calls = []

            def urlopen(request, timeout=None, code=code, body=body):
                calls.append(1)
                raise self.error(code, body)

            with self.subTest(code=code), mock.patch.object(review.urllib.request, "urlopen", urlopen):
                status, note, _ = review.ask_gate_model(cfg, "gemini-4-carbon", "p", KEY, review._clock() + 600)
                self.assertEqual(status, "unavailable")
                self.assertIn(words, note)
                self.assertTrue(note.endswith("(it cannot serve this model)"))
                self.assertEqual(len(calls), 1, "no second try at a spent budget")

    def test_a_request_error_is_still_an_error(self):
        cfg = parse(ON)
        with mock.patch.object(review.urllib.request, "urlopen", mock.Mock(side_effect=self.error(400, "contents: field required"))):
            self.assertEqual(review.ask_gate_model(cfg, "gemini-4-carbon", "p", KEY, review._clock() + 600)[0], "error")

    def test_the_judge_moves_on_at_once(self):
        cfg = parse(ON)
        calls = []

        def opener(request, timeout=None):
            calls.append(1)
            raise self.error(500, "No deployments available - crossed budget")

        status, note, _ = visionjudge._ask(cfg, {"model": "gemini-4-neon"}, KEY, "responses", opener=opener, sleep=lambda s: None)
        self.assertEqual(status, "unavailable")
        self.assertIn("monthly budget", note)
        self.assertEqual(len(calls), 1)


class Schedules(unittest.TestCase):
    def cfg(self, on=True):
        return dataclasses.replace(fx.cfg(), schedule_gateway_model="gpt-6.2-sol",
                                   schedule_gateway_fallback_models=("copilot-claude-sonnet-5.5", "gemini-4-hydrogen"),
                                   schedule_context_tokens=262144, schedule_gateway_context_tokens=272000, copilot_on=True, gemini_on=on)

    def test_hydrogen_is_the_long_reader_only_with_the_switch_on(self):
        self.assertEqual(schedule.gateway_fallbacks(self.cfg(), lambda m: True), ["copilot-claude-sonnet-5.5", "gemini-4-hydrogen"])
        self.assertEqual(schedule.gateway_fallbacks(self.cfg(on=False), lambda m: True), ["copilot-claude-sonnet-5.5"])
        self.assertEqual(schedule.fit_for(self.cfg(), "gemini-4-hydrogen").context, 1_048_576)
        self.assertEqual(schedule.fit_for(self.cfg(), "copilot-claude-sonnet-5.5").context, schedule.FALLBACK_CONTEXT_TOKENS)
        # A run too long for the 128k fallback still has the 1M reader.
        fits = lambda m: schedule.fit_for(self.cfg(), m).context >= 500_000  # noqa: E731
        self.assertEqual(schedule.gateway_fallbacks(self.cfg(), fits), ["gemini-4-hydrogen"])

    def test_the_digest_names_whose_model_it_was(self):
        self.assertEqual(schedule.plan_of("gemini-4-hydrogen"), "the paid Gemini API's")
        self.assertEqual(schedule.plan_of("copilot-claude-sonnet-5.5"), "the Copilot plan's")
        self.assertIn("monthly budget", schedule.refusal_words({"model": "gemini-4-hydrogen", "gateway_status": "http_402"}))
        self.assertEqual(schedule.refusal_words({"model": "gpt-6.2-sol", "gateway_status": "http_429"}), "")


class Doctor(unittest.TestCase):
    def lab(self, *rows):
        return {"results": {"gemini_usd_month": {"status": "ok", "series": [
            {"labels": {"requested_model": m, "api_key_alias": k}, "value": v} for m, k, v in rows]}}}

    def github(self, **over):
        return {"control_repo": "agents", "gemini": {"on": True, "monthly_cap_usd": 100.0, "warn_pct": 75, "fallback_pct": 90,
                                                     "month": "2026-12", "engine_keys": ["bromigos-"], **over}}

    def test_nothing_under_the_warning(self):
        self.assertEqual(doctor.check_gemini_budget(self.github(), self.lab(("gemini-4-neon", "bromigos-review-gate", 60.0))), [])

    def test_a_notice_at_75_then_90_then_the_cap(self):
        (warn,) = doctor.check_gemini_budget(self.github(), self.lab(("gemini-4-neon", "bromigos-review-gate", 50.0),
                                                                     ("gemini-4-hydrogen", "bromigo", 26.0)))
        self.assertEqual((warn.key, warn.severity, warn.action, warn.repo), ("gemini:2026-12:warn", "slow", "ticket", "agents"))
        self.assertIn("About $76.00 of the $100 monthly cap", warn.summary)
        self.assertIn("$50.00 of it through the engine's keys", warn.summary)
        keys = [f.key for f in doctor.check_gemini_budget(self.github(), self.lab(("gemini-4-carbon", "bromigos-review-gate", 91.0)))]
        self.assertEqual(keys, ["gemini:2026-12:warn", "gemini:2026-12:fallback"])
        keys = [f.key for f in doctor.check_gemini_budget(self.github(), self.lab(("gemini-4-carbon", "bromigos-review-gate", 100.5)))]
        self.assertEqual(keys, ["gemini:2026-12:warn", "gemini:2026-12:fallback", "gemini:2026-12:cap"])

    def test_spend_while_off_is_a_notice(self):
        found = doctor.check_gemini_budget(self.github(on=False), self.lab(("gemini-4-neon", "bromigo", 0.5)))
        self.assertEqual([f.key for f in found], ["gemini:2026-12:while_off"])

    def test_other_routes_and_an_unread_lab_say_nothing(self):
        self.assertEqual(doctor.check_gemini_budget(self.github(), self.lab(("copilot-gemini-4-neon", "bromigos-review-gate", 999.0))), [])
        self.assertEqual(doctor.check_gemini_budget(self.github(), None), [])
        self.assertEqual(doctor.check_gemini_budget({}, self.lab(("gemini-4-neon", "x", 999.0))), [])

    def test_the_check_is_known_everywhere(self):
        self.assertIn("gemini_budget", dict(doctor.CHECKS))
        self.assertIn("gemini_budget", schedules.DOCTOR_CHECKS)
        self.assertIn("gemini_budget", doctor.LAB_CHECKS)
        self.assertIn("gemini_budget", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("gemini_usd_month", doctor.OPTIONAL_LAB_QUERIES)


if __name__ == "__main__":
    unittest.main()
