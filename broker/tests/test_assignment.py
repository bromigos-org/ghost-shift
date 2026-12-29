"""Assignment as a start signal, in the broker (docs/plane.md, "Ghosts in
Plane"; docs/linear.md, "Delegating an issue to the ghosts"): the ready
items include those assigned to a ghost's account (Plane) or delegated to
the broker's app (Linear), with who did it read from the tracker's own log
and whether that was a bot; an update may hand an item to a ghost or back
to a person; a ghost's proposal goes to Plane's intake as that ghost."""

import json
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import test_broker  # noqa: E402
import test_linear  # noqa: E402
from test_broker import GUEST, ITEM_A, ITEM_B, MEMBER, PLANE_TOKEN, PLANE_URL, PROJECT, FakePlane, sign, stamp, tick_claims  # noqa: E402

FANDROID, SHARED, VECTOR = ("99999999-9999-4999-8999-99999999999" + c for c in "abc")
ACCOUNTS = {"ghosts": "bot_ghosts_acme@bots.invalid", "fandroid": "bot_ghost_fandroid_acme@bots.invalid",
            "vector": "bot_ghost_vector_acme@bots.invalid"}
GHOST_TOKEN = "plane_api_" + "f" * 32


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class AssigningPlane(FakePlane):
    """FakePlane with members' addresses, assignees, the PATCH of an item's
    assignees, and a project's intake (makeplane/plane 1.5.1's
    intake-issues: no external id; pending is status -2)."""

    def __init__(self, now):
        super().__init__(now)
        self.members = [
            {"id": MEMBER, "display_name": "nick", "role": 20, "email": "nick@example.com"},
            {"id": GUEST, "display_name": "visitor", "role": 5, "email": "visitor@example.com"},
            {"id": FANDROID, "display_name": "FANDROID", "role": 15, "email": "bot_ghost_fandroid_acme@bots.invalid"},
            {"id": SHARED, "display_name": "ghosts", "role": 15, "email": "bot_ghosts_acme@bots.invalid"},
            {"id": VECTOR, "display_name": "VECTOR", "role": 15, "email": "bot_ghost_vector_acme@bots.invalid"},
        ]
        for item in self.items:
            item["assignees"] = []
        self.patched = {}
        self.intake = []
        self.intake_tokens = []
        self.refuse_key = 0
        self.member_only = False
        self.admin_tokens = None            # the accounts that are the project's admins (None: any)

    def __call__(self, method, url, headers, body, timeout):
        path = url[len(PLANE_URL + "/api/v1/workspaces/acme/"):]
        route = path.split("?", 1)[0]
        if route == "members/":
            self.calls.append((method, url, dict(headers), body))
            return 200, json.dumps(self.members).encode()
        if route == f"projects/{PROJECT}/intake-issues/" and route not in self.fail:
            self.calls.append((method, url, dict(headers), body))
            if method == "GET":
                return 200, json.dumps({"results": self.intake, "next_page_results": False}).encode()
            sent = json.loads(body)["issue"]
            self.intake_tokens.append(headers["X-Api-Key"])
            issue = {"id": f"aaaaaaaa-aaaa-4aaa-8aaa-{len(self.intake) + 1:012d}", "name": sent["name"], "description_html": sent["description_html"],
                     "sequence_id": 60 + len(self.intake)}
            self.intake.append({"id": "bbbbbbbb-bbbb-4bbb-8bbb-000000000001", "status": -2, "issue": issue["id"], "issue_detail": issue})
            return 201, json.dumps(self.intake[-1]).encode()
        for item in self.items:
            base = f"projects/{PROJECT}/work-items/{item['id']}/"
            if route == base and method == "GET" and "assignees" in path:
                self.calls.append((method, url, dict(headers), body))
                return 200, json.dumps({"id": item["id"], "assignees": item["assignees"]}).encode()
            if route == base and method == "PATCH" and "assignees" in json.loads(body):
                self.calls.append((method, url, dict(headers), body))
                item["assignees"] = json.loads(body)["assignees"]
                self.patched[item["id"]] = item["assignees"]
                return 200, b"{}"
        if route == f"projects/{PROJECT}/work-items/" and method == "GET" and "external_id=" in path:
            # Plane 1.5.1: with external_id and external_source, the one item
            # (an intake item too: it is a work item), or 404.
            self.calls.append((method, url, dict(headers), body))
            wanted = dict(urllib.parse.parse_qsl(path.split("?", 1)[1]))
            for issue in [entry["issue_detail"] for entry in self.intake]:
                if (issue.get("external_id"), issue.get("external_source")) == (wanted.get("external_id"), wanted.get("external_source")):
                    return 200, json.dumps(issue).encode()
            return 404, b'{"error": "not found"}'
        for entry in self.intake:
            if route == f"projects/{PROJECT}/intake-issues/{entry['issue_detail']['id']}/" and method == "PATCH":
                # The intake's decision (accept 1, decline -1), as Plane 1.5.1 takes it:
                # a project admin's changes it; a member's answers 200 and changes nothing.
                self.calls.append((method, url, dict(headers), body))
                if route in self.fail:
                    return self.fail[route], b'{"error": "You don\'t have the required permissions."}'
                if not self.member_only and (self.admin_tokens is None or headers["X-Api-Key"] in self.admin_tokens):
                    entry["status"] = json.loads(body)["status"]
                return 200, json.dumps(entry).encode()
            if route == f"projects/{PROJECT}/work-items/{entry['issue_detail']['id']}/comments/" and method == "POST":
                self.calls.append((method, url, dict(headers), body))
                sent = json.loads(body)
                if any(c.get("external_id") == sent.get("external_id") for c in entry.get("comments", [])):
                    return 409, b'{"error": "exists"}'
                entry.setdefault("comments", []).append(sent)
                return 201, b"{}"
        for issue in [entry["issue_detail"] for entry in self.intake]:
            if route == f"projects/{PROJECT}/work-items/{issue['id']}/" and method == "PATCH":
                self.calls.append((method, url, dict(headers), body))
                sent = json.loads(body)
                if self.refuse_key:
                    return self.refuse_key, b'{"error": "nope"}'
                issue.update(sent)
                return 200, json.dumps(issue).encode()
            if route == f"projects/{PROJECT}/work-items/{issue['id']}/links/":
                self.calls.append((method, url, dict(headers), body))
                issue.setdefault("links", []).append(json.loads(body))
                return 201, b"{}"
        return super().__call__(method, url, headers, body, timeout)


