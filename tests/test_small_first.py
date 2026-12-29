"""Small model first (docs/schedules.md, "Small model first"): a
mechanical job with `small_model` asks the lab's small model first; a
timeout, a refusal or an empty answer asks the lab's own model once in the
time left; an empty answer from it goes to the gateway's model. The digest's
first line names the model that wrote it. No network."""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import unittest
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T
from test_prompt_fit import JOB, Response, write

from agentlib import localmodel, schedules

import schedule  # scripts/schedule.py

SMALL_JOB = JOB.replace("model: local\n", "model: local\nsmall_model: qwen3.5-9b\n")


def ok(text):
    return {"ok": True, "text": text, "turns": 1, "error": ""}


def empty():
    return {"ok": False, "text": "", "turns": 2, "error": "the model gave no answer (turn 2, finish_reason stop)", "gateway_status": "empty_answer"}


def timed_out():
    return {"ok": False, "text": "", "turns": 1, "error": "the model gateway did not answer within 600 s", "gateway_status": "timeout"}


class Asker:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __call__(self, model, timeout):
        self.asked.append((model, timeout))
        return self.answers[model]()


class Cascade(unittest.TestCase):
    def go(self, answers, gateway="gpt"):
        asker = Asker(answers)
        return localmodel.cascade(asker, "small", "large", gateway, 1_800), asker

    def test_the_small_model_answers_first_in_half_the_time(self):
        result, asker = self.go({"small": lambda: ok("# Digest")})
        self.assertEqual(asker.asked, [("small", 900)])
        self.assertTrue(result["ok"])
        self.assertEqual(result["model"], "small")
        self.assertTrue(result["text"].startswith("*Written by the lab's small model (small)"), result["text"])

    def test_a_timeout_refusal_or_empty_answer_asks_the_large_model_once(self):
        for failing in (timed_out, empty, lambda: ok("I'm sorry, but I can't help with that.")):
            result, asker = self.go({"small": failing, "large": lambda: ok("# Digest")})
            self.assertEqual([m for m, _t in asker.asked], ["small", "large"])
            self.assertTrue(result["ok"])
            self.assertEqual(result["model"], "large")
            self.assertTrue(result["text"].startswith("*Written by the lab's model (large): small: "), result["text"])

    def test_an_empty_answer_from_the_large_model_goes_to_the_gateway(self):
        result, asker = self.go({"small": empty, "large": empty, "gpt": lambda: ok("# Digest")})
        self.assertEqual([m for m, _t in asker.asked], ["small", "large", "gpt"])
        self.assertEqual(result["model"], "gpt")
        self.assertTrue(result["text"].startswith("*Written by gpt through the gateway, not the lab's models: small: "), result["text"])
        self.assertIn("large: the model gave no answer", result["text"].splitlines()[0])

    def test_a_lab_only_job_stops_at_the_lab_model(self):
        result, asker = self.go({"small": empty, "large": empty}, gateway="")
        self.assertEqual([m for m, _t in asker.asked], ["small", "large"])
        self.assertFalse(result["ok"])
        self.assertIn("small: the model gave no answer", result["error"])

    def test_a_large_model_that_timed_out_is_not_sent_on(self):
        result, asker = self.go({"small": empty, "large": timed_out, "gpt": lambda: ok("# Digest")})
        self.assertEqual([m for m, _t in asker.asked], ["small", "large"], "only an empty or declining answer goes to the gateway")
        self.assertFalse(result["ok"])


class StandIn:
    """The gateway: an empty answer from the models in `empty`, a digest from the rest."""

    def __init__(self, empty_from=()):
        self.empty_from, self.asked = set(empty_from), []

    def __call__(self, request, timeout=0):
        body = json.loads(request.data)
        self.asked.append((body["model"], bool(body.get("disable_fallbacks"))))
        content = "" if body["model"] in self.empty_from else f"# Digest by {body['model']}\n\nAll quiet."
        return Response(json.dumps({"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]}).encode())


class TheRun(T.Base):
    """scripts/schedule.py's lab path, with `small_model` on the job."""
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="brief", IN_ACCOUNT="1", SCHEDULE_MODEL="local", SCHEDULE_GATEWAY_KEY="gateway-key-value-123", TRIAL="", SCHEDULE_FALLBACK="")
        self.cfg = dataclasses.replace(fx.cfg(), schedule_model="local", schedule_local_model="hive", schedule_gateway_model="big-model",
                                       schedule_context_tokens=262_144, schedule_gateway_context_tokens=400_000, schedule_chars_per_token_tenths=25,
                                       schedule_pack_tokens=60_000)
        self.job = SMALL_JOB
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, self.job)),
                        mock.patch.object(schedule.config, "load", lambda path=None: self.cfg)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.put("schedule-area", "prompt.md", "Write the owner's brief.")
        data = os.path.join(self.tmp.name, "schedule-area", "data")
        os.makedirs(data, exist_ok=True)
        write(data, "_control.json", 3_000)

    def go(self, standin):
        with mock.patch.object(schedule.localmodel, "run", functools.partial(localmodel.run, opener=standin)):
            schedule.run()
        with open(os.path.join(self.tmp.name, "schedule-result", "answer.md"), encoding="utf-8") as handle:
            return handle.read()

    def test_the_small_model_writes_it_asked_exactly(self):
        standin = StandIn()
        answer = self.go(standin)
        self.assertEqual(standin.asked, [("qwen3.5-9b", True)], "no gateway fallback answers under the small model's name")
        self.assertTrue(answer.startswith("*Written by the lab's small model (qwen3.5-9b)"), answer[:200])

    def test_empty_twice_goes_to_the_gateway_model(self):
        standin = StandIn(empty_from=("qwen3.5-9b", "hive"))
        answer = self.go(standin)
        # Each lab model is re-asked once for its empty answer (localmodel.REASK_EMPTY), then the next is asked.
        self.assertEqual([m for m, _f in standin.asked], ["qwen3.5-9b", "qwen3.5-9b", "hive", "hive", "big-model"])
        self.assertTrue(answer.startswith("*Written by big-model through the gateway, not the lab's models: qwen3.5-9b: "), answer[:300])

    def test_a_lab_only_job_never_reaches_the_gateway(self):
        self.job = SMALL_JOB.replace("model: local\n", "model: local\nlab_only: true\n")
        standin = StandIn(empty_from=("qwen3.5-9b", "hive"))
        self.go(standin)
        self.assertNotIn("big-model", {m for m, _f in standin.asked})


class TheFile(unittest.TestCase):
    def test_small_model_only_with_the_lab_model(self):
        self.assertEqual(schedules.parse("w", SMALL_JOB).small_model, "qwen3.5-9b")
        self.assertEqual(schedules.parse("w", JOB).small_model, "")
        for text in (SMALL_JOB.replace("model: local", "model: gateway"), SMALL_JOB.replace("qwen3.5-9b", "Not A Model!")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("w", text)


if __name__ == "__main__":
    unittest.main()
