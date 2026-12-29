"""A company's Plane and Linear as their APIs answer the calls the broker's
call changes make (callchanges.py), in memory, for the tests: an item's
state, people assigned and due date, changed by PATCH or issueUpdate, and
comments made, refused again under the same key, and deleted."""

from __future__ import annotations

import json
import os
import urllib.parse

import broker
import callchanges
import linear

PROJECT = "11111111-1111-4111-8111-111111111111"
ITEM = "22222222-2222-4222-8222-222222222222"
TODO, DOING, DONE, CANCELLED = ("33333333-3333-4333-8333-33333333333" + str(n) for n in range(4))
NICK, SAM, GHOST = ("44444444-4444-4444-8444-44444444444" + str(n) for n in range(3))
TEAM = "55555555-5555-4555-8555-555555555555"
ISSUE = "66666666-6666-4666-8666-666666666666"
L_TODO, L_DONE = ("77777777-7777-4777-8777-77777777777" + str(n) for n in range(2))
L_NICK, L_SAM = ("88888888-8888-4888-8888-88888888888" + str(n) for n in range(2))


class FakePlane:
    """Plane's API for one workspace, `acme`, with the project ACME and the
    item ACME-7 (to do, nobody assigned, no due date)."""

    def __init__(self):
        self.item = {"id": ITEM, "sequence_id": 7, "state": TODO, "assignees": [], "target_date": None}
        self.comments: dict = {}        # id -> {external_id, comment_html}
        self.calls: list = []

    def __call__(self, method, url, headers, body, timeout):
        assert headers["X-Api-Key"] == "plane-token-for-tests", "the company's Plane key"
        path = urllib.parse.urlsplit(url).path.split("/api/v1/workspaces/acme/", 1)[1]
        data = json.loads(body) if body else None
        self.calls.append((method, path, data))
        base = f"projects/{PROJECT}/work-items/{ITEM}/"

        def answer(status, value=None):
            return status, json.dumps(value).encode() if value is not None else b""
        if method == "GET" and path == "projects/":
            return answer(200, {"results": [{"id": PROJECT, "identifier": "ACME"}], "next_page_results": False})
        if method == "GET" and path == f"projects/{PROJECT}/intake-issues/":
            return answer(200, {"results": [], "next_page_results": False})
        if method == "GET" and path == f"projects/{PROJECT}/work-items/":
            return answer(200, {"results": [{"id": ITEM, "sequence_id": 7}], "next_page_results": False})
        if method == "GET" and path == f"projects/{PROJECT}/states/":
            return answer(200, {"results": [{"id": TODO, "name": "Todo", "group": "unstarted", "sequence": 1},
                                            {"id": DOING, "name": "In Progress", "group": "started", "sequence": 2},
                                            {"id": DONE, "name": "Done", "group": "completed", "sequence": 3},
                                            {"id": CANCELLED, "name": "Cancelled", "group": "cancelled", "sequence": 4}],
                                "next_page_results": False})
        if method == "GET" and path == "members/":
            return answer(200, [{"id": NICK, "role": 20, "display_name": "Nick", "email": "nick@acme.example"},
                                {"id": SAM, "role": 15, "display_name": "Sam", "email": "sam@acme.example"},
                                {"id": GHOST, "role": 15, "display_name": "Sam", "email": "bot_ghosts_acme@bots.invalid"}])
        if method == "GET" and path == base:
            return answer(200, dict(self.item))
        if method == "PATCH" and path == base:
            for field in ("state", "assignees", "target_date"):
                if field in data:
                    self.item[field] = data[field]
            return answer(200, dict(self.item))
        if method == "POST" and path == base + "comments/":
            if any(c["external_id"] == data["external_id"] for c in self.comments.values()):
                return answer(409, {"error": "already exists"})
            made = f"99999999-9999-4999-8999-{len(self.comments):012d}"
            self.comments[made] = data
            return answer(201, {"id": made})
        if method == "DELETE" and path.startswith(base + "comments/"):
            self.comments.pop(path.rstrip("/").rsplit("/", 1)[1], None)
            return answer(204)
        return answer(404, {"error": "not found"})


