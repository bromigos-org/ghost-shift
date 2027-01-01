"""Offline routing tests at the ask(model, timeout) callback boundary."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agentlib import localmodel


REPORT = "# Digest"
REFUSAL = "I'm sorry, but I can't help with that."

# These fixtures describe run() results, not gateway responses. run() returns
# unsuccessful results for timeouts and blank completions, and passes textual
# refusals through as successful completions for the cascade to classify.
# See localmodel.run's failed(), TimeoutError and empty_answer branches.


def completion(text=REPORT):
    return {"ok": True, "text": text, "error": ""}


def failure(status, error):
    return {"ok": False, "text": "", "gateway_status": status, "error": error}


TIMEOUT = failure("timeout", "the model gateway did not answer within 900 s")
EMPTY = failure("empty_answer", "the model gave no answer")
HTTP_ERROR = failure("http_500", "the model gateway answered HTTP 500")


class ScheduledCascade(unittest.TestCase):
    def route(self, replies, *, budget=1800, tick=0, gateway="gpt"):
        now = 0
        calls = []
        pending = dict(replies)

        def clock():
            nonlocal now
            now += tick
            return now

        def ask(model, timeout):
            nonlocal now
            calls.append((model, timeout))
            self.assertIn(model, pending, f"unexpected attempt: {calls[-1]}")
            elapsed, result = pending.pop(model)
            self.assertGreater(timeout, 0)
            now += elapsed
            return result

        result = localmodel.scheduled_cascade(ask, "small", "large", gateway, budget, clock=clock)
        return result, calls

    def assert_report(self, result, model):
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["model"], model)
        self.assertIn("Written by", result["text"].splitlines()[0])
        self.assertIn(model, result["text"].splitlines()[0])
        self.assertEqual(result["text"].split("\n\n", 1)[1], REPORT)

    def test_small_writes_without_fallback(self):
        for budget, timeout in ((100, 100), (200, 120), (1800, 900)):
            with self.subTest(budget=budget):
                result, calls = self.route({"small": (0, completion())}, budget=budget)
                self.assertEqual(calls, [("small", timeout)])
                self.assert_report(result, "small")
                self.assertEqual(result["cascade"], [])

    def test_large_writes_after_small_timeout_refusal_or_empty_reply(self):
        for reply in (TIMEOUT, completion(REFUSAL), EMPTY):
            with self.subTest(reply=reply):
                result, calls = self.route({"small": (900, reply), "large": (0, completion())})
                self.assertEqual(calls, [("small", 900), ("large", 900)])
                self.assert_report(result, "large")
                self.assertEqual(len(result["cascade"]), 1)

    def test_gateway_writes_after_large_timeout_refusal_empty_reply_or_error(self):
        for reply in (TIMEOUT, completion(REFUSAL), EMPTY, HTTP_ERROR):
            with self.subTest(reply=reply):
                result, calls = self.route({
                    "small": (900, EMPTY),
                    "large": (870, reply),
                    "gpt": (1, completion()),
                })
                self.assertEqual(calls, [("small", 900), ("large", 900), ("gpt", 30)])
                self.assert_report(result, "gpt")
                self.assertEqual(len(result["cascade"]), 2)

    def test_deadline_crosses_between_potential_clock_reads(self):
        result, calls = self.route({
            "small": (900, EMPTY),
            "large": (897, TIMEOUT),
            "gpt": (1, completion()),
        }, tick=1)
        self.assertEqual(calls, [("small", 900), ("large", 899), ("gpt", 1)])
        self.assert_report(result, "gpt")

    def test_deadline_reached_before_gateway_skips_it(self):
        for elapsed in (900, 950):
            with self.subTest(elapsed=elapsed):
                result, calls = self.route({"small": (900, EMPTY), "large": (elapsed, TIMEOUT)})
                self.assertEqual(calls, [("small", 900), ("large", 900)])
                self.assertFalse(result["ok"])
                self.assertEqual(result["model"], "large")
                self.assertIn("no time was left to ask gpt", result["error"])

    def test_deadline_reached_before_large_skips_it(self):
        result, calls = self.route({"small": (100, TIMEOUT)}, budget=100)
        self.assertEqual(calls, [("small", 100)])
        self.assertFalse(result["ok"])
        self.assertEqual(result["model"], "small")

    def test_deadline_rejects_a_nonpositive_initial_budget(self):
        for budget in (0, -1):
            with self.subTest(budget=budget):
                with self.assertRaisesRegex(ValueError, "budget must be positive"):
                    self.route({}, budget=budget)

    def test_large_writes_with_a_short_remaining_budget(self):
        result, calls = self.route({
            "small": (70, EMPTY),
            "large": (1, completion()),
        }, budget=100)
        self.assertEqual(calls, [("small", 100), ("large", 30)])
        self.assert_report(result, "large")

    def test_lab_only_does_not_use_gateway(self):
        result, calls = self.route({"small": (0, EMPTY), "large": (0, EMPTY)}, gateway="")
        self.assertEqual(calls, [("small", 900), ("large", 1800)])
        self.assertFalse(result["ok"])
        self.assertEqual(result["model"], "large")

    def test_gateway_refusal_is_a_failure(self):
        result, calls = self.route({
            "small": (0, EMPTY),
            "large": (0, EMPTY),
            "gpt": (0, completion(REFUSAL)),
        })
        self.assertEqual(calls, [("small", 900), ("large", 1800), ("gpt", 1800)])
        self.assertFalse(result["ok"])
        self.assertEqual(result["text"], "")
        self.assertIn("gpt: it declined the job", result["error"])
