"""A ticket the broker creates carries Plane's own blocked-by relation
(control#5452): its Kind line's `blocked by A, B` (agentlib/
ticketstyle.py `document`) and its `waits-on: ticket <ref> done` lines are
posted as `blocked_by` relations right after the item is made, and read back.
A proposal in the intake gets them when it is accepted: Plane 1.5.1 relates no
item in its triage state.

The stand-in answers the relation routes as makeplane/plane v1.5.1 does
(read 2026-12-26 from https://github.com/makeplane/plane at tag v1.5.1,
apps/api/plane/api/views/issue.py:2493-2788 `IssueRelationListCreateAPIEndpoint`,
apps/api/plane/api/serializers/issue.py:565-593 `IssueRelationCreateSerializer`,
and apps/api/plane/db/models/issue.py:92-101 `IssueManager`):
- GET answers the relations grouped by type, `blocked_by` and `blocking` each
  a list of {project_id, issue_id};
- POST takes {"relation_type": one of eight choices, "issues": a non-empty
  list of UUIDs} (400 otherwise), looks the item up in the URL's project
  with `Issue.issue_objects`, which leaves out the triage state, so an item in
  the intake answers 404; it keeps only other items `issue_objects` has in
  the workspace, of any project, silently (no error for one in the intake or
  unknown: the real view filters, it never refuses them), keeps a pair once
  (`ignore_conflicts=True`) and answers 201.
The routes and verbs are held to broker/tests/plane_routes.py (`Plane151`).
broker/tests/plane_e2e_create_relations.py runs the same against the real
Plane 1.5.1 image in CI (broker/tests/plane_e2e.sh).
"""

import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
BROKER = os.path.join(HERE, "..", "broker")
if BROKER not in sys.path:
    sys.path.insert(0, BROKER)

import broker  # noqa: E402

# The route table every fake Plane is held to, loaded by its path so broker/tests is not put on sys.path
# (its test modules share names with this folder's).
_spec = importlib.util.spec_from_file_location("plane_routes_for_relations", os.path.join(BROKER, "tests", "plane_routes.py"))
plane_routes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plane_routes)

URL = "http://plane-api.plane:8000"
PREFIX = URL + "/api/v1/workspaces/acme/"
PROJECT = "11111111-1111-4111-8111-111111111111"
OTHER_PROJECT = "11111111-1111-4111-8111-111111111112"
ACCESS = "unit-test-plane-access-for-relations"
# serializers/issue.py:573-582 (`IssueRelationCreateSerializer.RELATION_TYPE_CHOICES`).
RELATION_TYPES = ("blocking", "blocked_by", "duplicate", "relates_to", "start_before", "start_after", "finish_before", "finish_after")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
NOW = 1797_500_000.0


