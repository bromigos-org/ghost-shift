"""A `lab_only` job calls no model but the lab's, on the normal path and on a
model trial's, and a first request too long for the lab's model fails with
the reason on the failed digest's first line (docs/schedules.md, "Lab only";
ticket 1763, re-filed from ticket 1140).

The stand-in model is test_prompt_fit's: it counts each request and refuses
one longer than its context with LiteLLM's own 400 (recorded for hive on
2026-11-30, test_prompt_fit.REFUSAL). No network.

    python3 -m unittest discover -s tests -p test_lab_only_enforced.py
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import io
import json
import os
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T
from test_prompt_fit import JOB, StandIn, write

from agentlib import localmodel, runtime, schedules

import schedule  # scripts/schedule.py

LAB_ONLY_JOB = JOB.replace("model: local\n", "model: local\nlab_only: true\n")


class LabOnlyRun(T.Base):
    """The model job's own runner, with the lab-only job loaded (as test_prompt_fit's TheRun sets it up)."""
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="brief", IN_ACCOUNT="1", SCHEDULE_MODEL="local", SCHEDULE_GATEWAY_KEY="gateway-key-value-123", TRIAL="", SCHEDULE_FALLBACK="")
        self.cfg = dataclasses.replace(fx.cfg(), schedule_model="local", schedule_local_model="hive", schedule_gateway_model="big-model",
                                       schedule_context_tokens=262_144, schedule_gateway_context_tokens=400_000, schedule_chars_per_token_tenths=25,
                                       schedule_pack_tokens=60_000)
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, LAB_ONLY_JOB)),
                        mock.patch.object(schedule.config, "load", lambda path=None: self.cfg)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.put("schedule-area", "prompt.md", "Write the owner's brief.")
        self.data = os.path.join(self.tmp.name, "schedule-area", "data")
        os.makedirs(self.data, exist_ok=True)
        write(self.data, "_control.json", 300_000)

    def more(self, **values):
        """More of the step's environment, on top of what setUp gave it."""
        patcher = mock.patch.dict(os.environ, values)
        patcher.start()
        self.addCleanup(patcher.stop)

    def go(self, standin):
        real = localmodel.run
        with mock.patch.object(schedule.localmodel, "run", functools.partial(real, opener=standin)):
            schedule.run()
        with open(os.path.join(self.tmp.name, "schedule-result", "answer.md"), encoding="utf-8") as handle:
            return handle.read()

    def run_json(self):
        with open(os.path.join(self.tmp.name, "schedule-result", "run.json"), encoding="utf-8") as handle:
            return json.load(handle)


class Normal(LabOnlyRun):
    def test_only_the_lab_model_is_asked(self):
        standin = StandIn({"hive": 262_144, "big-model": 400_000})
        self.assertIn("Digest by hive", self.go(standin))
        self.assertEqual({m for m, _p, _t in standin.requests}, {"hive"})

    def test_handed_the_gateway_model_it_asks_nothing(self):
        # The prepare job's output says `gateway`: the lab-only job asks neither the gateway's model nor its fallbacks.
        self.more(SCHEDULE_MODEL="gateway")
        standin = StandIn({"hive": 262_144, "big-model": 400_000})
        self.go(standin)
        self.assertEqual(standin.requests, [])
        run = self.run_json()
        self.assertFalse(run["ok"])
        self.assertIn("lab-only job: it was handed the model `gateway`", run["error"])

    def test_handed_claude_it_asks_nothing(self):
        self.more(SCHEDULE_MODEL="frontier", CLAUDE_CODE_OAUTH_TOKEN="claude-token-value-456")
        standin = StandIn({"hive": 262_144, "big-model": 400_000})
        with mock.patch.object(schedule.claude_cli, "run_print", side_effect=AssertionError("Claude was asked")), \
             mock.patch.object(schedule.claude_cli, "ensure_cli", side_effect=AssertionError("Claude was installed")):
            self.go(standin)
        self.assertEqual(standin.requests, [])
        self.assertIn("handed the model `frontier`", self.run_json()["error"])


