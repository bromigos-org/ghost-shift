"""The ghosts tool's `consult` (scripts/ghosts_mcp.py): offered
to a writer's run the broker opened it for; the named files of the checkout
go with the question; one answer back, advice only."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
import ghosts_mcp

GRANT = {"grant": "g" * 43, "url": "http://broker:8084", "expires_at": 1, "anchor": "github:1#7", "consult": True}


class Offered(unittest.TestCase):
    def test_only_when_the_grant_says_so(self):
        self.assertIn("consult", [t["name"] for t in ghosts_mcp.tools_for(GRANT)])
        self.assertNotIn("consult", [t["name"] for t in ghosts_mcp.tools_for(dict(GRANT, consult=False))])
        failed, text = ghosts_mcp.tool_call(dict(GRANT, consult=False), "consult", {"key": "q1", "who": "ops", "question": "Why?"})
        self.assertTrue(failed)
        self.assertIn("not open to this run", text)


class Asked(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "src"))
        with open(os.path.join(self.tmp.name, "src", "app.py"), "w") as handle:
            handle.write("x = 1\n")
        here = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, here)
        self.sent = []

    def broker(self, status, answer):
        def fake(grant, method, path, body, sleep=None, timeout=None, deadline=None, clock=None):
            # The consult ends within the safe wait (agentlib/cachelife.py).
            self.assertIsNotNone(deadline)
            self.sent.append((method, path, body))
            return status, answer
        return mock.patch.object(ghosts_mcp, "with_retries", fake)

    def test_the_files_go_with_the_question_and_the_answer_comes_back(self):
        with self.broker(200, {"who": "ops", "model": "ops-model", "answer": "Raise the runner's memory.", "note": "advice", "left_this_run": 2}):
            failed, text = ghosts_mcp.tool_call(GRANT, "consult", {"key": "q1", "who": "ops", "question": "Why is the build killed?", "files": ["src/app.py"]})
        self.assertFalse(failed)
        self.assertEqual(json.loads(text)["answer"], "Raise the runner's memory.")
        ((method, path, body),) = self.sent
        self.assertEqual((method, path), ("POST", "/v1/session/consult"))
        self.assertEqual(body["files"], [{"path": "src/app.py", "text": "x = 1\n"}])

    def test_nothing_outside_the_checkout(self):
        with self.broker(200, {}):
            failed, text = ghosts_mcp.tool_call(GRANT, "consult", {"key": "q1", "who": "ops", "question": "Why?", "files": ["../../etc/hostname"]})
        self.assertTrue(failed)
        self.assertIn("not a file in the checkout", text)
        self.assertEqual(self.sent, [], "nothing was asked")

    def test_the_limit_and_a_refusal_are_said(self):
        with self.broker(429, {"max": 3}):
            failed, text = ghosts_mcp.tool_call(GRANT, "consult", {"key": "q4", "who": "other_family", "question": "And this?"})
        self.assertTrue(failed)
        self.assertIn("as often as it may (3)", text)
        with self.broker(400, {"reason": "`files`: `.env` is shaped like a secret's file and is never sent"}):
            failed, text = ghosts_mcp.tool_call(GRANT, "consult", {"key": "q5", "who": "reviewer", "question": "What does finding 2 mean?"})
        self.assertIn("never sent", json.loads(text)["refused"])


if __name__ == "__main__":
    unittest.main()