class RelatingPlane(plane_routes.Plane151):
    """Plane 1.5.1's work items, intake and relations, as far as `create`
    and `_intake_fields` use them (see the module's docstring)."""

    def __init__(self):
        self.items = {}            # id: {"project", "sequence_id", "triage", "external_id", "description_html", "name"}
        self.relations = set()     # (issue, related) of relation_type blocked_by: `issue` is blocked by `related`
        self.calls = []
        self.fail_relations = None
        self.sequence = 0

    def add(self, project=PROJECT, triage=False, **more) -> dict:
        self.sequence += 1
        work_id = f"88888888-8888-4888-8888-{self.sequence:012d}"
        self.items[work_id] = dict({"id": work_id, "project": project, "sequence_id": self.sequence, "triage": triage, "external_id": None,
                                    "description_html": "<p></p>", "name": "x"}, **more)
        return self.items[work_id]

    def ref(self, held) -> str:
        return f"{'ACME' if held['project'] == PROJECT else 'OTHER'}-{held['sequence_id']}"

    def blocked_by(self, work_id) -> list:
        return sorted(related for issue, related in self.relations if issue == work_id)

    def __call__(self, method, url, headers, body, timeout):
        assert url.startswith(PREFIX), url
        route, _, query = url[len(PREFIX):].partition("?")
        self.calls.append((method, route))
        sent = json.loads(body) if body else None
        base = f"projects/{PROJECT}/"
        page = lambda rows: (200, json.dumps({"results": rows, "next_page_results": False}).encode())  # noqa: E731
        missing = (404, json.dumps({"error": "The required object does not exist."}).encode())
        if route == "projects/":
            return page([{"id": PROJECT, "identifier": "ACME"}, {"id": OTHER_PROJECT, "identifier": "OTHER"}])
        if route == base + "labels/" and method == "GET":
            return page([])
        if route == base + "labels/" and method == "POST":
            return 201, json.dumps({"id": "77777777-7777-4777-8777-%012d" % len(self.calls), "name": sent["name"]}).encode()
        if route == base + "work-items/" and method == "POST":
            for work_id, held in self.items.items():
                if held["external_id"] == sent.get("external_id"):
                    return 409, json.dumps({"error": "Issue with the same external id and external source already exists", "id": work_id}).encode()
            held = self.add(external_id=sent.get("external_id"), description_html=sent.get("description_html"), name=sent["name"])
            return 201, json.dumps({"id": held["id"], "sequence_id": held["sequence_id"], "name": held["name"]}).encode()
        if route == base + "work-items/" and method == "GET":
            wanted = dict(urllib.parse.parse_qsl(query)).get("external_id")
            found = next((held for held in self.items.values() if wanted and held["external_id"] == wanted), None)
            return (200, json.dumps({"id": found["id"], "sequence_id": found["sequence_id"]}).encode()) if found else missing
        if route == base + "intake-issues/" and method == "GET":
            return page([{"issue_detail": {k: v for k, v in held.items() if k != "triage"}, "status": -2}
                         for held in self.items.values() if held["triage"]])
        if route == base + "intake-issues/" and method == "POST":
            held = self.add(triage=True, description_html=sent["issue"]["description_html"], name=sent["issue"]["name"])
            return 201, json.dumps({"issue_detail": {"id": held["id"], "sequence_id": held["sequence_id"]}}).encode()
        if route.startswith("work-items/ACME-") and method == "GET":
            number = int(route.rstrip("/").rsplit("-", 1)[1])
            found = next((held for held in self.items.values() if held["project"] == PROJECT and held["sequence_id"] == number), None)
            return (200, json.dumps({k: v for k, v in found.items() if k != "triage"}).encode()) if found else missing
        for work_id, held in self.items.items():
            one = f"projects/{held['project']}/work-items/{work_id}/"
            if route == one and method == "PATCH":
                held.update({k: v for k, v in sent.items() if k == "external_id"})
                return 200, json.dumps({"id": work_id}).encode()
            if route == one and method == "GET":
                return 200, json.dumps({k: v for k, v in held.items() if k != "triage"}).encode()
            if route == one + "relations/" and method == "GET":
                return 200, json.dumps({
                    "blocking": [{"project_id": self.items[i]["project"], "issue_id": i} for i, r in sorted(self.relations) if r == work_id],
                    "blocked_by": [{"project_id": self.items[r]["project"], "issue_id": r} for i, r in sorted(self.relations) if i == work_id],
                    "duplicate": [], "relates_to": [], "start_after": [], "start_before": [], "finish_after": [], "finish_before": []}).encode()
            if route == one + "relations/" and method == "POST":
                # makeplane/plane v1.5.1 apps/api/plane/api/views/issue.py:2703-2788, line by line:
                if self.fail_relations:
                    return self.fail_relations, b'{"error": "nope"}'
                # :2710-2712, serializers/issue.py:565-593: relation_type one of the eight choices, issues a non-empty
                # list of UUIDs, both required; anything else 400 with the serializer's errors.
                errors = {}
                if not isinstance(sent, dict) or sent.get("relation_type") not in RELATION_TYPES:
                    errors["relation_type"] = ["\"%s\" is not a valid choice." % (sent or {}).get("relation_type")]
                issues = sent.get("issues") if isinstance(sent, dict) else None
                if not isinstance(issues, list) or not issues:
                    errors["issues"] = ["This field is required." if issues is None else "Ensure this field has at least 1 elements."]
                elif not all(isinstance(i, str) and UUID.fullmatch(i) for i in issues):
                    errors["issues"] = {str(n): ["Must be a valid UUID."] for n, i in enumerate(issues) if not (isinstance(i, str) and UUID.fullmatch(i))}
                if errors:
                    return 400, json.dumps(errors).encode()
                # :2716-2718: the item must be in the URL's project (the route above is the item's own project, so an item
                # of another project never reaches here: 404) and `Issue.issue_objects`, which leaves out the triage state
                # (db/models/issue.py:92-101): an item in the intake answers 404.
                if held["triage"]:
                    return missing
                # :2721-2730: blocking, start_after and finish_after are stored reversed; the other items are filtered to
                # `Issue.issue_objects` of the workspace (any project, never the triage state), silently: an unknown or
                # intake id is no error. :2732-2746: a pair is kept once (`ignore_conflicts=True`). :2788: 201.
                kept = [i for i in issues if i in self.items and not self.items[i]["triage"]]
                reverse = sent["relation_type"] in ("blocking", "start_after", "finish_after")
                for other in kept:
                    if sent["relation_type"] in ("blocked_by", "blocking"):
                        self.relations.add((other, work_id) if reverse else (work_id, other))
                return 201, json.dumps([{"id": i, "relation_type": sent["relation_type"]} for i in kept]).encode()
        return missing


