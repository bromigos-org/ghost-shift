"""POST /v1/hub/mirror (docs/hub.md): an external ticket a ghost works on gets
one linked item in the business's internal ghost workspace, under the
business's privacy rule (link only unless the author is trusted and the
business copies bodies), assigned to the ghost, with the outcome said there;
for the tick's identity alone. Fakes for Linear and Plane, no network."""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import test_broker  # noqa: E402
from test_broker import PLANE_TOKEN, PLANE_URL, sign, tick_claims  # noqa: E402
from test_observe import observe_claims  # noqa: E402
import plane_routes  # noqa: E402

LINEAR_TOKEN = "lin_api_" + "k" * 40
LINEAR_URL = "http://127.0.0.1:9/graphql"
PROJECT = "11111111-1111-4111-8111-111111111111"
TRUSTED, STRANGER, APP = ("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa" + c for c in "123")
TICKET_A, TICKET_B, TICKET_GONE = ("66666666-6666-4666-8666-66666666666" + c for c in "abc")
SHARED, DEEPWIRE, OWNER = ("55555555-5555-4555-8555-55555555555" + c for c in "123")
MIRROR_LABEL, LINK_LABEL = "22222222-2222-4222-8222-222222222221", "22222222-2222-4222-8222-222222222222"
STARTED, CANCELLED = "44444444-4444-4444-8444-444444444441", "44444444-4444-4444-8444-444444444442"
POLICY = {"body": "full", "titles": "neutral", "trusted": [TRUSTED]}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class FakeLinear:
    def __init__(self):
        self.issues = {
            TICKET_A: {"id": TICKET_A, "identifier": "ENG-7", "title": "Fix the founders' export", "description": "Steps: open the export.", "priority": 2,
                       "url": "https://linear.app/acme/issue/ENG-7/x", "archivedAt": None, "creator": {"id": TRUSTED}, "state": {"type": "started"}},
            TICKET_B: {"id": TICKET_B, "identifier": "ENG-8", "title": "Customer jane@example.org cannot sign in",
                       "description": "Account 12345, email jane@example.org", "priority": 1, "url": "https://linear.app/acme/issue/ENG-8/y",
                       "archivedAt": None, "creator": {"id": STRANGER}, "state": {"type": "unstarted"}},
        }
        self.calls = []

        self.comments, self.links = {}, []

    def __call__(self, url, headers, body, timeout):
        sent = json.loads(body)
        query, variables = sent["query"], sent["variables"]
        # The ticket told where its ghost works (broker.py `_tell_ticket`).
        if "GhostTeams" in query:
            return 200, json.dumps({"data": {"organization": {"urlKey": "acme"}, "teams": {"nodes": []}}}).encode()
        if "GhostCommentCreate" in query:
            self.comments[variables["input"]["id"]] = (variables["input"]["issueId"], variables["input"]["body"])
            return 200, json.dumps({"data": {"commentCreate": {"success": True}}}).encode()
        if "GhostComment(" in query:
            found = {"id": variables["id"]} if variables["id"] in self.comments else None
            return 200, json.dumps({"data": {"comment": found}} if found else {"data": {"comment": None}, "errors": [{"message": "Entity not found"}]}).encode()
        if "GhostLink" in query:
            self.links.append((variables["input"]["issueId"], variables["input"]["url"]))
            return 200, json.dumps({"data": {"attachmentCreate": {"success": True}}}).encode()
        assert "GhostMirror" in query, query
        self.calls.append(variables)
        nodes = [self.issues[i] for i in variables["ids"] if i in self.issues]
        return 200, json.dumps({"data": {"viewer": {"id": APP}, "issues": {"nodes": nodes}}}).encode()


