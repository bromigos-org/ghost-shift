"""The broker's Linear (linear.py, docs/linear.md): the ready issues of a
business's Linear teams and the updates the tick sends back, against a fake
Linear GraphQL API. Who may ask (the tick's identity, once per token) is
the same code as Plane's and is tested once more here for the routes."""

import base64
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import test_broker as base  # noqa: E402
from test_broker import CONFIG, LEAD_TOKEN, TICK, Case, claims, sign, tick_claims  # noqa: E402


def setUpModule():
    base.setUpModule()


LINEAR_TOKEN = "lin_api_" + "k" * 40
LINEAR_URL = "http://127.0.0.1:9/graphql"
TEAM, OTHER_TEAM = "11111111-1111-4111-8111-111111111111", "11111111-1111-4111-8111-111111111112"
READY, TEAM_READY, REPO_GROUP, REPO_APP, BUG = ("22222222-2222-4222-8222-22222222222" + c for c in "abcde")
TRIAGE, TODO, DOING, DONE, GONE = ("44444444-4444-4444-8444-44444444444" + c for c in "abcde")
MEMBER, GUEST, ADMIN, LEFT = ("55555555-5555-4555-8555-55555555555" + c for c in "abcd")
ISSUE_A, ISSUE_B, ISSUE_C, ISSUE_D, ISSUE_E = ("66666666-6666-4666-8666-66666666666" + c for c in "abcde")
USERS = {
    MEMBER: {"id": MEMBER, "name": "Nick", "displayName": "nick", "admin": False, "guest": False, "active": True},
    GUEST: {"id": GUEST, "name": "Visitor", "displayName": "visitor", "admin": False, "guest": True, "active": True},
    ADMIN: {"id": ADMIN, "name": "Boss", "displayName": "boss", "admin": True, "guest": False, "active": True},
    LEFT: {"id": LEFT, "name": "Gone", "displayName": "gone", "admin": False, "guest": False, "active": False},
}
STATES = {TRIAGE: ("Triage", "triage", 0), TODO: ("Todo", "unstarted", 1), DOING: ("In Progress", "started", 2), DONE: ("Done", "completed", 3),
          GONE: ("Canceled", "canceled", 4)}
LABELS = {READY: ("ghost-ready", None, None), TEAM_READY: ("Ghost-Ready", OTHER_TEAM, None), REPO_GROUP: ("repo", None, None),
          REPO_APP: ("app", None, "repo"), BUG: ("Bug", TEAM, None)}


def stamp(seconds: float) -> str:
    return broker._utc(seconds).replace("Z", ".000Z")


