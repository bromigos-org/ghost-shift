"""The check events from the bus (docs/sessions.md, "Checks from the bus";
agents architecture "Less GitHub" 10.7, P5f): the relay writer reads the
`check_suite.*`, `check_run.*` and `workflow_run.*` events that name their
commit after a cursor, each with its repository, the commit's first 7
characters, its pull request and engine branch when it has them, and its
conclusion, in bounded reads. No table of its own.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_bus_pull_requests import pr, stamp  # noqa: E402
from test_events import event  # noqa: E402
from test_sessions import DSN  # noqa: E402


def check(delivery, kind="check_suite.completed", subject="acme/app#12", sha="4e5f6a7", head="agent/issue-7", conclusion="success", minutes_ago=5):
    facts = [{"name": "action", "value": kind.split(".", 1)[1]}, {"name": "conclusion", "value": conclusion}]
    facts += [{"name": "sha", "value": sha}] if sha else []
    facts += [{"name": "head", "value": head}] if head else []
    return event(delivery=delivery, kind=kind, subject=subject, facts=facts, at=stamp(minutes_ago))


class Route(unittest.TestCase):
    def test_the_route(self):
        self.assertEqual(S.WRITER_ROUTES["/v1/bus/checks"], "POST")
        self.assertIn("/v1/bus/checks", S.WRITER_BODY_LIMITS)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class BusChecksTest(T.DatabaseCase):
    def ask(self, body, token="writer_broker"):
        return self.writer.handle("POST", "/v1/bus/checks", {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": "bromigos"},
                                  "192.0.2.1", json.dumps({"schema": 1, **body}).encode())[:2]

    def every(self, body=None):
        found, body = [], dict(body or {})
        for _ in range(50):
            status, page = self.ask(body)
            self.assertEqual(status, 200, page)
            found += page["events"]
            body["after"] = page["next"]
            if not page["more"]:
                return found, page["next"]
        raise AssertionError("never ended")

    def test_the_check_events_that_name_their_commit_in_order(self):
        status, answer = self.post([check("cs-a"), check("cr-b", "check_run.completed", "acme/app@4e5f6a7", head=None, conclusion="failure", minutes_ago=4),
                                    check("cs-c", sha=None, minutes_ago=4), pr("pr-d", 12, minutes_ago=3),
                                    check("wr-e", "workflow_run.completed", "acme/app#13", sha="0a1b2c3", head="someone/launch", minutes_ago=3)])
        self.assertEqual(status, 200, answer)
        found, cursor = self.every()
        mine = [(e["type"], e["repo"], e["sha"], e["number"], e["head"], e["conclusion"]) for e in found if e["repo"] == "acme/app"]
        self.assertEqual(mine, [("check_suite.completed", "acme/app", "4e5f6a7", 12, "agent/issue-7", "success"),
                                ("check_run.completed", "acme/app", "4e5f6a7", None, None, "failure"),
                                ("workflow_run.completed", "acme/app", "0a1b2c3", 13, None, "success")],
                         "no event without its commit, no pull request event, no branch but the engine's")
        self.post([check("cs-f", sha="9f8e7d6", minutes_ago=1)])
        later, _ = self.every({"after": cursor})
        self.assertEqual([e["sha"] for e in later], ["9f8e7d6"])

    def test_a_read_is_bounded(self):
        self.post([check(f"cs-w{n}", sha=f"{n}abcdef", minutes_ago=2) for n in range(3)])
        with mock.patch.object(S, "PR_EVENTS_WINDOW", 1):
            status, page = self.ask({})
        self.assertEqual(status, 200, page)
        self.assertLessEqual(len(page["events"]), 1)
        self.assertTrue(page["more"])

    def test_only_the_relay(self):
        self.assertEqual(self.ask({}, token="writer_lead_bromigos")[0], 403)


if __name__ == "__main__":
    unittest.main()
