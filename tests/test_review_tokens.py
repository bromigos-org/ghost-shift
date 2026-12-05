"""Tokens per gate review: the gateway's usage of the gate's
answers on the Reviews line, and the weekly retro's comparison."""

import io
import json
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

import review
from agentlib import markers, responses, retro, reviewtokens, verdict
from agentlib.github import ACTIONS_BOT
from test_review_and_schedule import finished, stream

USAGE = {"input_tokens": 52000, "input_tokens_details": {"cached_tokens": 40000}, "output_tokens": 1200,
         "output_tokens_details": {"reasoning_tokens": 700}, "total_tokens": 53200}


class UsageOf(unittest.TestCase):
    def test_the_counts_of_a_finished_response(self):
        self.assertEqual(responses.usage_of({"usage": USAGE}), {"input": 52000, "output": 1200, "cached": 40000, "reasoning": 700})

    def test_what_is_not_a_plain_count_is_left_out(self):
        for usage in (None, "lots", [], {"input_tokens": "52000"}, {"input_tokens": True}, {"input_tokens": -1}, {"input_tokens_details": 5}):
            self.assertEqual(responses.usage_of({"usage": usage}), {}, usage)
        self.assertEqual(responses.usage_of({"usage": {"input_tokens": 9, "output_tokens": 2.5}}), {"input": 9})
        self.assertEqual(responses.usage_of("not a response"), {})


class TheGateSumsItsAnswers(unittest.TestCase):
    def urlopen(self, replies):
        class Response(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        queue = list(replies)

        def fake(request, timeout=None):
            if request.full_url.endswith("/chat/completions"):
                raise OSError("no pre-filter in this test")
            return Response(stream(queue.pop(0)))
        return mock.patch.object(review.urllib.request, "urlopen", fake)

    def test_a_re_ask_adds_its_tokens_to_the_first_answers(self):
        approve = fx.answer("approve", "low", ["ok"])
        with self.urlopen([finished("not a verdict", usage=USAGE), finished(approve, usage={"input_tokens": 53000, "output_tokens": 300})]):
            status, _note, answer = review.gate_review(fx.cfg(), "the prompt", "key-123456789")
        self.assertEqual((status, answer), ("ok", approve))
        self.assertEqual(review.LAST_TOKENS, {"input": 105000, "output": 1500, "cached": 40000, "reasoning": 700})

    def test_each_review_starts_from_nothing_and_an_answer_without_usage_adds_nothing(self):
        review.LAST_TOKENS.update({"input": 7})
        with self.urlopen([finished(fx.answer("approve", "low", ["ok"]))]):
            review.gate_review(fx.cfg(), "the prompt", "key-123456789")
        self.assertEqual(review.LAST_TOKENS, {})


def line(at, tokens=None, records=None, engine="gate", model="big-model"):
    result = verdict.evaluate('{"verdict":"approve","risk":"low","reasons":["ok"],"reviewed_paths":[],"omitted_paths":[],"complete":true}', changed=[])
    if tokens is not None:
        result["tokens"] = tokens
    body = verdict.render_ledger_comment(result, "app", 7, "a" * 40, engine, model=model)
    if records is not None:
        body = body.replace(" -->", f" records={records} -->", 1)
    return {"body": body, "user": {"login": ACTIONS_BOT}, "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}


class TheLedgerLine(unittest.TestCase):
    def test_the_tokens_go_into_the_marker_and_back(self):
        comment = line(NOW, {"input": 41200, "output": 900, "cached": 30000, "reasoning": 400})
        self.assertIn(" input=41200 output=900 cached=30000 -->", comment["body"].splitlines()[0])
        (entry,) = markers.ledger_entries([comment], ACTIONS_BOT)
        self.assertEqual((entry.tokens, entry.records), ({"input": 41200, "output": 900, "cached": 30000}, None))

    def test_older_lines_and_odd_values_read_as_unmeasured(self):
        (entry,) = markers.ledger_entries([line(NOW)], ACTIONS_BOT)
        self.assertEqual(entry.tokens, {})
        self.assertNotIn("input=", markers.review_marker("approve", "low", "a" * 40, tokens={"input": True, "output": -3, "cached": "9"}))
        (routed,) = markers.ledger_entries([line(NOW, {"input": 10}, records=2)], ACTIONS_BOT)
        self.assertEqual(routed.records, 2)


class TheReport(unittest.TestCase):
    def entries(self, comments):
        return markers.ledger_entries(comments, ACTIONS_BOT)

    def test_this_week_against_the_last_and_routed_against_not(self):
        comments = [line(NOW - timedelta(days=1), {"input": 30000, "output": 500, "cached": 15000}, records=1),
                    line(NOW - timedelta(days=2), {"input": 40000, "output": 700}, records=3),
                    line(NOW - timedelta(days=3)),  # no usage on record
                    line(NOW - timedelta(days=9), {"input": 80000, "output": 900}),
                    line(NOW - timedelta(days=10), {"input": 60000, "output": 1100}),
                    line(NOW - timedelta(days=20), {"input": 999999}),  # older than two weeks
                    line(NOW - timedelta(days=1), {"input": 5}, engine="tests", model="")]  # no gate took it
        numbers = reviewtokens.report(self.entries(comments), NOW)
        self.assertEqual(numbers["this_week"], {"reviews": 3, "measured": 2, "input_mean": 35000, "input_median": 35000, "output_mean": 600, "cached_share": 0.21})
        self.assertEqual(numbers["last_week"]["input_mean"], 70000)
        self.assertEqual((numbers["routed"]["measured"], numbers["routed"]["input_mean"]), (2, 35000))
        self.assertEqual((numbers["unrouted"]["reviews"], numbers["unrouted"]["measured"], numbers["unrouted"]["input_mean"]), (3, 2, 70000))
        text = "\n".join(reviewtokens.render(numbers))
        self.assertIn("This week: 2 of 3 review(s) measured, 35,000 input tokens on average (median 35,000, 21% from the cache), 600 output", text)
        self.assertIn("The week before: 2 of 2 review(s) measured, 70,000 input tokens", text)
        self.assertIn("Shown only the decision records that apply: 2 of 2", text)
        self.assertIn("Shown every record in force: 2 of 3", text)

    def test_nothing_measured_says_nothing(self):
        self.assertEqual(reviewtokens.render(reviewtokens.report(self.entries([line(NOW)]), NOW)), [])
        numbers = reviewtokens.report(self.entries([line(NOW, {"input": 100})]), NOW)
        self.assertNotIn("decision records", "\n".join(reviewtokens.render(numbers)), "no routed review yet: no split")

    def test_the_retro_carries_it(self):
        entries = self.entries([line(NOW - timedelta(days=1), {"input": 30000, "output": 500})])
        numbers = retro.compute([], entries, {}, fx.BOT, NOW)
        self.assertEqual(numbers["review_tokens"]["this_week"]["measured"], 1)
        json.dumps(numbers)
        self.assertIn("Tokens per gate review", retro.render(numbers))


if __name__ == "__main__":
    unittest.main()