class Trial(LabOnlyRun):
    """A model trial would send the input to the gateway's model and Claude, and have the gateway's model judge: refused."""

    def test_the_model_job_refuses_a_trial_before_any_model(self):
        self.more(TRIAL="local,gateway,frontier", CLAUDE_CODE_OAUTH_TOKEN="claude-token-value-456")
        standin = StandIn({"hive": 262_144, "big-model": 400_000})
        out = io.StringIO()
        with mock.patch.object(schedule.claude_cli, "run_print", side_effect=AssertionError("Claude was asked")), \
             mock.patch.object(schedule.claude_cli, "ensure_cli", side_effect=AssertionError("Claude was installed")), \
             contextlib.redirect_stdout(out), self.assertRaises(runtime.Stop):
            self.go(standin)
        self.assertEqual(standin.requests, [], "no model is asked, the lab's included: a trial of one model is no trial")
        self.assertIn("is never trialled", out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "schedule-trial", "trial.json")))

    def test_even_a_trial_of_the_lab_model_alone(self):
        # Its judges would still be the gateway's model and the lab's.
        self.more(TRIAL="local")
        standin = StandIn({"hive": 262_144, "big-model": 400_000})
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(runtime.Stop):
            self.go(standin)
        self.assertEqual(standin.requests, [])

    def prepare(self):
        """The prepare job, with the real actor check (runtime.require_actor):
        only an account in business.yml `allowed_actors` (fx.cfg() lists
        `alice`) or github-actions[bot] may start it by hand."""
        out = io.StringIO()
        with mock.patch.object(schedule.runtime, "github_from_env", lambda name: fx.FakeGitHub()), \
             mock.patch.object(schedule.runtime, "set_output", side_effect=AssertionError("an output was set")), \
             contextlib.redirect_stdout(out), self.assertRaises(runtime.Stop):
            schedule.prepare()
        return out.getvalue()

    def test_the_prepare_job_refuses_it_before_any_ticket(self):
        # A trial is started by hand: by a person `allowed_actors` lists.
        self.assertIn("alice", self.cfg.allowed_actors)
        self.more(TRIAL="local,gateway,frontier", GITHUB_ACTOR="alice", GITHUB_TRIGGERING_ACTOR="alice")
        self.assertIn("Not started: a `lab_only` job is never trialled", self.prepare())

    def test_the_prepare_job_still_refuses_an_unlisted_actor_first(self):
        # The actor check is the real one: an account `allowed_actors` does not list is refused by it, as before.
        self.more(TRIAL="local,gateway,frontier", GITHUB_ACTOR="mallory", GITHUB_TRIGGERING_ACTOR="mallory")
        out = self.prepare()
        self.assertIn("mallory may not start this workflow", out)
        self.assertNotIn("never trialled", out)

    def test_a_job_that_is_not_lab_only_is_still_trialled(self):
        # The refusal is the lab-only job's alone: the plain job's trial asks each model it names.
        self.more(TRIAL="local")
        with mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, JOB)):
            standin = StandIn({"hive": 262_144, "big-model": 400_000})
            with contextlib.redirect_stdout(io.StringIO()):
                real = schedule.localmodel.run
                with mock.patch.object(schedule.localmodel, "run", functools.partial(real, opener=standin)):
                    self.assertEqual(schedule.run(), 0)
        self.assertIn("hive", {m for m, _p, _t in standin.requests})


class FirstLine(LabOnlyRun):
    """Too long for the lab's model: nothing is sent, the run fails, and the digest's first line says why."""

    def file(self, result):
        self.put("schedule-file", "tickets.json", {"digest": "", "tickets": [], "notes": [], "result": result})
        with mock.patch.dict(os.environ, {"TODAY": "2026-12-01", "GITHUB_RUN_ID": "78"}), contextlib.redirect_stdout(io.StringIO()):
            code = schedule.file()
        ((_, _, title, body, _labels, _a),) = [c for c in self.control.did("create_issue") if "(failed)" in str(c)]
        return code, title, body

    def test_an_oversized_first_request_fails_with_the_reason_on_the_first_line(self):
        self.cfg = dataclasses.replace(self.cfg, schedule_context_tokens=18_000)
        standin = StandIn({"hive": 18_000, "big-model": 400_000})
        self.go(standin)
        self.assertEqual(standin.requests, [], "never sent to the lab model to be refused, nor to the gateway's")
        run = self.run_json()
        self.assertFalse(run["ok"])
        code, title, body = self.file(run)
        self.assertEqual(code, 1)
        self.assertTrue(title.endswith("(failed)"), title)
        first = body.splitlines()[0]
        self.assertTrue(first.startswith("**The scheduled job did not produce a digest.** lab-only job: its input is about "), first)
        self.assertIn("for the lab's model (hive)", first)
        self.assertIn("never goes to the gateway's model, so nothing more was sent", first)

    def test_a_refusal_for_length_says_so_on_the_first_line_too(self):
        for n in range(5):
            write(self.data, f"repo{n}.json", 25_000)
        standin = StandIn({"hive": 60_000, "big-model": 400_000}, chars_per_token=1.0)
        self.go(standin)
        self.assertEqual({m for m, _p, _t in standin.requests}, {"hive"}, "the gateway's model is never asked")
        _code, _title, body = self.file(self.run_json())
        self.assertIn("lab-only job: its input is longer than its context", body.splitlines()[0])


if __name__ == "__main__":
    import unittest

    unittest.main()
