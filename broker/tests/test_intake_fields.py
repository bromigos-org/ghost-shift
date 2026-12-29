"""A proposal's fields applied once it is accepted (ticket 365; broker.py
`intake_fields_html`, `intake_fields`, `PlaneDesk._intake_fields`).

Plane's intake form takes only words, so the module, priority, due date and
parent a proposal is filed with are written as lines right above its key line,
and applied when the lead, triage or a person's card accepts it: by the
intake's own accept, by a move out of the intake in place, or on the item it is
re-made as. Never over a person's choice. The stand-in Plane is
test_triage_move's, with modules, a parent looked up by its number, and the
intake's create route."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_triage_move as moving  # noqa: E402

PROJECT, KEY = moving.PROJECT, moving.KEY
MODULE, OTHER = "99999999-9999-4999-8999-000000000001", "99999999-9999-4999-8999-000000000002"
PARENT = "ffffffff-ffff-4fff-8fff-000000000012"


class Plane(moving.Plane):
    def __init__(self):
        super().__init__()
        self.members = {MODULE: [], OTHER: []}           # module: the items in it

    def __call__(self, method, url, headers, body, timeout):
        path = url.split("/api/v1/workspaces/acme/", 1)[1]
        route = path.partition("?")[0]
        sent = json.loads(body) if body else {}
        page = lambda rows: (200, json.dumps({"results": rows, "next_page_results": False}).encode())  # noqa: E731
        base = f"projects/{PROJECT}/"
        if route == base + "modules/":
            return page([{"id": MODULE, "name": "Ghost Shift", "description": ""}, {"id": OTHER, "name": "Desk", "description": ""}])
        for module, items in self.members.items():
            if route == f"{base}modules/{module}/module-issues/":
                self.calls.append((method, route, headers.get("X-Api-Key")))
                if method == "POST":
                    items.extend(sent["issues"])
                    return 201, b"{}"
                return page([{"issue": work} for work in items])
        if route == "work-items/ACME-12/":
            return 200, json.dumps({"id": PARENT, "project": PROJECT}).encode()
        if route == base + "intake-issues/" and method == "POST":
            self.sequence += 1
            work = f"aaaaaaaa-aaaa-4aaa-8aaa-{self.sequence:012d}"
            detail = dict(sent["issue"], id=work, sequence_id=self.sequence, labels=[])
            self.intake.append({"id": f"bbbbbbbb-bbbb-4bbb-8bbb-{self.sequence:012d}", "status": -2, "issue": work, "issue_detail": detail})
            self.creator_of[work] = headers.get("X-Api-Key")
            return 201, json.dumps(self.intake[-1]).encode()
        return super().__call__(method, url, headers, body, timeout)


FIELDS = "<p>Module: Ghost Shift</p><p>Priority: high</p><p>Due: 2026-12-31</p><p>Parent: ACME-12</p>"


class Lines(unittest.TestCase):
    def test_written_in_order_and_read_back(self):
        fields = {"parent": "ACME-12", "due": "2026-12-31", "module": "Ghost Shift", "priority": "high"}
        self.assertEqual(broker.intake_fields_html(fields), FIELDS)
        self.assertEqual(broker.intake_fields(f"<p>Why.</p>{FIELDS}<p>Key: {KEY}</p>"), fields)
        self.assertEqual(broker.intake_fields(f"<h3>Why</h3><p>w</p>{FIELDS}<p><sub>For the system: key {KEY}</sub></p>"), fields, "a document's footer")

    def test_a_cycle_an_estimate_and_priority_none_are_not_held(self):
        self.assertEqual(broker.intake_fields_html({"cycle": "next", "estimate": "3", "priority": "none"}), "")

    def test_only_lines_right_above_the_key_line_count(self):
        """A `Priority:` line in the proposal's own words is never a field."""
        self.assertEqual(broker.intake_fields(f"<p>Priority: urgent</p><p>Why.</p><p>Key: {KEY}</p>"), {})
        self.assertEqual(broker.intake_fields("<p>Module: Ghost Shift</p>"), {}, "no key line")
        self.assertEqual(broker.intake_fields(f"<p>Priority: urgent</p><p>Why.</p><p>Module: Desk</p><p>Key: {KEY}</p>"), {"module": "Desk"})

    def test_a_line_a_person_made_wrong_is_left_out(self):
        said = broker.intake_fields(f'<p class="x">Module: Desk</p><p>Due: 31 Dec</p><p>Priority: soon</p><p>Parent: acme</p><p>Key: {KEY}</p>')
        self.assertEqual(said, {"module": "Desk"})


