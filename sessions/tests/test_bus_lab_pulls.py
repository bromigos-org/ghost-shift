"""The lab forge's pull request events from the bus (docs/sessions.md, "Lab
pull requests from the bus"; control#2863, F4): the relay writer reads the
`forge` source's `pull_request.*`, `review.*` and `comment.*` events of lab
PRs (agents broker/forgehooks.py) after a cursor, each with the GitHub
repository its working copy is of, the lab PR's number, branch, state, short
commit and Plane item. A GitHub pull request event with the same type is not
one of them.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_bus_pull_requests import pr, stamp  # noqa: E402
from test_events import event  # noqa: E402
from test_sessions import DSN  # noqa: E402


def lab(delivery, kind="pull_request.opened", number=4, repo="acme/app", branch="agent/issue-7", state="open", sha="1c24633", item=None,
        minutes_ago=5, owner="acme-work"):
    facts = [{"name": "repo", "value": repo}, {"name": "sender", "value": "ghost"}, {"name": "pr", "value": str(number)},
             {"name": "state", "value": state}, {"name": "sha", "value": sha}]
    facts += [{"name": "branch", "value": branch}] if branch else []
    facts += [{"name": "item", "value": item}] if item else []
    return event(source="forge", delivery=f"forge-{delivery}", kind=kind, subject=f"forge/{owner}/{repo.split('/')[1]}/pull/{number}", facts=facts,
                 at=stamp(minutes_ago))


class Checks(unittest.TestCase):
    def test_the_route(self):
        self.assertEqual(S.WRITER_ROUTES["/v1/bus/lab-pulls"], "POST")
        self.assertIn("/v1/bus/lab-pulls", S.WRITER_BODY_LIMITS)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class BusLabPullsTest(T.DatabaseCase):
    def ask(self, body, token="writer_broker"):
        return self.writer.handle("POST", "/v1/bus/lab-pulls", {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": "bromigos"},
                                  "192.0.2.1", json.dumps({"schema": 1, **body}).encode())[:2]

    def test_the_lab_prs_events_in_order_and_nothing_else(self):
        status, answer = self.post([lab("a" * 32, item="ticket 7"), pr("pr-a", 12, "opened", merged="false", state="open"),
                                    lab("b" * 32, kind="review.approved", minutes_ago=4),
                                    lab("c" * 32, kind="push", minutes_ago=4),
                                    lab("1" * 32, number=100001, owner="acme", minutes_ago=4),            # of a repository that lives there
                                    lab("d" * 32, kind="pull_request.closed", state="merged", branch="feature/x", minutes_ago=3),
                                    event(source="forge", delivery="forge-" + "e" * 32, kind="review.rejected", subject="forge/acme-work/app/branch/main",
                                          at=stamp(3))])
        self.assertEqual(status, 200, answer)
        status, page = self.ask({})
        self.assertEqual(status, 200, page)
        self.assertEqual([(e["repo"], e["number"], e["type"], e["branch"], e["state"], e["sha"], e["item"]) for e in page["events"]],
                         [("acme/app", 4, "pull_request.opened", "agent/issue-7", "open", "1c24633", "ticket 7"),
                          ("acme/app", 4, "review.approved", "agent/issue-7", "open", "1c24633", None),
                          ("acme/app", 4, "pull_request.closed", None, "merged", "1c24633", None)])
        later = self.ask({"after": page["next"]})[1]
        self.assertEqual(later["events"], [])
        self.assertEqual({e["sender"] for e in page["events"]}, {"ghost"})
        self.post([lab("f" * 32, kind="comment.created", minutes_ago=1)])
        self.assertEqual([e["type"] for e in self.ask({"after": page["next"]})[1]["events"]], ["comment.created"])

    def test_only_the_relay(self):
        self.assertEqual(self.ask({}, token="writer_lead_bromigos")[0], 403)


if __name__ == "__main__":
    unittest.main()