def created(text="", doc=None, key="lead/" + "a" * 32, intake=False) -> dict:
    body = {"items": [dict({"key": key, "project": "ACME", "title": "Show the export's end", "text": text, "labels": [], "assignee": "",
                            "link": None, "intake": intake}, **({"doc": doc} if doc else {}))]}
    (item,) = broker.parse_create_request(json.dumps(body).encode())
    return item


def doc_blocked_by(*refs) -> dict:
    """A ticket's document as agentlib/ticketstyle.py `document` renders its
    `blocked_by`: a fact of its Kind detail."""
    return {"sections": [{"heading": "What this is", "text": "The export has no end check."}],
            "details": [{"label": "Done when", "text": "the export page shows Finished."},
                        {"label": "Kind", "text": "fix; about 20 changed lines; blocked by " + ", ".join(refs) + "; labels engine"}]}


class StandIn(unittest.TestCase):
    """The stand-in refuses what Plane 1.5.1 refuses (the module's docstring cites where)."""

    def post(self, plane, work_id, body, project=PROJECT):
        return plane("POST", f"{PREFIX}projects/{project}/work-items/{work_id}/relations/", {}, json.dumps(body).encode(), 5)

    def test_it_refuses_what_the_real_view_refuses(self):
        plane = RelatingPlane()
        item, other, waiting = plane.add(), plane.add(project=OTHER_PROJECT), plane.add(triage=True)
        for body in ({"issues": [other["id"]]}, {"relation_type": "blocks", "issues": [other["id"]]}, {"relation_type": "blocked_by"},
                     {"relation_type": "blocked_by", "issues": []}, {"relation_type": "blocked_by", "issues": ["ACME-1"]}):
            self.assertEqual(self.post(plane, item["id"], body)[0], 400, body)
        self.assertEqual(self.post(plane, item["id"], {"relation_type": "blocked_by", "issues": [other["id"]]}, project=OTHER_PROJECT)[0], 404,
                         "the item under another project's address")
        self.assertEqual(self.post(plane, waiting["id"], {"relation_type": "blocked_by", "issues": [other["id"]]})[0], 404, "an item in the intake")
        self.assertEqual(plane.relations, set())
        unknown = "99999999-9999-4999-8999-999999999999"
        status, raw = self.post(plane, item["id"], {"relation_type": "blocked_by", "issues": [other["id"], waiting["id"], unknown]})
        self.assertEqual((status, [r["id"] for r in json.loads(raw)]), (201, [other["id"]]),
                         "another project's item is related; an intake or unknown id is left out silently, as the real view filters")
        self.assertEqual(self.post(plane, other["id"], {"relation_type": "blocking", "issues": [item["id"]]}, project=OTHER_PROJECT)[0], 201)
        self.assertEqual(plane.relations, {(item["id"], other["id"])}, "blocking is stored reversed, and a pair once")
        self.assertEqual(plane.refused, [])


class Blockers(unittest.TestCase):
    def test_the_kind_line_and_the_waits_on_lines_of_this_project_only(self):
        text = broker.create_text(created(text="waits-on: ticket ACME-9 done\nwaits-on: ticket OTHER-3 done\nwaits-on: pr app#4 merged",
                                          doc=doc_blocked_by("ACME-7", "app#12", "ACME-8")))
        self.assertEqual(broker.create_blockers(text, "ACME"), ["ACME-7", "ACME-8", "ACME-9"])
        self.assertEqual(broker.create_blockers("It depends on ACME-7 and is blocked by ACME-8 in words.", "ACME"), [],
                         "words alone stay the text's (grooming's fallback), never a relation made on a guess")
        self.assertEqual(broker.create_blockers("Kind: fix; blocked by ACME-7, ACME-7", "ACME"), ["ACME-7"], "once each")


