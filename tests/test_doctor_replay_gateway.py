"""Offline contract for the shift-doctor pair's gateway boundary."""

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import fake_github  # noqa: F401 (adds scripts/ to the import path)


URL = "https://gateway.invalid"


class GatewayReplay(unittest.TestCase):
    def run_pair(self, opener, authorization):
        import doctor_replay

        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory) / "case.json"
            case.write_text(json.dumps({
                "prefix": "Report the retry delay.",
                "correction": "Use seconds.",
            }), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, authorization, clear=True):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = doctor_replay.main([str(case), "--gateway", URL, "--model", "local"], opener=opener)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_missing_authorization(self):
        def no_request(*args, **kwargs):
            self.fail("missing authorization reached the gateway")

        code, stdout, stderr = self.run_pair(no_request, {})
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn("REVIEW_GATEWAY_KEY is required", stderr)

    def test_records_usage_for_each_arm(self):
        # Request contract: scripts/agentlib/localmodel.py:_post and _run.
        # OpenAI-compatible completions and bearer auth: company-rules.yml CR-85.
        # Synthetic responses use the chat completion usage fields that
        # scripts/agentlib/comparison.py:_TOKEN_KEYS recognizes.
        expected = [
            [{"role": "user", "content": "Report the retry delay."}],
            [{"role": "user", "content": "Report the retry delay.\n\nUse seconds."}],
        ]
        counts = [(217, 19), (391, 6)]
        requests = []

        def gateway(request, *, timeout):
            def refuse(status):
                raise HTTPError(request.full_url, status, "fixture refusal", {}, None)

            if request.full_url != URL + "/v1/chat/completions":
                refuse(404)
            if request.get_method() != "POST":
                refuse(405)
            if request.get_header("Authorization") != "Bearer fixture":
                refuse(401)
            body = json.loads(request.data)
            index = len(requests)
            if request.get_header("Content-type") != "application/json" or index >= len(expected):
                refuse(400)
            if body != {"model": "local", "temperature": 0, "messages": expected[index]}:
                refuse(400)
            requests.append(body)
            prompt, completion = counts[index]
            return io.BytesIO(json.dumps({
                "id": "fixture",
                "object": "chat.completion",
                "created": 0,
                "model": "local",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Synthetic answer."},
                             "finish_reason": "stop", "logprobs": None}],
                "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
            }).encode())

        code, stdout, stderr = self.run_pair(gateway, {"REVIEW_GATEWAY_KEY": "fixture"})
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout), {
            "without": {"usage": {"prompt_tokens": 217, "completion_tokens": 19, "total_tokens": 236}},
            "with": {"usage": {"prompt_tokens": 391, "completion_tokens": 6, "total_tokens": 397}},
        })
