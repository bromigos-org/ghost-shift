"""The engine's branches' pull request events from the bus (docs/sessions.md,
"Pull requests from the bus"; agents architecture "Less GitHub" 10.7, P5):
the relay writer reads the `pull_request.*` events of `agent/issue-<n>`
branches after a cursor, with each one's repository, number, branch, state,
merged and head sha, in bounded reads. No table of its own: the bus's
events are the record.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_events import event  # noqa: E402
from test_sessions import DSN  # noqa: E402


def stamp(minutes_ago=5):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def pr(delivery, number=12, action="closed", head="agent/issue-7", merged="true", state="closed", sha="9b1c2d3", repo="acme/app", minutes_ago=5):
    facts = [{"name": "action", "value": action}, {"name": "merged", "value": merged}, {"name": "state", "value": state}]
    facts += [{"name": "head", "value": head}] if head else []
    facts += [{"name": "sha", "value": sha}] if sha else []
    return event(delivery=delivery, kind=f"pull_request.{action}", subject=f"{repo}#{number}", facts=facts, at=stamp(minutes_ago))


class Checks(unittest.TestCase):
    def test_a_read(self):
        ask = S.check_pull_request_events_read({"schema": 1, "after": 5, "limit": 10})
        self.assertEqual((ask["after"], ask["limit"]), (5, 10))
        far = S.check_pull_request_events_read({"schema": 1, "since": "2020-01-01T00:00:00Z"})["since"]
        self.assertGreater(far, datetime.now(timezone.utc) - timedelta(days=8, minutes=1), "at most 8 days back")
        for bad in ({"schema": 1, "after": -1}, {"schema": 1, "limit": 0}, {"schema": 1, "limit": 1001}, {"schema": 1, "since": "x"},
                    {"schema": 1, "repo": "x"}, {"schema": 2}):
            self.assertIsNone(S.check_pull_request_events_read(bad), bad)

    def test_the_route(self):
        self.assertEqual(S.WRITER_ROUTES["/v1/bus/pull-requests"], "POST")
        self.assertIn("/v1/bus/pull-requests", S.WRITER_BODY_LIMITS)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class BusPullRequestsTest(T.DatabaseCase):
    def ask(self, body, token="writer_broker"):
        return self.writer.handle("POST", "/v1/bus/pull-requests", {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": "bromigos"},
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

    def test_the_engine_branches_events_in_order(self):
        status, answer = self.post([pr("pr-a", 12, "opened", merged="false", state="open"), pr("pr-b", 12),
                                    pr("pr-c", 13, head="someone/launch", minutes_ago=4),
                                    event(delivery="cs-a", kind="check_suite.completed", subject="acme/app#12", at=stamp(3)),
                                    pr("pr-d", 14, head=None, minutes_ago=3)])
        self.assertEqual(status, 200, answer)
        found, cursor = self.every()
        mine = [e for e in found if e["repo"] == "acme/app"]
        self.assertEqual([(e["number"], e["type"], e["head"], e["state"], e["merged"], e["sha"]) for e in mine],
                         [(12, "pull_request.opened", "agent/issue-7", "open", False, "9b1c2d3"),
                          (12, "pull_request.closed", "agent/issue-7", "closed", True, "9b1c2d3")])
        self.assertEqual(mine, sorted(mine, key=lambda e: e["seq"]))
        # From the cursor on, only what came after.
        self.post([pr("pr-e", 15, "opened", head="agent/issue-9", merged="false", state="open", minutes_ago=1)])
        later, _ = self.every({"after": cursor})
        self.assertEqual([(e["number"], e["head"]) for e in later], [(15, "agent/issue-9")])

    def test_a_read_is_bounded(self):
        self.post([pr(f"pr-w{n}", 20 + n, minutes_ago=2) for n in range(3)])
        with mock.patch.object(S, "PR_EVENTS_WINDOW", 1):
            status, page = self.ask({})
        self.assertEqual(status, 200, page)
        self.assertLessEqual(len(page["events"]), 1)
        self.assertTrue(page["more"], "the rest is after `next`")

    def test_only_the_relay(self):
        self.assertEqual(self.ask({}, token="writer_lead_bromigos")[0], 403)


if __name__ == "__main__":
    unittest.main()