class FakePlane(plane_routes.Plane151):
    def __init__(self):
        self.items, self.comments, self.links, self.calls = {}, {}, {}, []
        self.next = 1

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, body))
        path = url[len(PLANE_URL + "/api/v1/workspaces/acme/"):]
        route, _, query = path.partition("?")
        data = json.loads(body) if body else None

        def page(results):
            return 200, json.dumps({"results": results, "next_page_results": False, "next_cursor": "500:1:0"}).encode()

        if route == "projects/":
            return page([{"id": PROJECT, "identifier": "GHOST"}])
        if route == "members/":
            return 200, json.dumps([{"id": SHARED, "display_name": "ghosts", "role": 15, "email": "bot_ghosts_acme@bots.invalid"},
                                    {"id": DEEPWIRE, "display_name": "Deepwire", "role": 15, "email": "bot_ghost_deepwire_acme@bots.invalid"},
                                    {"id": OWNER, "display_name": "owner", "role": 20, "email": "owner@example.org"}]).encode()
        if route == f"projects/{PROJECT}/labels/":
            return page([{"id": MIRROR_LABEL, "name": "mirror"}, {"id": LINK_LABEL, "name": "link-only"}])
        if route == f"projects/{PROJECT}/states/":
            return page([{"id": STARTED, "name": "In Progress", "group": "started", "sequence": 1},
                         {"id": CANCELLED, "name": "Cancelled", "group": "cancelled", "sequence": 2}])
        if route == f"projects/{PROJECT}/work-items/" and method == "GET":
            ext = dict(p.split("=", 1) for p in query.split("&"))
            found = next((i for i in self.items.values() if i["external_id"] == ext["external_id"] and i["external_source"] == ext["external_source"]), None)
            return (200, json.dumps(found).encode()) if found else (404, b'{"error": "not found"}')
        if route == f"projects/{PROJECT}/work-items/" and method == "PUT":
            return 405, b'{"detail": "Method \\"PUT\\" not allowed."}'   # Plane 1.5.1 routes no PUT here
        if route == f"projects/{PROJECT}/work-items/" and method == "POST":
            held = next((i for i in self.items.values() if i["external_id"] == data.get("external_id") and i["external_source"] == data.get("external_source")), None)
            if held:
                return 409, json.dumps({"error": "Issue with the same external id and external source already exists", "id": held["id"]}).encode()
            item = {**data, "id": f"77777777-7777-4777-8777-77777777777{self.next}", "sequence_id": self.next}
            self.next += 1
            self.items[item["id"]] = item
            return 201, json.dumps(item).encode()
        for item_id, item in self.items.items():
            base = f"projects/{PROJECT}/work-items/{item_id}/"
            if route == base and method == "PATCH":
                item.update(data)
                return 200, json.dumps(item).encode()
            if route == base + "comments/":
                if data["external_id"] in self.comments:
                    return 409, b'{"error": "exists"}'
                self.comments[data["external_id"]] = data
                return 201, b"{}"
            if route == base + "links/":
                self.links.setdefault(item_id, []).append(data["url"])
                return 201, b"{}"
        return 404, b'{"error": "not found"}'


def item(ticket=TICKET_A, key="picked/app/12", ghost="deepwire", state="group:started"):
    return {"item": ticket, "ghost": ghost, "key": key, "text": "A ghost picked this up: it works on it as acmeinc/app#12.",
            "links": [{"title": "GitHub: app#12", "url": "https://github.com/acmeinc/app/issues/12"}], "state": state}


