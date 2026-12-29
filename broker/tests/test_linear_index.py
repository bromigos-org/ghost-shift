"""POST /v1/linear/index (docs/sessions.md, "The tracker"; docs/hub.md, "The
privacy rule"): a business's Linear tickets in the one place, metadata only,
for the tick's identity alone. An untrusted author's ticket is its neutral
title and no labels, and no address that carries its title: a customer's name
in an old title never leaves the broker. A fake Linear, no network."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import test_broker  # noqa: E402
from test_broker import sign, tick_claims  # noqa: E402

LINEAR_TOKEN = "lin_api_" + "k" * 40
LINEAR_URL = "http://127.0.0.1:9/graphql"
TEAM = "11111111-1111-4111-8111-111111111111"
CYCLE = "33333333-3333-4333-8333-333333333331"
TRUSTED, STRANGER, APP = ("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa" + c for c in "123")
OWN, CUSTOMER, DONE = ("66666666-6666-4666-8666-66666666666" + c for c in "abc")
EXPORTS, OLD, ELSEWHERE = ("77777777-7777-4777-8777-77777777777" + c for c in "abc")


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class FakeLinear:
    def __init__(self):
        self.issues = [
            {"id": OWN, "identifier": "ENG-7", "title": "Fix the founders' export", "updatedAt": "2026-11-30T10:00:00Z", "priority": 2,
             "dueDate": "2026-12-04", "state": {"name": "In Progress", "type": "started"}, "assignee": {"id": APP, "name": "ghosts", "displayName": "ghosts"},
             "creator": {"id": TRUSTED}, "cycle": {"id": CYCLE}, "project": {"id": EXPORTS}, "labels": {"nodes": [{"name": "export"}]},
             "url": "https://linear.app/acme/issue/ENG-7/fix-the-founders-export"},
            {"id": CUSTOMER, "identifier": "ENG-8", "title": "Customer Jane Rivera (jane@example.org) cannot sign in", "updatedAt": "2026-11-29T10:00:00Z",
             "priority": 1, "dueDate": None, "state": {"name": "Todo", "type": "unstarted"}, "assignee": {"id": TRUSTED, "name": "nick", "displayName": "Nick"},
             "creator": {"id": STRANGER}, "cycle": None, "project": None, "labels": {"nodes": [{"name": "customer:jane-rivera"}]},
             "url": "https://linear.app/acme/issue/ENG-8/customer-jane-rivera-cannot-sign-in"},
            {"id": DONE, "identifier": "ENG-9", "title": "Shipped last week", "updatedAt": "2026-11-28T10:00:00Z", "priority": 0, "dueDate": None,
             "state": {"name": "Done", "type": "completed"}, "assignee": None, "creator": {"id": APP}, "cycle": None, "project": {"id": ELSEWHERE},
             "labels": {"nodes": []}},
        ]
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        sent = json.loads(body)
        query, variables = sent["query"], sent["variables"]
        self.calls.append((query.split("(")[0].split()[-1], variables))
        if "GhostTeams" in query:
            return 200, json.dumps({"data": {"organization": {"urlKey": "acme"}, "teams": {"nodes": [{"id": TEAM, "key": "ENG", "name": "Acme  Engineering"}]}}}).encode()
        if "GhostIndexCycles" in query:
            # Linear's answer shape: a team's projects with their status object and plain dates.
            return 200, json.dumps({"data": {"team": {"cycles": {"nodes": [
                {"id": CYCLE, "name": None, "number": 12, "startsAt": "2026-11-24T08:00:00.000Z", "endsAt": "2026-12-08T08:00:00.000Z", "archivedAt": None}]},
                "projects": {"nodes": [
                    {"id": EXPORTS, "name": "Founder  exports", "startDate": "2026-11-20", "targetDate": "2026-12-15", "archivedAt": None,
                     "status": {"name": "In Progress"}},
                    {"id": OLD, "name": "Old launch", "startDate": None, "targetDate": None, "archivedAt": "2026-10-01T00:00:00.000Z",
                     "status": {"name": "Completed"}}]}}}}).encode()
        if "GhostIndex" in query:
            assert "description" not in query and "comments" not in query, "metadata only"
            return 200, json.dumps({"data": {"viewer": {"id": APP}, "issues": {"nodes": self.issues, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}).encode()
        raise AssertionError(query)


class LinearIndex(test_broker.Case):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.dir.name, "linear", "example"))
        with open(os.path.join(self.dir.name, "linear", "example", linear.LINEAR_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(LINEAR_TOKEN + "\n")
        self.linear = FakeLinear()
        self.broker.linear = linear.LinearDesk(linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": LINEAR_URL, "workspace": "acme"}}}),
                                                                         {"example"}), os.path.join(self.dir.name, "linear"), send=self.linear,
                                               clock=lambda: self.now, monotonic=lambda: self.mono)

    def index(self, body=None, token=None):
        body = json.dumps({"projects": ["ENG"], "policy": {"titles": "neutral", "trusted": [TRUSTED]}} if body is None else body).encode()
        return self.broker.handle("POST", "/v1/linear/index", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def test_a_customers_name_in_an_old_title_never_leaves_the_broker(self):
        status, payload = self.index()
        self.assertEqual(status, 200, self.lines[-1])
        text = payload.decode("ascii").lower()
        for leak in ("jane", "rivera", "example.org", "customer"):
            self.assertNotIn(leak, text, leak)
        items = {item["ref"]: item for item in json.loads(payload)["projects"][0]["items"]}
        stranger = items["ENG-8"]
        self.assertEqual((stranger["title"], stranger["labels"], stranger["link_only"], stranger["url"]),
                         ("Linear ENG-8", [], True, "https://linear.app/acme/issue/ENG-8"))
        self.assertEqual(stranger["assignees"], [{"kind": "person", "ghost": None, "name": "Nick"}])
        self.assertNotIn("jane", json.dumps(self.lines).lower(), "nor in the log")

    def test_a_trusted_authors_ticket_and_the_teams_cycles(self):
        _status, payload = self.index()
        [project] = json.loads(payload)["projects"]
        self.assertTrue(project["complete"])
        self.assertEqual(project["name"], "Acme Engineering", "the team's display name, on one line")
        items = {item["ref"]: item for item in project["items"]}
        own = items["ENG-7"]
        self.assertEqual((own["title"], own["group"], own["priority"], own["due"], own["cycle"], own["labels"], own["link_only"]),
                         ("Fix the founders' export", "started", "high", "2026-12-04", CYCLE, ["export"], False))
        self.assertEqual(own["assignees"], [{"kind": "ghost", "ghost": None, "name": None}], "the app is any ghost")
        self.assertEqual(own["url"], "https://linear.app/acme/issue/ENG-7")
        self.assertEqual(items["ENG-9"]["title"], "Shipped last week", "what the broker filed itself is trusted")
        self.assertEqual(project["cycles"], [{"cycle": CYCLE, "name": "Cycle 12", "start": "2026-11-24", "end": "2026-12-08", "total": None, "done": None}])
        logged = self.lines[-1] if isinstance(self.lines[-1], dict) else json.loads(self.lines[-1])
        self.assertEqual((logged["items"], logged["cycles"], logged["neutral"]), (3, 1, 1))

    def test_each_issue_is_in_its_linear_project_and_the_rest_in_the_teams_line_each_named(self):
        # The faction once showed a line named by the team's id: Linear sent no modules at all.
        _status, payload = self.index()
        [project] = json.loads(payload)["projects"]
        self.assertEqual(project["modules"], [
            {"module": TEAM, "name": "Acme Engineering", "status": None, "start": None, "target": None, "total": None, "done": None, "lead": None},
            {"module": EXPORTS, "name": "Founder exports", "status": "in-progress", "start": "2026-11-20", "target": "2026-12-15", "total": None,
             "done": None, "lead": None}], "an archived project is no line")
        items = {item["ref"]: item for item in project["items"]}
        self.assertEqual(items["ENG-7"]["modules"], [EXPORTS])
        self.assertEqual(items["ENG-8"]["modules"], [TEAM], "no project: the team's line")
        self.assertEqual(items["ENG-9"]["modules"], [TEAM], "a project the team's list does not hold: the team's line")
        # No query per issue: the same three calls as before (the projects ride on the cycles' query).
        self.assertEqual([name for name, _v in self.linear.calls], ["GhostTeams", "GhostIndexCycles", "GhostIndex"])

    def test_titles_tracker_shows_every_title(self):
        _status, payload = self.index({"projects": ["ENG"], "policy": {"titles": "tracker", "trusted": []}})
        items = {item["ref"]: item for item in json.loads(payload)["projects"][0]["items"]}
        self.assertIn("Jane", items["ENG-8"]["title"], "the business chose to show tracker titles")

    def test_a_request_is_strict_and_for_the_ticks_identity(self):
        for body in ({"projects": ["ENG"]}, {"projects": ["ENG"], "policy": {"titles": "all", "trusted": []}},
                     {"projects": ["ENG"], "policy": {"titles": "neutral", "trusted": ["nick"]}},
                     {"projects": ["ENG"], "policy": {"titles": "neutral", "trusted": []}, "more": 1}):
            self.assertEqual(self.index(body)[0], 400, body)
        self.broker.linear = linear.LinearDesk()
        self.assertEqual(self.index()[0], 404)


if __name__ == "__main__":
    unittest.main()