class FakeLinear:
    """Stands in for Linear's GraphQL API: one POST per request, answered by
    the operation's name (the broker names each), `data` and `errors` as
    GraphQL has them, a comment's client-given id refused a second time."""

    def __init__(self, now):
        self.calls = []
        self.comments = {}
        self.attachments = {}
        self.states = {}
        self.url_key = "acme"
        self.http = {}
        self.errors = {}
        self.issues = [
            self.issue(ISSUE_A, 7, "Fix the parser", "It crashes on **empty** input.\n\n![shot](https://uploads.linear.app/x.png)", TODO, [READY, REPO_APP],
                       created=now - 7200, updated=now - 3600),
            self.issue(ISSUE_B, 8, "Not ready", "x", TODO, [BUG], created=now - 7100, updated=now - 3600),
            self.issue(ISSUE_C, 9, "Done already", "x", DONE, [READY], created=now - 7000, updated=now - 3600),
            self.issue(ISSUE_D, 10, "Made ready by a guest", "y", TRIAGE, [READY], created=now - 6900, updated=now - 60),
        ]
        self.catalog_team = {
            "issueEstimationType": "fibonacci", "issueEstimationAllowZero": False, "issueEstimationExtended": True,
            "cycles": {"nodes": [{"id": "c1c1c1c1-0000-4000-8000-000000000001", "name": None, "number": 12, "startsAt": "2026-11-30T08:00:00.000Z",
                                  "endsAt": "2026-12-07T08:00:00.000Z", "archivedAt": None}]},
            "projects": {"nodes": [{"id": "d1d1d1d1-0000-4000-8000-000000000001", "name": "Funnel", "description": "The sign-up funnel.", "startDate": "2026-11-01",
                                    "targetDate": None, "archivedAt": None, "status": {"name": "In Progress"}}]},
            "labels": {"nodes": [{"id": BUG, "name": "Bug", "description": "Something is broken.", "isGroup": False, "archivedAt": None, "parent": None},
                                 {"id": READY, "name": "ghost-ready", "description": "", "isGroup": False, "archivedAt": None, "parent": None},
                                 {"id": REPO_APP, "name": "app", "description": "", "isGroup": False, "archivedAt": None, "parent": {"name": "repo"}}]},
        }
        self.long_history = set()
        self.history = {ISSUE_A: [], ISSUE_D: [{"createdAt": stamp(now - 120), "addedLabelIds": [BUG], "actor": USERS[MEMBER]},
                                               {"createdAt": stamp(now - 60), "addedLabelIds": [READY], "actor": USERS[GUEST]}]}

    @staticmethod
    def issue(ident, number, title, description, state, labels, created, updated, creator=MEMBER, team=TEAM):
        return {"id": ident, "number": number, "title": title, "description": description, "state": state, "labels": labels,
                "createdAt": stamp(created), "updatedAt": stamp(updated), "creator": creator, "team": team}

    def shown(self, issue):
        name, kind, _position = STATES[issue["state"]]
        return {"id": issue["id"], "number": issue["number"], "title": issue["title"], "description": issue["description"],
                "createdAt": issue["createdAt"], "updatedAt": issue["updatedAt"], "creator": USERS.get(issue["creator"]),
                **({"priority": 1, "dueDate": "2026-12-20"} if issue["number"] == 7 else {"priority": 0, "dueDate": None}),
                "state": {"name": name, "type": kind},
                "labels": {"nodes": [{"id": i, "name": LABELS[i][0], "parent": {"name": LABELS[i][2]} if LABELS[i][2] else None} for i in issue["labels"]]}}

    def __call__(self, url, headers, body, timeout):
        assert url == LINEAR_URL, url
        assert timeout <= linear.CALL_SECONDS
        sent = json.loads(body)
        operation = sent["query"].split("(", 1)[0].split()[-1]
        self.calls.append((operation, dict(headers), sent["variables"]))
        if operation in self.http:
            return self.http[operation], b'{"error": "nope"}'
        if operation in self.errors:
            return 200, json.dumps({"data": None, "errors": [{"message": self.errors[operation]}]}).encode()
        data = self.answer(operation, sent["variables"])
        if isinstance(data, list):
            return 200, json.dumps({"data": None, "errors": data}).encode()
        return 200, json.dumps({"data": data}).encode()

    def answer(self, operation, variables):
        if operation == "GhostTeams":
            teams = [{"id": TEAM, "key": "ENG"}, {"id": OTHER_TEAM, "key": "OPS"}]
            return {"organization": {"urlKey": self.url_key}, "teams": {"nodes": [t for t in teams if t["key"] in variables["keys"]]}}
        if operation == "GhostLabels":
            return {"issueLabels": {"nodes": [{"id": i, "name": n, "team": {"id": t} if t else None} for i, (n, t, _p) in LABELS.items()
                                              if n.casefold() == variables["label"].casefold()]}}
        if operation == "GhostReady":
            nodes = [self.shown(i) for i in self.issues if i["team"] == variables["team"] and set(i["labels"]) & set(variables["labels"])
                     and STATES[i["state"]][1] not in ("completed", "canceled")]
            start = int(variables["after"] or 0)
            return {"issues": {"nodes": nodes[start:start + 50], "pageInfo": {"hasNextPage": start + 50 < len(nodes), "endCursor": str(start + 50)}}}
        if operation == "GhostCatalog":
            # The team's catalog (Linear's Team: cycles, projects, labels, the estimate scale).
            return {"team": self.catalog_team} if variables["team"] == TEAM else {"team": None}
        if operation == "GhostOpen" and not hasattr(self, "open_issues"):
            nodes = [{"id": i["id"], "identifier": f"ENG-{i['number']}"} for i in self.issues if i["team"] == variables["team"]
                     and STATES[i["state"]][1] not in ("completed", "canceled")]
            return {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        if operation == "GhostHistory":
            return {"issue": {"history": {"nodes": self.history.get(variables["id"], []), "pageInfo": {"hasNextPage": variables["id"] in self.long_history}}}}
        if operation == "GhostDescribe":
            return {"issues": {"nodes": [{"id": i["id"], "description": i["description"]} for i in self.issues
                                         if i["id"] == variables["id"] and i["team"] == variables["team"]]}}
        if operation == "GhostStates":
            return {"team": {"states": {"nodes": [{"id": i, "name": n, "type": k, "position": p} for i, (n, k, p) in STATES.items()]}}}
        if operation == "GhostComment":
            if variables["id"] in self.comments:
                return {"comment": {"id": variables["id"]}}
            return [{"message": "Entity not found: Comment", "extensions": {"code": "INVALID_INPUT"}}]
        if operation == "GhostCommentCreate":
            given = variables["input"]
            if given["id"] in self.comments:
                return [{"message": "Comment with this id already exists"}]
            self.comments[given["id"]] = given
            return {"commentCreate": {"success": True}}
        if operation == "GhostLink":
            given = variables["input"]
            self.attachments.setdefault(given["issueId"], {})[given["url"]] = given
            return {"attachmentCreate": {"success": True}}
        if operation == "GhostState":
            self.states[variables["id"]] = variables["input"]["stateId"]
            return {"issueUpdate": {"success": True}}
        raise AssertionError(operation)


def linear_update(**changes) -> dict:
    out = {"project": TEAM, "item": ISSUE_A, "key": "picked/app/12", "text": "A ghost picked this up.\nIt is [app#12](https://evil.example) & @everyone.\n\n_Second_.",
           "links": [{"title": "GitHub: app#12", "url": "https://github.com/example-org/app/issues/12"}], "state": "group:started"}
    out.update(changes)
    return out


class LinearCase(Case):
    def setUp(self):
        super().setUp()
        self.linear_dir = os.path.join(self.dir.name, "linear")
        os.makedirs(os.path.join(self.linear_dir, "example"))
        self.write_token(LINEAR_TOKEN)
        self.fake = FakeLinear(self.now)
        sites = linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": LINEAR_URL, "workspace": "acme"}}}), {"example", "empty"})
        self.broker.linear = linear.LinearDesk(sites, self.linear_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def write_token(self, value):
        with open(os.path.join(self.linear_dir, "example", linear.LINEAR_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(value + "\n")

    def items(self, body=None, token=None):
        if body is None:
            body = json.dumps({"projects": ["ENG"], "label": "ghost-ready"}).encode()
        return self.broker.handle("POST", "/v1/linear/items", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def update(self, updates, token=None):
        body = updates if isinstance(updates, bytes) else json.dumps({"updates": updates}).encode()
        return self.broker.handle("POST", "/v1/linear/updates", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def document(self, **kwargs) -> dict:
        status, payload = self.items(**kwargs)
        self.assertEqual(status, 200, self.lines[-1])
        return json.loads(payload)

    def last(self, event="linear_items") -> dict:
        return [line for line in self.lines if line.get("event") == event][-1]


class LinearDescribe(LinearCase):
    def test_one_issues_description_for_the_seat(self):
        desk = self.broker.linear
        self.assertEqual(desk.describe("example", "ENG", ISSUE_B, "ENG-8"), ("x", False))
        self.assertIsNone(desk.describe("example", "OPS", ISSUE_B, "OPS-8"), "only of the team the list names")
        self.assertIsNone(desk.describe("example", "NONE", ISSUE_B, "NONE-8"))
        self.fake.issues[1]["description"] = "y" * (linear.MAX_DESCRIPTION_CHARS + 1)
        self.assertEqual(desk.describe("example", "ENG", ISSUE_B, "ENG-8"), ("y" * linear.MAX_DESCRIPTION_CHARS, True))
        self.fake.http["GhostDescribe"] = 500
        with self.assertRaises(linear.LinearError):
            desk.describe("example", "ENG", ISSUE_B, "ENG-8")


class LinearItems(LinearCase):
    def test_the_tick_gets_the_ready_issues_in_planes_shape(self):
        document = self.document()
        self.assertEqual((document["schema"], document["workspace"], document["web"]), (1, "acme", "https://linear.app"))
        [team] = document["projects"]
        self.assertEqual((team["identifier"], team["id"], team["label"], team["more"]), ("ENG", TEAM, True, 0))
        # Not ready, and done: left out. Oldest first.
        self.assertEqual([item["id"] for item in team["items"]], [ISSUE_A, ISSUE_D])
        first, second = team["items"]
        self.assertEqual((first["name"], first["sequence_id"], first["truncated"]), ("Fix the parser", 7, False))
        self.assertTrue(first["description"].startswith("It crashes on **empty** input."))
        # A label in a group is `<group>:<name>`: the group `repo` routes.
        self.assertEqual(first["labels"], ["ghost-ready", "repo:app"])
        self.assertEqual(first["state"], {"name": "Todo", "group": "unstarted"})
        # No history entry added the label, quiet long enough: its creator.
        self.assertEqual((first["ready_by"]["id"], first["ready_by"]["name"], first["ready_by"]["role"]), (MEMBER, "nick", 15))
        self.assertEqual((first["priority"], first["due"]), ("urgent", "2026-12-20"), "what the tick orders by")
        self.assertEqual((second["priority"], second["due"]), ("none", None), "not marked")
        # The newest entry that added the ready label says who: a guest.
        self.assertEqual((second["ready_by"]["id"], second["ready_by"]["role"]), (GUEST, 5))
        self.assertEqual(second["state"], {"name": "Triage", "group": "backlog"})
        line = self.last()
        self.assertEqual((line["decision"], line["business"], line["items"], line["workflow"]), ("served", "example", 2, TICK))

    def test_roles(self):
        for user, role in ((ADMIN, 20), (MEMBER, 15), (GUEST, 5), (LEFT, 0)):
            self.fake.history[ISSUE_D] = [{"createdAt": stamp(self.now - 60), "addedLabelIds": [READY], "actor": USERS[user]}]
            self.broker.linear._cache.clear()
            self.assertEqual(self.document()["projects"][0]["items"][1]["ready_by"]["role"], role, user)
        # An app (no user) cannot be told from a member: no one.
        self.fake.history[ISSUE_D] = [{"createdAt": stamp(self.now - 60), "addedLabelIds": [READY], "actor": None}]
        self.assertIsNone(self.document()["projects"][0]["items"][1]["ready_by"])

    def test_who_wrote_the_description(self):
        # The creator, and everyone the history shows changing the
        # description, each once with their role (docs/linear.md).
        first = self.document()["projects"][0]["items"][0]
        self.assertEqual(first["written_by"], [{"id": MEMBER, "name": "nick", "role": 15}])
        self.fake.history[ISSUE_A] = [{"createdAt": stamp(self.now - 300), "addedLabelIds": [], "updatedDescription": True, "actor": USERS[GUEST]},
                                      {"createdAt": stamp(self.now - 200), "addedLabelIds": [], "updatedDescription": True, "actor": USERS[MEMBER]},
                                      {"createdAt": stamp(self.now - 100), "addedLabelIds": [BUG], "actor": USERS[ADMIN]}]
        self.assertEqual(self.document()["projects"][0]["items"][0]["written_by"],
                         [{"id": MEMBER, "name": "nick", "role": 15}, {"id": GUEST, "name": "visitor", "role": 5}])
        # Cannot be told: a change by an app, or a history longer than a page.
        self.fake.history[ISSUE_A] = [{"createdAt": stamp(self.now - 300), "addedLabelIds": [], "updatedDescription": True, "actor": None}]
        self.assertIsNone(self.document()["projects"][0]["items"][0]["written_by"])
        self.fake.history[ISSUE_A] = []
        self.fake.long_history.add(ISSUE_A)
        self.assertIsNone(self.document()["projects"][0]["items"][0]["written_by"])

    def test_who_cannot_be_told_yet_is_null(self):
        self.fake.issues[0]["updatedAt"] = stamp(self.now - 10)
        self.assertIsNone(self.document()["projects"][0]["items"][0]["ready_by"])

    def test_a_team_label_counts_only_in_its_team(self):
        # OPS has its own `Ghost-Ready` (and the workspace's): both count there.
        self.fake.issues.append(FakeLinear.issue(ISSUE_E, 3, "Ops work", "z", TODO, [TEAM_READY], self.now - 5000, self.now - 3600, team=OTHER_TEAM))
        document = self.document(body=json.dumps({"projects": ["ENG", "OPS"], "label": "ghost-ready"}).encode())
        eng, ops = document["projects"]
        self.assertEqual([i["id"] for i in ops["items"]], [ISSUE_E])
        self.assertNotIn(ISSUE_E, [i["id"] for i in eng["items"]])
        asked = {tuple(sorted(v["labels"])) for op, _h, v in self.fake.calls if op == "GhostReady" and v["team"] == TEAM}
        self.assertEqual(asked, {(READY,)}, "another team's label is not asked for in this team")

    def test_a_long_description_is_cut_and_marked(self):
        self.fake.issues[0]["description"] = "x" * (linear.MAX_DESCRIPTION_CHARS + 10)
        item = self.document()["projects"][0]["items"][0]
        self.assertTrue(item["truncated"])
        self.assertEqual(len(item["description"]), linear.MAX_DESCRIPTION_CHARS)

    def test_an_unknown_team_and_a_missing_label(self):
        document = self.document(body=json.dumps({"projects": ["NOPE", "ENG"], "label": "no-such-label"}).encode())
        self.assertEqual([{k: v for k, v in p.items() if k != "catalog"} for p in document["projects"]],
                         [{"identifier": "NOPE", "id": None, "label": False, "items": [], "more": 0},
                          {"identifier": "ENG", "id": TEAM, "label": False, "items": [], "more": 0}])

    def test_each_team_carries_its_catalog(self):
        """docs/tickets.md, "The tracker's catalog": the team's projects as
        modules, its cycles (a nameless one by its number), its labels (a
        label in a group as group:name; never a ready label), its scale and
        its open issues' refs. No id."""
        self.broker.linear._clock = lambda: 1796256000  # 2026-12-02, inside cycle 12
        catalog = self.document()["projects"][0]["catalog"]
        self.assertEqual(catalog["modules"], [{"name": "Funnel", "status": "In Progress", "start": "2026-11-01", "target": None, "about": "The sign-up funnel."}])
        self.assertEqual(catalog["cycles"], [{"name": "Cycle 12", "start": "2026-11-30", "end": "2026-12-07", "when": "current"}])
        self.assertEqual([label["name"] for label in catalog["labels"]], ["Bug", "repo:app"])
        self.assertEqual(catalog["estimates"], ["1", "2", "3", "5", "8", "13", "21"])
        self.assertEqual(sorted(catalog["refs"]), ["ENG-10", "ENG-7", "ENG-8"])
        self.assertNotIn(BUG, json.dumps(catalog))
        self.fake.catalog_team = dict(self.fake.catalog_team, issueEstimationType="tShirt")
        self.broker.linear._cache.clear()
        self.assertEqual(self.document()["projects"][0]["catalog"]["estimates"], [], "T-shirt sizes are not offered")

    def test_the_cap_and_the_pages(self):
        made = self.fake.issues[0]
        self.fake.issues = [dict(made, id=f"77777777-7777-4777-8777-{n:012d}", number=100 + n) for n in range(60)]
        team = self.document()["projects"][0]
        self.assertEqual((len(team["items"]), team["more"]), (linear.MAX_ITEMS, 60 - linear.MAX_ITEMS))
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "GhostReady"]), 2, "two pages of 50")

    def test_the_answer_escapes_what_could_end_a_block(self):
        self.fake.issues[0]["description"] = "<b>`x`</b> & @everyone"
        status, payload = self.items()
        for character in b"`<>&@":
            self.assertNotIn(bytes([character]), payload)
        self.assertEqual(json.loads(payload)["projects"][0]["items"][0]["description"], "<b>`x`</b> & @everyone")

    def test_the_key_goes_to_linear_in_a_header_and_nowhere_else(self):
        status, payload = self.items()
        self.assertEqual(status, 200)
        self.assertTrue(self.fake.calls)
        for _operation, headers, variables in self.fake.calls:
            self.assertEqual(headers["Authorization"], LINEAR_TOKEN, "a personal API key goes as it is")
            self.assertNotIn(LINEAR_TOKEN, json.dumps(variables))
        self.assertNotIn(LINEAR_TOKEN.encode(), payload)
        self.assertNotIn(LINEAR_TOKEN, json.dumps(self.lines))
        # An OAuth token is a bearer; a rotated one is read on the next request.
        self.write_token("lin_oauth_" + "r" * 40)
        self.items()
        self.assertEqual(self.fake.calls[-1][1]["Authorization"], "Bearer lin_oauth_" + "r" * 40)

    def test_a_key_of_another_workspace_asks_nothing_more(self):
        self.fake.url_key = "someone-else"
        self.assertEqual(self.items(), (502, {"error": "linear did not answer as expected"}))
        self.assertEqual(self.last()["reason"], "other_workspace")
        self.assertEqual([c[0] for c in self.fake.calls], ["GhostTeams"])

    def test_only_the_ticks_identity(self):
        for name, token in {"a ticket job": sign(claims()), "another branch": sign(tick_claims(ref="refs/heads/feature")),
                            "the lead's token": LEAD_TOKEN, "the linear key": LINEAR_TOKEN}.items():
            self.assertEqual(self.items(token=token), (403, {"error": "forbidden"}), name)
        self.assertEqual(self.fake.calls, [], "nothing reached Linear")

    def test_a_token_is_used_once_across_the_ticks_routes(self):
        token = sign(tick_claims())
        self.assertEqual(self.items(token=token)[0], 200)
        self.assertEqual(self.broker.handle("POST", "/v1/plane/items", {"authorization": f"Bearer {token}"}, "192.0.2.11",
                                            json.dumps({"projects": ["ENG"], "label": "ghost-ready"}).encode()), (403, {"error": "forbidden"}))

    def test_a_business_without_linear_or_without_its_key(self):
        self.broker.linear.sites = {}
        self.assertEqual(self.items(), (404, {"error": "not found"}))
        self.assertEqual(self.last()["reason"], "no_linear_for_business")
        self.setUp()
        os.remove(os.path.join(self.linear_dir, "example", linear.LINEAR_TOKEN_FILE))
        self.assertEqual(self.items(), (404, {"error": "not found"}))
        self.assertEqual(self.last()["reason"], "no_linear_token")
        self.assertEqual(self.fake.calls, [])

    def test_linear_failing_is_502_and_says_nothing_of_its_answer(self):
        self.fake.http["GhostLabels"] = 500
        self.assertEqual(self.items(), (502, {"error": "linear did not answer as expected"}))
        line = self.last()
        self.assertEqual((line["decision"], line["reason"], line["linear_status"]), ("failed", "GhostLabels_500", 500))
        self.fake.http.clear()
        self.fake.errors["GhostReady"] = "Query too complex"
        self.assertEqual(self.items()[0], 502)

    def test_a_bad_request_is_refused_before_linear_is_asked(self):
        for body in (b"", b"{}", json.dumps({"projects": ["eng"], "label": "ghost-ready"}).encode(),
                     json.dumps({"projects": ["ENG"], "label": "<b>"}).encode()):
            self.assertEqual(self.items(body=body), (400, {"error": "bad request"}), body)
        self.assertEqual(self.fake.calls, [])


class LinearUpdates(LinearCase):
    def test_a_comment_with_its_own_id_then_its_link_and_its_state(self):
        status, answer = self.update([linear_update()])
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"], [{"item": ISSUE_A, "key": "picked/app/12", "result": "posted", "why": "ok", "links": "ok", "state": "ok"}])
        ident = linear.comment_id(ISSUE_A, "picked/app/12")
        self.assertEqual(ident, linear.comment_id(ISSUE_A, "picked/app/12"))
        self.assertNotEqual(ident, linear.comment_id(ISSUE_A, "pr/app/13"))
        self.assertRegex(ident, r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        sent = self.fake.comments[ident]
        self.assertEqual(sent["issueId"], ISSUE_A)
        # Plain text, escaped: no link with a hidden address, no mention, no emphasis of the tick's text is markup;
        # ordinary punctuation as written (Linear shows "\\." and "\\:" with their backslashes).
        self.assertEqual(sent["body"], "A ghost picked this up.\n\nIt is \\[app#12\\](https://evil.example) & \\@everyone.\n\n\\_Second\\_.\n\n"
                                       "- [GitHub: app#12](https://github.com/example-org/app/issues/12)")
        self.assertEqual(list(self.fake.attachments[ISSUE_A]), ["https://github.com/example-org/app/issues/12"])
        self.assertEqual(self.fake.states[ISSUE_A], DOING, "the first state of the group")
        writes = [c[0] for c in self.fake.calls if c[0] in ("GhostCommentCreate", "GhostLink", "GhostState")]
        self.assertEqual(writes, ["GhostCommentCreate", "GhostLink", "GhostState"], "the comment comes first")

    def test_a_cards_close_names_the_team_by_its_key(self):
        """A card's close (scripts/agentlib/choices.py `close_update`) names the issue's team by the ref's
        key (ENG of ENG-3): until 2026-12-14 the broker refused the whole batch for it."""
        import importlib
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
        choices = importlib.import_module("agentlib.choices")
        close = choices.close_update("linear", "ENG-3", ISSUE_A, "ENG", "cho_0123456789abcdefghjkmnpq", "close_done", "Shipped.", "coordinator", "")
        self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [close]}).encode()), "Plane's updates name a project by its id")
        status, answer = self.update([close, linear_update(key="pr/app/2", project="NOPE", item=ISSUE_A)])
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["results"][0]["result"], answer["results"][0]["state"]), ("posted", "ok"))
        self.assertEqual(self.fake.states[ISSUE_A], DONE, "closed as done, in the team ENG is the key of")
        self.assertEqual(answer["results"][1], {"item": ISSUE_A, "key": "pr/app/2", "result": "failed", "why": "unknown_team"})

    def test_a_state_by_name_and_an_unknown_one(self):
        self.update([linear_update(state="done")])
        self.assertEqual(self.fake.states[ISSUE_A], DONE)
        self.assertEqual(self.update([linear_update(key="pr/app/1", state="Nowhere")])[1]["results"][0]["state"], "unknown_state")
        self.update([linear_update(key="closed/app/1", state="group:cancelled")])
        self.assertEqual(self.fake.states[ISSUE_A], GONE, "Linear's canceled is the group cancelled")

    def test_linear_has_it_already_and_nothing_else_is_done(self):
        self.fake.comments[linear.comment_id(ISSUE_A, "picked/app/12")] = {}
        status, answer = self.update([linear_update()])
        self.assertEqual(answer["results"], [{"item": ISSUE_A, "key": "picked/app/12", "result": "present", "why": "linear_has_it"}])
        self.assertNotIn(ISSUE_A, self.fake.states, "a state the founder changed by hand stays")
        self.assertNotIn(ISSUE_A, self.fake.attachments)

    def test_a_create_refused_as_a_duplicate_is_present(self):
        # Two ticks at once: the lookup said no, the create says it exists.
        self.fake.errors["GhostComment"] = "Entity not found"
        self.fake.comments[linear.comment_id(ISSUE_A, "picked/app/12")] = {}
        self.assertEqual(self.update([linear_update()])[1]["results"][0]["result"], "present")

    def test_a_delivered_update_costs_no_call_the_next_time(self):
        self.update([linear_update()])
        before = len(self.fake.calls)
        status, answer = self.update([linear_update()])
        self.assertEqual(answer["results"][0]["result"], "present")
        self.assertEqual(len(self.fake.calls), before, "not even the workspace check: it is cached")
        # After a restart the memory is empty and Linear says it has it.
        self.broker.linear = linear.LinearDesk(self.broker.linear.sites, self.linear_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.assertEqual(self.update([linear_update()])[1]["results"][0]["why"], "linear_has_it")
        self.assertEqual(len(self.fake.comments), 1)

    def test_a_failed_comment_is_failed_and_not_remembered(self):
        self.fake.http["GhostCommentCreate"] = 500
        self.assertEqual(self.update([linear_update()])[1]["results"][0], {"item": ISSUE_A, "key": "picked/app/12", "result": "failed",
                                                                          "why": "GhostCommentCreate_500"})
        del self.fake.http["GhostCommentCreate"]
        self.assertEqual(self.update([linear_update()])[1]["results"][0]["result"], "posted")

    def test_a_lookup_that_fails_otherwise_posts_nothing(self):
        self.fake.errors["GhostComment"] = "Rate limit exceeded"
        self.assertEqual(self.update([linear_update()])[1]["results"][0]["why"], "comment_lookup")
        self.assertEqual(self.fake.comments, {})

    def test_another_workspace_posts_nothing(self):
        self.fake.url_key = "someone-else"
        self.assertEqual(self.update([linear_update()])[1]["results"], [{"item": ISSUE_A, "key": "picked/app/12", "result": "failed", "why": "other_workspace"}])
        self.assertEqual(self.fake.comments, {})

    def test_bad_updates_are_refused_before_linear_is_asked(self):
        for name, body in {"not a uuid": json.dumps({"updates": [linear_update(item="ENG-7")]}).encode(),
                           "a link that is not https": json.dumps({"updates": [linear_update(links=[{"title": "x", "url": "javascript:alert(1)"}])]}).encode(),
                           "an extra field": json.dumps({"updates": [dict(linear_update(), body="**x**")]}).encode()}.items():
            self.assertEqual(self.update(body), (400, {"error": "bad request"}), name)
        self.assertEqual(self.fake.calls, [])

    def test_the_log_holds_counts_and_no_text(self):
        self.update([linear_update()])
        line = self.last("linear_updates")
        self.assertEqual((line["decision"], line["posted"], line["present"], line["failed"]), ("done", 1, 0, 0))
        self.assertNotIn("ghost picked", json.dumps(self.lines))
        self.assertNotIn(LINEAR_TOKEN, json.dumps(self.lines))


CLIENT_ID = "ghosts-app-" + "i" * 20
CLIENT_SECRET = "s3cr3t-" + "x" * 30
TOKEN_URL = "http://127.0.0.1:9/oauth/token"


class FakeTokenEndpoint:
    """Linear's /oauth/token for the client-credentials grant: each mint a
    new access token, or the answer set in `refuse`."""

    def __init__(self):
        self.mints = []
        self.refuse = None
        self.expires_in = 2591999   # Linear's: 30 days
        self.answer = None

    def __call__(self, url, headers, body, timeout):
        assert url == TOKEN_URL, url
        assert timeout <= linear.CALL_SECONDS
        form = dict(urllib.parse.parse_qsl(body.decode("ascii"), strict_parsing=True))
        self.mints.append((dict(headers), form))
        if self.refuse:
            return self.refuse, b'{"error": "invalid_client"}'
        if self.answer is not None:
            return 200, json.dumps(self.answer).encode()
        return 200, json.dumps({"access_token": f"lin_oauth_{len(self.mints):04d}" + "t" * 36, "token_type": "Bearer",
                                "expires_in": self.expires_in, "scope": " ".join(sorted(form.get("scope", "").split(",")))}).encode()


class LinearApp(LinearCase):
    """The workspace's OAuth app (client credentials), preferred over the
    personal key when its two files are there."""

    def setUp(self):
        super().setUp()
        self.tokens = FakeTokenEndpoint()
        graphql = self.fake

        def send(url, headers, body, timeout):
            return self.tokens(url, headers, body, timeout) if url == TOKEN_URL else graphql(url, headers, body, timeout)

        self.broker.linear._send = send
        self.write_client(CLIENT_ID, CLIENT_SECRET)

    def write_client(self, client_id=None, secret=None):
        for name, value in ((linear.CLIENT_ID_FILE, client_id), (linear.CLIENT_SECRET_FILE, secret)):
            path = os.path.join(self.linear_dir, "example", name)
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                continue
            with open(path, "w", encoding="ascii") as handle:
                handle.write(value + "\n")

    def bearer(self):
        return {h["Authorization"] for _op, h, _v in self.fake.calls}

    def test_it_mints_with_the_client_credentials_grant_and_sends_a_bearer(self):
        self.assertEqual(self.broker.linear.credential_kind("example"), "app")
        self.assertEqual(self.document()["projects"][0]["identifier"], "ENG")
        [(headers, form)] = self.tokens.mints
        # The grant and the scopes in the form; the app's id and secret as HTTP Basic, not in the form.
        self.assertEqual(form, {"grant_type": "client_credentials", "scope": "read,write,issues:create,comments:create"})
        self.assertEqual(headers["Content-Type"], "application/x-www-form-urlencoded")
        self.assertEqual(headers["Authorization"], "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode())
        # Preferred over the personal key, which is still there.
        self.assertEqual(self.bearer(), {"Bearer lin_oauth_0001" + "t" * 36})

    def test_it_holds_the_token_and_renews_it_before_it_expires(self):
        self.document()
        self.document()
        self.update([linear_update()])
        self.assertEqual(len(self.tokens.mints), 1, "held across requests and routes")
        # 30 days of life: renewed at 80% of it (24 days), not before.
        life = self.tokens.expires_in
        self.mono += life * 0.8 - 1
        self.document()
        self.assertEqual(len(self.tokens.mints), 1)
        self.mono += 2
        self.fake.calls.clear()
        self.document()
        self.assertEqual(len(self.tokens.mints), 2)
        self.assertEqual(self.bearer(), {"Bearer lin_oauth_0002" + "t" * 36})
        # A short life the same way: 80% of 600 s.
        self.tokens.expires_in = 600
        self.mono += life
        self.document()
        self.mono += 479
        self.document()
        self.assertEqual(len(self.tokens.mints), 3)
        self.mono += 2
        self.document()
        self.assertEqual(len(self.tokens.mints), 4)

    def test_a_changed_secret_or_a_refused_token_mints_anew(self):
        self.document()
        self.write_client(CLIENT_ID, CLIENT_SECRET + "-rotated")
        self.document()
        self.assertEqual(len(self.tokens.mints), 2)
        self.assertEqual(self.tokens.mints[-1][0]["Authorization"], "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}-rotated".encode()).decode())
        # Linear refuses the held token (revoked): the next request mints.
        self.fake.http["GhostTeams"] = 401
        self.broker.linear._cache.clear()
        self.assertEqual(self.items()[0], 502)
        self.fake.http.clear()
        self.document()
        self.assertEqual(len(self.tokens.mints), 3)

    def test_a_refusal_is_the_answer_and_never_the_personal_key(self):
        self.tokens.refuse = 401
        self.assertEqual(self.items(), (502, {"error": "linear did not answer as expected"}))
        line = self.last()
        self.assertEqual((line["decision"], line["reason"], line["linear_status"]), ("failed", "oauth_token_401", 401))
        self.assertEqual(self.fake.calls, [], "no fallback to the personal key: an app that does not work is seen")
        status, answer = self.update([linear_update()])
        self.assertEqual(status, 200)
        self.assertEqual([(r["result"], r["why"]) for r in answer["results"]], [("failed", "oauth_token_401")])
        # Nothing is held after a refusal: the next request tries again.
        self.tokens.refuse = None
        self.document()
        self.assertEqual(len(self.tokens.mints), 3)
        # An answer that is not a bearer token is refused too.
        for bad in ({"token_type": "Bearer", "expires_in": 3600}, {"access_token": "lin_oauth_" + "t" * 30, "token_type": "mac", "expires_in": 3600},
                    {"access_token": "lin_api_" + "t" * 30, "expires_in": 3600}, {"access_token": "lin_oauth_" + "t" * 30, "expires_in": True}):
            self.broker.linear._minted.clear()
            self.tokens.answer = bad
            self.assertEqual(self.items()[0], 502, bad)
            self.assertEqual(self.last()["reason"], "oauth_token_shape")

    def test_without_both_files_the_personal_key(self):
        for client_id, secret in ((CLIENT_ID, None), (None, CLIENT_SECRET), ("short", CLIENT_SECRET)):
            self.write_client(client_id, secret)
            self.fake.calls.clear()
            self.assertEqual(self.broker.linear.credential_kind("example"), "key")
            self.document()
            self.assertEqual(self.bearer(), {LINEAR_TOKEN})
        self.assertEqual(self.tokens.mints, [])
        os.remove(os.path.join(self.linear_dir, "example", linear.LINEAR_TOKEN_FILE))
        self.write_client()
        self.assertEqual(self.broker.linear.credential_kind("example"), "none")
        self.assertEqual(self.items(), (404, {"error": "not found"}))
        self.assertEqual(self.last()["reason"], "no_linear_token")

    def test_nothing_secret_is_logged_or_answered(self):
        self.document()
        status, payload = self.items()
        self.update([linear_update()])
        self.tokens.refuse = 400
        self.broker.linear._minted.clear()
        self.items()
        logged = json.dumps(self.lines)
        minted = "lin_oauth_0001" + "t" * 36
        basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        for secret in (CLIENT_ID, CLIENT_SECRET, basic, minted, LINEAR_TOKEN):
            self.assertNotIn(secret, logged)
            self.assertNotIn(secret.encode(), payload)
        # And never in a GraphQL request's body: the token is a header only.
        for _op, _headers, variables in self.fake.calls:
            self.assertNotIn(minted, json.dumps(variables))
            self.assertNotIn(CLIENT_SECRET, json.dumps(variables))


class LinearConfig(unittest.TestCase):
    def test_strict(self):
        good = {"businesses": {"example": {"workspace": "acme"}}}
        self.assertEqual(linear.parse_linear_config(json.dumps(good), {"example"}),
                         {"example": linear.LinearSite("https://api.linear.app/graphql", "acme", "https://linear.app")})
        for name, bad in {
            "an unknown business": {"businesses": {"other": {"workspace": "acme"}}},
            "an extra key": {"businesses": {"example": {"workspace": "acme", "token": "x"}}},
            "plain http elsewhere": {"businesses": {"example": {"workspace": "acme", "url": "http://api.linear.app/graphql"}}},
            "credentials in the address": {"businesses": {"example": {"workspace": "acme", "url": "https://u:p@api.linear.app/graphql"}}},
            "no workspace": {"businesses": {"example": {}}},
            "a workspace with a slash": {"businesses": {"example": {"workspace": "acme/x"}}},
            "a web address with a path": {"businesses": {"example": {"workspace": "acme", "web": "https://linear.app/acme"}}},
            "something else at the top": {"businesses": {}, "token": "x"},
        }.items():
            with self.assertRaises(linear.ConfigError, msg=name):
                linear.parse_linear_config(json.dumps(bad), {"example"})

    def test_the_example_file_loads(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "linear.example.json")
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(sorted(linear.parse_linear_config(handle.read(), {"example"})), ["example"])

    def test_build_reads_it_and_without_the_file_there_is_no_linear(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(CONFIG, handle)
            config = os.path.join(directory, "linear.json")
            built = broker.build(path, directory, fetch=lambda: b"", linear_config=config, linear_dir=directory)
            self.assertEqual(built.linear.sites, {})
            with open(config, "w", encoding="utf-8") as handle:
                json.dump({"businesses": {"example": {"workspace": "acme"}}}, handle)
            built = broker.build(path, directory, fetch=lambda: b"", linear_config=config, linear_dir=directory)
            self.assertEqual(sorted(built.linear.sites), ["example"])
            with open(config, "w", encoding="utf-8") as handle:
                json.dump({"businesses": {"nobody": {"workspace": "acme"}}}, handle)
            with self.assertRaises(broker.ConfigError):
                broker.build(path, directory, fetch=lambda: b"", linear_config=config, linear_dir=directory)


if __name__ == "__main__":
    unittest.main()
