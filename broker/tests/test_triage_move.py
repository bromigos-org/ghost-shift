"""A proposal moved out of the owner's intake (docs/lead.md, "A lane checked
again"; broker.py `PlaneDesk._move_from_intake`): an ordinary item in its
lane under the same key, with the intake copy's name and text, one comment,
and the intake copy removed by its creator; nothing lost or made twice
whatever step a tick dies at; a proposal a person decided left alone.

A stand-in Plane (makeplane/plane 1.5.1's routes, as test_assignment's) on
no network: projects, labels, the intake, work items keyed by external id,
comments keyed the same way, and the intake's delete, which only the item's
creator (or an admin) may do."""

import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402

URL = "https://plane.example.test"
PROJECT = "11111111-1111-4111-8111-111111111111"
SHARED, GHOST = "shared-token-" + "s" * 30, "ghost-token-" + "g" * 30
KEY = "ghost/9100/author/1"


class Plane:
    def __init__(self):
        self.intake, self.items, self.labels, self.comments, self.calls = [], {}, {}, {}, []
        self.creator_of = {}
        self.refuse_delete = 0
        self.admin = False              # the shared account a project admin (Bromigos's), or a member
        self.sequence = 60

    def file_intake(self, key=KEY, name="Add a test for empty input", by=GHOST, status=-2, external=True):
        self.sequence += 1
        work = f"aaaaaaaa-aaaa-4aaa-8aaa-{self.sequence:012d}"
        detail = {"id": work, "name": name, "description_html": f"<p>Why.</p><p>Key: {key}</p>", "sequence_id": self.sequence, "labels": []}
        if external:
            detail.update(external_source="ghosts", external_id=key)
        self.intake.append({"id": f"bbbbbbbb-bbbb-4bbb-8bbb-{self.sequence:012d}", "status": status, "issue": work, "issue_detail": detail})
        self.creator_of[work] = by
        return work

    def all_items(self):
        return [entry["issue_detail"] for entry in self.intake] + list(self.items.values())

    def __call__(self, method, url, headers, body, timeout):
        path = url.split("/api/v1/workspaces/acme/", 1)[1]
        route, _, query = path.partition("?")
        token = headers.get("X-Api-Key")
        self.calls.append((method, route, token))
        sent = json.loads(body) if body else {}
        page = lambda rows: (200, json.dumps({"results": rows, "next_page_results": False}).encode())  # noqa: E731
        base = f"projects/{PROJECT}/"
        if route == "projects/":
            return page([{"id": PROJECT, "identifier": "ACME", "name": "Acme"}])
        if route == "members/":
            return 200, b"[]"
        if route == base + "labels/":
            if method == "POST":
                label = f"cccccccc-cccc-4ccc-8ccc-{len(self.labels) + 1:012d}"
                self.labels[label] = sent["name"]
                return 201, json.dumps({"id": label, "name": sent["name"]}).encode()
            return page([{"id": i, "name": n} for i, n in self.labels.items()])
        if route == base + "intake-issues/":
            return page(self.intake)
        if route == base + "work-items/" and method == "GET":
            wanted = dict(urllib.parse.parse_qsl(query))
            if "external_id" in wanted:
                found = [d for d in self.all_items() if d.get("external_id") == wanted["external_id"] and d.get("external_source") == "ghosts"]
                return (200, json.dumps(found[0]).encode()) if found else (404, b'{"error": "not found"}')
            return page(list(self.items.values()))
        if route == base + "work-items/" and method == "POST":
            for detail in self.all_items():
                if detail.get("external_id") == sent["external_id"]:
                    return 409, json.dumps({"id": detail["id"]}).encode()
            self.sequence += 1
            work = f"dddddddd-dddd-4ddd-8ddd-{self.sequence:012d}"
            self.items[work] = dict(sent, id=work, sequence_id=self.sequence)
            self.creator_of[work] = token
            return 201, json.dumps(self.items[work]).encode()
        for detail in self.all_items():
            item = f"{base}work-items/{detail['id']}/"
            if route == item and method == "PATCH":
                detail.update(sent)
                return 200, json.dumps(detail).encode()
            if route == item and method == "GET":
                return 200, json.dumps(detail).encode()
            if route == item + "comments/" and method == "GET":
                return page([{"external_source": "ghosts", "external_id": k} for k, c in self.comments.items() if c["on"] == detail["id"]])
            if route == item + "comments/":
                if sent["external_id"] in self.comments:
                    return 409, b'{"error": "exists"}'
                self.comments[sent["external_id"]] = dict(sent, on=detail["id"], by=token)
                return 201, b"{}"
        for entry in list(self.intake):
            if route == f"{base}intake-issues/{entry['issue']}/" and method == "PATCH":
                if token != SHARED:
                    return 403, b'{"error": "Only admin or creator can update the work item"}'
                if self.admin:                                  # Plane: only a project admin's status change is kept
                    entry["status"] = sent["status"]
                    if sent["status"] == 1:
                        entry["issue_detail"]["state"] = "default"
                return 200, json.dumps(entry).encode()
            if route == f"{base}intake-issues/{entry['issue']}/" and method == "DELETE":
                if self.refuse_delete or token != self.creator_of.get(entry["issue"]):
                    return self.refuse_delete or 403, b'{"error": "Only admin or creator can delete the work item"}'
                self.intake.remove(entry)
                return 204, b""
        return 404, b'{"error": "not found"}'


