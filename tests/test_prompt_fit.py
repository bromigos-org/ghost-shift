"""What fits the model (docs/schedules.md, "What fits the model"): every
request is counted before it is sent, none longer than the model's context
goes out, a run that cannot fit the lab model goes to the gateway's, the
files are paged instead of pasted whole, runs that share a start minute are
spread, hand starts keep the order, and a cancelled run drops its call.

A stand-in model refuses over-long prompts exactly as LiteLLM does for the
lab's: HTTP 400, ContextWindowExceededError. No network."""

from __future__ import annotations

import dataclasses
import functools
import io
import json
import math
import os
import signal
import types
import unittest
import urllib.error
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T
from fake_github import NOW, FakeGitHub

from agentlib import localmodel, planner, schedules

import schedule  # scripts/schedule.py

# What LiteLLM answers for hive when the prompt is longer than its model's context (2026-11-30).
REFUSAL = ("litellm.ContextWindowExceededError: litellm.BadRequestError: ContextWindowExceededError: OpenAIException - This model's maximum "
           "context length is 262144 tokens. However, you requested {asked} tokens ({prompt} in the messages, 16000 in the completion). Please "
           "reduce the length of the messages or completion. Received Model Group=hive\nAvailable Model Group Fallbacks=None")


class StandIn:
    """A model behind the gateway: counts each request's tokens (characters
    over `chars_per_token`) and refuses one whose prompt and answer do not
    fit its context, with LiteLLM's own error; else answers. With
    `read_first`, it reads one listed file before answering."""

    def __init__(self, contexts: dict, chars_per_token: float = 2.9, read_first: str | None = None, pages=None, calls_tools: int = 0):
        self.contexts, self.cpt, self.read_first, self.pages, self.calls_tools = contexts, chars_per_token, read_first, pages or {}, calls_tools
        self.requests: list = []

    def __call__(self, request, timeout=0):
        url = request.full_url
        if not url.endswith("/v1/chat/completions"):
            if url in self.pages:
                return Response(self.pages[url].encode(), "text/html")
            raise urllib.error.URLError("no such page")
        body = json.loads(request.data)
        chars = sum(len(str(m.get("content") or "")) + len(json.dumps(m.get("tool_calls") or "")) for m in body["messages"]) + len(json.dumps(body.get("tools") or []))
        prompt = math.ceil(chars / self.cpt)
        self.requests.append((body["model"], prompt, [t["function"]["name"] for t in body.get("tools") or []]))
        context = self.contexts[body["model"]]
        if prompt + body["max_tokens"] > context:
            error = json.dumps({"error": {"message": REFUSAL.format(asked=prompt + body["max_tokens"], prompt=prompt), "type": None, "param": None,
                                          "code": "400"}}).encode()
            raise urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(error))
        tools = [t["function"]["name"] for t in body.get("tools") or []]
        done = sum(1 for m in body["messages"] if m.get("role") == "tool")
        if self.read_first and "read_file" in tools and done == 0:
            return Response(json.dumps(call(("read_file", {"name": self.read_first, "start": 0}))).encode())
        if "fetch_page" in tools and done < self.calls_tools and "Not read" not in str(body["messages"][-1].get("content")):
            return Response(json.dumps(call(("fetch_page", {"url": f"https://example.org/{done}"})) ).encode())
        return Response(json.dumps({"choices": [{"message": {"role": "assistant", "content": f"# Digest by {body['model']}\n\nAll quiet."},
                                                 "finish_reason": "stop"}]}).encode())


class Response(io.BytesIO):
    def __init__(self, body: bytes, content_type: str = "application/json"):
        super().__init__(body)
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def call(*calls):
    return {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}} for n, (name, args) in enumerate(calls)]},
        "finish_reason": "tool_calls"}]}


