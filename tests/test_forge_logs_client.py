"""The client of a moved repository's job log (scripts/agentlib/forgelogs.py):
the end of the log, or GitHubError for every other state and refusal, never
"" for a log that could not be read, never OSError."""
from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import brokerclient, forgelogs  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

ENV = {"AGENT_BROKER_URL": "http://broker.example:8080", "GITHUB_REPOSITORY_OWNER": "example-org", "GITHUB_RUN_ID": "1"}


class Broker:
    def __init__(self, answers):
        self.answers, self.asks = list(answers), []

    def ask(self, request, max_bytes, timeout):
        self.asks.append(json.loads(request.data))
        found = self.answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found


def call(answers, fn=forgelogs.tail, **changes):
    broker = Broker(answers)
    args = {"owner": "example-org", "repo": "app", "task_id": 300, "max_bytes": 8192, **changes}
    return fn(args["owner"], args["repo"], args["task_id"], args["max_bytes"], lambda audience: "a.b.c", environ=ENV, ask=broker.ask,
              sleep=lambda s: None), broker


class Client(unittest.TestCase):
    def test_the_end_of_the_log(self):
        text, broker = call([(200, {"state": "log", "cut": True, "size": 99, "text": "FAILED x\n"})])
        self.assertEqual(text, "FAILED x\n")
        self.assertEqual(broker.asks, [{"repo": "app", "task": 300, "bytes": 8192}])
        found, _ = call([(200, {"state": "log", "cut": True, "size": 99, "text": "y"})], fn=forgelogs.answer)
        self.assertTrue(found["cut"])

    def test_every_other_state_is_an_error_never_empty_text(self):
        for said in ({"state": "empty"}, {"state": "no_log"}, {"state": "not_finished"}):
            with self.assertRaises(GitHubError) as caught:
                call([(200, said)])
            self.assertEqual((caught.exception.status, caught.exception.message), (409, said["state"]))
            self.assertEqual(call([(200, said)], fn=forgelogs.answer)[0], said)
        with self.assertRaises(GitHubError) as caught:
            call([(409, {"error": "unknown_layout"})])
        self.assertEqual(caught.exception.message, "unknown_layout")
        with self.assertRaises(GitHubError):
            call([(200, {"state": "log", "text": None, "cut": False})])
        with self.assertRaises(GitHubError):
            call([(200, {"state": "log", "text": "", "cut": False, "size": 0})])
        with self.assertRaises(GitHubError):
            call([(200, {"state": "log", "text": "x", "cut": False, "size": 0})])
        with self.assertRaises(GitHubError):
            call([(200, {"state": "log", "text": "x" * (8192 + 1), "cut": False, "size": 9})])
        with self.assertRaises(GitHubError):
            call([(200, {"state": "log", "text": "a\ud800b", "cut": False, "size": 9})])

    def test_asked_again_only_while_the_broker_is_away_and_never_oserror(self):
        import http.client
        found, broker = call([http.client.IncompleteRead(b"{", 9), (503, {}), (200, {"state": "log", "cut": False, "size": 1, "text": "x"})])
        self.assertEqual((found, len(broker.asks)), ("x", 3))
        with self.assertRaises(GitHubError):
            call([OSError("down")] * (1 + len(brokerclient.waits(brokerclient.SHORT_PATIENCE))))

    def test_a_token_that_cannot_be_had_is_githubs_error(self):
        for error in (OSError("no route"), ValueError("bad"), RuntimeError("odd"), KeyError("k")):
            def token(audience, error=error):
                raise error
            with self.assertRaises(GitHubError):
                forgelogs.tail("example-org", "app", 300, 10, token, environ=ENV, ask=Broker([]).ask, sleep=lambda s: None)

    def test_refused_before_asking(self):
        for changes, why in (({"task_id": 0}, "no_task"), ({"task_id": True}, "no_task"), ({"max_bytes": forgelogs.MAX_BYTES + 1}, "too_much"),
                             ({"owner": "other-org"}, "not_allowed")):
            with self.assertRaises(GitHubError) as caught:
                call([], **changes)
            self.assertEqual(caught.exception.message, why, changes)


if __name__ == "__main__":
    unittest.main()
