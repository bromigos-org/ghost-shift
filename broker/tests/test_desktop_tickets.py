"""Tickets people file from ghost on their own machine (desktoptickets.py;
docs/security.md, "The ghost tickets port"; ghost's protocol
`ghost-shift.tickets/1`): a person's own key names the business and the
member, the ticket is filed by the create path (keyed, `agent-filed`, the
day's cap), and `ready` puts the ready label on for a member only, whose
ready it then is when the tick reads the item, never the broker's account."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import desktoptickets  # noqa: E402
import test_assignment  # noqa: E402
import test_broker  # noqa: E402
import test_create  # noqa: E402
from test_broker import ITEM_A, MEMBER, PLANE_TOKEN, PLANE_URL, PROJECT, READY, stamp  # noqa: E402

NICK_KEY = "n" * 40
VISITOR_KEY = "v" * 40
STRANGER_KEY = "s" * 40
SITES = {"example": desktoptickets.Site(ready_label="ghost-ready", projects=())}
KEY = "ghost-session/ses_4f2a/3f2a9c0d1e7b"


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def ticket(**changes) -> dict:
    out = {"schema": 1, "company": "example", "project": "ACME", "key": KEY, "title": "Make the cart total match the receipt",
           "text": "What this is\nThe cart is a cent off.\n\nFor the system: key " + KEY, "ready": False, "origin": {"repo": "acme-org/shop"}}
    out.update(changes)
    return out


def keys(directory: str, held: dict) -> None:
    for (business, member), value in held.items():
        os.makedirs(os.path.join(directory, business), exist_ok=True)
        with open(os.path.join(directory, business, member), "w", encoding="ascii") as handle:
            handle.write(value)


class Parsing(unittest.TestCase):
    def test_a_ticket_as_ghost_sends_it(self):
        parsed = desktoptickets.parse_ticket(json.dumps(ticket()).encode())
        self.assertEqual((parsed["company"], parsed["project"], parsed["repo"], parsed["ready"]), ("example", "ACME", "acme-org/shop", False))
        self.assertEqual(desktoptickets.parse_ticket(json.dumps(ticket(key="ghost-cli/0123456789ab", origin={})).encode())["repo"], "")
        self.assertEqual(desktoptickets.item_key(KEY), "ghost/session/ses_4f2a/3f2a9c0d1e7b")
        self.assertEqual(desktoptickets.item_key("ghost-cli/0123456789ab"), "ghost/cli/0123456789ab")
        self.assertTrue(broker._PLANE_KEY_RE.fullmatch(desktoptickets.item_key(KEY)), "the create path's key shape")

    def test_anything_else_is_refused(self):
        for name, bad in {
            "another schema": ticket(schema=2),
            "a field more": dict(ticket(), labels=["ghost-ready"]),
            "a field less": {k: v for k, v in ticket().items() if k != "origin"},
            "a key not ghost's": ticket(key="lead/abc"),
            "a title of two lines": ticket(title="one\ntwo"),
            "an empty text": ticket(text="  "),
            "a text too long": ticket(text="x" * 7601),
            "a control character": ticket(text="a\x07b"),
            "ready not a boolean": ticket(ready="yes"),
            "a project in lower case": ticket(project="acme"),
            "an origin with more": ticket(origin={"repo": "a/b", "path": "/home/x"}),
            "a repo out of shape": ticket(origin={"repo": "not a repo"}),
        }.items():
            self.assertIsNone(desktoptickets.parse_ticket(json.dumps(bad).encode()), name)
        self.assertIsNone(desktoptickets.parse_ticket(b'{"schema": 1, "schema": 1}'), "a key twice")
        self.assertIsNone(desktoptickets.parse_ticket(b"[]"))
        self.assertIsNone(desktoptickets.parse_ticket(b'{"a": [[[[{}]]]]}'), "nested too deep")

    def test_the_configuration(self):
        sites = desktoptickets.parse_config(json.dumps({"businesses": {"example": {"ready_label": "ghost-ready", "projects": ["ACME"]}}}), {"example"}, {"example"})
        self.assertEqual(sites["example"], desktoptickets.Site("ghost-ready", ("ACME",)))
        for name, bad in {
            "another business": {"businesses": {"other": {"ready_label": "ghost-ready"}}},
            "no Plane": {"businesses": {"noplane": {"ready_label": "ghost-ready"}}},
            "not a ready label": {"businesses": {"example": {"ready_label": "agent-filed"}}},
            "a key more": {"businesses": {"example": {"ready_label": "ghost-ready", "token": "x"}}},
            "projects out of shape": {"businesses": {"example": {"ready_label": "ghost-ready", "projects": ["acme"]}}},
        }.items():
            with self.assertRaises(desktoptickets.GhostTicketsConfigError, msg=name):
                desktoptickets.parse_config(json.dumps(bad), {"example", "noplane"}, {"example"})


class Tokens(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        keys(self.dir.name, {("example", "nick"): NICK_KEY + "\n", ("example", "visitor"): json.dumps({"token": VISITOR_KEY})})
        self.book = desktoptickets.TokenBook(self.dir.name, ["example"])

    def test_a_key_names_the_business_and_the_member(self):
        self.assertEqual(self.book.whose(f"Bearer {NICK_KEY}"), (("example", "nick"), ""))
        self.assertEqual(self.book.whose(f"Bearer {VISITOR_KEY}"), (("example", "visitor"), ""), "the secret store's JSON")
        self.assertEqual(self.book.whose(f"Bearer {STRANGER_KEY}"), (None, "unknown_token"))
        self.assertEqual(self.book.whose(None), (None, "no_bearer_token"))
        self.assertEqual(self.book.whose("Bearer short"), (None, "no_bearer_token"))

    def test_a_rotated_key_counts_on_the_next_request_and_a_key_held_twice_counts_for_no_one(self):
        keys(self.dir.name, {("example", "nick"): STRANGER_KEY})
        self.assertEqual(self.book.whose(f"Bearer {NICK_KEY}"), (None, "unknown_token"))
        self.assertEqual(self.book.whose(f"Bearer {STRANGER_KEY}"), (("example", "nick"), ""))
        keys(self.dir.name, {("example", "visitor"): STRANGER_KEY})
        self.assertEqual(self.book.whose(f"Bearer {STRANGER_KEY}"), (None, "token_held_twice"))


class Port(unittest.TestCase):
    """The routes, with the broker's three calls stood in for."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        keys(self.dir.name, {("example", "nick"): NICK_KEY, ("example", "visitor"): VISITOR_KEY})
        self.now = 1_800_000_000.0
        self.filed, self.readied, self.lines = [], [], []
        self.answer = {"result": "created", "why": "", "id": "88888888-8888-4888-8888-000000000041", "ref": "ACME-41", "url": "https://plane.example/41"}
        self.record = desktoptickets.ReadyRecord(clock=lambda: self.now)

        def ready(business, project, work_id, label):
            self.readied.append((business, project, work_id, label, self.record.get(business, work_id)))
            return "ok"

        self.port = desktoptickets.GhostTicketsPort(
            sites=dict(SITES), book=desktoptickets.TokenBook(self.dir.name, ["example"]), file=lambda business, item: (self.filed.append((business, item)), dict(self.answer))[1],
            member=lambda business, name: MEMBER if name == "nick" else None, ready=ready, record=self.record, clock=lambda: self.now,
            log=lambda **fields: self.lines.append(fields))

    def send(self, body, key=NICK_KEY, method="POST", route="/v1/ghost/tickets"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.port.handle(method, route, {"authorization": f"Bearer {key}"}, "192.0.2.50", raw)

    def test_hello_says_the_protocol_the_company_and_whether_this_person_may_mark_ready(self):
        self.assertEqual(self.send(b"", method="GET", route="/v1/ghost/hello"),
                         (200, {"schema": 1, "protocol": "ghost-shift.tickets/1", "companies": ["example"], "member": "nick", "ready": True}))
        self.assertFalse(self.send(b"", key=VISITOR_KEY, method="GET", route="/v1/ghost/hello")[1]["ready"])
        self.assertEqual(self.send(b"", key=STRANGER_KEY, method="GET", route="/v1/ghost/hello"), desktoptickets.FORBIDDEN)
        self.assertEqual(self.send(b"", method="GET", route="/v1/lead/feed"), desktoptickets.NOT_FOUND, "no other route here")
        self.assertEqual(self.send(b"", method="POST", route="/v1/ghost/hello"), desktoptickets.NOT_ALLOWED)

    def test_a_ticket_is_filed_by_the_create_path_with_who_filed_it(self):
        status, answer = self.send(ticket())
        self.assertEqual((status, answer), (200, {"result": "created", "ref": "ACME-41", "url": "https://plane.example/41", "why": None}))
        [(business, item)] = self.filed
        self.assertEqual((business, item["key"], item["project"], item["labels"], item["assignee"], item["link"]),
                         ("example", "ghost/session/ses_4f2a/3f2a9c0d1e7b", "ACME", ["agent-filed"], "", None))
        self.assertTrue(item["text"].endswith("\n\nFiled with ghost by nick, from acme-org/shop."))
        self.assertEqual(self.readied, [], "not asked to be ready")
        line = self.lines[-1]
        self.assertEqual((line["result"], line["member"], line["project"], line["ready"]), ("created", "nick", "ACME", "not_asked"))
        self.assertNotIn("cart", json.dumps(self.lines), "never a title or a text in the log")
        self.assertNotIn(NICK_KEY, json.dumps(self.lines))

    def test_ready_is_written_down_for_the_member_before_the_label_goes_on(self):
        status, answer = self.send(ticket(ready=True))
        self.assertEqual((status, answer["result"], answer["why"]), (200, "created", None))
        self.assertEqual(self.readied, [("example", "ACME", self.answer["id"], "ghost-ready", MEMBER)], "the record held the member when the label went on")
        self.assertEqual(self.lines[-1]["ready"], "ok")

    def test_a_key_whose_name_is_no_member_files_without_ready_and_says_so(self):
        status, answer = self.send(ticket(ready=True), key=VISITOR_KEY)
        self.assertEqual((status, answer["result"]), (200, "created"))
        self.assertIn("Filed without ghost-ready: visitor is not a member", answer["why"])
        self.assertEqual(self.readied, [])
        self.assertIsNone(self.record.get("example", self.answer["id"]))

    def test_a_ticket_filed_before_is_present_and_nothing_is_made_ready(self):
        self.answer.update(result="present", why="known")
        self.assertEqual(self.send(ticket(ready=True))[1]["result"], "present")
        self.assertEqual(self.readied, [])

    def test_another_company_a_closed_project_and_the_persons_cap_are_refused(self):
        self.assertEqual(self.send(ticket(company="other"))[1]["why"], "this key files tickets for example only, not other")
        self.port.sites["example"] = desktoptickets.Site("ghost-ready", ("WEB",))
        self.assertIn("ACME takes no tickets from ghost", self.send(ticket())[1]["why"])
        self.port.sites["example"] = desktoptickets.Site("ghost-ready", ())
        self.assertEqual(self.filed, [])
        for _ in range(desktoptickets.MAX_PER_MEMBER_PER_DAY):
            self.assertEqual(self.send(ticket())[1]["result"], "created")
        self.assertEqual(self.send(ticket())[1]["result"], "refused")
        self.assertEqual(self.send(ticket(), key=VISITOR_KEY)[1]["result"], "created", "the cap is each person's")
        self.now += desktoptickets.DAY_SECONDS
        self.assertEqual(self.send(ticket())[1]["result"], "created", "a day later")

    def test_what_the_tracker_says_no_to(self):
        self.answer.update(result="refused", why="daily_cap", id=None, ref=None, url=None)
        self.assertEqual(self.send(ticket())[1], {"result": "refused", "ref": None, "url": None, "why": "example's tickets for today are used up; try tomorrow"})
        self.answer.update(result="failed", why="unknown_project")
        self.assertEqual(self.send(ticket())[1]["why"], "example's tracker has no project ACME")
        self.answer.update(result="failed", why="failed_500")
        self.assertEqual(self.send(ticket()), desktoptickets.UNAVAILABLE)
        self.assertEqual(self.send(b'{"schema": 1}'), desktoptickets.BAD_REQUEST)

    def test_the_record_survives_a_restart_and_forgets_after_its_time(self):
        self.record.put("example", ITEM_A, MEMBER)
        again = desktoptickets.ReadyRecord(clock=lambda: self.now)
        self.assertEqual(again.restore(json.loads(json.dumps(self.record.snapshot(self.now))), self.now), 1)
        self.assertEqual(again.get("example", ITEM_A), MEMBER)
        self.now += desktoptickets.READY_KEEP_SECONDS
        self.assertIsNone(again.get("example", ITEM_A))
        self.assertEqual(again.restore({"items": [["example", "not-an-id", MEMBER, self.now]]}, self.now), 0)


class ReadyBy(test_assignment.Base):
    """The tick's reading of who made an item ready (`PlaneDesk._item`)."""

    def setUp(self):
        super().setUp()
        self.broker.plane.ready_record = desktoptickets.ReadyRecord(clock=lambda: self.now)

    def labelled_by(self, actor):
        self.fake.activities[ITEM_A] = [{"field": "labels", "verb": "updated", "new_identifier": READY, "actor": actor, "created_at": stamp(self.now - 600)}]
        self.broker.plane._ready_items.clear()    # each case a new change to the item (its `updated_at` would move)
        return self.by_id(self.items())[ITEM_A]["ready_by"]

    def test_the_brokers_label_for_a_member_is_that_members(self):
        self.broker.plane.ready_record.put("example", ITEM_A, MEMBER)
        ready_by = self.labelled_by(test_assignment.SHARED)
        self.assertEqual((ready_by["id"], ready_by["role"], ready_by["bot"]), (MEMBER, 20, False))

    def test_without_a_record_a_bots_label_stays_a_bots(self):
        self.assertTrue(self.labelled_by(test_assignment.SHARED)["bot"])

    def test_a_persons_label_stays_theirs_and_a_record_never_names_a_guest_or_a_bot(self):
        self.broker.plane.ready_record.put("example", ITEM_A, test_assignment.FANDROID)
        self.assertTrue(self.labelled_by(test_assignment.SHARED)["bot"], "a record naming a ghost's account changes nothing")
        self.broker.plane.ready_record.put("example", ITEM_A, test_broker.GUEST)
        self.assertTrue(self.labelled_by(test_assignment.SHARED)["bot"], "nor one naming a guest")
        self.broker.plane.ready_record.put("example", ITEM_A, MEMBER)
        self.assertEqual(self.labelled_by(test_broker.GUEST)["id"], test_broker.GUEST, "a person's own label is never rewritten")

    def test_the_desks_member_and_label_calls(self):
        desk = self.broker.plane
        self.assertEqual(desk.member_named("example", "NICK"), MEMBER)
        self.assertIsNone(desk.member_named("example", "visitor"), "a guest")
        self.assertIsNone(desk.member_named("example", "FANDROID"), "a ghost's account")
        self.assertIsNone(desk.member_named("example", "nobody"))
        self.assertEqual(desk.add_ready_label("example", "ACME", test_broker.ITEM_B, "ghost-ready"), "ok")
        self.assertIn(READY, self.fake.items[1]["labels"])
        self.assertEqual(desk.add_ready_label("example", "ACME", test_broker.ITEM_B, "ghost-ready"), "unchanged")
        self.assertEqual(desk.add_ready_label("example", "ACME", test_broker.ITEM_B, "not-there-ready"), "no_label")
        self.assertEqual(desk.add_ready_label("example", "NOPE", test_broker.ITEM_B, "ghost-ready"), "unknown_project")


class LabelledCreatingPlane(test_create.CreatingPlane):
    """CreatingPlane, plus a created item's labels read and changed."""

    def __call__(self, method, url, headers, body, timeout):
        route = url[len(PLANE_URL + "/api/v1/workspaces/acme/"):].split("?", 1)[0]
        for work_id, held in self.created.items():
            if route == f"projects/{PROJECT}/work-items/{work_id}/" and method == "GET" and "labels" in url:
                self.calls.append((method, url, dict(headers), body))
                return 200, json.dumps({"id": work_id, "labels": held.get("labels", [])}).encode()
            if route == f"projects/{PROJECT}/work-items/{work_id}/" and method == "PATCH":
                self.calls.append((method, url, dict(headers), body))
                held["labels"] = json.loads(body)["labels"]
                return 200, b"{}"
        return super().__call__(method, url, headers, body, timeout)


class EndToEnd(test_create.PlaneCreate):
    """The port as main() builds it, filing into a fake Plane 1.5.1."""

    def setUp(self):
        super().setUp()
        self.fake = LabelledCreatingPlane(self.now)
        self.broker.plane._send = self.fake
        self.broker.plane.ready_record = desktoptickets.ReadyRecord(clock=lambda: self.now)
        self.keys = os.path.join(self.dir.name, "ghost-tickets")
        keys(self.keys, {("example", "nick"): NICK_KEY})
        self.port = broker.ghost_tickets_port_for(self.broker, dict(SITES), self.keys)

    def test_a_ready_ticket_is_one_item_with_the_label_that_the_member_put_on(self):
        status, answer = self.port.handle("POST", "/v1/ghost/tickets", {"authorization": f"Bearer {NICK_KEY}"}, "192.0.2.50",
                                          json.dumps(ticket(ready=True)).encode())
        self.assertEqual((status, answer["result"], answer["ref"], answer["why"]), (200, "created", "ACME-41", None))
        [(work_id, made)] = self.fake.created.items()
        self.assertEqual((made["external_source"], made["external_id"]), ("ghosts", "ghost/session/ses_4f2a/3f2a9c0d1e7b"))
        self.assertIn(READY, made["labels"])
        self.assertIn(test_broker.OTHER_LABEL, made["labels"], "agent-filed")
        self.assertEqual(self.broker.plane.ready_record.get("example", work_id), MEMBER)
        self.assertIn("Filed with ghost by nick, from acme-org/shop.", made["description_html"])
        again = self.port.handle("POST", "/v1/ghost/tickets", {"authorization": f"Bearer {NICK_KEY}"}, "192.0.2.50", json.dumps(ticket(ready=True)).encode())
        self.assertEqual(again[1]["result"], "present", "the same key once")
        self.assertEqual(len(self.fake.created), 1)

    def test_it_takes_from_the_businesss_daily_allowance(self):
        self.broker.creates = broker.CreateBudget(limit=0, clock=lambda: self.now)
        self.port = broker.ghost_tickets_port_for(self.broker, dict(SITES), self.keys)
        status, answer = self.port.handle("POST", "/v1/ghost/tickets", {"authorization": f"Bearer {NICK_KEY}"}, "192.0.2.50", json.dumps(ticket()).encode())
        self.assertEqual((status, answer["result"]), (200, "refused"))
        self.assertEqual(self.fake.created, {})


if __name__ == "__main__":
    unittest.main()
