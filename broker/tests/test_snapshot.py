"""POST /v1/plane/snapshot and /v1/linear/snapshot (docs/schedules.md,
`tracker-read`): a read-only view of the business's tracker for a
schedule's observe job, and for nobody else."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import test_broker  # noqa: E402
from test_broker import LEAD_TOKEN, MEMBER, PLANE_TOKEN, PLANE_URL, PROJECT, FakePlane, claims, sign, stamp, tick_claims  # noqa: E402
from test_linear import LINEAR_TOKEN, LINEAR_URL, TEAM, FakeLinear  # noqa: E402
from test_observe import observe_claims  # noqa: E402

DOING, DONE = test_broker.DOING, test_broker.DONE


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class SnapshotPlane(FakePlane):
    """FakePlane's work items with assignees, update times and descriptions in the list."""

    def __init__(self, now):
        super().__init__(now)
        self.items[0].update(assignees=[MEMBER], updated_at=stamp(now - 60), description_html="<p>It crashes on <b>empty</b> input &amp; more.</p><p>" + "x" * 3000 + "</p>")
        self.items[1].update(assignees=["not-a-member"], updated_at=stamp(now - 30), description_html="<p>Second @everyone `code`</p>")
        self.items[3].update(updated_at=stamp(now - 7200))


class Case(test_broker.Case):
    def ask(self, route, body, token=None, authorization=None):
        token = token or sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        return self.broker.handle("POST", route, {"authorization": authorization or f"Bearer {token}"}, "192.0.2.50", json.dumps(body).encode())


