"""Tokens per gate review: the gateway's usage of the gate's
answers on the Reviews line, and the weekly retro's comparison."""

import io
import itertools
import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

import review
from agentlib import config, markers, responses, retro, reviewtokens, routingcost, verdict
from agentlib.github import ACTIONS_BOT
from test_review_and_schedule import WRITING, finished, sse, stream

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


class WhoWasAsked(unittest.TestCase):
    """Each reviewer's own start, end, tokens and cost, in the Reviews ledger's line."""
    ENTRY = {"seat": "gate", "model": "copilot-gpt-6.2-sol", "status": "ok", "began": 1797957486, "ended": 1797957590, "tokens": {"input": 81000, "output": 3000, "cached": 1000}}
    PRICES = {"copilot-gpt-6.2-sol": ("usd", 2, 2, 10), "plan-model": ("credits", 100, 10, 1000)}

    urlopen = TheGateSumsItsAnswers.urlopen

    def test_the_gate_and_the_second_have_their_own_times_and_tokens(self):
        review.ASKED.clear()
        cfg = fx.cfg()
        approve = fx.answer("approve", "low", ["ok"])
        with self.urlopen([finished(approve, usage=USAGE), finished(approve, usage={"input_tokens": 9000, "output_tokens": 30})]),\
                mock.patch.object(review.time, "time", side_effect=itertools.count(1000, 10)):
            review.ask_gate(cfg, "the prompt", "key-123456789", ("one",))
            first = review.seated("gate")
            review.ask_gate(cfg, "the prompt", "key-123456789", ("two",))
        gate, second = first + review.seated("second", len(first))
        self.assertEqual((gate["seat"], gate["model"], gate["status"], gate["tokens"]["input"]), ("gate", "one", "ok", 52000))
        self.assertEqual((second["seat"], second["model"], second["tokens"]), ("second", "two", {"input": 9000, "output": 30}))
        self.assertTrue(gate["began"] < gate["ended"] <= second["began"] < second["ended"], (gate, second))
        self.assertEqual(verdict.checked_asked([gate, second]), [gate, second])

    def test_what_the_line_says(self):
        said = verdict.asked_lines([self.ENTRY, {**self.ENTRY, "seat": "second", "model": "plan-model", "began": 1797957600, "ended": 1797957601, "tokens": {"input": 1000, "output": 100}},
                                    {**self.ENTRY, "model": "away", "status": "unavailable", "tokens": {}}, {**self.ENTRY, "tokens": {}}, {**self.ENTRY, "model": "free"}], self.PRICES)
        self.assertEqual(said, [
            "Asked: gate, copilot-gpt-6.2-sol: 2026-12-22 16:38:06 to 16:39:50 UTC, 104 s; 81,000 tokens in (1,000 from the cache), 3,000 out; about $0.192",
            "Asked: second review, plan-model: 2026-12-22 16:40:00 to 16:40:01 UTC, 1 s; 1,000 tokens in (0 from the cache), 100 out; about 0.2 of the plan's credits",
            "Asked: gate, away: 2026-12-22 16:38:06 to 16:39:50 UTC, 104 s, could not serve",
            "Asked: gate, copilot-gpt-6.2-sol: 2026-12-22 16:38:06 to 16:39:50 UTC, 104 s; the gateway gave no token count, so its cost is not known",
            "Asked: gate, free: 2026-12-22 16:38:06 to 16:39:50 UTC, 104 s; 81,000 tokens in (1,000 from the cache), 3,000 out; no price is set for it"])

    def test_it_changes_nothing_a_reader_of_the_line_decides_by(self):
        result = verdict.evaluate(fx.answer("approve", "low", ["ok"]), changed=[])
        plain = verdict.render_ledger_comment(result, "app", 7, "a" * 40, "gate", model="big-model")
        full = verdict.render_ledger_comment({**result, "asked": [self.ENTRY]}, "app", 7, "a" * 40, "gate", model="big-model", prices=self.PRICES)
        self.assertEqual(plain.splitlines()[:2], full.splitlines()[:2])
        # As the planner reads them: the same verdict and the same reasons, for the change's writer too.
        read = lambda text: vars(markers.ledger_entries([fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=5))], ACTIONS_BOT)[0])
        self.assertEqual(read(plain), read(full))
        self.assertIn("Asked: gate, copilot-gpt-6.2-sol: ", full)

    def test_only_the_expected_shape_is_said(self):
        for wrong in (None, "x", {}, [1], [{**self.ENTRY, "model": "a b"}], [{**self.ENTRY, "model": "<!-- x -->"}], [{**self.ENTRY, "seat": "owner"}], [{**self.ENTRY, "ended": 5}],
                      [{**self.ENTRY, "began": True}], [{**self.ENTRY, "tokens": {"input": -1}}], [{**self.ENTRY, "tokens": {"other": 1}}], [{**self.ENTRY, "more": 1}],
                      [{**self.ENTRY, "status": "approve"}]):
            self.assertEqual(verdict.asked_lines(wrong, self.PRICES), [], wrong)
        self.assertEqual(len(verdict.checked_asked([self.ENTRY] * 50)), 12)

    @unittest.skipUnless(os.path.isfile(os.path.join(config.repo_root(), "data", "routing-costs.json")), "a business's copy has no prices of its own")
    def test_the_reviewers_on_the_copilot_plan_have_a_price(self):
        found = routingcost.prices(config.repo_root())
        for model in ("copilot-gpt-6.2-sol", "copilot-gemini-4-neon"):
            self.assertEqual(found[model][0], "usd")

    def test_no_price_list_is_no_price(self):
        self.assertEqual(routingcost.prices("/nowhere"), {})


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
        self.assertEqual(numbers["this_week"], {"reviews": 3, "measured": 2, "input_mean": 35000, "input_median": 35000, "output_mean": 600, "cached_share": 0.21,
                                               "sized": 0, "chars_median": 0, "prefix_share": 0.0})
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