class Moving(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "example", "ghosts"))
        with open(os.path.join(self.dir.name, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(SHARED + "\n")
        with open(os.path.join(self.dir.name, "example", "ghosts", "fandroid"), "w", encoding="ascii") as handle:
            handle.write(GHOST + "\n")
        self.plane = Plane()
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example"})
        self.desk = broker.PlaneDesk(sites, self.dir.name, send=self.plane, clock=lambda: 1800000000.0, monotonic=lambda: 0.0)

    def move(self, lane="for:coordinator", key=KEY, as_="fandroid", at="20261130200000", copy=None):
        update = {"project": "ACME", "item": f"key:{key}", "key": f"lane/{lane.split(':')[-1]}/{at}", "as": as_, "lane": lane,
                  "text": "Moved out of the owner's intake to the coordinator: it is a kind of change the coordinator handles (release).",
                  "links": [], "state": ""}
        if copy:
            update["intake_copy"] = copy
        (parsed,) = broker.parse_plane_updates(json.dumps({"updates": [update]}).encode())
        return self.desk.updates("example", [parsed])[0]

    def comments_on(self, work):
        return [c["comment_html"] for c in self.plane.comments.values() if c["on"] == work]

    def test_as_a_project_admin_it_is_accepted_in_place(self):
        """Bromigos's account is BROMI's admin: the intake's own accept, read
        back; the same item, number and link; its lane label and one comment."""
        self.plane.admin = True
        old = self.plane.file_intake()
        self.plane.intake[0]["issue_detail"]["labels"] = ["eeeeeeee-eeee-4eee-8eee-000000000001"]      # a person's label stays
        result = self.move()
        self.assertEqual((result["result"], result["why"], result["intake"], result["from"], result["ref"]), ("posted", "moved", "accepted", "ACME-61", "ACME-61"))
        self.assertEqual(self.plane.items, {}, "no second ticket")
        (entry,) = self.plane.intake
        self.assertEqual((entry["status"], entry["issue"], entry["issue_detail"]["external_id"], entry["issue_detail"]["state"]), (1, old, KEY, "default"))
        self.assertEqual(sorted(self.plane.labels.get(label, label) for label in entry["issue_detail"]["labels"]),
                         ["eeeeeeee-eeee-4eee-8eee-000000000001", "for:coordinator"])
        (said,) = self.comments_on(old)
        self.assertIn("Moved out of the owner&#x27;s intake to the coordinator", said)
        self.assertNotIn("This was", said, "the same number")
        again = self.move()
        self.assertEqual((again["result"], len(self.plane.comments), self.plane.items), ("present", 1, {}), "nothing twice")
        names, refs, moved = self.desk._pending_intake("example", self.desk.sites["example"], SHARED, PROJECT, "ACME", 1e18)
        self.assertEqual((refs, moved), ({}, []), "no longer waiting, and no move of numbers to write down")

    def test_one_a_person_accepted_is_left_alone(self):
        self.plane.file_intake(status=1)
        self.plane.admin = True
        self.assertEqual(self.move()["why"], "decided")
        self.assertEqual(self.plane.comments, {})

    def test_as_a_member_the_accept_is_not_taken_and_it_is_re_made(self):
        self.plane.file_intake()
        result = self.move()
        self.assertEqual((result["in_place"], result["intake"], result["from"], result["ref"]), ("not_taken", "kept", "ACME-61", "ACME-62"))
        self.assertEqual(self.plane.intake[0]["status"], -2, "Plane kept it pending: never said done")

    def test_moved_to_an_ordinary_item_and_the_intake_copy_kept_naming_it(self):
        """The default (`keep`): the old number stays a page that leads to
        the new one, and the new one says which number it was."""
        old = self.plane.file_intake()
        self.plane.intake[0]["issue_detail"]["name"] = "Add a test for empty input (renamed by a person)"
        result = self.move()
        self.assertEqual((result["result"], result["why"], result["intake"], result["from"], result["ref"]), ("posted", "moved", "kept", "ACME-61", "ACME-62"))
        (new,) = self.plane.items.values()
        self.assertEqual((new["external_id"], new["name"]), (KEY, "Add a test for empty input (renamed by a person)"), "the same key, the text as it is now")
        self.assertIn(f"Key: {KEY}", new["description_html"])
        self.assertEqual(sorted(self.plane.labels[label] for label in new["labels"]), ["agent-filed", "for:coordinator"])
        (said,) = self.comments_on(new["id"])
        self.assertIn("Moved out of the owner&#x27;s intake to the coordinator", said)
        self.assertIn("This was ACME-61 in the intake.", said)
        (entry,) = self.plane.intake
        self.assertEqual((entry["issue"], entry["issue_detail"]["external_id"]), (old, KEY + broker.INTAKE_COPY))
        self.assertEqual([self.plane.labels[label] for label in entry["issue_detail"]["labels"]], ["moved"], "in no lane and no one's Needs you")
        notes = self.comments_on(old)
        self.assertTrue(any("Moved to ACME-62, where it continues. This copy stays so that every link to ACME-61 still leads there." in n for n in notes),
                        notes)
        self.assertEqual([c for c in self.plane.calls if c[0] == "DELETE"], [], "nothing removed by default")

    def test_a_lookup_by_the_key_lands_on_the_new_item_not_the_old_copy(self):
        old = self.plane.file_intake()
        self.move()
        (new,) = self.plane.items.values()
        body = {"updates": [{"project": "ACME", "item": f"key:{KEY}", "key": "triage/accept", "text": "Accepted by the lead.", "links": [], "state": "",
                             "lane": "none"}]}
        (update,) = broker.parse_plane_updates(json.dumps(body).encode())
        result = self.desk.updates("example", [update])[0]
        self.assertEqual(result["result"], "posted")
        self.assertTrue(any("Accepted by the lead." in c for c in self.comments_on(new["id"])))
        self.assertFalse(any("Accepted by the lead." in c for c in self.comments_on(old)))

    def test_with_remove_the_creator_removes_the_copy(self):
        old = self.plane.file_intake()
        result = self.move(copy="remove")
        self.assertEqual((result["intake"], result["from"], result["ref"]), ("removed", "ACME-61", "ACME-62"))
        self.assertEqual(self.plane.intake, [])
        self.assertEqual([c for c in self.plane.calls if c[0] == "DELETE"], [("DELETE", f"projects/{PROJECT}/intake-issues/{old}/", GHOST)],
                         "removed by its creator, the ghost that filed it")
        (said,) = self.comments_on(next(iter(self.plane.items)))
        self.assertIn("This was ACME-61 in the intake.", said)

    def test_with_remove_a_copy_plane_will_not_remove_is_kept(self):
        old = self.plane.file_intake(by="a person's token")
        result = self.move(copy="remove")
        self.assertEqual(result["intake"], "kept_403")
        (entry,) = self.plane.intake
        self.assertEqual([self.plane.labels[label] for label in entry["issue_detail"]["labels"]], ["moved"])
        self.assertTrue(any("only its creator or an admin can remove it" in n for n in self.comments_on(old)))

    def test_the_same_move_again_makes_nothing_twice(self):
        self.plane.file_intake()
        self.move()
        again = self.move()
        self.assertEqual(again["result"], "posted")
        self.assertEqual((len(self.plane.items), len([c for c in self.plane.comments.values() if c["on"] in self.plane.items])), (1, 1), "one item, one comment")
        self.move(copy="remove")
        self.assertEqual(len(self.plane.items), 1)

    def test_a_tick_that_died_mid_move_finishes_it(self):
        # Died after giving up the key, before making the ordinary item.
        self.plane.file_intake()
        self.plane.intake[0]["issue_detail"]["external_id"] = KEY + broker.INTAKE_COPY
        self.assertEqual(self.move()["intake"], "kept")
        self.assertEqual([v["external_id"] for v in self.plane.items.values()], [KEY])
        # Died after making it, before marking the intake copy.
        other = "ghost/9100/author/2"
        self.plane.file_intake(key=other)
        self.plane.intake[-1]["issue_detail"]["external_id"] = other + broker.INTAKE_COPY
        self.plane.items["dddddddd-dddd-4ddd-8ddd-000000000999"] = {"id": "dddddddd-dddd-4ddd-8ddd-000000000999", "external_id": other,
                                                                    "external_source": "ghosts", "sequence_id": 99, "name": "n", "labels": []}
        result = self.move(key=other)
        self.assertEqual((result["intake"], result["ref"]), ("kept", "ACME-99"))
        self.assertEqual(sorted(v["external_id"] for v in self.plane.items.values()), [KEY, other], "no second item")

    def test_one_filed_before_external_ids_is_found_by_its_key_line(self):
        self.plane.file_intake(external=False)
        self.assertEqual(self.move()["intake"], "kept")
        self.assertEqual([v["external_id"] for v in self.plane.items.values()], [KEY])

    def test_a_proposal_a_person_decided_is_left_alone(self):
        self.plane.file_intake(status=1)
        result = self.move()
        self.assertEqual((result["result"], result["why"]), ("present", "decided"))
        self.assertEqual((self.plane.items, self.plane.comments), ({}, {}))

    def test_the_tick_is_told_what_waits_and_what_moved(self):
        self.plane.file_intake()
        self.plane.file_intake(key="ghost/9100/author/2", status=1)
        self.plane.file_intake(key="ghost/9100/author/3", external=False)
        site = self.desk.sites["example"]
        names, refs, moved = self.desk._pending_intake("example", site, SHARED, PROJECT, "ACME", 1e18)
        self.assertEqual((len(names), refs, moved), (2, {KEY: "ACME-61"}, []))
        self.move()
        for entry in self.plane.intake:
            entry["issue_detail"]["updated_at"] = "2027-01-15T07:00:00Z"
        names, refs, moved = self.desk._pending_intake("example", site, SHARED, PROJECT, "ACME", 1e18)
        self.assertEqual((refs, moved), ({}, [{"key": KEY, "from": "ACME-61", "to": "ACME-64"}]), "moved: no longer waiting; both numbers said")
        fresh = broker.PlaneDesk(self.desk.sites, self.dir.name, send=self.plane, clock=lambda: 1800000000.0, monotonic=lambda: 0.0)
        self.assertEqual(fresh._pending_intake("example", site, SHARED, PROJECT, "ACME", 1e18)[2], [{"key": KEY, "from": "ACME-61", "to": "ACME-64"}],
                         "a restarted broker reads the move from the kept copy")

    def test_only_a_lane_label_and_a_known_copy_rule_are_taken(self):
        for lane in ("queued", "for:lead", "for:coordinator", "needs-owner", "none"):
            body = {"updates": [{"project": "ACME", "item": f"key:{KEY}", "key": "lane/x/1", "lane": lane, "text": "t", "links": [], "state": ""}]}
            self.assertIsNotNone(broker.parse_plane_updates(json.dumps(body).encode()), lane)
        for bad in ({"lane": "ghost-ready"}, {"lane": "for:lead", "intake_copy": "shred"}):
            body = {"updates": [{"project": "ACME", "item": f"key:{KEY}", "key": "lane/x/1", "text": "t", "links": [], "state": "", **bad}]}
            self.assertIsNone(broker.parse_plane_updates(json.dumps(body).encode()), bad)


if __name__ == "__main__":
    unittest.main()