class PlaneSnapshot(Case):
    def setUp(self):
        super().setUp()
        self.plane_dir = os.path.join(self.dir.name, "plane")
        os.makedirs(os.path.join(self.plane_dir, "example"))
        with open(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(PLANE_TOKEN + "\n")
        self.fake = SnapshotPlane(self.now)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example", "empty"})
        self.broker.plane = broker.PlaneDesk(sites, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def snapshot(self, **kwargs):
        return self.ask("/v1/plane/snapshot", {"projects": ["ACME"], "documents": ""}, **kwargs)

    def test_the_open_items_newest_first_as_plain_text(self):
        status, payload = self.snapshot()
        self.assertEqual(status, 200, self.lines[-1])
        document = json.loads(payload)
        self.assertEqual((document["schema"], document["kind"], document["workspace"], document["documents"]), (1, "plane", "acme", []))
        [project] = document["projects"]
        # Done is left out; the newest change first.
        self.assertEqual([item["ref"] for item in project["items"]], ["ACME-8", "ACME-7", "ACME-10"])
        second, first = project["items"][0], project["items"][1]
        self.assertEqual(first["url"], "https://plane.example/acme/browse/ACME-7/")
        self.assertEqual((first["title"], first["state"], first["group"], first["assignees"]), ("Fix the parser", "Todo", "unstarted", ["nick"]))
        self.assertTrue(first["text"].startswith("It crashes on empty input & more."))
        self.assertEqual((len(first["text"]), first["truncated"]), (broker.MAX_SNAPSHOT_TEXT_CHARS, True))
        self.assertEqual(second["assignees"], [], "a name that is not a member's is left out")
        self.assertEqual(second["labels"], ["repo:app"])
        for character in b"`<>&@":
            self.assertNotIn(bytes([character]), payload)
        line = [entry for entry in self.lines if entry.get("event") == "plane_snapshot"][-1]
        self.assertEqual((line["decision"], line["items"], line["business"]), ("served", 3, "example"))
        self.assertNotIn("parser", json.dumps(self.lines))
        self.assertNotIn(PLANE_TOKEN, json.dumps(self.lines))

    def test_an_item_the_system_made_carries_its_key(self):
        """Its identity: a person may rename or rewrite it, the key stays."""
        self.fake.items[0].update(external_source="ghosts", external_id="schedule/tool-coverage/46371261711/3", name="Renamed by a person")
        self.fake.items[1].update(external_source="linear", external_id="someone-elses")
        self.fake.items[3].update(external_source="ghosts", external_id="bad key with spaces")
        items = {i["ref"]: i for i in json.loads(self.snapshot()[1])["projects"][0]["items"]}
        self.assertEqual(items["ACME-7"]["key"], "schedule/tool-coverage/46371261711/3")
        self.assertIsNone(items["ACME-8"]["key"], "another source's id is not our key")
        self.assertIsNone(items["ACME-10"]["key"], "a key of another shape is left out")

    def test_it_writes_nothing(self):
        self.snapshot()
        self.assertEqual({method for method, *_ in self.fake.calls}, {"GET"})

    def test_only_a_schedules_observe_job(self):
        for token in (sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)), sign(claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)),
                      sign(observe_claims(environment="agent-account-1"))):
            self.assertEqual(self.snapshot(token=token), (403, {"error": "forbidden"}))
        self.assertEqual(self.snapshot(authorization=f"Bearer {LEAD_TOKEN}"), (403, {"error": "forbidden"}))
        token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(self.snapshot(token=token)[0], 200)
        self.assertEqual(self.snapshot(token=token)[0], 403, "once per token")
        self.assertEqual([c for c in self.fake.calls if "work-items" in c[1]].__len__() > 0, True)

    def test_a_request_is_strict(self):
        for body in ({"projects": ["ACME"]}, {"projects": [], "documents": ""}, {"projects": ["acme"], "documents": ""},
                     {"projects": ["ACME"], "documents": "<x>"}, {"projects": ["ACME"], "documents": "", "label": "x"}):
            self.now += 1
            self.assertEqual(self.ask("/v1/plane/snapshot", body)[0], 400, body)

    def test_no_plane_no_snapshot(self):
        os.remove(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE))
        self.assertEqual(self.snapshot()[0], 404)
        self.broker.plane = broker.PlaneDesk()
        self.now += 1
        self.assertEqual(self.snapshot()[0], 404)

    def test_an_unknown_project_is_empty(self):
        document = json.loads(self.ask("/v1/plane/snapshot", {"projects": ["NOPE"], "documents": "Meetings"})[1])
        self.assertEqual(document["projects"], [{"identifier": "NOPE", "id": None, "items": [], "more": 0}])
        self.assertEqual(document["documents_note"], "Plane's pages are not read")

    def test_the_owners_requests_of_any_state_only_when_asked(self):
        """`asks`: every item whose description quotes the owner, done ones too,
        with the quoted line and its date; none when not asked for."""
        self.fake.items[2].update(updated_at=stamp(self.now - 10), created_at=stamp(self.now - 86400),
                                  description_html='<p>Why: the owner, 2026-12-02: "add X11 support for the OS."</p><p>If accepted: more</p>')
        self.fake.items[1].update(description_html="<p>Why: the owner: lighter themes, without animations. Then more.</p>")
        self.assertNotIn("asks", json.loads(self.snapshot()[1]), "not asked, not read")
        self.now += 1
        status, payload = self.ask("/v1/plane/snapshot", {"projects": ["ACME"], "documents": "", "asks": True})
        self.assertEqual(status, 200, self.lines[-1])
        document = json.loads(payload)
        self.assertEqual([(a["ref"], a["group"], a["quote"], a["date"]) for a in document["asks"]],
                         [("ACME-9", "completed", "add X11 support for the OS.", "2026-12-02"),
                          ("ACME-8", "unstarted", "lighter themes, without animations.", None)])
        self.assertEqual(document["asks_more"], 0)
        done = document["asks"][0]
        self.assertEqual((done["title"], done["url"]), ("Done already", "https://plane.example/acme/browse/ACME-9/"))
        self.assertNotIn("ACME-9", [i["ref"] for i in document["projects"][0]["items"]], "the open items are as before")
        line = [entry for entry in self.lines if entry.get("event") == "plane_snapshot"][-1]
        self.assertEqual(line["asks"], 2)
        self.assertNotIn("X11", json.dumps(self.lines), "the log has counts, never the words")
        self.assertEqual({method for method, *_ in self.fake.calls}, {"GET"})
        for body in ({"projects": ["ACME"], "documents": "", "asks": "yes"}, {"projects": ["ACME"], "documents": "", "asks": 1}):
            self.now += 1
            self.assertEqual(self.ask("/v1/plane/snapshot", body)[0], 400, body)

    def test_owner_quote(self):
        self.assertEqual(broker.owner_quote('Why:  the owner, 2026-12-02, looking at the board: "what can we do to not get stuck" and more'),
                         ("2026-12-02", "what can we do to not get stuck"))
        self.assertEqual(broker.owner_quote("Why: the owner, 2026-12-01, asked whether ghosts need cleanup jobs. They don't."),
                         ("2026-12-01", "asked whether ghosts need cleanup jobs."))
        self.assertEqual(broker.owner_quote("the owner: “a Lite theme”"), (None, "a Lite theme"))
        for text in ("", "the owner of the repository said so", "nobody quoted"):
            self.assertIsNone(broker.owner_quote(text), text)
        long = broker.owner_quote('the owner, 2026-12-02: "' + "word " * 100 + '"')[1]
        self.assertLessEqual(len(long), broker.MAX_ASK_QUOTE_CHARS)
        self.assertTrue(long.endswith("…"))

    def test_plain_text(self):
        self.assertEqual(broker.plain_text("<p>a</p><p>b<br>c</p>"), ("a\nb\nc", False))
        self.assertEqual(broker.plain_text("<script>x</script>&lt;b&gt;"), ("x<b>", False))
        self.assertEqual(broker.plain_text("y" * 10, 4), ("yyyy", True))