def write(folder, name, chars):
    with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"items": ["x" * 90] * (chars // 100)}))


class Client(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = self.tmp.name
        # What a real run reads: the control repository's 300k, three repositories, small files.
        write(self.data, "_control.json", 300_000)
        for name, size in (("lab.json", 110_000), ("brodec.json", 80_000), ("app.json", 20_000), ("index.md", 3_000)):
            write(self.data, name, size)

    def run_on(self, model, standin, fit, web=False):
        return localmodel.run("Write the digest.", self.data, gateway_url="http://gw", key="k", model=model, system_prompt="You write digests.",
                              web=web, search_url="http://search", max_turns=12, timeout=600, opener=standin, fit=fit)

    def test_before_the_whole_folder_went_in_and_was_refused(self):
        # As before this change: the whole folder into a 262,144-token model whose tokenizer counts 1.6 characters a token.
        standin = StandIn({"hive": 262_144}, chars_per_token=1.6)
        result = self.run_on("hive", standin, None)
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("too_long"), "the refusal is recognised for what it is")
        self.assertGreater(standin.requests[0][1], 262_144 - 16_000)

    def test_the_files_are_paged_and_every_request_fits(self):
        standin = StandIn({"hive": 262_144}, read_first="_control.json")
        fit = localmodel.Fit(262_144, 25, 60_000)
        result = self.run_on("hive", standin, fit)
        self.assertTrue(result["ok"], result)
        first = standin.requests[0]
        self.assertLess(first[1], 60_000 * 25 / 29 + 2_000, "the first request carries about pack_tokens of files, not the whole folder")
        self.assertIn("read_file", first[2])
        self.assertTrue(all(prompt + 16_000 <= 262_144 for _m, prompt, _t in standin.requests))

    def test_a_first_request_that_cannot_fit_is_never_sent(self):
        standin = StandIn({"hive": 8_192})
        result = self.run_on("hive", standin, localmodel.Fit(8_192, 25, 60_000))
        self.assertTrue(result.get("too_long") or result["ok"], result)
        self.assertTrue(all(prompt + 16_000 <= 8_192 for _m, prompt, _t in standin.requests) or not standin.requests)

    def test_pages_never_push_a_conversation_past_the_context(self):
        pages = {f"https://example.org/{n}": "<p>" + ("word " * 4_000) + "</p>" for n in range(24)}
        standin = StandIn({"hive": 70_000}, pages=pages, calls_tools=10)
        result = self.run_on("hive", standin, localmodel.Fit(70_000, 25, 30_000), web=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(all(prompt + 16_000 <= 70_000 for _m, prompt, _t in standin.requests), standin.requests)
        # Once full, the tools stay offered (a request without them makes the
        # lab's model write a call the server parses away: an empty answer),
        # and its calls are answered "not read": it writes from what it has.
        self.assertIn("fetch_page", standin.requests[-1][2])
        self.assertIn("All quiet", result["text"])

    def test_read_file_reads_only_listed_files(self):
        _block, paged = localmodel.pack(self.data, 10_000)
        self.assertIn("_control.json", paged)
        self.assertIn("characters 0 to 20000", localmodel.read_slice(paged, "_control.json", 0))
        self.assertIn("No such file", localmodel.read_slice(paged, "../../etc/passwd", 0))

    def test_before_and_after_sizes(self):
        before, _cut = localmodel.files_block(self.data)
        after, _paged = localmodel.pack(self.data, localmodel.Fit(262_144, 25, 60_000).pack_chars)
        self.assertGreater(len(before), 400_000)
        self.assertLess(len(after), 160_000)


JOB = "---\nname: Brief\nwhen: daily 11:30\ntools: [github-read]\nmodel: local\n---\nReport on the repositories in scope, bluntly, with every claim sourced.\n"


class TheRun(T.Base):
    """scripts/schedule.py's lab path decides before it sends."""
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="brief", IN_ACCOUNT="1", SCHEDULE_MODEL="local", SCHEDULE_GATEWAY_KEY="gateway-key-value-123", TRIAL="", SCHEDULE_FALLBACK="")
        self.cfg = dataclasses.replace(fx.cfg(), schedule_model="local", schedule_local_model="hive", schedule_gateway_model="big-model",
                                       schedule_context_tokens=262_144, schedule_gateway_context_tokens=400_000, schedule_chars_per_token_tenths=25,
                                       schedule_pack_tokens=60_000)
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, JOB)),
                        mock.patch.object(schedule.config, "load", lambda path=None: self.cfg)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.put("schedule-area", "prompt.md", "Write the owner's brief.")
        self.data = os.path.join(self.tmp.name, "schedule-area", "data")
        os.makedirs(self.data, exist_ok=True)
        write(self.data, "_control.json", 300_000)

    def go(self, standin):
        real = localmodel.run
        with mock.patch.object(schedule.localmodel, "run", functools.partial(real, opener=standin)):
            schedule.run()
        with open(os.path.join(self.tmp.name, "schedule-result", "answer.md"), encoding="utf-8") as handle:
            return handle.read()

    def test_it_fits_so_it_runs_on_the_lab_model(self):
        standin = StandIn({"hive": 262_144, "big-model": 400_000})
        answer = self.go(standin)
        self.assertEqual({m for m, _p, _t in standin.requests}, {"hive"})
        self.assertIn("Digest by hive", answer)

    def test_it_cannot_fit_so_it_goes_to_the_gateway_and_says_so(self):
        self.cfg = dataclasses.replace(self.cfg, schedule_context_tokens=18_000)
        standin = StandIn({"hive": 18_000, "big-model": 400_000})
        answer = self.go(standin)
        self.assertEqual({m for m, _p, _t in standin.requests}, {"big-model"}, "never sent to the lab model to be refused")
        self.assertTrue(answer.startswith("*Written by big-model through the gateway, not the lab's model (hive): its input is longer"), answer[:200])

    def test_a_refusal_for_length_goes_to_the_gateway_once(self):
        # Its tokenizer counts more than ours: the lab model refuses after all.
        for n in range(5):
            write(self.data, f"repo{n}.json", 25_000)
        standin = StandIn({"hive": 60_000, "big-model": 400_000}, chars_per_token=1.0)
        answer = self.go(standin)
        self.assertEqual([m for m, _p, _t in standin.requests][:1], ["hive"])
        self.assertIn("big-model", {m for m, _p, _t in standin.requests})
        self.assertIn("the lab model refused its input as longer than its context", answer)