class Base(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.plane_dir = os.path.join(self.dir.name, "plane")
        os.makedirs(os.path.join(self.plane_dir, "example"))
        with open(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(PLANE_TOKEN + "\n")
        self.fake = AssigningPlane(self.now)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example", "empty"})
        self.broker.plane = broker.PlaneDesk(sites, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def ask(self, route, payload):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return self.broker.handle("POST", route, {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.11", body)

    def items(self, **extra):
        status, payload = self.ask("/v1/plane/items", {"projects": ["ACME"], "label": "ghost-ready", "accounts": ACCOUNTS, "start": ["fandroid", "ghosts"],
                                                       **extra})
        self.assertEqual(status, 200, self.lines[-1])
        return json.loads(payload)

    def by_id(self, document):
        return {item["id"]: item for item in document["projects"][0]["items"]}


class Request(Base):
    def test_the_options_are_optional_and_strict(self):
        self.assertEqual(broker.parse_plane_items_request(b'{"projects": ["ACME"], "label": "ghost-ready"}'),
                         (("ACME",), "ghost-ready", {"accounts": {}, "start": (), "intake": False}))
        ok = {"projects": ["ACME"], "label": "ghost-ready", "accounts": ACCOUNTS, "start": ["ghosts"], "intake": True}
        self.assertEqual(broker.parse_plane_items_request(json.dumps(ok).encode())[2], {"accounts": ACCOUNTS, "start": ("ghosts",), "intake": True})
        self.assertIsNotNone(broker.parse_plane_items_request(json.dumps({"projects": ["ENG"], "label": "ghost-ready", "start": ["ghosts"]}).encode()),
                             "Linear's: the app, with no accounts")
        for name, bad in {
            "a start that is no account": dict(ok, start=["koschei"]),
            "a ghost twice": dict(ok, start=["ghosts", "ghosts"]),
            "two ghosts, one account": dict(ok, accounts={"a": "x@bots.invalid", "b": "X@bots.invalid"}),
            "an id out of shape": dict(ok, accounts={"Fandroid": "x@bots.invalid"}),
            "an address out of shape": dict(ok, accounts={"fandroid": "not an address"}),
            "intake not a boolean": dict(ok, intake="yes"),
            "an unknown key": dict(ok, people={}),
        }.items():
            self.assertIsNone(broker.parse_plane_items_request(json.dumps(bad).encode()), name)


class Items(Base):
    def test_an_item_assigned_to_a_ghost_by_a_member_is_handed_over(self):
        self.fake.items[1]["assignees"] = [FANDROID, MEMBER]
        self.fake.activities[ITEM_B] = [{"field": "assignees", "verb": "updated", "new_identifier": FANDROID, "actor": MEMBER, "created_at": stamp(self.now - 600)}]
        document = self.items()
        self.assertEqual(document["accounts"], {"ghosts": SHARED, "fandroid": FANDROID, "vector": VECTOR})
        found = self.by_id(document)
        self.assertIn(ITEM_B, found, "assigned, not labelled: still handed over")
        one = found[ITEM_B]
        self.assertEqual(one["assignees"], [{"id": FANDROID, "ghost": "fandroid", "bot": True}, {"id": MEMBER, "ghost": None, "bot": False}])
        self.assertEqual({k: one["assigned_by"][k] for k in ("id", "role", "bot", "ghost")}, {"id": MEMBER, "role": 20, "bot": False, "ghost": "fandroid"})
        self.assertIsNone(one["ready_by"], "no ready label on it")
        self.assertNotIn("email", json.dumps(document), "no address leaves the broker")

    def test_who_last_moved_its_state_and_when(self):
        """ticket 425: a member moving a stopped ticket's item back to Todo
        restarts it, so the item says who made the newest state move and
        when; a guest's move says its role, and no move says None."""
        self.fake.activities[ITEM_A] = [
            {"field": "state", "verb": "updated", "actor": MEMBER, "created_at": stamp(self.now - 3600)},
            {"field": "state", "verb": "updated", "actor": GUEST, "created_at": stamp(self.now - 600)},
            {"field": "name", "verb": "updated", "actor": MEMBER, "created_at": stamp(self.now - 60)},
        ]
        found = self.by_id(self.items())
        moved = found[ITEM_A]["state_by"]
        self.assertEqual((moved["id"], moved["role"], moved["bot"], moved["at"]), (GUEST, 5, False, stamp(self.now - 600)))
        self.assertIsNone(found[ITEM_B]["state_by"] if ITEM_B in found else None)

    def test_a_bots_assignment_and_label_say_bot(self):
        self.fake.items[1]["assignees"] = [FANDROID]
        self.fake.activities[ITEM_B] = [{"field": "assignees", "verb": "updated", "new_identifier": FANDROID, "actor": SHARED, "created_at": stamp(self.now - 600)}]
        self.fake.activities[ITEM_A] = [{"field": "labels", "verb": "updated", "new_identifier": test_broker.READY, "actor": FANDROID,
                                         "created_at": stamp(self.now - 600)}]
        found = self.by_id(self.items())
        self.assertTrue(found[ITEM_B]["assigned_by"]["bot"])
        self.assertTrue(found[ITEM_A]["ready_by"]["bot"])

    def test_an_account_that_cannot_start_work_hands_nothing_over(self):
        self.fake.items[1]["assignees"] = [VECTOR]
        self.fake.activities[ITEM_B] = [{"field": "assignees", "verb": "updated", "new_identifier": VECTOR, "actor": MEMBER, "created_at": stamp(self.now - 600)}]
        self.assertNotIn(ITEM_B, self.by_id(self.items()), "VECTOR is not in `start`")

    def test_a_default_assignee_hands_nothing_over_and_takes_no_room(self):
        """Plane puts a project's default assignee (the shared `ghosts`) on
        every new item, with no activity entry: nobody's decision. Such an
        item is not handed over and does not crowd out a real one."""
        self.fake.items[1]["assignees"] = [SHARED]
        self.assertNotIn(ITEM_B, self.by_id(self.items()), "no activity added the account: not handed over")
        # While Plane may not have written the activity yet, it waits (null).
        self.fake.items[1]["updated_at"] = stamp(self.now - 10)
        self.broker.plane._cache.clear()
        self.assertIsNone(self.by_id(self.items())[ITEM_B]["assigned_by"])

    def test_a_bots_edit_on_the_shared_account_is_no_hand_over_and_waiting_is_said(self):
        """The lab, 17:38 UTC: another builder rewrote titles and descriptions as the `ghosts` bot
        while two items sat on the shared account by default. Changed a moment ago, they read as
        "ready" for two minutes. The change that made them new is a bot's own edit, and Plane's log
        already has it: never a hand-over. An item changed a moment ago with nothing in the log yet
        still waits, and says so (`waiting`)."""
        self.fake.items[1]["assignees"] = [SHARED]
        self.fake.items[1]["updated_at"] = stamp(self.now - 13)
        self.fake.activities[ITEM_B] = [{"field": "name", "verb": "updated", "actor": SHARED, "created_at": stamp(self.now - 13)},
                                        {"field": "description", "verb": "updated", "actor": SHARED, "created_at": stamp(self.now - 13)}]
        self.broker.plane._cache.clear()
        self.assertNotIn(ITEM_B, self.by_id(self.items()), "a bot's name and description edit hands nothing over")
        # Nothing in the log yet for the newest change: it waits, and says so.
        self.fake.activities[ITEM_B] = [{"field": "name", "verb": "updated", "actor": SHARED, "created_at": stamp(self.now - 3600)}]
        self.broker.plane._cache.clear()
        waiting = self.by_id(self.items())[ITEM_B]
        self.assertEqual((waiting["assigned_by"], waiting["waiting"]), (None, True))
        self.assertNotIn("_bot_edit", waiting)
        # A person's assignment is listed and is not waiting.
        self.fake.activities[ITEM_B] = [{"field": "assignees", "verb": "updated", "new_identifier": SHARED, "actor": MEMBER, "created_at": stamp(self.now - 13)}]
        self.broker.plane._cache.clear()
        handed = self.by_id(self.items())[ITEM_B]
        self.assertEqual((handed["assigned_by"]["id"], handed["waiting"]), (MEMBER, False))

    def test_labelled_items_first_then_recent_assignments(self):
        base = dict(self.fake.items[1], assignees=[SHARED], labels=[test_broker.OTHER_LABEL])
        self.fake.items = [dict(base, id=f"77777777-7777-4777-8777-{n:012d}", sequence_id=200 + n) for n in range(40)] + self.fake.items[:1]
        fresh = self.fake.items[5]["id"]
        self.fake.items[5]["updated_at"] = stamp(self.now - 600)
        self.fake.activities[fresh] = [{"field": "assignees", "verb": "updated", "new_identifier": SHARED, "actor": MEMBER, "created_at": stamp(self.now - 600)}]
        found = self.by_id(self.items())
        self.assertEqual(sorted(found), sorted([ITEM_A, fresh]), "the labelled item, and the one a member really assigned; the defaults take no room")

    def test_without_accounts_it_is_the_ready_label_only(self):
        self.fake.items[1]["assignees"] = [FANDROID]
        status, payload = self.ask("/v1/plane/items", {"projects": ["ACME"], "label": "ghost-ready"})
        document = json.loads(payload)
        self.assertNotIn(ITEM_B, self.by_id(document))
        self.assertNotIn("accounts", document)
        self.assertIs(document["assignment"], True, "the tick sends assignment only to a broker that says so")
        self.assertEqual(document["renders"], ["doc"], "the tick sends a ticket's document only to a broker that renders it")
        self.assertIs(document["triage"], True, "the tick files by lane only through a broker that says it does")
        self.assertIs(document["lanes"], True, "and moves a proposal between lanes only through one that says so")

    def test_pending_intake_names_when_asked(self):
        self.fake.intake = [{"status": -2, "issue_detail": {"id": "x", "name": "Add a test for the parser"}},
                            {"status": 1, "issue_detail": {"id": "y", "name": "Accepted already"}}]
        self.assertEqual(self.items(intake=True)["projects"][0]["intake"], ["Add a test for the parser"])
        self.assertNotIn("intake", self.items()["projects"][0])
        self.fake.fail[f"projects/{PROJECT}/intake-issues/"] = 404
        self.assertEqual(self.items(intake=True)["projects"][0]["intake"], [], "a project without intake has none")


class Updates(Base):
    def update(self, **changes):
        status, answer = self.ask("/v1/plane/updates", {"updates": [dict(test_broker.plane_update(state=""), **changes)]})
        self.assertEqual(status, 200)
        return answer["results"][0]

    def test_a_ghost_picks_it_up_its_bot_assignees_give_way_and_people_stay(self):
        self.fake.items[0]["assignees"] = [SHARED, MEMBER]
        self.assertEqual(self.update(assignee=FANDROID)["assignee"], "ok")
        self.assertEqual(self.fake.patched[ITEM_A], [MEMBER, FANDROID])

    def test_back_to_the_person_who_handed_it_over(self):
        self.fake.items[0]["assignees"] = [FANDROID]
        self.assertEqual(self.update(key="needs/app/12/1", assignee=MEMBER)["assignee"], "ok")
        self.assertEqual(self.fake.patched[ITEM_A], [MEMBER])

    def test_only_with_a_new_comment_and_only_a_member(self):
        self.fake.comments[f"{ITEM_A}/picked/app/12"] = {}
        self.assertEqual(self.update(assignee=FANDROID)["result"], "present")
        self.assertNotIn(ITEM_A, self.fake.patched)
        self.assertEqual(self.update(key="picked/app/13", assignee=GUEST)["assignee"], "unknown_member")
        self.assertNotIn(ITEM_A, self.fake.patched)
        self.fake.items[0]["assignees"] = [FANDROID]
        self.assertEqual(self.update(key="picked/app/14", assignee=FANDROID)["assignee"], "unchanged")

    def test_an_assignee_out_of_shape_is_refused(self):
        for bad in ("nick", "x" * 36, 7):
            status, _answer = self.ask("/v1/plane/updates", {"updates": [dict(test_broker.plane_update(), assignee=bad)]})
            self.assertEqual(status, 400, bad)


class Intake(Base):
    def proposal(self, **changes):
        out = {"key": "ghost/9100/author/1", "project": "ACME", "title": "Add a test for empty input", "text": "Why it matters.\n\nDone when: a test.",
               "labels": [], "assignee": "", "link": {"title": "app#13", "url": "https://github.com/example-org/app/pull/13"}, "intake": True,
               "ghost": "fandroid"}
        out.update(changes)
        return out

    def create(self, *items):
        status, answer = self.ask("/v1/plane/create", {"items": list(items)})
        self.assertEqual(status, 200, self.lines[-1])
        return answer["results"]

    def write_ghost_token(self, value=GHOST_TOKEN):
        os.makedirs(os.path.join(self.plane_dir, "example", "ghosts"), exist_ok=True)
        with open(os.path.join(self.plane_dir, "example", "ghosts", "fandroid"), "w", encoding="ascii") as handle:
            handle.write(value + "\n")

    def test_into_the_intake_as_the_ghost_that_filed_it(self):
        self.write_ghost_token()
        (result,) = self.create(self.proposal())
        self.assertEqual((result["result"], result["ref"], result["as"], result["link"]), ("created", "ACME-60", "ghost", "ok"))
        self.assertEqual(self.fake.intake_tokens, [GHOST_TOKEN])
        sent = self.fake.intake[0]["issue_detail"]
        self.assertEqual(sent["name"], "Add a test for empty input")
        self.assertTrue(sent["description_html"].endswith("<p>Key: ghost/9100/author/1</p>"))
        self.assertNotIn(GHOST_TOKEN, json.dumps(self.lines))

    def test_triage_marks_whose_it_is_and_nothing_else(self):
        """docs/lead.md, "Triage": a proposal for the owner gets the lane's
        label (made when missing) and him as its assignee, as the shared
        account; any other label is still a member's to give."""
        made = []
        plain = self.fake.__call__

        def labelling(method, url, headers, body, timeout):
            route = url[len(PLANE_URL + "/api/v1/workspaces/acme/"):].split("?", 1)[0]
            if route == f"projects/{PROJECT}/labels/" and method == "POST":
                made.append({"id": f"cccccccc-cccc-4ccc-8ccc-{len(made) + 1:012d}", "name": json.loads(body)["name"]})
                return 201, json.dumps(made[-1]).encode()
            if route == f"projects/{PROJECT}/labels/" and method == "GET":
                return 200, json.dumps({"results": made, "next_page_results": False}).encode()
            return plain(method, url, headers, body, timeout)

        self.broker.plane._send = labelling
        (result,) = self.create(self.proposal(labels=["needs-owner", "repo:app"], assignee="nick"))
        self.assertEqual((result["result"], result["labels"], result["assignee"]), ("created", "ok", "ok"))
        self.assertEqual([m["name"] for m in made], ["needs-owner"], "only the lane's label is made")
        sent = self.fake.intake[0]["issue_detail"]
        self.assertEqual((sent["labels"], sent["assignees"]), ([made[0]["id"]], [MEMBER]))
        (result,) = self.create(self.proposal(key="ghost/9100/author/2", title="Add another test for empty input", labels=["repo:app"]))
        self.assertEqual((result["labels"], result["assignee"]), ("none", "none"), "without a lane, as before")
        self.assertNotIn("labels", self.fake.intake[1]["issue_detail"])

    def test_its_key_becomes_the_items_external_id(self):
        (result,) = self.create(self.proposal())
        self.assertEqual(result["key_set"], "ok")
        sent = self.fake.intake[0]["issue_detail"]
        self.assertEqual((sent["external_source"], sent["external_id"]), ("ghosts", "ghost/9100/author/1"))
        patch = [c for c in self.fake.calls if c[0] == "PATCH"]
        self.assertEqual(len(patch), 1)
        self.assertEqual(json.loads(patch[0][3]), {"external_source": "ghosts", "external_id": "ghost/9100/author/1"}, "only the key: never its words")
        self.assertEqual(patch[0][2]["X-Api-Key"], PLANE_TOKEN, "set by the shared account")

    def test_a_renamed_and_rewritten_proposal_is_still_the_same_item(self):
        """A person (or the audit) renamed the item and rewrote its whole
        description, key line included: the tick's next send of the same key
        finds it by its external id, files nothing and leaves its text."""
        self.create(self.proposal(title="Add a test for empty input <b>&</b> 'quotes'"))
        issue = self.fake.intake[0]["issue_detail"]
        issue.update(name="Stop the parser from crashing on empty input", description_html="<h3>What this is</h3><p>Rewritten by hand.</p>")
        before = dict(issue)
        mark = len(self.fake.calls)
        (again,) = self.create(self.proposal())
        self.assertEqual((again["result"], again["why"], again["ref"]), ("present", "plane_has_it", "ACME-60"))
        self.assertEqual(len(self.fake.intake), 1, "nothing new is filed")
        self.assertEqual(issue, before, "the item's name and text are left alone")
        self.assertFalse([c for c in self.fake.calls[mark:] if c[0] in ("POST", "PATCH")], "no write at all")

    def test_an_item_from_before_external_ids_is_found_by_its_key_and_adopted(self):
        """Filed before this change: no external id, only the key in its
        description, in either footer form. Found, never filed again, and
        given its external id so a later rewrite cannot lose it."""
        for n, footer in enumerate(("<p>Key: ghost/9100/author/1</p>", "<p><sub>For the system: key ghost/9100/author/1</sub></p>")):
            with self.subTest(footer=footer):
                self.fake.intake = [{"id": "bbbbbbbb-bbbb-4bbb-8bbb-000000000001", "status": 1, "issue": "x",
                                     "issue_detail": {"id": f"aaaaaaaa-aaaa-4aaa-8aaa-00000000009{n}", "name": "Renamed", "sequence_id": 296,
                                                      "description_html": "<h3>What this is</h3><p>Words.</p>" + footer}}]
                (again,) = self.create(self.proposal())
                self.assertEqual((again["result"], again["ref"], again["key_set"]), ("present", "ACME-296", "ok"))
                self.assertEqual(len(self.fake.intake), 1)
                self.assertEqual(self.fake.intake[0]["issue_detail"]["external_id"], "ghost/9100/author/1")
                self.assertEqual(self.fake.intake[0]["issue_detail"]["name"], "Renamed")

    def test_a_key_is_never_found_inside_a_longer_one(self):
        self.assertTrue(broker.description_has_key("<p>Key: ghost/9100/author/1</p>", "ghost/9100/author/1"))
        self.assertFalse(broker.description_has_key("<p>Key: ghost/9100/author/10</p>", "ghost/9100/author/1"))
        self.assertFalse(broker.description_has_key("<p>See ghost/9100/author/1 for more.</p>", "ghost/9100/author/1"), "only as the footer")
        self.assertTrue(broker.description_has_key("<sub>For the system: key ghost/9100/author/1</sub>", "ghost/9100/author/1"))

    def test_when_plane_refuses_the_external_id_the_key_line_still_finds_it(self):
        self.fake.refuse_key = 400
        (result,) = self.create(self.proposal())
        self.assertEqual((result["result"], result["key_set"]), ("created", "failed_400"))
        self.fake.refuse_key = 0
        (again,) = self.create(self.proposal())
        self.assertEqual((again["result"], again["key_set"]), ("present", "ok"), "found by its key line, and adopted now")
        self.assertEqual(len(self.fake.intake), 1)

    def test_a_proposals_title_is_plain_and_its_text_escaped_exactly_once(self):
        from test_create import TRICKY_TEXT, TRICKY_TITLE
        self.create(self.proposal(title=TRICKY_TITLE, text=TRICKY_TEXT))
        sent = self.fake.intake[0]["issue_detail"]
        self.assertEqual(sent["name"], TRICKY_TITLE)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt; &amp; \"quotes\"", sent["description_html"])
        self.assertNotIn("&amp;lt;b", sent["description_html"])

    def test_a_persons_decline_from_a_card_reaches_the_intake_by_its_ref(self):
        """docs/sessions.md, "Choices": the tick sends the intake's decision
        on the proposal it names by ref (`ref:ACME-60`), with the reason as a
        comment, as the account the update speaks for (the lead's)."""
        self.create(self.proposal())
        update = {"project": "ACME", "item": "ref:ACME-60", "key": "choice/cho_" + "a" * 26, "text": "Declined by the owner: not now.", "links": [],
                  "state": "", "intake": "decline"}
        status, answer = self.ask("/v1/plane/updates", {"updates": [update]})
        self.assertEqual(status, 200, self.lines[-1])
        (result,) = answer["results"]
        self.assertEqual((result["result"], result["intake"]), ("posted", "ok"))
        self.assertEqual(self.fake.intake[0]["status"], -1)
        # Said again: checked again, never assumed.
        status, answer = self.ask("/v1/plane/updates", {"updates": [update]})
        self.assertEqual((answer["results"][0]["result"], answer["results"][0]["intake"]), ("present", "ok"))
        self.assertIn("not now", self.fake.intake[0]["comments"][0]["comment_html"])
        self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [dict(update, intake="maybe")]}).encode()))
        status, answer = self.ask("/v1/plane/updates", {"updates": [dict(update, item="ref:ACME-99", key="choice/x2")]})
        self.assertEqual(answer["results"][0]["why"], "no_item_for_key")

    def test_a_change_plane_keeps_as_it_was_is_not_taken(self):
        """Plane 1.5.1: only a project admin decides an intake item; a member's
        change answers 200 and does nothing. Read back: `not_taken`."""
        self.fake.member_only = True
        self.create(self.proposal())
        update = {"project": "ACME", "item": "ref:ACME-60", "key": "choice/cho_" + "b" * 26, "text": "Accepted by the owner.", "links": [],
                  "state": "", "intake": "accept"}
        (result,) = self.ask("/v1/plane/updates", {"updates": [update]})[1]["results"]
        self.assertEqual(result["intake"], "not_taken")
        self.assertEqual(self.fake.intake[0]["status"], -2, "still waiting, as Plane kept it")
        self.fake.member_only = False
        self.fake.fail[f"projects/{PROJECT}/intake-issues/{self.fake.intake[0]['issue_detail']['id']}/"] = 403
        (result,) = self.ask("/v1/plane/updates", {"updates": [dict(update, key="choice/cho_" + "c" * 26)]})[1]["results"]
        self.assertEqual(result["intake"], "not_taken", "or refused outright, as the real Plane does a member")

    def test_not_taken_changes_nothing_else_on_it(self):
        """Plane's work-item PATCH takes a state even on an item still pending
        in the intake: a decline that was not taken must not move it."""
        self.fake.member_only = True
        self.create(self.proposal())
        mark = len(self.fake.calls)
        update = {"project": "ACME", "item": "ref:ACME-60", "key": "choice/cho_" + "d" * 26, "text": "Declined by the owner.", "links": [],
                  "state": "group:completed", "lane": "none", "intake": "decline"}
        (result,) = self.ask("/v1/plane/updates", {"updates": [update]})[1]["results"]
        self.assertEqual((result["intake"], result["state"]), ("not_taken", "none"))
        item = self.fake.intake[0]["issue_detail"]["id"]
        self.assertEqual([c for c in self.fake.calls[mark:] if c[0] == "PATCH" and f"/work-items/{item}/" in c[1]], [], "no state, no labels")

    def test_the_lead_a_member_the_shared_account_the_admin_decides_it(self):
        """The update speaks as the lead (a ghost's account, a project member);
        the lab makes the shared account the project's admin: when the ghost's
        change is not taken, the shared account makes it, then the state."""
        self.write_ghost_token()
        self.create(self.proposal())
        self.fake.admin_tokens = {PLANE_TOKEN}
        update = {"project": "ACME", "item": "ref:ACME-60", "key": "choice/cho_" + "e" * 26, "text": "Declined by the owner.", "links": [],
                  "state": "group:completed", "intake": "decline", "as": "fandroid"}
        (result,) = self.ask("/v1/plane/updates", {"updates": [update]})[1]["results"]
        self.assertEqual((result["result"], result.get("as"), result["intake"], result["state"]), ("posted", "ghost", "ok", "ok"), result)
        self.assertEqual(self.fake.intake[0]["status"], -1)
        item = self.fake.intake[0]["issue_detail"]["id"]
        tokens = [c[2]["X-Api-Key"] for c in self.fake.calls if c[0] == "PATCH" and f"/intake-issues/{item}/" in c[1]]
        self.assertEqual(tokens, [GHOST_TOKEN, PLANE_TOKEN], "the ghost's first, then the shared account's")

    def test_without_its_token_the_shared_account_files_it(self):
        (result,) = self.create(self.proposal())
        self.assertEqual((result["result"], result["as"]), ("created", "shared"))
        self.assertEqual(self.fake.intake_tokens, [PLANE_TOKEN])

    def test_the_same_key_is_never_a_second_intake_item(self):
        self.create(self.proposal())
        (again,) = self.create(self.proposal())
        self.assertEqual((again["result"], again["why"], again["ref"]), ("present", "plane_has_it", "ACME-60"))
        self.assertEqual(len(self.fake.intake), 1)

    def test_the_days_cap_holds_for_the_intake_too(self):
        self.broker.creates = broker.CreateBudget(limit=0, clock=lambda: self.now)
        (result,) = self.create(self.proposal())
        self.assertEqual((result["result"], result["why"]), ("refused", "daily_cap"))
        self.assertEqual(self.fake.intake, [])

    def test_the_fields_are_strict(self):
        for bad in (dict(self.proposal(), intake="yes"), dict(self.proposal(), ghost="Fandroid"), dict(self.proposal(), extra=1)):
            self.assertIsNone(broker.parse_create_request(json.dumps({"items": [bad]}).encode()), bad)
        plain = {k: v for k, v in self.proposal().items() if k not in ("intake", "ghost")}
        (parsed,) = broker.parse_create_request(json.dumps({"items": [plain]}).encode())
        self.assertEqual((parsed["intake"], parsed["ghost"]), (False, ""), "a tick from before them")

    def test_a_ghost_token_out_of_shape_is_not_used(self):
        self.write_ghost_token("short")
        self.create(self.proposal())
        self.assertEqual(self.fake.intake_tokens, [PLANE_TOKEN])
        self.assertIsNone(self.broker.plane.ghost_token("example", "../plane_token"))