class Mirror(test_broker.Case):
    def setUp(self):
        super().setUp()
        for kind, file, value in (("plane", broker.PLANE_TOKEN_FILE, PLANE_TOKEN), ("linear", linear.LINEAR_TOKEN_FILE, LINEAR_TOKEN)):
            os.makedirs(os.path.join(self.dir.name, kind, "example"))
            with open(os.path.join(self.dir.name, kind, "example", file), "w", encoding="ascii") as handle:
                handle.write(value + "\n")
        self.plane, self.linear = FakePlane(), FakeLinear()
        self.broker.plane = broker.PlaneDesk(broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme",
                                                                                                                 "web": "https://plane.example"}}}),
                                                                       {"example"}), os.path.join(self.dir.name, "plane"), send=self.plane,
                                             clock=lambda: self.now, monotonic=lambda: self.mono)
        self.broker.linear = linear.LinearDesk(linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": LINEAR_URL, "workspace": "acme"}}}),
                                                                         {"example"}), os.path.join(self.dir.name, "linear"), send=self.linear,
                                               clock=lambda: self.now, monotonic=lambda: self.mono)

    def mirror(self, items, policy=None, token=None, raw=None):
        body = raw if raw is not None else json.dumps({"source": "linear", "project": "GHOST", "policy": policy or POLICY, "items": items}).encode()
        return self.broker.handle("POST", "/v1/hub/mirror", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def mirrored_item(self, ticket):
        return next(i for i in self.plane.items.values() if i["external_id"] == ticket)

    def test_a_trusted_authors_ticket_is_copied_and_assigned_to_its_ghost(self):
        status, answer = self.mirror([item()])
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual([(r["result"], r["ref"]) for r in answer["results"]], [("mirrored", "GHOST-1")])
        mine = self.mirrored_item(TICKET_A)
        self.assertEqual((mine["external_source"], mine["name"], mine["priority"], mine["assignees"]), ("linear", "Fix the founders' export", "high",
                                                                                                         [DEEPWIRE]))
        self.assertIn("Steps: open the export.", mine["description_html"])
        self.assertEqual(mine["labels"], [MIRROR_LABEL])
        self.assertIn(f"{mine['id']}/picked/app/12", self.plane.comments)
        self.assertEqual(self.plane.links[mine["id"]], ["https://linear.app/acme/issue/ENG-7/x", "https://github.com/acmeinc/app/issues/12"])

    def test_the_ticket_is_told_its_item_once(self):
        status, answer = self.mirror([item()])
        self.assertEqual(status, 200, self.lines[-1])
        self.assertNotIn("url", answer["results"][0], "the answer to the tick keeps its shape")
        [(issue, body)] = self.linear.comments.values()
        self.assertEqual(issue, TICKET_A)
        self.assertIn("GHOST-1", body)
        self.assertEqual(self.linear.links, [(TICKET_A, "https://plane.example/acme/browse/GHOST-1/")])
        logged = self.lines[-1] if isinstance(self.lines[-1], dict) else json.loads(self.lines[-1])
        self.assertEqual((logged["told"], logged["told_present"]), (1, 0))
        self.mirror([item()])
        self.assertEqual(len(self.linear.comments), 1, "each ticket is told once")
        self.assertNotIn("GHOST-1", json.dumps(self.lines[-1]), "counts only in the log")

    def test_a_strangers_ticket_is_link_only_with_a_neutral_title(self):
        self.mirror([item(TICKET_B, ghost=None)])
        mine = self.mirrored_item(TICKET_B)
        self.assertEqual(mine["name"], "Linear ENG-8")
        self.assertNotIn("jane", json.dumps(mine))
        self.assertNotIn("12345", json.dumps(mine))
        self.assertEqual(sorted(mine["labels"]), sorted([MIRROR_LABEL, LINK_LABEL]))
        self.assertEqual(mine["assignees"], [SHARED], "no ghost yet: the shared bot")
        self.assertNotIn("jane", json.dumps(self.lines))

    def test_a_text_the_linear_sync_wrote_is_left_to_it(self):
        """linearsync.py `text`: one writer of an item's title and text, or each tick would take them away again."""
        self.mirror([item(TICKET_B)])
        mine = self.mirrored_item(TICKET_B)
        mine.update(name="Its own title", description_html="<p>Its own words</p>", labels=[MIRROR_LABEL])
        self.broker.plane.linear_sync = mock.Mock(told=lambda _business, issue: issue == TICKET_B)
        self.mirror([item(TICKET_B, key="pr/app/13")])
        mine = self.mirrored_item(TICKET_B)
        self.assertEqual((mine["name"], mine["description_html"], mine["labels"]), ("Its own title", "<p>Its own words</p>", [MIRROR_LABEL]))

    def test_titles_tracker_copies_the_title_only(self):
        self.mirror([item(TICKET_B)], policy={**POLICY, "titles": "tracker"})
        mine = self.mirrored_item(TICKET_B)
        self.assertEqual(mine["name"], "Customer jane@example.org cannot sign in")
        self.assertNotIn("12345", mine["description_html"])

    def test_link_only_even_for_a_trusted_author_when_the_business_copies_no_bodies(self):
        self.mirror([item()], policy={**POLICY, "body": "link_only"})
        mine = self.mirrored_item(TICKET_A)
        self.assertEqual(mine["name"], "Fix the founders' export")
        self.assertNotIn("Steps", mine["description_html"])

    def test_what_the_broker_filed_itself_is_trusted(self):
        self.linear.issues[TICKET_B]["creator"] = {"id": APP}
        self.mirror([item(TICKET_B)])
        self.assertIn("12345", self.mirrored_item(TICKET_B)["description_html"])

    def test_again_writes_nothing_new_and_a_rename_is_copied(self):
        self.mirror([item()])
        before = len([c for c in self.plane.calls if c[0] in ("POST", "PATCH") and "/comments/" not in c[1] and "/links/" not in c[1]])
        self.mirror([item()])
        self.assertEqual(len([c for c in self.plane.calls if c[0] in ("POST", "PATCH") and "/comments/" not in c[1] and "/links/" not in c[1]]), before, "nothing differs, nothing written")
        self.linear.issues[TICKET_A]["title"] = "Fix the founders' CSV export"
        self.mirror([item(key="pr/app/13")])
        self.assertEqual(self.mirrored_item(TICKET_A)["name"], "Fix the founders' CSV export")
        self.assertEqual(len(self.plane.items), 1, "one internal item per ticket")

    def test_a_ticket_gone_from_linear_is_cancelled_never_deleted(self):
        self.mirror([item()])
        del self.linear.issues[TICKET_A]
        status, answer = self.mirror([item(key="pr/app/13")])
        self.assertEqual(answer["results"][0]["why"], "gone")
        mine = self.mirrored_item(TICKET_A)
        self.assertEqual(mine["state"], CANCELLED)
        self.assertNotIn("DELETE", [c[0] for c in self.plane.calls])
        status, answer = self.mirror([item(TICKET_GONE)])
        self.assertEqual(answer["results"][0]["why"], "gone_never_mirrored")

    def test_only_the_ticks_identity_and_both_trackers(self):
        self.assertEqual(self.mirror([item()], token=sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 403)
        self.broker.linear = linear.LinearDesk()
        self.assertEqual(self.mirror([item()])[0], 404)

    def test_never_put_and_a_raced_create_is_written_to_the_item_plane_has(self):
        # Plane 1.5.1 serves no PUT on the work-item list: the first mirror in the lab failed every
        # item with 405 and said nothing more. Now: POST, and a 409 for a known external id
        # (another tick made it between our read and our create) writes to that item.
        self.mirror([item()])
        self.assertNotIn("PUT", [c[0] for c in self.plane.calls])
        mine = self.mirrored_item(TICKET_A)
        mine["name"] = "renamed in Plane"
        found = self.plane.__class__.__call__
        def blind(method, url, headers, body, timeout):          # the read misses it, as in a race
            if method == "GET" and "external_id=" in url:
                self.plane.calls.append((method, url, body))
                return 404, b'{"error": "not found"}'
            return found(self.plane, method, url, headers, body, timeout)
        self.broker.plane._send = blind
        status, answer = self.mirror([item(key="pr/app/13")])
        self.assertEqual(answer["results"][0]["result"], "mirrored", answer)
        self.assertEqual((len(self.plane.items), mine["name"]), (1, "Fix the founders' export"))

    def test_labels_it_cannot_see_or_does_not_own_are_never_written(self):
        # linearsync.py owns readiness on these items: the hub keeps every
        # label but its own two, never writes labels it can't see, and a raced
        # create leaves the item's labels as they are.
        self.mirror([item()])
        mine = self.mirrored_item(TICKET_A)
        mine["labels"] = [*mine["labels"], "11111111-1111-4111-8111-111111111111"]   # the ready label, the sync's
        mine["name"] = "renamed in Plane"
        self.mirror([item(key="pr/app/13")])
        self.assertIn("11111111-1111-4111-8111-111111111111", mine["labels"])
        found = self.plane.__class__.__call__

        def unknown(method, url, headers, body, timeout):          # Plane says no labels list
            status, data = found(self.plane, method, url, headers, body, timeout)
            if method == "GET" and "external_id=" in url and status == 200:
                return status, json.dumps({k: v for k, v in json.loads(data).items() if k != "labels"}).encode()
            return status, data
        self.broker.plane._send = unknown
        mine["name"] = "renamed again"
        before = len(self.plane.calls)
        self.mirror([item(key="pr/app/14")])
        patches = [json.loads(c[2]) for c in self.plane.calls[before:] if c[0] == "PATCH" and "/comments/" not in c[1] and "/links/" not in c[1]]
        self.assertTrue(patches and all("labels" not in p for p in patches), patches)

        def blind(method, url, headers, body, timeout):          # the read misses it, as in a race
            if method == "GET" and "external_id=" in url:
                self.plane.calls.append((method, url, body))
                return 404, b'{"error": "not found"}'
            return found(self.plane, method, url, headers, body, timeout)
        self.broker.plane._send = blind
        before = len(self.plane.calls)
        self.mirror([item(key="pr/app/15")])
        patches = [json.loads(c[2]) for c in self.plane.calls[before:] if c[0] == "PATCH" and "/comments/" not in c[1] and "/links/" not in c[1]]
        self.assertTrue(patches and all("labels" not in p for p in patches), patches)
        self.assertIn("11111111-1111-4111-8111-111111111111", mine["labels"])

    def test_the_log_says_why_each_item_failed_in_codes(self):
        found = self.plane.__class__.__call__
        def refusing(method, url, headers, body, timeout):
            if method == "POST" and url.endswith("/work-items/"):
                return 405, b'{"detail": "Method not allowed"}'
            return found(self.plane, method, url, headers, body, timeout)
        self.broker.plane._send = refusing
        status, answer = self.mirror([item(), item(TICKET_B, ghost=None)])
        self.assertEqual([r["why"] for r in answer["results"]], ["upsert_405", "upsert_405"])
        line = next(l for l in reversed(self.lines) if l.get("event") == "hub_mirror")
        self.assertEqual((line["failed"], line["failed_why"]), (2, {"upsert_405": 2}))
        self.assertNotIn("ENG-", json.dumps(line))
        self.assertNotIn("export", json.dumps(line))

    def test_a_request_is_strict(self):
        for change in ({"source": "github"}, {"project": "ghost"}, {"policy": {**POLICY, "body": "all"}}, {"policy": {**POLICY, "trusted": ["nick"]}},
                       {"items": []}, {"items": [{**item(), "ghost": "Not An Id"}]}, {"items": [{**item(), "extra": 1}]}):
            body = {"source": "linear", "project": "GHOST", "policy": POLICY, "items": [item()], **change}
            self.assertEqual(self.mirror(None, raw=json.dumps(body).encode())[0], 400, change)

    def test_mirror_fields(self):
        self.assertEqual(broker.mirror_fields("linear", None, APP, {"body": "full", "titles": "neutral", "trusted": ()}), {"gone": True})
        meta = {"ref": "ENG-9", "title": "x", "description": "y", "priority": 9, "url": None, "creator": None, "group": "completed", "archived": False}
        fields = broker.mirror_fields("linear", meta, APP, {"body": "full", "titles": "neutral", "trusted": ()})
        self.assertEqual((fields["name"], fields["link_only"], fields["priority"], fields["closed"]), ("Linear ENG-9", True, "none", True))


if __name__ == "__main__":
    unittest.main()