class Created(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.dir.name, "example"))
        with open(os.path.join(self.dir.name, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(ACCESS + "\n")
        self.plane = RelatingPlane()
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": URL, "workspace": "acme"}}}), {"example"})
        self.desk = broker.PlaneDesk(sites, self.dir.name, send=self.plane, clock=lambda: NOW, monotonic=lambda: 100.0)

    def tearDown(self):
        self.dir.cleanup()

    def create(self, item) -> dict:
        (result,) = self.desk.create("example", [item], 10)
        self.assertEqual(self.plane.refused, [], "only routes and verbs Plane 1.5.1 serves")
        return result

    def test_a_ticket_with_blockers_carries_them_as_relations_from_the_start(self):
        first, second, third = self.plane.add(), self.plane.add(), self.plane.add()
        result = self.create(created(text=f"waits-on: ticket {self.plane.ref(third)} done", doc=doc_blocked_by(self.plane.ref(first), self.plane.ref(second))))
        self.assertEqual((result["result"], result.get("blocked_by")), ("created", "ok"), result)
        self.assertEqual(self.plane.blocked_by(result["id"]), sorted([first["id"], second["id"], third["id"]]))
        self.assertEqual([r for _i, r in self.plane.relations if r == result["id"]], [], "blocked by them, never blocking them")

    def test_more_than_ten_blockers_are_all_posted(self):
        blockers = [self.plane.add() for _ in range(12)]
        text = "\n".join(f"waits-on: ticket {self.plane.ref(held)} done" for held in blockers)
        result = self.create(created(text=text))
        self.assertEqual(result.get("blocked_by"), "ok", result)
        self.assertEqual(self.plane.blocked_by(result["id"]), sorted(held["id"] for held in blockers))

    def test_every_blocker_is_posted_however_many(self):
        blockers = [self.plane.add() for _ in range(25)]
        result = self.create(created(text="\n".join(f"waits-on: ticket {self.plane.ref(held)} done" for held in blockers)))
        self.assertEqual(result.get("blocked_by"), "ok", result)
        self.assertEqual(self.plane.blocked_by(result["id"]), sorted(held["id"] for held in blockers), "all 25, none cut")

    def test_an_unknown_ref_is_said_and_the_rest_posted(self):
        known = self.plane.add()
        result = self.create(created(doc=doc_blocked_by(self.plane.ref(known), "ACME-999")))
        self.assertEqual(result.get("blocked_by"), "unknown_ref", result)
        self.assertEqual(self.plane.blocked_by(result["id"]), [known["id"]])

    def test_a_blocker_plane_leaves_out_is_said_never_claimed(self):
        waiting = self.plane.add(triage=True)          # a proposal still in the intake: Plane posts it nowhere, and says nothing
        result = self.create(created(doc=doc_blocked_by(self.plane.ref(waiting))))
        self.assertEqual(result.get("blocked_by"), "not_kept", result)
        self.assertEqual(self.plane.blocked_by(result["id"]), [])

    def test_a_ticket_without_blockers_makes_no_relation_call(self):
        result = self.create(created(text="Nothing waits."))
        self.assertNotIn("blocked_by", result)
        self.assertFalse([c for c in self.plane.calls if c[1].endswith("/relations/")])

    def test_a_failed_first_post_is_made_good_when_the_tick_sends_it_again(self):
        blocker = self.plane.add()
        item = created(doc=doc_blocked_by(self.plane.ref(blocker)))
        self.plane.fail_relations = 500
        first = self.create(item)
        self.assertEqual((first["result"], first.get("blocked_by")), ("created", "failed_500"), first)
        self.assertEqual(self.plane.blocked_by(first["id"]), [])
        self.plane.fail_relations = None
        again = self.create(item)
        self.assertEqual((again["result"], again.get("blocked_by")), ("present", "ok"), "its key is known, its relations are not: read and posted")
        self.assertEqual(self.plane.blocked_by(first["id"]), [blocker["id"]])

    def test_a_present_item_is_read_and_nothing_is_written_twice(self):
        blocker = self.plane.add()
        item = created(doc=doc_blocked_by(self.plane.ref(blocker)))
        first = self.create(item)
        self.assertEqual(first.get("blocked_by"), "ok")
        mark = len(self.plane.calls)
        again = self.create(item)
        self.assertEqual((again["result"], again.get("blocked_by")), ("present", "ok"))
        self.assertFalse([c for c in self.plane.calls[mark:] if c[0] in ("POST", "PATCH")], "known in this process: read, nothing written")
        self.assertIn(("GET", f"projects/{PROJECT}/work-items/{first['id']}/relations/"), self.plane.calls[mark:], "read from Plane, never from memory")
        # A fresh broker (a restart): Plane says it has the key (409); its relations are read, nothing posted.
        self.desk = broker.PlaneDesk(self.desk.sites, self.dir.name, send=self.plane, clock=lambda: NOW, monotonic=lambda: 100.0)
        mark = len(self.plane.calls)
        later = self.create(item)
        self.assertEqual((later["result"], later.get("blocked_by")), ("present", "ok"), later)
        self.assertFalse([c for c in self.plane.calls[mark:] if c == ("POST", f"projects/{PROJECT}/work-items/{first['id']}/relations/")])
        self.assertIn(("GET", f"projects/{PROJECT}/work-items/{first['id']}/relations/"), self.plane.calls[mark:])

    def test_a_blocker_made_since_is_related_on_the_same_send_again(self):
        item = created(text="waits-on: ticket ACME-3 done")
        first = self.create(item)
        self.assertEqual(first.get("blocked_by"), "unknown_ref", first)
        while self.plane.sequence < 3:
            self.plane.add()                       # ACME-2, ACME-3 (the ticket itself is ACME-1)
        again = self.create(item)
        self.assertEqual((again["result"], again.get("blocked_by")), ("present", "ok"), again)
        self.assertEqual(self.plane.blocked_by(first["id"]), [next(i for i, h in self.plane.items.items() if h["sequence_id"] == 3)])

    def test_a_blocker_out_of_the_intake_since_is_related_on_the_same_send_again(self):
        waiting = self.plane.add(triage=True)
        item = created(doc=doc_blocked_by(self.plane.ref(waiting)))
        first = self.create(item)
        self.assertEqual(first.get("blocked_by"), "not_kept", first)
        waiting["triage"] = False                  # accepted
        again = self.create(item)
        self.assertEqual((again["result"], again.get("blocked_by")), ("present", "ok"), again)
        self.assertEqual(self.plane.blocked_by(first["id"]), [waiting["id"]])

    def test_a_relation_a_person_removed_is_never_reported_ok_from_memory(self):
        blocker = self.plane.add()
        item = created(doc=doc_blocked_by(self.plane.ref(blocker)))
        first = self.create(item)
        self.assertEqual(first.get("blocked_by"), "ok")
        self.plane.relations.clear()               # removed in Plane's Relations panel
        mark = len(self.plane.calls)
        again = self.create(item)
        self.assertEqual((again["result"], again.get("blocked_by")), ("present", "ok"), again)
        self.assertEqual(self.plane.blocked_by(first["id"]), [blocker["id"]], "posted again, because Plane no longer listed it")
        posts = [c for c in self.plane.calls[mark:] if c == ("POST", f"projects/{PROJECT}/work-items/{first['id']}/relations/")]
        self.assertEqual(len(posts), 1)

    def test_a_present_item_asked_with_other_blockers_gets_those(self):
        one, two = self.plane.add(), self.plane.add()
        first = self.create(created(doc=doc_blocked_by(self.plane.ref(one))))
        again = self.create(created(doc=doc_blocked_by(self.plane.ref(one), self.plane.ref(two))))
        self.assertEqual((again["result"], again.get("blocked_by")), ("present", "ok"), again)
        self.assertEqual(self.plane.blocked_by(first["id"]), sorted([one["id"], two["id"]]))

    def test_a_proposal_gets_its_blockers_when_it_is_accepted(self):
        blocker = self.plane.add()
        result = self.create(created(doc=doc_blocked_by(self.plane.ref(blocker)), intake=True))
        self.assertEqual((result["result"], result.get("blocked_by")), ("created", "on_accept"), result)
        self.assertFalse([c for c in self.plane.calls if c[0] == "POST" and c[1].endswith("/relations/")], "Plane would answer 404 in the intake")
        self.plane.items[result["id"]]["triage"] = False          # accepted: Plane moves it to the project's default state
        deadline = 100.0 + broker.PLANE_DEADLINE_SECONDS
        said = self.desk._intake_fields("example", self.desk.sites["example"], ACCESS, PROJECT, result["id"], deadline)
        self.assertEqual(said, {"blocked_by": "ok"}, said)
        self.assertEqual(self.plane.blocked_by(result["id"]), [blocker["id"]])


if __name__ == "__main__":
    unittest.main()