class Identity(Base):
    """Per-ghost identity on tracker writes (docs/plane.md, "Ghosts in
    Plane"): an update or a proposal `as` a ghost is written with that
    ghost's own token file when the broker has it, else the shared one."""

    def write_ghost_token(self, ghost="fandroid", value=GHOST_TOKEN):
        os.makedirs(os.path.join(self.plane_dir, "example", "ghosts"), exist_ok=True)
        with open(os.path.join(self.plane_dir, "example", "ghosts", ghost), "w", encoding="ascii") as handle:
            handle.write(value + "\n")

    def update(self, **changes):
        status, answer = self.ask("/v1/plane/updates", {"updates": [dict(test_broker.plane_update(), **changes)]})
        self.assertEqual(status, 200)
        return answer["results"][0]

    def keys_used(self):
        return [(method, url.split("/work-items/", 1)[-1].split("?")[0], headers["X-Api-Key"]) for method, url, headers, _b in self.fake.calls
                if "/work-items/" in url]

    def test_an_update_as_a_ghost_is_written_with_its_own_token(self):
        self.write_ghost_token()
        self.fake.items[0]["assignees"] = [SHARED]
        result = self.update(**{"as": "fandroid", "assignee": FANDROID})
        self.assertEqual((result["result"], result["as"], result["state"], result["links"], result["assignee"]), ("posted", "ghost", "ok", "ok", "ok"))
        writes = [(m, path, key) for m, path, key in self.keys_used() if m in ("POST", "PATCH")]
        self.assertTrue(writes)
        self.assertEqual({key for _m, _p, key in writes}, {GHOST_TOKEN}, "the comment, the link, the state and the assignee: all as the ghost")
        self.assertNotIn(GHOST_TOKEN, json.dumps(self.lines))

    def test_without_its_token_the_shared_account_writes(self):
        result = self.update(**{"as": "fandroid"})
        self.assertNotIn("as", result)
        self.assertEqual({key for _m, _p, key in self.keys_used()}, {PLANE_TOKEN})

    def test_a_refused_ghost_token_falls_back_and_is_booked(self):
        self.write_ghost_token()
        real = self.fake.__call__

        def refuse(method, url, headers, body, timeout):
            if headers["X-Api-Key"] == GHOST_TOKEN:
                self.fake.calls.append((method, url, dict(headers), body))
                return 401, b'{"error": "nope"}'
            return real(method, url, headers, body, timeout)

        self.broker.plane._send = refuse
        result = self.update(**{"as": "fandroid"})
        self.assertEqual(result["result"], "posted")
        self.assertNotIn("as", result)
        comments = [key for m, path, key in self.keys_used() if path.endswith("/comments/")]
        self.assertEqual(comments, [GHOST_TOKEN, PLANE_TOKEN])
        entries = {entry["name"]: entry for entry in self.broker.credentials("example")}
        self.assertEqual((entries["plane_ghosts"]["kind"], entries["plane_ghosts"]["refused_reason"]), ("ghost_token", "http_401"))
        self.assertIsNone(entries["plane"]["last_refused"], "the shared token was never refused")

    def test_a_ghosts_proposal_item_is_made_as_that_ghost(self):
        self.write_ghost_token()
        import test_create
        self.fake = test_create.CreatingPlane(self.now)
        self.broker.plane._send = self.fake
        item = dict(test_create.item(key="ghost/9100/author/1", labels=[], assignee="", link=None), ghost="fandroid")
        status, answer = self.ask("/v1/plane/create", {"items": [item]})
        self.assertEqual((answer["results"][0]["result"], answer["results"][0]["as"]), ("created", "ghost"))
        made = [headers["X-Api-Key"] for method, url, headers, _b in self.fake.calls if method == "POST" and url.endswith("/work-items/")]
        self.assertEqual(made, [GHOST_TOKEN])

    def test_a_message_mentions_its_receiver(self):
        """A message between ghosts (docs/sessions.md): Plane's own mention
        of the receiver's account first, then the text, escaped."""
        result = self.update(**{"key": "msg/9100/1", "as": "fandroid", "mention": FANDROID, "text": "Redline asks FANDROID: <b>?</b>", "links": [],
                                "state": ""})
        self.assertEqual(result["result"], "posted")
        html = self.fake.comments[f"{ITEM_A}/msg/9100/1"]["comment_html"]
        self.assertTrue(html.startswith(f'<p><mention-component entity_name="user_mention" entity_identifier="{FANDROID}"></mention-component></p>'))
        self.assertIn("&lt;b&gt;?&lt;/b&gt;", html)
        for bad in ("nick", "<x>", 7):
            status, _answer = self.ask("/v1/plane/updates", {"updates": [dict(test_broker.plane_update(), mention=bad)]})
            self.assertEqual(status, 400, bad)

    def test_as_is_strict_and_optional(self):
        for bad in ("FANDROID", "../x", 7):
            status, _answer = self.ask("/v1/plane/updates", {"updates": [dict(test_broker.plane_update(), **{"as": bad})]})
            self.assertEqual(status, 400, bad)
        self.assertEqual(broker.parse_plane_updates(json.dumps({"updates": [test_broker.plane_update()]}).encode())[0]["as"], "")

    def test_the_start_line_counts_the_ghost_tokens(self):
        self.assertEqual(self.broker.plane.ghost_tokens("example"), 0)
        self.write_ghost_token()
        self.write_ghost_token("redline")
        self.assertEqual(self.broker.plane.ghost_tokens("example"), 2)


