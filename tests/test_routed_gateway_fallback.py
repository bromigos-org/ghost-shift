from __future__ import annotations

import dataclasses
import functools
import json
import os
import urllib.error
import urllib.request
from unittest import mock

import fake_github as fx
import schedule
import test_prompt_fit as fit_tests
import test_review_and_schedule as fixtures
from agentlib import localmodel, schedules


class RoutedGatewayFallback(fixtures.Base):
    module = schedule

    def test_context_routed_job_uses_copilot_after_chatgpt_rate_limit(self) -> None:
        self.env(IN_SCHEDULE="brief", IN_ACCOUNT="1", SCHEDULE_MODEL="local",
                 SCHEDULE_GATEWAY_KEY="gateway-test-key", TRIAL="", SCHEDULE_FALLBACK="")
        cfg = dataclasses.replace(
            fx.cfg(), schedule_model="local", schedule_local_model="hive",
            schedule_gateway_model="big-model", schedule_context_tokens=262_144,
            schedule_gateway_context_tokens=400_000, schedule_chars_per_token_tenths=25,
            schedule_pack_tokens=60_000, copilot_on=True,
            schedule_gateway_fallback_models=("copilot-claude-sonnet-5.5",),
        )
        self.put("schedule-area", "prompt.md", "Write the owner's brief.")
        data = os.path.join(self.tmp.name, "schedule-area", "data")
        os.makedirs(data, exist_ok=True)
        fit_tests.write(data, "_control.json", 300_000)
        standin = fit_tests.StandIn({"hive": 16_000, "copilot-claude-sonnet-5.5": 200_000})

        def gateway(request: urllib.request.Request, timeout: float = 0) -> fit_tests.Response:
            if json.loads(request.data or b"{}")["model"] == "big-model":
                raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, None)
            return standin(request, timeout)

        with mock.patch.object(schedule.config, "load", return_value=cfg), \
             mock.patch.object(schedule.schedules, "load_one", return_value=schedules.parse("brief", fit_tests.JOB)), \
             mock.patch.object(schedule.localmodel, "run", functools.partial(localmodel.run, opener=gateway)):
            schedule.run()
        with open(os.path.join(self.tmp.name, "schedule-result", "answer.md"), encoding="utf-8") as handle:
            answer = handle.read()
        self.assertIn("Digest by copilot-claude-sonnet-5.5", answer)
        self.assertIn("HTTP 429", answer)