LAB_ONLY_JOB = JOB.replace("model: local\n", "model: local\nlab_only: true\n")


class LabOnly(TheRun):
    """`lab_only: true` (docs/schedules.md, "Lab only"): the lab's model or nothing."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, LAB_ONLY_JOB))
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_json(self):
        with open(os.path.join(self.tmp.name, "schedule-result", "run.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def test_it_fits_so_it_runs_on_the_lab_model(self):
        standin = StandIn({"hive": 262_144, "big-model": 400_000})
        self.assertIn("Digest by hive", self.go(standin))
        self.assertEqual({m for m, _p, _t in standin.requests}, {"hive"})

    def test_it_cannot_fit_so_it_fails_saying_why_and_sends_nothing(self):
        self.cfg = dataclasses.replace(self.cfg, schedule_context_tokens=18_000)
        standin = StandIn({"hive": 18_000, "big-model": 400_000})
        self.go(standin)
        self.assertEqual(standin.requests, [], "never sent to the lab model to be refused, nor to the gateway's")
        run = self.run_json()
        self.assertFalse(run["ok"])
        self.assertIn("lab-only job: its input is about", run["error"])
        self.assertIn("never goes to the gateway's model", run["error"])

    def test_a_refusal_for_length_stops_there(self):
        for n in range(5):
            write(self.data, f"repo{n}.json", 25_000)
        standin = StandIn({"hive": 60_000, "big-model": 400_000}, chars_per_token=1.0)
        self.go(standin)
        self.assertEqual({m for m, _p, _t in standin.requests}, {"hive"}, "the gateway's model is never asked")
        self.assertIn("longer than its context", self.run_json()["error"])

    def test_a_refusal_for_length_goes_to_the_gateway_once(self):
        self.skipTest("a lab-only job never goes to the gateway (test_a_refusal_for_length_stops_there)")

    def test_it_cannot_fit_so_it_goes_to_the_gateway_and_says_so(self):
        self.skipTest("a lab-only job never goes to the gateway (test_it_cannot_fit_so_it_fails_saying_why_and_sends_nothing)")


class LabOnlyFile(unittest.TestCase):
    def test_only_with_the_lab_model_and_no_pictures(self):
        self.assertTrue(schedules.parse("w", LAB_ONLY_JOB).lab_only)
        self.assertFalse(schedules.parse("w", JOB).lab_only)
        for text in (LAB_ONLY_JOB.replace("model: local", "model: gateway"), LAB_ONLY_JOB.replace("lab_only: true", "lab_only: yes"),
                     LAB_ONLY_JOB.replace("lab_only: true", "lab_only: true\nrenders: [app:home-*]")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("w", text)



class Stagger(unittest.TestCase):
    def test_runs_that_share_a_minute_spread_over_ticks(self):
        gh = FakeGitHub()
        gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        jobs = [schedules.parse(n, "---\nname: N\nwhen: daily 11:30\ntools: [github-read]\nmodel: frontier\n---\n"
                                   "Report on the repositories in scope, bluntly, with every claim sourced.\n") for n in ("a", "b", "c")]
        p = planner.build_plan(dataclasses.replace(fx.cfg(), schedule_gateway_model="big-model"), gh, NOW, 2, jobs)
        started = [a["id"] for a in p["actions"] if a["type"] == "schedule"]
        self.assertEqual(len(started), 2, "at most two new runs a tick")
        self.assertIn("a tick", [s["why"] for s in p["schedules"] if s["id"] not in started][0])


class HandStarts(T.Base):
    """A run started by hand, or a trial, keeps the order of our own load itself."""
    module = schedule

    def test_it_waits_when_the_lab_is_busy_with_ours(self):
        self.env(IN_SCHEDULE="brief", TRIAL="local,gateway,frontier")
        # The engine's own numbers (3 at once), whatever this business's policy.yml has.
        patcher = mock.patch.object(schedule.policies, "load", lambda: types.SimpleNamespace(schedule_order=schedule.policies.SCHEDULE_ORDER_DEFAULTS))
        patcher.start()
        self.addCleanup(patcher.stop)
        busy = [dict(fx.run("schedule ci-doctor (trial)", status="in_progress"), id=11), dict(fx.run("schedule docs-keeper", status="in_progress"), id=12),
                dict(fx.run("schedule ui-review", status="queued"), id=13)]

        class Runs:
            def workflow_runs(self, owner, repo, workflow=None, created=None):
                return busy
        held = schedule.load_held(fx.cfg(), Runs(), schedules.parse("brief", JOB), "local")
        self.assertIn("hold lane pods (at most 3 at once)", held)
        busy[:] = busy[:2]
        held = schedule.load_held(fx.cfg(), Runs(), schedules.parse("brief", JOB), "local")
        self.assertIsNone(held, "two in progress, one of them on the lab's model: room for one more")


class FirstLine(unittest.TestCase):
    """Which model wrote it, and why, stays the digest's first line and is
    never taken for a claim (digest #322 of 2026-12-01 had it marked
    "Unverified" under the citation summary)."""

    NOTE = "*Written by gpt-6.2-sol through the gateway, not Claude: one more run on either Claude account would have pushed coding into a bench.*"

    def test_the_line_is_split_off_and_put_back_first(self):
        note, rest = schedule.model_note_split(self.NOTE + "\n\nThe app's CI is red since #12.\n")
        self.assertEqual(note, self.NOTE + "\n\n")
        self.assertEqual(rest, "The app's CI is red since #12.\n")
        old = "**Sources:** 1 of 22 claim lines.\n\nUnverified: " + self.NOTE + "\n\nThe rest.\n"
        note, rest = schedule.model_note_split(old)
        self.assertEqual((note + rest).splitlines()[0], self.NOTE)
        self.assertNotIn("Unverified: *Written", note + rest)
        self.assertEqual(schedule.model_note_split("No note here.\n"), ("", "No note here.\n"))

    def test_the_citation_check_never_sees_it(self):
        from agentlib import citations
        checked = []
        real = citations.check

        def check(digest, sources):
            checked.append(digest)
            return real(digest, sources)
        with mock.patch.object(schedule.citations, "check", check), mock.patch.object(schedule.handoff, "unpack_verified", lambda *a: False):
            digest, _notes = schedule.cite(fx.cfg(), self.NOTE + "\n\nThe app's CI is red since 2026-11-30.\n", [])
        self.assertNotIn("Written by", checked[0])
        self.assertTrue(digest.startswith(self.NOTE + "\n\n"), digest[:200])


class Cancel(unittest.TestCase):
    def test_a_cancelled_run_stops_and_says_so(self):
        with self.assertRaises(SystemExit) as stopped, mock.patch("builtins.print") as said:
            schedule.cancelled(signal.SIGTERM, None)
        self.assertEqual(stopped.exception.code, 143)
        self.assertIn("nothing more is sent", said.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