class OpenLinear(FakeLinear):
    def answer(self, operation, variables):
        if operation == "GhostOpen":
            nodes = []
            for issue in self.issues:
                shown = self.shown(issue)
                if issue["team"] != variables["team"] or shown["state"]["type"] in ("completed", "canceled"):
                    continue
                shown.update(identifier=f"ENG-{issue['number']}", url=f"https://linear.app/acme/issue/ENG-{issue['number']}/x",
                             assignee={"name": "Nick", "displayName": "nick"} if issue["number"] == 7 else None)
                nodes.append(shown)
            return {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        if operation == "GhostDocuments":
            assert variables["project"] == "Founders meetings"
            return {"documents": {"nodes": [{"id": "77777777-7777-4777-8777-777777777777", "title": "Founders call 2026-11-29",
                                             "url": "https://linear.app/acme/document/call-2026-11-29", "updatedAt": "2026-11-29T20:00:00.000Z",
                                             "content": "## Notes\n" + "n" * 2000}]}}
        return super().answer(operation, variables)


class LinearSnapshot(Case):
    def setUp(self):
        super().setUp()
        self.linear_dir = os.path.join(self.dir.name, "linear")
        os.makedirs(os.path.join(self.linear_dir, "example"))
        with open(os.path.join(self.linear_dir, "example", linear.LINEAR_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(LINEAR_TOKEN + "\n")
        self.fake = OpenLinear(self.now)
        sites = linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": LINEAR_URL, "workspace": "acme"}}}), {"example", "empty"})
        self.broker.linear = linear.LinearDesk(sites, self.linear_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def test_the_open_issues_and_the_meetings_documents(self):
        status, payload = self.ask("/v1/linear/snapshot", {"projects": ["ENG"], "documents": "Founders meetings"})
        self.assertEqual(status, 200, self.lines[-1])
        document = json.loads(payload)
        [team] = document["projects"]
        self.assertEqual(sorted(item["ref"] for item in team["items"]), ["ENG-10", "ENG-7", "ENG-8"], "done is left out")
        seven = next(item for item in team["items"] if item["ref"] == "ENG-7")
        self.assertEqual((seven["assignees"], seven["labels"], seven["url"]), (["nick"], ["ghost-ready", "repo:app"], "https://linear.app/acme/issue/ENG-7/x"))
        self.assertTrue(all(item["id"] is None or linear._UUID_RE.fullmatch(item["id"]) for item in team["items"]), "the id, by which the tick knows one it made")
        self.assertEqual(linear.issue_id("acme", "schedule/x/1/1"), "b3e0df79-01cb-4027-8cc8-2d82232b40ad",
                         "the same derivation as agentlib/trackerread.py linear_issue_id (tests/test_roadmap_planner.py holds it to this value)")
        [doc] = document["documents"]
        self.assertEqual((doc["title"], doc["url"], len(doc["text"]), doc["truncated"]),
                         ("Founders call 2026-11-29", "https://linear.app/acme/document/call-2026-11-29", linear.SNAPSHOT_TEXT_CHARS, True))
        operations = {c[0] for c in self.fake.calls}
        self.assertFalse(operations & {"GhostCommentCreate", "GhostLink", "GhostState"}, "read only")

    def test_the_owners_requests_are_not_read_from_linear(self):
        status, payload = self.ask("/v1/linear/snapshot", {"projects": ["ENG"], "documents": "", "asks": True})
        self.assertEqual(status, 200, self.lines[-1])
        document = json.loads(payload)
        self.assertEqual((document["asks"], document["asks_note"]), ([], "Linear's issues are not read for the owner's requests"))

    def test_another_workspace_reads_nothing(self):
        self.fake.url_key = "someone-else"
        self.assertEqual(self.ask("/v1/linear/snapshot", {"projects": ["ENG"], "documents": ""})[0], 502)
        self.assertNotIn("GhostOpen", {c[0] for c in self.fake.calls})


if __name__ == "__main__":
    unittest.main()