class FakeLinear:
    """Linear's GraphQL API for the workspace `acme`, with the issue ENG-3."""

    def __init__(self):
        self.issue = {"state": L_TODO, "assignee": None, "dueDate": None}
        self.comments: dict = {}
        self.calls: list = []

    def __call__(self, url, headers, body, timeout):
        request = json.loads(body)
        name = request["query"].split("(", 1)[0].split()[-1]
        variables = request["variables"]
        self.calls.append((name, variables))

        def answer(data, errors=None):
            return 200, json.dumps({"data": data, **({"errors": errors} if errors else {})}).encode()
        users = {L_NICK: "Nick", L_SAM: "Sam"}
        if name == "GhostCallIssue":
            if variables["id"] != "ENG-3":
                return answer({"issue": None}, [{"message": "Entity not found"}])
            assignee = self.issue["assignee"]
            return answer({"issue": {"id": ISSUE, "identifier": "ENG-3", "dueDate": self.issue["dueDate"], "team": {"id": TEAM, "key": "ENG"},
                                     "state": {"id": self.issue["state"], "name": "Todo" if self.issue["state"] == L_TODO else "Done"},
                                     "assignee": {"id": assignee, "name": users[assignee], "displayName": users[assignee]} if assignee else None}})
        if name == "GhostStates":
            return answer({"team": {"states": {"nodes": [{"id": L_TODO, "name": "Todo", "type": "unstarted", "position": 1},
                                                         {"id": L_DONE, "name": "Done", "type": "completed", "position": 2}]}}})
        if name == "GhostUsers":
            return answer({"users": {"nodes": [{"id": u, "name": n, "displayName": n, "admin": False, "guest": False, "active": True}
                                               for u, n in users.items()]}})
        if name == "GhostCallChange":
            given = variables["input"]
            if "stateId" in given:
                self.issue["state"] = given["stateId"]
            if "assigneeId" in given:
                self.issue["assignee"] = given["assigneeId"]
            if "dueDate" in given:
                self.issue["dueDate"] = given["dueDate"]
            return answer({"issueUpdate": {"success": True}})
        if name == "GhostCallComment":
            given = variables["input"]
            if given["id"] in self.comments:
                return answer({"commentCreate": None}, [{"message": "Entity already exists"}])
            self.comments[given["id"]] = given["body"]
            return answer({"commentCreate": {"success": True, "comment": {"id": given["id"]}}})
        if name == "GhostCallUncomment":
            self.comments.pop(variables["id"], None)
            return answer({"commentDelete": {"success": True}})
        return answer({}, [{"message": f"unknown {name}"}])


def trackers(token_dir: str, plane=None, linear_api=None):
    """(CallChanges' trackers, the fake Plane, the fake Linear): the real
    PlaneDesk and LinearDesk on fake transports, for the business `example`."""
    plane = plane or FakePlane()
    linear_api = linear_api or FakeLinear()
    os.makedirs(os.path.join(token_dir, "example"), exist_ok=True)
    with open(os.path.join(token_dir, "example", "plane_token"), "w", encoding="ascii") as handle:
        handle.write("plane-token-for-tests\n")
    with open(os.path.join(token_dir, "example", "linear_token"), "w", encoding="ascii") as handle:
        handle.write("lin_api_" + "k" * 40 + "\n")
    plane_desk = broker.PlaneDesk({"example": broker.PlaneSite("http://plane-api.plane:8000", "acme")}, token_dir, send=plane)
    linear_desk = linear.LinearDesk({"example": linear.LinearSite("https://api.linear.app/graphql", "acme")}, token_dir, send=linear_api)
    return (callchanges.PlaneItems(plane_desk), callchanges.LinearItems(linear_desk)), plane, linear_api