APP = "77777777-7777-4777-8777-777777777777"


class DelegatingLinear(test_linear.FakeLinear):
    def __init__(self, now):
        super().__init__(now)
        self.delegates = {}
        self.updates = []

    def shown(self, issue):
        out = super().shown(issue)
        out["delegate"] = {"id": self.delegates[issue["id"]]} if issue["id"] in self.delegates else None
        return out

    def __call__(self, url, headers, body, timeout):
        if "query GhostViewer " in json.loads(body)["query"]:
            self.calls.append(("GhostViewer", dict(headers), {}))
            return 200, json.dumps({"data": {"viewer": {"id": APP, "app": True}}}).encode()
        return super().__call__(url, headers, body, timeout)

    def answer(self, operation, variables):
        if operation == "GhostDelegated":
            nodes = [self.shown(i) for i in self.issues if i["team"] == variables["team"] and self.delegates.get(i["id"]) == variables["app"]
                     and test_linear.STATES[i["state"]][1] not in ("completed", "canceled")]
            return {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        if operation == "GhostDelegate":
            self.updates.append((variables["id"], variables["input"]))
            return {"issueUpdate": {"success": True}}
        if operation == "GhostUsers":
            return {"users": {"nodes": list(test_linear.USERS.values())}}
        return super().answer(operation, variables)


class Delegation(test_linear.LinearCase):
    def setUp(self):
        super().setUp()
        self.tokens = test_linear.FakeTokenEndpoint()
        self.fake = DelegatingLinear(self.now)
        graphql = self.fake

        def send(url, headers, body, timeout):
            return self.tokens(url, headers, body, timeout) if url == test_linear.TOKEN_URL else graphql(url, headers, body, timeout)

        sites = linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": test_linear.LINEAR_URL, "workspace": "acme", "assignable": True}}}),
                                           {"example", "empty"})
        self.broker.linear = linear.LinearDesk(sites, self.linear_dir, send=send, clock=lambda: self.now, monotonic=lambda: self.mono)
        for name, value in ((linear.CLIENT_ID_FILE, test_linear.CLIENT_ID), (linear.CLIENT_SECRET_FILE, test_linear.CLIENT_SECRET)):
            with open(os.path.join(self.linear_dir, "example", name), "w", encoding="ascii") as handle:
                handle.write(value + "\n")

    def delegated_items(self):
        status, payload = self.items(body=json.dumps({"projects": ["ENG"], "label": "ghost-ready", "start": ["ghosts"]}).encode())
        self.assertEqual(status, 200, self.lines[-1])
        return {item["id"]: item for item in json.loads(payload)["projects"][0]["items"]}

    def test_the_app_asks_for_app_assignable_only_when_configured(self):
        self.delegated_items()
        [(_headers, form)] = self.tokens.mints
        self.assertEqual(form["scope"], "read,write,issues:create,comments:create,app:assignable")
        plain = linear.parse_linear_config(json.dumps({"businesses": {"example": {"workspace": "acme"}}}), {"example"})["example"]
        self.assertEqual(plain.scopes, linear.OAUTH_SCOPES)
        with self.assertRaises(linear.ConfigError):
            linear.parse_linear_config(json.dumps({"businesses": {"example": {"workspace": "acme", "assignable": "yes"}}}), {"example"})

    def test_an_issue_delegated_to_the_app_by_a_member_is_handed_over(self):
        self.fake.delegates[test_linear.ISSUE_B] = APP
        self.fake.history[test_linear.ISSUE_B] = [{"createdAt": test_linear.stamp(self.now - 300), "addedLabelIds": [], "toDelegate": {"id": APP},
                                                   "actor": test_linear.USERS[test_linear.ADMIN]}]
        found = self.delegated_items()
        one = found[test_linear.ISSUE_B]
        self.assertEqual(one["assignees"], [{"id": APP, "ghost": "ghosts", "bot": True}])
        self.assertEqual({k: one["assigned_by"][k] for k in ("id", "role", "bot", "ghost")},
                         {"id": test_linear.ADMIN, "role": 20, "bot": False, "ghost": "ghosts"})

    def test_an_integrations_delegation_is_a_bots(self):
        self.fake.delegates[test_linear.ISSUE_B] = APP
        self.fake.history[test_linear.ISSUE_B] = [{"createdAt": test_linear.stamp(self.now - 300), "addedLabelIds": [], "toDelegate": {"id": APP},
                                                   "actor": None}]
        self.assertTrue(self.delegated_items()[test_linear.ISSUE_B]["assigned_by"]["bot"])

    def test_without_assignable_or_the_app_nothing_is_delegated(self):
        self.fake.delegates[test_linear.ISSUE_B] = APP
        status, payload = self.items(body=json.dumps({"projects": ["ENG"], "label": "ghost-ready", "start": ["ghosts"]}).encode())
        self.assertEqual((json.loads(payload)["assignment"], json.loads(payload)["delegation"]), (True, True))
        self.assertEqual(json.loads(payload)["renders"], ["doc"])
        site = self.broker.linear.sites["example"]
        self.broker.linear.sites["example"] = linear.LinearSite(url=site.url, workspace=site.workspace)
        self.assertNotIn(test_linear.ISSUE_B, self.delegated_items())
        status, payload = self.items(body=json.dumps({"projects": ["ENG"], "label": "ghost-ready", "start": ["ghosts"]}).encode())
        self.assertIs(json.loads(payload)["delegation"], False)

    def test_the_app_as_delegate_and_back_to_the_person(self):
        update = dict(test_linear.linear_update(state=""), assignee="app")
        status, answer = self.update([update])
        self.assertEqual(answer["results"][0]["assignee"], "ok")
        self.assertEqual(self.fake.updates, [(test_linear.ISSUE_A, {"delegateId": APP})])
        status, answer = self.update([dict(update, key="needs/app/12/1", assignee=test_linear.MEMBER)])
        self.assertEqual(self.fake.updates[-1], (test_linear.ISSUE_A, {"assigneeId": test_linear.MEMBER, "delegateId": None}))
        status, answer = self.update([dict(update, key="needs/app/12/2", assignee=test_linear.GUEST)])
        self.assertEqual(answer["results"][0]["assignee"], "unknown_member")


if __name__ == "__main__":
    unittest.main()