class EachAttempt(unittest.TestCase):
    """2026-12-23: the lab's model thinks with no budget and no limit on what it writes; about 17 of its answers an hour
    ran their whole 600 s and were thrown away, and nothing said how far each had got. Now its request asks at most
    GATE_LAB_MAX_OUTPUT_TOKENS (an answer cut there is no verdict), and each request leaves one line: seconds to its first
    word, in all, thinking and answer, and how it ended."""
    urlopen = TheGateSumsItsAnswers.urlopen

    def lab_cfg(self):
        return config.parse(fx.BUSINESS.replace("  model_families:\n", "  model_families:\n    lab-model: lab\n", 1))

    def asked(self, cfg, model, reply):
        bodies = []

        class Response(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake(request, timeout=None):
            bodies.append(json.loads(request.data))
            return Response(reply)
        review.ASKED.clear()
        with mock.patch.object(review.urllib.request, "urlopen", fake), mock.patch("builtins.print") as said:
            out = review.ask_gate(cfg, "the prompt", "key-123456789", (model,))
        return out, bodies, review.ASKED[-1], [c.args[0] for c in said.call_args_list if c.args and str(c.args[0]).startswith("Gate request:")]

    def test_the_labs_model_is_asked_at_most_its_cap_and_no_other_reviewer_changes(self):
        approve = fx.answer("approve", "low", ["ok"])
        _out, bodies, _entry, _lines = self.asked(self.lab_cfg(), "lab-model", stream(finished(approve)))
        self.assertEqual(bodies[0]["max_output_tokens"], review.GATE_LAB_MAX_OUTPUT_TOKENS)
        self.assertEqual(review.GATE_LAB_MAX_OUTPUT_TOKENS, 24000)
        _out, bodies, _entry, _lines = self.asked(self.lab_cfg(), "big-model", stream(finished(approve)))
        self.assertNotIn("max_output_tokens", bodies[0], "every other reviewer's request stays as it is")

    def test_an_answer_cut_at_the_cap_is_no_verdict(self):
        cut = review.responses.NoAnswer
        for reply in (sse(*WRITING, ("response.incomplete", {"type": "response.incomplete", "response": {"status": "incomplete"}})),
                      stream(finished(fx.answer("approve", "low", ["ok"]), status="incomplete"))):
            (status, note, answer), _bodies, entry, lines = self.asked(self.lab_cfg(), "lab-model", reply)
            self.assertEqual((status, answer, entry["end"]), ("error", "", "cut"), note)
            self.assertEqual(verdict.evaluate(answer, status, note)["verdict"], "unavailable")
            self.assertTrue(lines and ", cut, " in lines[0], lines)
        self.assertTrue(issubclass(cut, Exception))

    def test_each_request_says_its_first_word_its_pieces_and_how_it_ended(self):
        approve = fx.answer("approve", "low", ["ok"])
        (status, _note, _answer), _b, entry, lines = self.asked(self.lab_cfg(), "lab-model", stream(finished(approve, usage=USAGE)))
        self.assertEqual((status, entry["end"], entry["pieces"]), ("ok", "completed", {"reasoning": 0, "answer": 2}))
        self.assertIn("first", entry)
        self.assertIn("700 thinking and 500 answer tokens", lines[0])
        self.assertEqual(verdict.checked_asked([{**entry, "seat": "gate"}]), [{**entry, "seat": "gate"}])

    def test_the_first_word_counts_from_when_the_request_went_out(self):
        """The gateway sends its reply's head only with the model's first word: counted from the reading's start it is 0."""
        timing = {"sent": 100.0}
        times = iter([131.0, 131.5, 132.0, 132.5, 133.0, 133.5, 134.0, 134.5, 135.0, 135.5, 136.0, 136.5, 137.0])
        list(review.responses.sse_events(io.BytesIO(stream(finished("x"))), 10 ** 6, clock=lambda: next(times), timing=timing))
        self.assertEqual(int(timing["first"]), 31)

    def test_out_of_time_says_whether_it_had_begun(self):
        timing = {}
        times = iter([0, 700, 701])
        with self.assertRaises(review.responses.NoAnswer):
            list(review.responses.sse_events(io.BytesIO(stream(finished("x"))), 600, clock=lambda: next(times), timing=timing))
        self.assertEqual(timing["late"], "writing")

        class Quiet(io.BytesIO):
            def read1(self, size=-1):
                raise TimeoutError("timed out")
        timing = {}
        with self.assertRaises(review.responses.NoAnswer):
            list(review.responses.sse_events(Quiet(), 600, timing=timing))
        self.assertEqual((timing["late"], "first" in timing), ("waiting", False))
        self.assertEqual(review.attempt_end("error", "the answer took too long", timing), "waiting")

    def test_the_ledger_line_says_it(self):
        entry = {**WhoWasAsked.ENTRY, "model": "lab-model", "status": "error", "tokens": {}, "end": "writing", "first": 14, "pieces": {"reasoning": 2300, "answer": 0}}
        self.assertEqual(verdict.asked_lines([entry]), [
            "Asked: gate, lab-model: 2026-12-22 16:38:06 to 16:39:50 UTC, 104 s, first word after 14 s, out of time while writing; 2300 pieces of thinking and 0 of answer streamed"])
        done = {**WhoWasAsked.ENTRY, "tokens": {"input": 81000, "output": 3000, "cached": 1000, "reasoning": 2000}, "end": "completed", "first": 3}
        self.assertIn("first word after 3 s; 81,000 tokens in (1,000 from the cache), 3,000 out (2,000 of them thinking)", verdict.asked_lines([done])[0])
        for wrong in ({**entry, "end": "approved"}, {**entry, "first": -1}, {**entry, "pieces": {"other": 1}}):
            self.assertEqual(verdict.checked_asked([wrong]), [], wrong)


class ThinkingBudget(unittest.TestCase):
    """`review.lab_thinking_budget`: the lab's own model asked through Chat Completions with `thinking_token_budget`
    (vLLM 0.32.0 takes it only there), the same instructions, text and answer shape; off by default."""

    def cfg(self, budget):
        text = fx.BUSINESS.replace("  model_families:\n", "  model_families:\n    lab-model: lab\n", 1)
        return config.parse(text.replace("review:\n", f"review:\n  lab_thinking_budget: {budget}\n", 1) if budget is not None else text)

    def chunks(self, *pieces, finish="stop", usage=True, done=True):
        lines = [{"choices": [{"index": 0, "delta": {"reasoning": "hmm "}, "finish_reason": None}]} for _ in range(3)]
        lines += [{"choices": [{"index": 0, "delta": {"content": p}, "finish_reason": None}]} for p in pieces]
        if finish:
            lines.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        if usage:
            lines.append({"choices": [], "usage": {"prompt_tokens": 9000, "completion_tokens": 900, "prompt_tokens_details": {"cached_tokens": 4000},
                                                   "completion_tokens_details": {"reasoning_tokens": 600}}})
        return ("".join(f"data: {json.dumps(line)}\n\n" for line in lines) + ("data: [DONE]\n\n" if done else "")).encode()

    def ask(self, cfg, model, reply):
        asked = []

        class Response(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake(request, timeout=None):
            asked.append((request.full_url, json.loads(request.data)))
            return Response(reply)
        review.ASKED.clear()
        review.LAST_TOKENS.clear()
        with mock.patch.object(review.urllib.request, "urlopen", fake), mock.patch("builtins.print"):
            out = review.ask_gate(cfg, "the prompt", "key-123456789", (model,))
        return out, asked

    def test_off_by_default_and_for_every_other_reviewer(self):
        self.assertEqual(self.cfg(None).review_lab_thinking_budget, 0)
        approve = fx.answer("approve", "low", ["ok"])
        _out, asked = self.ask(self.cfg(None), "lab-model", stream(finished(approve)))
        self.assertTrue(asked[0][0].endswith("/v1/responses"))
        _out, asked = self.ask(self.cfg(4000), "big-model", stream(finished(approve)))
        self.assertTrue(asked[0][0].endswith("/v1/responses"), "another family's reviewer is asked as before")
        self.assertNotIn("thinking_token_budget", asked[0][1])

    def test_with_a_budget_the_labs_model_is_asked_through_chat_completions(self):
        approve = fx.answer("approve", "low", ["ok"])
        (status, note, answer), asked = self.ask(self.cfg(4000), "lab-model", self.chunks(approve[:10], approve[10:]))
        self.assertEqual((status, answer), ("ok", approve), note)
        url, body = asked[0]
        self.assertTrue(url.endswith("/v1/chat/completions"))
        self.assertEqual((body["thinking_token_budget"], body["max_tokens"], body["stream"], body["stream_options"], body["disable_fallbacks"]),
                         (4000, review.GATE_LAB_MAX_OUTPUT_TOKENS, True, {"include_usage": True}, True))
        self.assertEqual(body["response_format"], {"type": "json_schema", "json_schema": {"name": "review_verdict", "schema": review.GATE_SCHEMA, "strict": True}})
        responses_body = review.gate_body(self.cfg(4000), "lab-model", "the prompt")
        self.assertEqual([m["content"] for m in body["messages"]],
                         [responses_body["instructions"], responses_body["input"][0]["content"][0]["text"]], "the same instructions and the same text")
        self.assertEqual(review.LAST_TOKENS, {"input": 9000, "output": 900, "cached": 4000, "reasoning": 600})
        self.assertEqual((review.ASKED[-1]["end"], review.ASKED[-1]["pieces"]), ("completed", {"reasoning": 3, "answer": 2}))

    def test_the_gateways_empty_chunks_after_the_finish_are_no_more_words(self):
        """2026-12-23, the bench's first two requests: the gateway closes the stream with an empty chunk after the finish."""
        approve = fx.answer("approve", "low", ["ok"])
        closing = b'data: {"choices": [{"index": 0, "delta": {}, "finish_reason": null}]}' + b"\n\n"
        reply = self.chunks(approve).replace(b"data: [DONE]", closing + b"data: [DONE]")
        (status, note, answer), _asked = self.ask(self.cfg(4000), "lab-model", reply)
        self.assertEqual((status, answer), ("ok", approve), note)

    def test_anything_not_finished_is_no_verdict(self):
        approve = fx.answer("approve", "low", ["ok"])
        for what, reply, end in (("cut at its limit", self.chunks(approve, finish="length"), "cut"),
                                 ("no finish", self.chunks(approve, finish=None), "failed"),
                                 ("an error in the stream", b'data: {"error": {"message": "x"}}\n\n', "failed"),
                                 ("more after the finish", self.chunks(approve) .replace(b"data: [DONE]", b'data: {"choices": [{"delta": {"content": "x"}}]}\n\ndata: [DONE]'), "failed"),
                                 ("finished, then closed without [DONE]", self.chunks(approve, done=False), "failed"),
                                 ("thinking only", self.chunks(finish="stop"), "completed")):
            with self.subTest(what):
                (status, note, answer), _asked = self.ask(self.cfg(4000), "lab-model", reply)
                self.assertEqual(review.ASKED[-1]["end"], end, note)
                self.assertEqual(verdict.evaluate(answer, status, note)["verdict"], "unavailable", what)
