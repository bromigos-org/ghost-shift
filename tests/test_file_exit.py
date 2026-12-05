"""A run's last job never exits non-zero without saying why on its last
line, and the admin numbers are never lost to the broker client's small
default answer size (the other company's funnel-doctor, 2026-12-01: "Digest filed as
#66" and then exit 1 with nothing said; and "the broker answered 200 to
/v1/admin/read: no admin numbers" for an answer over 32 KB).

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import os
import unittest
from unittest import mock

import test_review_and_schedule as T

from agentlib import brokerclient, schedules

import doctor  # scripts/doctor.py
import schedule  # scripts/schedule.py
from test_schedule_cadence import local_cfg

JOB = "---\nname: Funnel doctor\nwhen: daily 07:05\ntools: [github-read]\n---\nWhat moved in the funnel and why, bluntly, every claim sourced.\n"


class FileJob(T.Base):
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="funnel-doctor", IN_ACCOUNT="1")
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, JOB)),
                        mock.patch.object(schedule.config, "load", lambda path=None: local_cfg())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def file(self, result):
        self.put("schedule-file", "tickets.json", {"digest": "" if not result.get("ok") else "# Funnel\n\nAll steady.\n", "tickets": [], "notes": [],
                                                   "result": result})
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TODAY": "2026-12-01", "GITHUB_RUN_ID": "78"}), contextlib.redirect_stdout(out):
            code = schedule.file()
        return code, [line for line in out.getvalue().splitlines() if line.strip()]

    def test_a_failed_model_says_so_on_the_last_line(self):
        from agentlib import quiet
        code, lines = self.file({"ok": False, "error": "the model gateway answered 401", "model": "hive", "route": "lab", "gateway_status": "http_401"})
        ((_, _, _title, body, _labels, _a),) = self.control.did("create_issue")
        self.assertIn("The model was hive (the lab's model).", body)
        self.assertEqual(quiet.failed_words(quiet.read_failed(body)), "failed: hive (the lab's model) refused the key (HTTP 401)")
        self.assertEqual(code, 1)
        self.assertTrue(lines[-1].startswith("::error::The run's model did not answer (the model gateway answered 401)"), lines[-1])
        self.assertIn("filed as failed", lines[-1])

    def test_a_run_that_answered_exits_zero(self):
        code, lines = self.file({"ok": True, "model": "hive"})
        self.assertEqual(code, 0)
        self.assertTrue(lines[-1].startswith("Digest filed as #"), lines[-1])


class WhichModelAndWhy(unittest.TestCase):
    """When the model does not answer, the digest and the card say which
    model, which route and what the gateway said."""

    def test_the_gateway_says_why_in_fixed_words(self):
        import urllib.error
        from email.message import Message

        from agentlib import localmodel, quiet

        def call(status=None, error=None, retry=None):
            def opener(request, timeout=None):
                if error is not None:
                    raise error
                headers = Message()
                if retry:
                    headers["Retry-After"] = retry
                raise urllib.error.HTTPError("http://gateway/v1/chat/completions", status, "no", headers, io.BytesIO(b"{}"))
            return localmodel.run("Say what moved.", self.tmp, gateway_url="http://gateway", key="k" * 20, model="hive", system_prompt="s",
                                  web=False, search_url="", max_turns=2, timeout=600, opener=opener)
        self.assertEqual(call(401)["gateway_status"], "http_401")
        limited = call(429, retry="120")
        self.assertEqual(limited["gateway_status"], "http_429")
        self.assertRegex(limited["retry_at"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
        self.assertIn("over its limit until", limited["error"])
        self.assertEqual(call(error=TimeoutError())["gateway_status"], "timeout")
        self.assertEqual(call(error=urllib.error.URLError(ConnectionRefusedError()))["gateway_status"], "unreachable")
        self.assertIn("ConnectionRefusedError", call(error=urllib.error.URLError(ConnectionRefusedError()))["error"])
        mark = quiet.read_failed(quiet.failed_marker("funnel-doctor", "hive", "lab", "http_429", limited["retry_at"]))
        self.assertEqual(quiet.failed_words(mark)[:56], "failed: hive (the lab's model) is over its limit (HTTP 4")
        self.assertIn(" UTC", quiet.failed_words(mark))

    def test_an_empty_answer_and_anything_unexpected_have_a_code_too(self):
        import json as _json

        from agentlib import localmodel

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def empty(request, timeout=None):
            return Answer(_json.dumps({"choices": [{"message": {"content": "", "reasoning_content": "thinking..."}, "finish_reason": "stop"}]}).encode())

        said = localmodel.run("Say what moved.", self.tmp, gateway_url="http://gateway", key="k" * 20, model="hive", system_prompt="s", web=False,
                              search_url="", max_turns=2, timeout=600, opener=empty)
        self.assertEqual(said["gateway_status"], "empty_answer")
        self.assertIn("finish_reason stop, 11 characters of reasoning and no answer", said["error"])

        def broken(request, timeout=None):
            raise RuntimeError("something nobody expected")
        said = localmodel.run("Say what moved.", self.tmp, gateway_url="http://gateway", key="k" * 20, model="hive", system_prompt="s", web=False,
                              search_url="", max_turns=2, timeout=600, opener=broken)
        self.assertEqual((said["gateway_status"], said["error"]), ("unknown", "the model call failed: unknown (RuntimeError)"))

    def setUp(self):
        import tempfile
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.tmp = self._dir.name


class AdminAnswerSize(unittest.TestCase):
    def test_the_observe_job_reads_a_large_answer_and_says_when_it_cannot(self):
        seen = []

        def post(broker, path, token, body, timeout=None, max_bytes=None):
            seen.append(max_bytes)
            return 200, {}
        out = io.StringIO()
        with mock.patch.object(brokerclient, "post", post), mock.patch.dict(os.environ, {"ADMIN_READS": ""}), contextlib.redirect_stdout(out):
            doctor.admin_numbers("http://broker:8080", lambda broker: "id-token")
        self.assertEqual(seen, [doctor.MAX_ADMIN_ANSWER])
        self.assertGreater(doctor.MAX_ADMIN_ANSWER, brokerclient.MAX_ANSWER_BYTES)
        self.assertIn("larger than 8 MB or not JSON", out.getvalue())

    def test_the_client_passes_the_size_on(self):
        asked = []

        def answer(request, max_bytes=brokerclient.MAX_ANSWER_BYTES, timeout=brokerclient.TIMEOUT_SECONDS):
            asked.append(max_bytes)
            return 200, {"schema": 1}
        with mock.patch.object(brokerclient, "answer", answer):
            brokerclient.post("http://broker:8080", "/v1/admin/read", "t", {"schema": 1}, max_bytes=5 * 1024 * 1024)
            brokerclient.post("http://broker:8080", "/v1/feed", "t", {"schema": 1})
        self.assertEqual(asked, [5 * 1024 * 1024, brokerclient.MAX_ANSWER_BYTES])


if __name__ == "__main__":
    unittest.main()