class Accepting(unittest.TestCase):
    move = moving.Moving.move            # triage's move out of the intake, as a lane update

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "example", "ghosts"))
        with open(os.path.join(self.dir.name, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(moving.SHARED + "\n")
        self.plane = Plane()
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": moving.URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example"})
        self.desk = broker.PlaneDesk(sites, self.dir.name, send=self.plane, clock=lambda: 1800000000.0, monotonic=lambda: 0.0)

    def file(self, fields, doc=False):
        item = {"key": KEY, "project": "ACME", "title": "Add a test for empty input", "text": "Why it matters.", "labels": [], "assignee": "",
                "link": None, "fields": fields, "intake": True}
        if doc:
            item["doc"] = {"sections": [{"heading": "What this is", "text": "Why it matters."}], "details": [{"label": "Priority", "text": "urgent"}]}
        (parsed,) = broker.parse_create_request(json.dumps({"items": [item]}).encode())
        (result,) = self.desk.create("example", [parsed], 10)
        self.assertEqual(result["result"], "created", result)
        return result["id"]

    def accept(self, work, key="card/accept/1"):
        body = {"updates": [{"project": PROJECT, "item": work, "key": key, "text": "Accepted.", "links": [], "state": "", "intake": "accept"}]}
        (update,) = broker.parse_plane_updates(json.dumps(body).encode())
        return self.desk.updates("example", [update])[0]

    def detail(self, work):
        return next(d for d in self.plane.all_items() if d["id"] == work)

    def test_filed_with_its_fields_as_lines_above_the_key(self):
        work = self.file({"module": "Ghost Shift", "priority": "high", "cycle": "next"})
        description = self.detail(work)["description_html"]
        self.assertTrue(description.endswith(f"<p>Module: Ghost Shift</p><p>Priority: high</p><p>Key: {KEY}</p>"), description)
        self.assertEqual(self.plane.members, {MODULE: [], OTHER: []}, "nothing applied while it waits")
        self.assertNotIn("priority", {k for k, v in self.detail(work).items() if v != "none"})

    def test_a_document_proposal_keeps_its_footer_last(self):
        work = self.file({"module": "Ghost Shift"}, doc=True)
        description = self.detail(work)["description_html"]
        self.assertTrue(description.endswith(f"<p>Module: Ghost Shift</p><p><sub>For the system: key {KEY}</sub></p>"), description)
        self.assertEqual(broker.intake_fields(description), {"module": "Ghost Shift"}, "its details' Priority line is no field")

    def test_accepted_from_a_card_the_fields_are_applied(self):
        self.plane.admin = True
        work = self.file({"module": "Ghost Shift", "priority": "high", "due": "2026-12-31", "parent": "ACME-12"})
        result = self.accept(work)
        self.assertEqual((result["result"], result["intake"]), ("posted", "ok"))
        self.assertEqual(result["fields"], {"module": "ok", "priority": "ok", "due": "ok", "parent": "ok"})
        self.assertEqual(self.plane.members[MODULE], [work])
        detail = self.detail(work)
        self.assertEqual((detail["priority"], detail["target_date"], detail["parent"]), ("high", "2026-12-31", PARENT))

    def test_a_persons_choice_is_never_replaced(self):
        self.plane.admin = True
        work = self.file({"module": "Ghost Shift", "priority": "high", "due": "2026-12-31"})
        self.plane.members[OTHER].append(work)
        self.detail(work).update(priority="low", target_date="2027-01-05")
        result = self.accept(work)
        self.assertEqual(result["fields"], {"module": "unchanged", "priority": "unchanged", "due": "unchanged"})
        self.assertEqual((self.plane.members[MODULE], self.detail(work)["priority"], self.detail(work)["target_date"]), ([], "low", "2027-01-05"))

    def test_an_unknown_module_is_said_never_made(self):
        self.plane.admin = True
        work = self.file({"module": "Nowhere"})
        self.assertEqual(self.accept(work)["fields"], {"module": "unknown_module"})

    def test_not_taken_or_declined_nothing_is_applied(self):
        work = self.file({"module": "Ghost Shift"})
        self.assertEqual(self.accept(work)["intake"], "not_taken", "a member's accept Plane did not keep")
        self.assertEqual(self.plane.members[MODULE], [])
        self.plane.admin = True
        body = {"updates": [{"project": PROJECT, "item": work, "key": "card/decline/1", "text": "No.", "links": [], "state": "", "intake": "decline"}]}
        (update,) = broker.parse_plane_updates(json.dumps(body).encode())
        self.assertNotIn("fields", self.desk.updates("example", [update])[0])
        self.assertEqual(self.plane.members[MODULE], [])

    def test_a_proposal_without_fields_says_none(self):
        self.plane.admin = True
        work = self.file({})
        self.assertNotIn("fields", self.accept(work))

    def test_moved_in_place_by_triage_the_fields_are_applied(self):
        self.plane.admin = True
        work = self.file({"module": "Ghost Shift", "priority": "high"})
        result = self.move(lane="queued")
        self.assertEqual((result["why"], result["intake"]), ("moved", "accepted"))
        self.assertEqual(result["fields"], {"module": "ok", "priority": "ok"})
        self.assertEqual((self.plane.members[MODULE], self.detail(work)["priority"]), ([work], "high"))

    def test_re_made_as_an_ordinary_item_the_new_one_gets_them(self):
        old = self.file({"module": "Ghost Shift", "due": "2026-12-31"})
        result = self.move(lane="queued")
        (new,) = self.plane.items.values()
        self.assertEqual((result["intake"], result["fields"]), ("kept", {"module": "ok", "due": "ok"}))
        self.assertEqual((self.plane.members[MODULE], new["target_date"]), ([new["id"]], "2026-12-31"))
        self.assertNotIn(old, self.plane.members[MODULE], "the intake copy stays out of the line of work")
        self.move(lane="queued")
        self.assertEqual(self.plane.members[MODULE], [new["id"]], "once")


if __name__ == "__main__":
    unittest.main()
