"""The lead's grooming, the broker's side (docs/lead.md, "Grooming the
backlog"; broker.py `PlaneDesk._backlog`, `_repo_label`): the backlog listed
beside the ready items when the tick asks, the texts of a few items that
wait for nobody (in turn), the asks on items in progress and quiet, and the
`repo:` label an update adds to an item that has none.

A stand-in Plane (makeplane/plane 1.5.1's routes) on no network."""

import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402

URL = "https://plane.example.test"
PROJECT = "11111111-1111-4111-8111-111111111111"
SHARED = "shared-token-" + "s" * 30
TODO, DOING, DONE, CANCELLED, INTAKE = ("22222222-2222-4222-8222-00000000000" + str(n) for n in (1, 2, 3, 4, 5))
READY, LEAD_LANE, REPO_APP = ("33333333-3333-4333-8333-00000000000" + str(n) for n in (1, 2, 3))
MEMBER, SHARED_MEMBER, VECTOR = ("44444444-4444-4444-8444-00000000000" + str(n) for n in (1, 2, 3))
NOW = 1800000000.0
OLD, RECENT = "2026-11-01T00:00:00Z", "2027-01-15T07:00:00Z"   # NOW is 2027-01-15T08:00:00Z


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def wid(n: int) -> str:
    return f"aaaaaaaa-aaaa-4aaa-8aaa-{n:012d}"


class Plane:
    def __init__(self):
        self.labels = {READY: "ghost-ready", LEAD_LANE: "for:lead", REPO_APP: "repo:app"}
        self.items, self.comments, self.calls = {}, {}, []
        # Plane 1.5.1's relations, as its GET answers them (grouped by type),
        # and its cycles with their items.
        self.blocked = {}
        self.activities = {}        # an item's own log, by its id
        self.cycles, self.cycle_items = [], {}
        # Its modules (the lines of work) with their items.
        self.modules, self.module_items = [], {}
        # Whether a list says its `total_count`, as the live Plane does.
        self.counts = False
        self.unreadable = set()     # items whose comments Plane doesn't give

    def add(self, n, labels=(), state=TODO, assignees=(), system=False, priority="none", updated=OLD, created_by=MEMBER, key=None):
        self.items[wid(n)] = {"id": wid(n), "sequence_id": n, "name": f"Item {n}", "labels": list(labels), "state": state, "assignees": list(assignees),
                              "created_by": created_by, "created_at": f"2026-10-{n:02d}T00:00:00Z", "updated_at": updated, "priority": priority,
                              "external_source": "ghosts" if system else None, "external_id": key if system else None,
                              "description_html": f"<p>Text of {n}.</p>"}
        self.comments[wid(n)] = []

    def __call__(self, method, url, headers, body, timeout):
        path = url.split("/api/v1/workspaces/acme/", 1)[1]
        route, _, query = path.partition("?")
        self.calls.append((method, route, query))
        sent = json.loads(body) if body else {}
        page = lambda rows: (200, json.dumps({"results": rows, "next_page_results": False}).encode())  # noqa: E731
        base = f"projects/{PROJECT}/"
        if route == "projects/":
            return page([{"id": PROJECT, "identifier": "ACME", "name": "Acme"}])
        if route == "members/":
            return 200, json.dumps([{"id": MEMBER, "role": 20, "display_name": "nick", "email": "nick@example.org"},
                                    {"id": SHARED_MEMBER, "role": 15, "display_name": "ghosts", "email": "ghosts@ghosts.acme.invalid"},
                                    {"id": VECTOR, "role": 15, "display_name": "vector", "email": "vector@ghosts.acme.invalid"}]).encode()
        if route == base + "states/":
            return page([{"id": TODO, "name": "Todo", "group": "unstarted"}, {"id": DOING, "name": "In Progress", "group": "started"},
                         {"id": DONE, "name": "Done", "group": "completed"}, {"id": CANCELLED, "name": "Cancelled", "group": "cancelled"},
                         {"id": INTAKE, "name": "Intake", "group": "triage"}])
        if route == base + "labels/":
            if method == "POST":
                label = f"cccccccc-cccc-4ccc-8ccc-{len(self.labels) + 1:012d}"
                self.labels[label] = sent["name"]
                return 201, json.dumps({"id": label, "name": sent["name"]}).encode()
            return page([{"id": i, "name": n} for i, n in self.labels.items()])
        if route == base + "cycles/" and method == "GET":
            return page(self.cycles)
        if route == base + "modules/" and method == "GET":
            return page(self.modules)
        for module in self.modules:
            if route == f"{base}modules/{module['id']}/module-issues/" and method == "GET":
                return page([{"id": f"eeeeeeee-eeee-4eee-8eee-{n:012d}", "issue": work} for n, work in enumerate(self.module_items.get(module["id"], []))])
            if route == f"{base}modules/{module['id']}/module-issues/" and method == "POST":
                self.module_items.setdefault(module["id"], []).extend(sent.get("issues") or [])
                return 201, b"[]"
        for cycle in self.cycles:
            if route == f"{base}cycles/{cycle['id']}/cycle-issues/" and method == "GET":
                return page([{"id": f"dddddddd-dddd-4ddd-8ddd-{n:012d}", "issue": work} for n, work in enumerate(self.cycle_items.get(cycle["id"], []))])
        if route == base + "work-items/" and method == "GET":
            # Plane answers only the fields asked for (live, 2 Dec 2026: no
            # `external_id` unless the list names it).
            asked = next((part[len("fields="):].split(",") for part in query.split("&") if part.startswith("fields=")), None)
            found = list(self.items.values())
            if "order_by=-updated_at" in query:
                found.sort(key=lambda item: item["updated_at"], reverse=True)
            rows = [{k: v for k, v in item.items() if k != "description_html" and (asked is None or k in asked)} for item in found]
            if not self.counts:
                return page(rows)
            return 200, json.dumps({"results": rows, "next_page_results": False, "total_count": len(rows)}).encode()
        if route.startswith("work-items/ACME-") and method == "GET":
            item = self.items.get(wid(int(route[len("work-items/ACME-"):].strip("/"))))
            return (200, json.dumps({"project": PROJECT, **item}).encode()) if item else (404, b'{"error": "The requested resource does not exist."}')
        for work, item in self.items.items():
            one = f"{base}work-items/{work}/"
            if route == one and method == "GET":
                return 200, json.dumps(item).encode()
            if route == one and method == "PATCH":
                item.update(sent)
                # Plane moves an item's `updated_at` with every edit.
                item["updated_at"] = "2026-12-02T21:00:00Z"
                return 200, json.dumps(item).encode()
            if route == one + "activities/":
                return page(self.activities.get(work, []))
            if route == one + "relations/" and method == "GET":
                return 200, json.dumps({"blocking": [], "blocked_by": list(self.blocked.get(work, [])), "duplicate": [], "relates_to": []}).encode()
            if route == one + "relations/" and method == "POST":
                if sent.get("relation_type") != "blocked_by" or not isinstance(sent.get("issues"), list):
                    return 400, b'{"error": "bad"}'
                self.blocked.setdefault(work, [])
                self.blocked[work] += [i for i in sent["issues"] if i not in self.blocked[work]]
                return 201, b"[]"
            if route == one + "comments/" and method == "GET" and work in self.unreadable:
                return 500, b"{}"
            if route == one + "comments/" and method == "GET":
                return page(self.comments[work])
            if route == one + "comments/" and method == "POST":
                self.comments[work].append(dict(sent, created_at=RECENT, actor=SHARED_MEMBER))
                return 201, b"{}"
        return 404, b'{"error": "not found"}'


class Backlog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "example"))
        with open(os.path.join(self.dir.name, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(SHARED + "\n")
        self.plane = Plane()
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example"})
        self.desk = broker.PlaneDesk(sites, self.dir.name, send=self.plane, clock=lambda: NOW, monotonic=lambda: 0.0)

    def items(self, **options):
        accounts = {"ghosts": "ghosts@ghosts.acme.invalid", "vector": "vector@ghosts.acme.invalid"}
        return self.desk.items("example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts",), **options)

    def test_the_request(self):
        def parse(**extra):
            return broker.parse_plane_items_request(json.dumps({"projects": ["ACME"], "label": "ghost-ready", **extra}).encode())
        self.assertEqual(parse()[2], {"accounts": {}, "start": (), "intake": False}, "a tick from before grooming")
        self.assertEqual(parse(backlog=True, offset=30)[2], {"accounts": {}, "start": (), "intake": False, "backlog": True, "offset": 30})
        self.assertEqual(parse(backlog=False, offset=30)[2], {"accounts": {}, "start": (), "intake": False})
        for bad in ({"backlog": "yes"}, {"backlog": True, "offset": -1}, {"backlog": True, "offset": True}, {"backlog": True, "offset": 10**6}):
            self.assertIsNone(parse(**bad), bad)

    def test_without_backlog_nothing_changes(self):
        self.plane.add(1)
        document = self.items()
        (project,) = document["projects"]
        self.assertEqual((project["items"], "backlog" in project, document["groom"]), ([], False, True))

    def test_every_open_item_is_listed_and_the_texts_of_those_that_wait_for_nobody(self):
        self.plane.add(1, labels=[READY])                    # ready: in `items`, not the backlog
        self.plane.add(2)                                    # waits for nobody: its text
        self.plane.add(3, labels=[LEAD_LANE])                # the lead's lane
        self.plane.add(4, assignees=[VECTOR])                # the ghost that runs the shift: builders' work, read
        self.plane.add(5, assignees=[SHARED_MEMBER])         # the shared account is no one
        self.plane.add(6, system=True)                       # the system's own proposal, no lane: read (the lead accepted it)
        self.plane.add(7, state=DONE)                        # done: not listed
        self.plane.add(8, state=DOING)                       # in progress, not quiet long
        (project,) = self.items(backlog=True)["projects"]
        self.assertEqual([i["sequence_id"] for i in project["items"]], [1])
        rows = {row["sequence_id"]: row for row in project["backlog"]}
        self.assertEqual(sorted(rows), [2, 3, 4, 5, 6, 8])
        self.assertEqual(sorted(n for n, row in rows.items() if "description_html" in row), [2, 3, 4, 5, 6], "the lead's lane too: it decides on the text")
        self.assertEqual(rows[2]["description_html"], "<p>Text of 2.</p>")
        self.assertEqual([(w["id"], w["role"]) for w in rows[2]["written_by"]], [(MEMBER, 20)])
        self.assertEqual((rows[3]["labels"], rows[4]["assignees"][0]["ghost"], rows[6]["system"]), (["for:lead"], "vector", True))
        self.assertEqual(rows[2]["state"], {"name": "Todo", "group": "unstarted"})

    def test_the_leads_lane_is_read_first_oldest_first_and_then_from_memory(self):
        """2026-12-17: no `for:lead` item's text was ever read, so the lead's
        queue stayed empty with 86 items on its lane."""
        total = broker.MAX_PLANE_LEAD_TEXTS + 5
        for n in range(1, total + 1):
            self.plane.add(n, labels=[LEAD_LANE], system=True)

        def read():
            return [r["sequence_id"] for r in self.items(backlog=True)["projects"][0]["backlog"] if "description_html" in r]
        self.assertEqual(read(), list(range(1, broker.MAX_PLANE_LEAD_TEXTS + 1)))
        self.assertEqual(len(read()), total, "the rest the next time, the first ones from memory")

    def test_a_founders_answer_nobody_carried_on_is_seen(self):
        """2026-12-17: 17 items the owner answered stood on his lane for 31 hours, and nothing could see it."""
        owner, coordinator = ("33333333-3333-4333-8333-00000000000" + str(n) for n in (8, 9))
        self.plane.labels.update({owner: "needs-owner", coordinator: "for:coordinator"})

        def say(n, family, at, **more):
            self.plane.comments[wid(n)].append({"id": f"{family}-{n}-{at}", "created_at": at, "updated_at": at, "comment_html": "<p>x</p>",
                                                "external_source": "ghosts", "external_id": f"{wid(n)}/{family}/{'a' * 16}", **more})
        day = "2027-01-13T"
        for n, labels in ((1, [owner]), (2, [owner]), (3, [coordinator]), (4, [owner]), (5, [owner]), (6, [owner])):
            self.plane.add(n, labels=labels)
        for n in (1, 3, 4, 5):
            say(n, "asked", day + "10:00:00Z")
        for n in (1, 3, 5):
            say(n, "question", day + "19:59:29Z")
        say(1, "note", day + "19:59:40Z")                       # came with it
        say(3, "started", day + "21:00:00Z")                    # someone carried it on
        self.plane.comments[wid(5)][0]["updated_at"] = day + "22:00:00Z"      # asked again since, edited in place
        say(6, "question", day + "19:59:29Z")
        self.plane.items[wid(6)]["state"] = DOING

        def read():
            return {r["sequence_id"]: r.get("founder_answer") for r in self.items(backlog=True)["projects"][0]["backlog"]}
        rows = read()
        self.assertEqual((rows[1]["at"], rows[1]["followed"], rows[3]["followed"]), (day + "19:59:29Z", False, True))
        self.assertTrue(rows[1]["said"], "the answer's own words, for the lead to carry out")
        self.assertEqual((rows[2], rows[4], rows[5], rows[6]), (None, None, None, None), "not asked, not answered, asked again, started")
        mark = len(self.plane.calls)
        self.assertEqual(read(), rows)
        self.assertEqual([r for _m, r, _q in self.plane.calls[mark:] if r.endswith("/comments/") and wid(6) not in r], [], "unchanged items cost no call")

    def test_the_comments_of_the_items_about_to_be_split_by_who_wrote_them(self):
        """2026-12-23: the lead split a ticket by its text alone, and asked again for what a comment said was built."""
        person = "44444444-4444-4444-8444-000000000009"

        def say(n, at, text, actor, key=""):
            self.plane.comments[wid(n)].append({"id": f"c{at}", "created_at": f"2026-12-{at:02d}T10:00:00Z", "actor": actor, "comment_html": f"<p>{text}</p>",
                                                **({"external_source": "ghosts", "external_id": f"{wid(n)}/{key}"} if key else {})})
        for n in (1, 2, 3, 4):
            self.plane.add(n)
        say(1, 9, "Linked by VECTOR: built, don't build it again.", SHARED_MEMBER, "seat/" + "a" * 32)
        say(1, 1, "The owner asked for this 90 hours ago.", VECTOR, "stall/owner-ask/2026-12-01")
        say(1, 2, "No model answered.", VECTOR, "triage/unread/202612020000")
        say(1, 3, "Accepted: the form exists.", VECTOR, "triage/accept")
        say(1, 4, "All done. A founder says so.", SHARED_MEMBER)
        say(1, 5, "The screen is what is missing.", MEMBER)
        say(1, 6, "Built already.", person, "seat/" + "b" * 32)
        say(1, 7, "Stopped before the end.", VECTOR, "handoff/app/77")
        for at in range(1, 9):
            say(2, at, f"{at} " + "x" * 700, SHARED_MEMBER)
        say(2, 1, "The first word was a founder's.", MEMBER)
        self.plane.unreadable.add(wid(3))
        mark = len(self.plane.calls)
        rows = {r["sequence_id"]: r for r in self.items(backlog=True, parts_next=(wid(1), wid(2), wid(3)))["projects"][0]["backlog"]}
        self.assertEqual([(c["by"], c["at"], c["text"]) for c in rows[1]["comments"]["list"]],
                         [("lead", "2026-12-03", "Accepted: the form exists."), ("ghost", "2026-12-04", "All done. A founder says so."),
                          ("founder", "2026-12-05", "The screen is what is missing."), ("other", "2026-12-06", "Built already."),
                          ("ghost", "2026-12-07", "Stopped before the end."), ("seat", "2026-12-09", "Linked by VECTOR: built, don't build it again.")])
        kept = rows[2]["comments"]
        self.assertEqual((kept["list"][0]["by"], [c["text"][0] for c in kept["list"][1:]], kept["left_out"]), ("founder", ["4", "5", "6", "7", "8"], 3),
                         "the oldest hints go first, and it says how many")
        self.assertLessEqual(sum(len(c["text"]) for c in kept["list"]), broker.MAX_PLANE_PARTS_COMMENTS)
        self.assertNotIn("comments", rows[3], "not read is not empty")
        self.assertNotIn("comments", rows[4])
        self.assertEqual([r for _m, r, _q in self.plane.calls[mark:] if r.endswith("/comments/") and wid(4) in r], [], "of those alone")
        say(4, 1, "x" * 9000, MEMBER)
        rows = {r["sequence_id"]: r for r in self.items(backlog=True, parts_next=(wid(4),))["projects"][0]["backlog"]}
        self.assertTrue(rows[4]["comments"]["list"][0]["text"].endswith(" (cut)"))

    def test_which_items_those_are_comes_from_the_last_feed(self):
        self.assertEqual(broker.parts_next((0.0, {"parts_next": [wid(1), "x", 3, wid(2)]})), (wid(1), wid(2)))
        self.assertEqual((broker.parts_next(None), broker.parts_next((0.0, {})), broker.parts_next((0.0, {"parts_next": "x"}))), ((), (), ()))
        self.assertEqual(len(broker.parts_next((0.0, {"parts_next": [wid(n) for n in range(1, 99)]}))), broker.MAX_PLANE_PARTS_NEXT)

    def lists(self, mark):
        return [q for m, r, q in self.plane.calls[mark:] if r.endswith("/work-items/")]

    def test_between_whole_reads_only_what_changed_is_asked_for(self):
        """2026-12-17: BROMI's whole list took about 18 of a request's 60 seconds, every tick."""
        self.plane.counts = True
        for n in range(1, 6):
            self.plane.add(n)
        self.items(backlog=True)
        self.plane.items[wid(2)].update(name="Renamed", updated_at=RECENT)
        self.plane.add(6, updated=RECENT)
        mark = len(self.plane.calls)
        (project,) = self.items(backlog=True)["projects"]
        (asked,) = self.lists(mark)
        self.assertIn("order_by=-updated_at", asked)
        self.assertEqual([(r["sequence_id"], r["name"]) for r in project["backlog"]][1::4], [(2, "Renamed"), (6, "Item 6")])
        self.assertEqual([r["sequence_id"] for r in project["backlog"]], [1, 2, 3, 4, 5, 6], "oldest first, as a whole read")

    def test_a_deleted_item_ends_in_a_whole_read(self):
        self.plane.counts = True
        for n in range(1, 6):
            self.plane.add(n)
        self.plane.items[wid(5)]["updated_at"] = RECENT
        self.items(backlog=True)
        del self.plane.items[wid(3)]
        mark = len(self.plane.calls)
        (project,) = self.items(backlog=True)["projects"]
        self.assertEqual(len(self.lists(mark)), 2, "the changes, then the whole list: the count did not match")
        self.assertEqual((sorted(r["sequence_id"] for r in project["backlog"]), project["missing"]), ([1, 2, 4, 5], [3]))

    def test_an_item_a_bot_made_ready_stays_in_the_backlog_for_grooming(self):
        """2 Dec 2026: 123 of 126 open ready items were filed with the ready
        label by the shared account (a session's key). The tick's hand-over
        skips a bot's label, and the backlog left them out as ready, so they
        sat in neither list. Now they are listed for grooming too."""
        self.plane.add(1, labels=[READY])                                   # a member's label: handed over, not groomed
        self.plane.add(2, labels=[READY], created_by=SHARED_MEMBER)         # filed ready by the shared account
        (project,) = self.items(backlog=True)["projects"]
        items = {i["sequence_id"]: i for i in project["items"]}
        self.assertEqual(sorted(items), [1, 2], "both are still listed as ready items")
        self.assertTrue(items[2]["ready_by"]["bot"] and not items[1]["ready_by"]["bot"])
        rows = {row["sequence_id"]: row for row in project["backlog"]}
        self.assertEqual(sorted(rows), [2], "only the bot-made-ready one is in the backlog")
        self.assertEqual(rows[2]["description_html"], "<p>Text of 2.</p>", "its text is read, for the lead to decide on")

    def test_the_texts_are_read_in_turn_urgent_first(self):
        total = broker.MAX_PLANE_BACKLOG_TEXTS * 3 // 2
        for n in range(1, total + 1):
            self.plane.add(n, priority="urgent" if n == total else "none")
        first = self.items(backlog=True, offset=0)["projects"][0]["backlog"]
        read = [row["sequence_id"] for row in first if "description_html" in row]
        self.assertEqual(len(read), broker.MAX_PLANE_BACKLOG_TEXTS)
        self.assertIn(total, read)
        later = self.items(backlog=True, offset=broker.MAX_PLANE_BACKLOG_TEXTS)["projects"][0]["backlog"]
        self.assertTrue({row["sequence_id"] for row in later if "description_html" in row} - set(read), "another tick reads others")

    def test_every_waiting_text_each_tick_an_unchanged_one_from_memory(self):
        """The coordinator, 2026-12-02: grooming read 100 of 400 items a tick.
        An item read before and unchanged since comes from the broker's memory
        (no call); the budget goes to what changed or was never read."""
        total = broker.MAX_PLANE_BACKLOG_TEXTS * 2
        for n in range(1, total + 1):
            self.plane.add(n)
        first = self.items(backlog=True)["projects"][0]["backlog"]
        self.assertEqual(len([r for r in first if "description_html" in r]), broker.MAX_PLANE_BACKLOG_TEXTS)
        second = self.items(backlog=True)["projects"][0]["backlog"]
        self.assertEqual(len([r for r in second if "description_html" in r]), total, "the rest read now, the first ones from memory")
        self.plane.items[wid(3)].update(updated_at="2026-12-02T20:00:00Z", description_html="<p>Changed text of 3.</p>")
        before = len(self.plane.calls)
        third = {r["sequence_id"]: r for r in self.items(backlog=True)["projects"][0]["backlog"]}
        self.assertEqual(third[3]["description_html"], "<p>Changed text of 3.</p>", "a changed item is read again")
        reads = [c for c in self.plane.calls[before:] if c[1].endswith("/") and "work-items/" in c[1] and c[1].count("/") >= 4 and "activities" not in c[1]]
        self.assertLessEqual(len({c[1] for c in reads}), 3, "only what changed costs a read")
        self.assertTrue(all("_kept" not in r for r in third.values()))

    def test_the_coordinators_lane_is_read_too_on_its_own_budget(self):
        """Its `waits-on:` lines, an "Also settles" claim and a proposal the
        lead takes back are read from an item's text; the free rows' budget
        is untouched by it (2026-12-01: the four proposals on the
        coordinator's lane were never taken back, their text never read)."""
        lane = "cccccccc-cccc-4ccc-8ccc-000000000099"
        self.plane.labels[lane] = "for:coordinator"
        for n in range(1, 6):
            self.plane.add(n, labels=[lane])
        for n in range(6, 6 + broker.MAX_PLANE_BACKLOG_TEXTS + 5):
            self.plane.add(n)
        rows = {row["sequence_id"]: row for row in self.items(backlog=True, offset=0)["projects"][0]["backlog"]}
        self.assertTrue(all("description_html" in rows[n] for n in range(1, 6)), "every lane item's text, within its own budget")
        self.assertEqual(len([n for n in range(6, 6 + broker.MAX_PLANE_BACKLOG_TEXTS + 5) if "description_html" in rows[n]]),
                         broker.MAX_PLANE_BACKLOG_TEXTS, "the free rows' budget as before")
        self.assertEqual(rows[3]["labels"], ["for:coordinator"])

    def test_the_lane_is_read_before_the_backlog_and_then_from_memory(self):
        """2026-12-22: read last, from what the backlog left of the request's minute: 153 of 157 items on the lane had no
        text tick after tick, so nothing took them off."""
        lane = "cccccccc-cccc-4ccc-8ccc-000000000099"
        self.plane.labels[lane] = "for:coordinator"
        for n in range(1, 41):
            self.plane.add(n, priority="urgent")
        for n in range(41, 44):
            self.plane.add(n, labels=[lane], system=n == 43, key="finding/app/43" if n == 43 else None)

        def reads(offset=0):
            """The rows, and the items whose text was asked of Plane, in order."""
            before = len(self.plane.calls)
            rows = {r["sequence_id"]: r for r in self.items(backlog=True, offset=offset)["projects"][0]["backlog"]}
            asked = [n for call in self.plane.calls[before:] for n in range(1, 44) if call[1].rstrip("/").endswith(f"work-items/{wid(n)}")]
            return rows, asked
        rows, asked = reads()
        self.assertEqual(set(asked[:3]), {41, 42, 43}, "the lane first, the system's own too")
        self.assertTrue(all("description_html" in rows[n] for n in (41, 42, 43)))
        rows, asked = reads(offset=1)
        self.assertFalse(set(asked) & {41, 42, 43}, "unchanged: from memory, at no call")
        self.assertTrue(all("description_html" in rows[n] for n in (41, 42, 43)))

    def test_system_items_are_read_on_the_coordinator_lane(self):
        lane = "cccccccc-cccc-4ccc-8ccc-000000000099"
        self.plane.labels[lane] = "for:coordinator"
        cases = [("builder/app/7", "Builder: Fix the workflow"),
                 ("unstick/app/8/follow", "Builder: Fix the workflow"),
                 ("unstick/app/9/follow12", "Builder: Fix the workflow"),
                 ("unstick/app/10", "Builder: Fix the workflow"),
                 ("ghost/app/11", "Builder: Another proposal"),
                 ("builder/app/12/follow", "Builder: Invalid key"),
                 ("unstick/app/13/follow1", "Builder: Invalid suffix"),
                 ("builder/app/14", "An ordinary proposal")]
        for n, (key, name) in enumerate(cases, 1):
            self.plane.add(n, labels=[lane], system=True, key=key)
            self.plane.items[wid(n)]["name"] = name
        with mock.patch.object(broker, "MAX_PLANE_LANE_TEXTS", 2):
            first = self.items(backlog=True)["projects"][0]["backlog"]
            second = self.items(backlog=True)["projects"][0]["backlog"]
        third = self.items(backlog=True)["projects"][0]["backlog"]
        self.assertEqual({r["sequence_id"]: r["description_html"] for r in first if "description_html" in r},
                         {n: f"<p>Text of {n}.</p>" for n in (1, 2)})
        self.assertEqual({r["sequence_id"]: r["description_html"] for r in second if "description_html" in r},
                         {n: f"<p>Text of {n}.</p>" for n in (1, 2, 3, 4)}, "the first two from memory")
        self.assertEqual([r["sequence_id"] for r in third if "description_html" in r], list(range(1, 9)), "any of the system's own, not only a builder's")

    def test_the_tracker_s_own_blockers_and_the_week_s_cycle(self):
        """Each read row carries the open items it is
        blocked by in Plane's relations, and which rows are in this week's
        and next week's cycle."""
        for n in range(1, 5):
            self.plane.add(n)
        self.plane.blocked[wid(1)] = [wid(2), wid(4)]
        self.plane.items.pop(wid(4))                      # a blocker that is closed is no longer listed: it blocks nothing
        self.plane.cycles = [{"id": "eeeeeeee-eeee-4eee-8eee-000000000001", "name": "Week of 2027-01-11", "start_date": "2027-01-11", "end_date": "2027-01-17"},
                             {"id": "eeeeeeee-eeee-4eee-8eee-000000000002", "name": "Week of 2027-01-18", "start_date": "2027-01-18", "end_date": "2027-01-24"}]
        self.plane.cycle_items = {"eeeeeeee-eeee-4eee-8eee-000000000001": [wid(2)], "eeeeeeee-eeee-4eee-8eee-000000000002": [wid(3)]}
        document = self.items(backlog=True, offset=0)
        rows = {row["sequence_id"]: row for row in document["projects"][0]["backlog"]}
        self.assertIs(document["relations"], True)
        self.assertEqual(rows[1]["blocked_by"], [2])
        self.assertEqual((rows[2].get("cycle"), rows[3].get("cycle"), rows[1].get("cycle")), ("current", "next", None))

    def test_a_ready_item_and_a_backlog_row_carry_what_the_tick_orders_by(self):
        """Its priority, its due date and the week's cycle (agentlib/workorder.py), for an item a person made ready too."""
        self.plane.add(1, labels=[READY], priority="high")
        self.plane.add(2, priority="urgent")
        self.plane.add(3, priority="whatever")
        self.plane.items[wid(1)]["target_date"] = "2027-01-20"
        self.plane.items[wid(2)]["target_date"] = "next week"
        self.plane.cycles = [{"id": "eeeeeeee-eeee-4eee-8eee-000000000001", "name": "Week of 2027-01-11", "start_date": "2027-01-11", "end_date": "2027-01-17"}]
        self.plane.cycle_items = {"eeeeeeee-eeee-4eee-8eee-000000000001": [wid(1)]}
        project = self.items(backlog=True, offset=0)["projects"][0]
        (ready,) = project["items"]
        self.assertEqual((ready["priority"], ready["due"], ready.get("cycle")), ("high", "2027-01-20", "current"))
        self.assertEqual([(row["priority"], row["due"]) for row in project["backlog"]], [("urgent", None), ("none", None)])
        self.assertTrue(any("target_date" in query for _method, _route, query in self.plane.calls), "asked of Plane")

    def test_an_order_update_marks_the_item_first_not_now_or_by_priority(self):
        """One action says when an item goes (docs/lead.md, "Which ticket is next")."""
        self.plane.add(1, labels=[REPO_APP])

        def send(n, order):
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": f"order/{n}", "text": "Asked for.", "links": [], "state": "", "order": order}]}
            return broker.parse_plane_updates(json.dumps(body).encode()), lambda parsed: self.desk.updates("example", parsed)[0]

        def named():
            return sorted(self.plane.labels[label] for label in self.plane.items[wid(1)]["labels"])

        parsed, go = send(1, "this-first")
        self.assertEqual((go(parsed)["order"], named()), ("ok", ["repo:app", "this-first"]), "made when missing; its other labels stay")
        parsed, go = send(2, "not-now")
        self.assertEqual((go(parsed)["order"], named()), ("ok", ["not-now", "repo:app"]), "one of the two")
        parsed, go = send(3, "clear")
        self.assertEqual((go(parsed)["order"], named()), ("ok", ["repo:app"]))
        parsed, go = send(4, "high")
        self.assertEqual((go(parsed)["order"], self.plane.items[wid(1)]["priority"]), ("ok", "high"))
        self.assertEqual(go(parsed)["result"], "present", "said once: a priority a person set since is not set back")
        for bad in ("first", "Urgent", 1, ["high"]):
            self.assertIsNone(send(5, bad)[0], bad)
        self.assertIs(self.items()["order"], True, "the tick sends one only to a broker that says so")

    def test_a_blocked_by_update_writes_the_relation(self):
        self.plane.add(1)
        self.plane.add(2)
        body = {"updates": [{"project": PROJECT, "item": wid(1), "key": "relation/abc", "text": "What this waits on, as the tracker's own blocked-by: ACME-2.",
                             "links": [], "state": "", "blocked_by": ["ACME-2"]}]}
        parsed = broker.parse_plane_updates(json.dumps(body).encode())
        (result,) = self.desk.updates("example", parsed)
        self.assertEqual((result["result"], result["blocked_by"]), ("posted", "ok"))
        self.assertEqual(self.plane.blocked[wid(1)], [wid(2)])
        body["updates"][0].update(key="relation/def", blocked_by=["ACME-9"])
        self.assertEqual(self.desk.updates("example", broker.parse_plane_updates(json.dumps(body).encode()))[0]["blocked_by"], "unknown_ref")
        for bad in (["acme-2"], ["ACME-2"] * 2, [f"ACME-{n}" for n in range(1, 8)], "ACME-2"):
            body["updates"][0]["blocked_by"] = bad
            self.assertIsNone(broker.parse_plane_updates(json.dumps(body).encode()), bad)

    def test_every_open_item_is_listed_not_the_oldest_400(self):
        """On 2 Dec 2026 a project had ~800 open items and the backlog
        listed the oldest 400, so the newest half was never promoted, closed
        as done or put in review."""
        for n in range(1, 451):
            self.plane.add(n)
        project = self.items(backlog=True, offset=0)["projects"][0]
        self.assertEqual((len(project["backlog"]), project["backlog_more"]), (450, 0))
        self.assertIn(450, {row["sequence_id"] for row in project["backlog"]})

    def test_a_system_item_carries_its_key(self):
        """2 Dec 2026: the listing did not ask Plane for `external_id`, so
        every backlog row's key was empty and the lead's accepted system
        proposals (their Triage line is found by key) never promoted."""
        self.plane.add(3, system=True, key="proposal/keeper/2026-12-02/1")
        self.plane.add(4)
        rows = {row["sequence_id"]: row for row in self.items(backlog=True, offset=0)["projects"][0]["backlog"]}
        self.assertEqual((rows[3]["key"], rows[4]["key"]), ("proposal/keeper/2026-12-02/1", None))
        (listing,) = {q for m, r, q in self.plane.calls if r.endswith("work-items/") and "external_source" in q}
        self.assertIn("external_id", listing)

    def test_a_sub_item_names_its_parent(self):
        """Each backlog row says its parent's number."""
        for n in (1, 2):
            self.plane.add(n)
        self.plane.items[wid(2)]["parent"] = wid(1)
        rows = {row["sequence_id"]: row for row in self.items(backlog=True, offset=0)["projects"][0]["backlog"]}
        self.assertEqual((rows[1]["parent"], rows[2]["parent"]), (None, 1))

    def test_the_leads_parts_that_closed_are_listed_with_their_parent(self):
        """docs/lead.md, "Grooming the backlog": the tick closes an item
        the lead split once every part it filed is Done, so the listing says
        which parts finished or were cancelled, with their parent and key."""
        for n in (1, 2, 3, 4, 5, 6):
            self.plane.add(n, system=n > 1)
        parts = {2: ("parts/x/app", DONE, "2026-12-01T00:00:00Z"), 3: ("parts/x/web", CANCELLED, "2026-12-02T00:00:00Z"),
                 4: ("parts/x/api", TODO, OLD), 5: ("lead/abc", DONE, OLD), 6: ("parts/x/ops", DONE, OLD)}
        for n, (key, state, updated) in parts.items():
            self.plane.items[wid(n)].update(external_id=key, state=state, updated_at=updated, parent=wid(1) if n != 6 else None)
        project = self.items(backlog=True, offset=0)["projects"][0]
        self.assertEqual(project["parts_closed"], [
            {"id": wid(3), "ref": "ACME-3", "key": "parts/x/web", "parent": 1, "group": "cancelled", "updated_at": "2026-12-02T00:00:00Z"},
            {"id": wid(2), "ref": "ACME-2", "key": "parts/x/app", "parent": 1, "group": "completed", "updated_at": "2026-12-01T00:00:00Z"}],
            "open parts, other keys, a part with no parent and a person's item are not listed")
        self.assertNotIn(wid(2), [row["id"] for row in project["backlog"]], "a closed part is not in the backlog")
        self.assertNotIn("parts_closed", self.items(offset=0)["projects"][0], "only with the backlog")

    def test_the_systems_open_items_the_backlog_leaves_out_are_named(self):
        """In the intake, handed over or past a limit, they are open: the tick must not take one for closed (scripts/agentlib/planner.py `lists_all_open`)."""
        for n in (1, 2, 3):
            self.plane.add(n, system=n > 1, state=TODO if n == 3 else INTAKE, key=f"unstick/app/{n}")
        project = self.items(backlog=True, offset=0)["projects"][0]
        self.assertEqual((project["unlisted"], [row["id"] for row in project["backlog"]]), ([{"id": wid(2), "key": "unstick/app/2"}], [wid(3)]))
        self.plane.add(4, system=True, labels=[READY], key="unstick/app/4")
        self.plane.add(5, system=True, state=DONE, key="unstick/app/5")
        with mock.patch.object(broker, "MAX_PLANE_BACKLOG", 0):
            project = self.items(backlog=True, offset=0)["projects"][0]
        self.assertEqual([row["key"] for row in project["unlisted"]], ["unstick/app/2", "unstick/app/3", "unstick/app/4"], "a finished one is not")
        self.assertNotIn("unlisted", self.items(offset=0)["projects"][0], "only with the backlog")

    def test_every_open_item_is_listed_and_a_full_answer_leaves_out_texts_in_turn(self):
        """2026-12-23: 3,145 open and a list of 3000, oldest first: whatever was filed that night was seen by nobody."""
        self.assertEqual(broker.MAX_PLANE_BACKLOG, broker.PLANE_LIST_PAGES * 500, "as many as are read")
        for n in range(1, 7):
            self.plane.add(n, priority="high" if n == 1 else "none", labels=[LEAD_LANE] if n == 2 else ())
        rows = lambda offset: self.items(backlog=True, offset=offset)["projects"][0]["backlog"]
        whole = rows(0)
        self.assertTrue(all("description_html" in row for row in whole))
        one = len(json.dumps({"description_html": whole[5]["description_html"]}))
        size = len(json.dumps(self.items(backlog=True, offset=0)["projects"]))
        with mock.patch.object(broker, "MAX_PLANE_LISTS_BYTES", size - one):
            said = [{row["sequence_id"] for row in rows(offset) if "description_html" in row} for offset in (0, 300, 600, 900, 1200)]
        self.assertTrue(all(len(seen) < 6 and {1, 2} <= seen for seen in said), "the urgent and the lead's keep theirs")
        self.assertEqual(set().union(*said), {1, 2, 3, 4, 5, 6}, "each has its turn")
        # None is left out again before every other one was: 240 neighbours lost theirs tick after tick (2026-12-26).
        freed = sum(len(json.dumps({name: whole[5][name]})) for name in ("description_html", "truncated", "written_by") if name in whole[5])
        with mock.patch.object(broker, "MAX_PLANE_LISTS_BYTES", size - freed - 1):
            left = [[row["sequence_id"] for row in rows(300) if "description_html" not in row] for _ in range(4)]
        self.assertEqual({len(gone) for gone in left}, {2})
        for before, after in zip(left, left[1:]):
            self.assertEqual(sorted(before + after), [3, 4, 5, 6], "even when two ticks ask with one number")
        with mock.patch.object(broker, "MAX_PLANE_LISTS_BYTES", 10):
            self.assertEqual([row["sequence_id"] for row in rows(0)], [1, 2, 3, 4, 5, 6], "never an item itself")

    def test_what_vector_filed_in_place_of_a_dropped_ticket_is_listed_open_or_closed(self):
        """docs/lead.md, "A ghost that let go": the tick closes the old item as replaced only when it finds the new one here."""
        rows = {1: ("unstick/app/501", TODO), 2: ("unstick/app/502", DONE), 3: ("unstick/app/503", CANCELLED), 4: ("unstick/app/504/follow", TODO),
                5: ("finding/ab12/20261220", DONE), 6: ("unstick/app/506", TODO), 7: ("pile/app/507", DONE)}
        for n, (key, state) in rows.items():
            self.plane.add(n, system=n != 6)
            self.plane.items[wid(n)].update(external_id=key, state=state)
        self.assertEqual(sorted(self.items(backlog=True, offset=0)["projects"][0]["refiles"], key=lambda r: r["ref"]), [
            {"key": "unstick/app/501", "ref": "ACME-1", "group": "open"}, {"key": "unstick/app/502", "ref": "ACME-2", "group": "completed"},
            {"key": "unstick/app/503", "ref": "ACME-3", "group": "cancelled"},
            {"key": "unstick/app/504/follow", "ref": "ACME-4", "group": "open"}, {"key": "pile/app/507", "ref": "ACME-7", "group": "completed"}], "what a narrowing left over too; not another key or a person's own")
        self.assertNotIn("refiles", self.items(offset=0)["projects"][0], "only with the backlog")
        with mock.patch.object(broker, "MAX_PLANE_REFILES", 2):
            self.assertNotIn("refiles", self.items(backlog=True, offset=0)["projects"][0], "a cut list would read as: there is none")

    def test_the_text_of_a_system_item_a_ghost_holds_is_apart_from_the_groomed_ones(self):
        """docs/lead.md, "A ghost that let go": who asked for it is read from the item as it is now."""
        for n in (1, 2, 3):
            self.plane.add(n, system=n != 2, key=f"finding/ab{n}/20261220" if n != 2 else None)
            self.plane.items[wid(n)].update(description_html=f"<p>Text {n}</p>", assignees=[VECTOR] if n != 3 else [])
        accounts = {"ghosts": "ghosts@ghosts.acme.invalid", "vector": "vector@ghosts.acme.invalid"}
        rows = lambda offset=0: {row["sequence_id"]: row for row in self.desk.items(
            "example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts", "vector"), backlog=True, offset=offset)["projects"][0]["backlog"]}
        first = rows()
        self.assertEqual((first[1]["held_html"], first[1]["held_cut"], "description_html" in first[1]), ("<p>Text 1</p>", False, False))
        self.assertFalse("held_html" in first[2] or "held_html" in first[3], "a person's own, or one no ghost holds")
        self.assertEqual([first[n].get("given_at") for n in (1, 2, 3)], ["", "", None], "no person gave it to that ghost")
        # The probe of who assigned it reads the item too, each time.
        ends = lambda end: len([r for _m, r, _q in self.plane.calls if r.endswith(f"work-items/{wid(1)}/{end}")])
        rows()
        self.assertEqual((ends(""), ends("activities/")), (3, 3), "twice by the probe, once for this: unchanged, it comes from memory")
        self.plane.items[wid(1)].update(description_html="<p>The owner asked for this.</p>", updated_at="2027-01-15T07:30:00Z")
        self.assertIn("owner", rows()[1]["held_html"])
        self.plane.add(4, system=True, key="finding/ab4/20261220", assignees=[VECTOR])
        rows()
        with mock.patch.object(broker, "MAX_PLANE_HELD_BYTES", 80):
            seen = [{n for n, row in rows().items() if "held_html" in row} for _ in range(3)]
        self.assertEqual(seen, [seen[0], {1, 4} - seen[0], seen[0]], "as much as one answer holds, the next one goes on where it stopped")
        with mock.patch.object(broker, "MAX_PLANE_ANSWER_BYTES", 100):
            self.assertEqual({n for n, row in rows().items() if "held_html" in row}, {1, 4}, "how much one call to Plane may answer is another limit")
        with mock.patch.object(broker, "MAX_PLANE_TICK_BYTES", 100):
            self.assertFalse(any("held_html" in row for row in rows().values()), "the lists fill the answer: no such text with them")
            self.plane.items[wid(1)]["assignees"] = self.plane.items[wid(4)]["assignees"] = []
            self.assertEqual(len(rows()), 4, "and with no such text at all")

    def test_an_alerts_ticket_the_watch_gave_a_ghost_comes_whole(self):
        """docs/events.md, "Lab alerts": that ghost holds nothing back (ticket 5242 was counted quiet for four days while its alert fired)."""
        for n, key in ((1, "ghost/501/event/1"), (2, "finding/ab2/20261220"), (3, "ghost/501/split/1")):
            self.plane.add(n, system=True, key=key, assignees=[VECTOR])
            self.plane.activities[wid(n)] = [{"verb": "updated", "field": "assignees", "actor": VECTOR, "new_identifier": VECTOR, "created_at": OLD}]
        accounts = {"ghosts": "ghosts@ghosts.acme.invalid", "vector": "vector@ghosts.acme.invalid"}
        for probes in (25, 0):          # among the last changed, whose assignment is looked at, or past them
            with self.subTest(probes), mock.patch.object(broker, "MAX_PLANE_ASSIGNED_PROBES", probes):
                found = self.desk.items("example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts", "vector"), backlog=True, offset=0)["projects"][0]
                texts = {row["sequence_id"]: row.get("description_html") for row in found["backlog"]}
                self.assertEqual(texts.get(1), "<p>Text of 1.</p>")
                self.assertEqual({n for n, text in texts.items() if text}, {1}, "no other item a ghost holds")
                self.assertEqual({row["sequence_id"] for row in found["by_bot"]}, {2, 3} if probes else set())

    def test_when_a_person_last_gave_an_item_to_its_ghost(self):
        """The tick takes no ghost off that a person put on after its last try."""
        accounts = {"ghosts": "ghosts@ghosts.acme.invalid", "vector": "vector@ghosts.acme.invalid"}
        gave = lambda who, at, to=VECTOR: {"verb": "updated", "field": "assignees", "actor": who, "new_identifier": to, "created_at": at}
        for n, log in ((1, [gave(MEMBER, "2026-12-01T00:00:00Z"), gave(MEMBER, "2026-11-01T00:00:00Z")]), (2, [gave(SHARED_MEMBER, "2026-12-01T00:00:00Z")]),
                       (3, [gave(MEMBER, "2026-12-01T00:00:00Z", SHARED_MEMBER)])):
            self.plane.add(n, system=True, key=f"finding/ab{n}/20261220", assignees=[VECTOR])
            self.plane.activities[wid(n)] = log
        rows = lambda: {row["sequence_id"]: row for row in self.desk.items(
            "example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts",), backlog=True, offset=0)["projects"][0]["backlog"]}
        self.assertEqual({n: row["given_at"] for n, row in rows().items()}, {1: "2026-12-01T00:00:00Z", 2: "", 3: ""}, "the newest; a bot's or another account's is none")
        self.assertEqual({n: row["given_at"] for n, row in rows().items()}, {1: "2026-12-01T00:00:00Z", 2: "", 3: ""}, "from memory")
        # The memory is of these accounts: with another account taken for the ghost's, it is read anew.
        self.assertTrue(all(kept[0][1] == frozenset({VECTOR}) for kept in self.desk._held_texts.values()))
        self.plane.activities[wid(3)] = [dict(gave(MEMBER, "2026-12-03T00:00:00Z"), actor=None)]
        self.plane.items[wid(3)]["updated_at"] = "2026-12-03T00:00:00Z"
        self.assertNotIn("given_at", rows()[3], "an assignment nobody is named for is not known, never nobody's")
        reads = lambda: len([r for _m, r, _q in self.plane.calls if r.endswith(f"work-items/{wid(3)}/activities/")])
        before = reads()
        self.assertNotIn("given_at", rows()[3])
        self.assertEqual(reads(), before, "asked once until it changes, so it holds up no other")
        self.plane.items[wid(1)]["updated_at"] = "2027-01-15T07:59:30Z"
        self.assertNotIn("given_at", rows()[1], "changed a moment ago: Plane's log may lag behind")
        found = self.desk.items("example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts", "vector"), backlog=True, offset=0)["projects"][0]
        self.assertEqual([item["sequence_id"] for item in found["items"] if item["assigned_by"]["bot"]], [2])
        self.assertEqual([(row["sequence_id"], row["given_at"]) for row in found["by_bot"]], [(2, "")], "a bot's assignment hands nothing over: the tick may take it off again")
        self.assertEqual(([row["sequence_id"] for row in found["backlog"]], found["backlog_more"]), ([3], 0), "in no other list, count or reading budget")

    def test_an_account_the_register_does_not_know_is_named(self):
        """docs/lead.md, "A ghost that let go": a ghost that left the cast keeps its account and its items."""
        old, tool, workspace = "55555555-5555-4555-8555-000000000001", "55555555-5555-4555-8555-000000000002", self.desk.sites["example"].workspace
        members = lambda desk, *a, _of=type(self.desk)._members: {**_of(desk, *a),
            old: {"name": "Static", "role": 15, "kind": "ghost", "ghost": "static", "email": f"bot_ghost_static_{workspace}@bots.invalid", "bot": True},
            tool: {"name": "importer", "role": 15, "kind": "bot", "ghost": None, "email": "importer@bots.invalid", "bot": True}}
        accounts = {"ghosts": "ghosts@ghosts.acme.invalid", "vector": "vector@ghosts.acme.invalid"}
        for n, who in ((1, old), (2, tool), (3, MEMBER), (4, VECTOR)):
            self.plane.add(n, assignees=[who])
        self.plane.activities[wid(1)] = [{"verb": "updated", "field": "assignees", "actor": MEMBER, "new_identifier": old, "created_at": "2026-12-01T00:00:00Z"}]
        with mock.patch.object(type(self.desk), "_members", members):
            read = lambda accounts: {row["sequence_id"]: row for row in self.desk.items(
                "example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts",), backlog=True, offset=0)["projects"][0]["backlog"]}
            rows = read(accounts)
            self.assertEqual({n: row["assignees"][0].get("unknown") for n, row in rows.items()}, {1: "static", 2: "importer", 3: None, 4: None})
            self.assertEqual((rows[1]["given_at"], rows[2]["given_at"]), ("2026-12-01T00:00:00Z", ""), "when a person gave it to that one is read")
            self.assertNotIn("bots.invalid", json.dumps(rows), "never its address")
            self.assertNotIn("description_html", rows[1], "its text is read once the account is off")
            self.assertNotIn("unknown", json.dumps(read({})), "no register, nothing to compare with")

    def test_a_failed_read_of_what_a_ghost_holds_costs_no_other(self):
        self.plane.add(1, system=True, key="finding/ab1/20261220", assignees=[VECTOR])
        accounts = {"ghosts": "ghosts@ghosts.acme.invalid", "vector": "vector@ghosts.acme.invalid"}
        with mock.patch.object(self.desk, "_held", side_effect=broker.PlaneError("away")):
            found = self.desk.items("example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts",), backlog=True, offset=0)["projects"][0]
        self.assertEqual([(row["sequence_id"], "given_at" in row) for row in found["backlog"]], [(1, False)])

    def test_what_a_bot_gave_to_the_shared_account_comes_whole(self):
        """It waits for nobody: with its text and what it waits on, the tick may groom it while it is among the last changed."""
        accounts = {"ghosts": "ghosts@ghosts.acme.invalid", "vector": "vector@ghosts.acme.invalid"}
        for n in (1, 2):
            self.plane.add(n, assignees=[SHARED_MEMBER] if n == 1 else [], labels=[LEAD_LANE] if n == 1 else [])
        self.plane.activities[wid(1)] = [{"verb": "updated", "field": "assignees", "actor": SHARED_MEMBER, "new_identifier": SHARED_MEMBER, "created_at": OLD}]
        self.plane.blocked[wid(1)] = [wid(2)]
        found = lambda: self.desk.items("example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts",), backlog=True, offset=0)["projects"][0]
        reads = lambda: len([r for _m, r, _q in self.plane.calls if r.endswith(f"work-items/{wid(1)}/relations/")])
        for _again in range(2):
            (row,) = found()["by_bot"]
            self.assertEqual((row["description_html"], row["blocked_by"], "given_at" in row, reads()), ("<p>Text of 1.</p>", [2], False, 1))
            self.assertTrue(row["founder_answer_read"], "on a lane: whether the owner answered there")
        with mock.patch.object(broker, "MAX_PLANE_BACKLOG", 0):
            self.assertEqual(found()["by_bot"][0]["blocked_by"], [2], "open, though the list was cut before it")

    def test_an_item_changed_since_the_tick_read_it_is_left_as_it_is(self):
        self.plane.add(1)
        def close(seen):
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": "replaced/app/501/20261222", "links": [], "state": "group:cancelled", "text": "Closed as replaced.", "if_unchanged": seen}]}
            (parsed,) = broker.parse_plane_updates(json.dumps(body).encode())
            (result,) = self.desk.updates("example", [parsed])
            return result["result"], result["why"], len([c for c in self.plane.calls if c[0] in ("POST", "PATCH")])
        self.assertEqual(close(RECENT), ("dropped", "changed_since", 0), "no comment either; the next tick decides anew")
        self.assertEqual(close(OLD)[0], "posted", "as it was read")

    def test_an_item_is_not_closed_as_replaced_by_one_cancelled_since(self):
        """Both would be closed then, and the work nowhere (control#5022)."""
        def close(state=None, wanted="ACME-2", there=True, day="20261222"):
            self.plane.add(1)
            if there:
                self.plane.add(2, state=state)
            else:
                self.plane.items.pop(wid(2), None)
            self.plane.calls.clear()
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": f"replaced/app/501/{day}", "links": [], "state": "group:cancelled", "text": "Closed as replaced.",
                                 "if_unchanged": OLD, "if_wanted": wanted}]}
            (parsed,) = broker.parse_plane_updates(json.dumps(body).encode())
            (result,) = self.desk.updates("example", [parsed])
            return result["result"], result.get("why"), len([c for c in self.plane.calls if c[0] in ("POST", "PATCH")])
        self.assertEqual(close(CANCELLED), ("dropped", "other_is_over", 0), "no comment either")
        self.assertEqual(close(there=False), ("dropped", "other_is_over", 0))
        self.assertEqual(close("99999999-9999-4999-8999-999999999999"), ("failed", "unknown_state", 0), "sent again the next tick, never guessed")
        self.assertEqual(close(TODO, wanted="OTHER-2"), ("failed", "no_project", 0))
        for n, state in enumerate((TODO, DOING, DONE)):
            self.assertEqual(close(state, day=f"2026122{n}")[0], "posted")
        # Plane's route for a reference may miss one that the project's own list has.
        plane = self.plane
        self.desk._send = lambda method, url, *rest: (404, b"{}") if url.endswith("/work-items/ACME-2/") and "/projects/" not in url else plane(method, url, *rest)
        self.assertEqual(close(TODO, day="20261225")[0], "posted")
        self.assertEqual(close(CANCELLED, day="20261226"), ("dropped", "other_is_over", 0))
        # What a state means may change too: it is read again, not remembered.
        groups = {DOING: "started"}
        def send(method, url, *rest):
            status, raw = plane(method, url, *rest)
            return (status, raw.replace(b'"name": "In Progress", "group": "started"', b'"name": "In Progress", "group": "%s"' % groups[DOING].encode())) if "/states/" in url else (status, raw)
        self.desk._send = send
        self.assertEqual(close(DOING, day="20261227")[0], "posted")
        groups[DOING] = "cancelled"
        self.assertEqual(close(DOING, day="20261228"), ("dropped", "other_is_over", 0))
        # A state of the wrong shape fails this close alone: the one after it is still written.
        for shape in (b'["a"]', b'{"id": ["a"]}', b"null"):
            def send(method, url, *rest):
                status, raw = plane(method, url, *rest)
                return (status, json.dumps({**json.loads(raw), "state": json.loads(shape)}).encode()) if url.endswith("/work-items/ACME-2/") else (status, raw)
            self.desk._send = send
            self.plane.add(1)
            self.plane.add(2, state=TODO)
            self.plane.add(3)
            base = {"project": PROJECT, "links": [], "state": "group:cancelled", "text": "Closed as replaced."}
            parsed = broker.parse_plane_updates(json.dumps({"updates": [
                {**base, "item": wid(1), "key": "replaced/app/501/20270101", "if_unchanged": OLD, "if_wanted": "ACME-2"},
                {**base, "item": wid(3), "key": f"replaced/app/503/{shape.hex()}"}]}).encode())
            first, second = self.desk.updates("example", parsed)
            self.assertEqual((first["result"], first["why"], second["result"]), ("failed", "unknown_state", "posted"), shape)
        self.desk._send = plane
        for wrong in (7, "acme-2", "ACME-0", "ACME-2/../x"):
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": "replaced/app/501/1", "links": [], "state": "", "text": "x", "if_wanted": wrong}]}
            self.assertIsNone(broker.parse_plane_updates(json.dumps(body).encode()), wrong)

    def test_a_closed_item_is_taken_back_only_when_no_person_closed_it(self):
        """2026-12-26: two tickets the lead cancelled and ten the idle switch closed could be put back by nobody."""
        count, plane = iter(range(1, 99)), self.plane

        def send(method, url, *rest):       # the lab's own accounts have such addresses (`plane_member_kind`)
            status, raw = plane(method, url, *rest)
            return status, raw.replace(b"@ghosts.acme.invalid", b"@bots.invalid")
        self.desk._send = send

        def take(actor=SHARED_MEMBER, state=DONE, days=13.0, whose="system", log=None, key=None, **over):
            key = key or f"choice/{next(count)}"
            self.plane.add(1, state=state)
            self.plane.items[wid(1)].update(over)
            moved = lambda who, to, ago: {"field": "state", "verb": "updated", "actor": who, "new_identifier": to, "created_at": iso(NOW - ago * 86400)}  # noqa: E731
            self.plane.activities[wid(1)] = log if log is not None else [moved(MEMBER, TODO, days + 3), moved(actor, state, days), {"field": "labels", "actor": MEMBER, "created_at": iso(NOW - 60)}]
            self.plane.calls.clear()
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": key, "links": [], "state": "Todo", "text": "Reopened.", "reopen": whose}]}
            (parsed,) = broker.parse_plane_updates(json.dumps(body).encode())
            (result,) = self.desk.updates("example", [parsed])
            return result["result"], result.get("why"), self.plane.items[wid(1)]["state"], len([c for c in self.plane.calls if c[0] == "POST"])
        for state in (DONE, CANCELLED):
            self.assertEqual(take(state=state), ("posted", "ok", TODO, 1), "the system closed it 13 days ago")
        self.assertEqual(take(VECTOR), ("posted", "ok", TODO, 1))
        self.assertEqual(take(MEMBER), ("dropped", "closed_by_a_person", DONE, 0), "no comment either")
        self.assertEqual(take("99999999-9999-4999-8999-999999999999")[:2], ("dropped", "closed_by_a_person"), "someone who left")
        self.assertEqual(take(external_source=broker.linearsync.SOURCE)[:2], ("dropped", "closed_by_a_person"), "closed in Linear, by nobody knows whom")
        self.assertEqual(take(days=15.0), ("dropped", "closed_long_ago", DONE, 0))
        for log in ([], [{"field": "state", "actor": SHARED_MEMBER, "new_identifier": TODO, "created_at": OLD}]):
            self.assertEqual(take(log=log), ("failed", "log_behind", DONE, 0), "Plane has not written the change yet: asked again")
        self.assertEqual(take(MEMBER, days=40.0, whose="anyone"), ("posted", "ok", TODO, 1), "an owner takes back any")
        self.assertEqual(take(state=DOING), ("posted", "ok", DOING, 1), "open already, and started: it stays where it is")
        for wrong in (True, "yes", 1):
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": "choice/x", "links": [], "state": "", "text": "x", "reopen": wrong}]}
            self.assertIsNone(broker.parse_plane_updates(json.dumps(body).encode()), wrong)

    def test_texts_stop_before_the_deadline_rather_than_fail_the_answer(self):
        """60 texts are 120 calls to Plane: a slow Plane must cost texts, never
        the whole answer (the ready items and the backlog's list still come)."""
        for n in range(1, 41):
            self.plane.add(n)
        clock = [0.0]
        slow = self.plane

        def send(*args):
            clock[0] += 1.0                  # every call to Plane takes a second
            return slow(*args)
        self.desk = broker.PlaneDesk(self.desk.sites, self.dir.name, send=send, clock=lambda: NOW, monotonic=lambda: clock[0])
        project = self.items(backlog=True, offset=0)["projects"][0]
        read = [row for row in project["backlog"] if "description_html" in row]
        self.assertEqual(len(project["backlog"]), 40, "every open item still listed")
        self.assertTrue(0 < len(read) < 40, len(read))
        self.assertLessEqual(clock[0], broker.PLANE_DEADLINE_SECONDS)

    def test_the_asks_on_quiet_items_in_progress(self):
        self.plane.add(1, state=DOING, updated=OLD)
        self.plane.comments[wid(1)] = [{"external_source": "ghosts", "external_id": f"{wid(1)}/stale/2026-11-01", "created_at": "2026-11-02T00:00:00Z",
                                        "actor": SHARED_MEMBER}]
        self.plane.add(2, state=DOING, updated=OLD)
        self.plane.comments[wid(2)] = [{"external_source": "ghosts", "external_id": f"{wid(2)}/stale/2026-11-01", "created_at": "2026-11-02T00:00:00Z",
                                        "actor": SHARED_MEMBER},
                                       {"external_source": None, "external_id": None, "created_at": "2026-11-03T00:00:00Z", "actor": MEMBER}]
        self.plane.add(3, state=DOING, updated=OLD)
        rows = {row["sequence_id"]: row for row in self.items(backlog=True)["projects"][0]["backlog"]}
        self.assertEqual((rows[1]["asked_at"], rows[1]["answered"]), ("2026-11-02T00:00:00Z", False))
        self.assertEqual(rows[2]["answered"], True, "a person commented after the ask")
        self.assertEqual((rows[3]["asked_at"], rows[3]["answered"]), (None, False))

    def test_the_default_assignee_is_never_counted_as_ready(self):
        """The shared account is the project's default assignee: an item that
        carries it was handed over only when Plane's log shows someone adding
        it. Those past the probes are `unchecked`, never `more` ready ones
        (the tick's warning said "34 more ready item(s)" for these)."""
        for n in range(1, 31):
            self.plane.add(n, assignees=[SHARED_MEMBER])
        (project,) = self.items()["projects"]
        self.assertEqual((project["items"], project["more"], project["unchecked"]), ([], 0, 30 - broker.MAX_PLANE_ASSIGNED_PROBES))

    def test_the_leads_done_when_line_is_appended_once(self):
        self.plane.add(1)
        body = {"updates": [{"project": PROJECT, "item": wid(1), "key": "donewhen/abc", "links": [], "state": "",
                             "text": "The lead added how anyone can tell this is finished.", "done_when": "a test reads a file & gets every line."}]}
        (parsed,) = broker.parse_plane_updates(json.dumps(body).encode())
        self.assertEqual(self.desk.updates("example", [parsed])[0]["done_when"], "ok")
        self.assertTrue(self.plane.items[wid(1)]["description_html"].endswith("<p><strong>Done when:</strong> a test reads a file &amp; gets every line.</p>"))
        self.plane.add(2)
        self.plane.items[wid(2)]["description_html"] = "<p>Done when: it builds.</p>"
        body["updates"][0].update(item=wid(2))
        (parsed,) = broker.parse_plane_updates(json.dumps(body).encode())
        self.assertEqual(self.desk.updates("example", [parsed])[0]["done_when"], "unchanged", "a person's line stays the only one")
        for bad in ("short", "x" * 401, "two\nlines of it, long enough to count"):
            body["updates"][0]["done_when"] = bad
            self.assertIsNone(broker.parse_plane_updates(json.dumps(body).encode()), bad)

    def test_what_an_item_is_worth_is_one_label_of_each_kind_and_a_date_it_had_none_of(self):
        """docs/lead.md, "The facts on a ticket"."""
        self.plane.add(1, labels=[REPO_APP])

        def send(n, **said):
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": f"facts/{n}", "text": "What it is for.", "links": [], "state": "", **said}]}
            return broker.parse_plane_updates(json.dumps(body).encode())

        def named():
            return sorted(self.plane.labels[label] for label in self.plane.items[wid(1)]["labels"])

        (done,) = self.desk.updates("example", send(1, facts=["goal:O3", "impact:some", "size:M"], due="2026-12-31"))
        self.assertEqual((done["facts"], done["due"], named()), ("ok", "ok", ["goal:O3", "impact:some", "repo:app", "size:M"]), "made when missing")
        self.assertEqual(self.plane.items[wid(1)]["target_date"], "2026-12-31")
        (done,) = self.desk.updates("example", send(2, facts=["goal:upkeep", "impact:little"], due="2027-01-31"))
        self.assertEqual((done["facts"], done["due"], named()), ("ok", "unchanged", ["goal:upkeep", "impact:little", "repo:app", "size:M"]))
        # A ticket filed as XL (its size label) that is sized again keeps one size, not two.
        self.desk.updates("example", send(4, facts=["size:XL"]))
        self.assertEqual(named(), ["goal:upkeep", "impact:little", "repo:app", "size:XL"])
        self.desk.updates("example", send(5, facts=["size:M"]))
        self.assertEqual(named(), ["goal:upkeep", "impact:little", "repo:app", "size:M"])
        self.assertEqual(self.plane.items[wid(1)]["target_date"], "2026-12-31", "a date it has stays")
        for bad in ({"facts": ["goal:soon"]}, {"facts": ["goal:O1", "goal:O2"]}, {"facts": "goal:O1"}, {"facts": ["repo:app"]}, {"due": "soon"}, {"due": 1}):
            self.assertIsNone(send(3, **bad), bad)
        self.assertIs(self.items()["facts"], True, "the tick sends them only to a broker that says so")

    def test_vectors_narrower_words_stand_above_the_items_own_once(self):
        """2026-12-18: 501 dropped tickets had been filed again as new items since 2 December, their own items still open."""
        self.plane.add(1)
        own = "<p>Nick's words.</p><p>Done when: everything works.</p>"
        self.plane.items[wid(1)]["description_html"] = own
        words = {"from": "app#12", "title": "Keep a file's last line", "why": "The rest needs a route that is <not> there.", "done_when": "The parser test passes."}
        update = {"project": PROJECT, "item": wid(1), "key": "narrowed/app/12", "links": [], "state": "", "text": "VECTOR narrowed this ticket.", "rescope": words}

        def send():
            (parsed,) = broker.parse_plane_updates(json.dumps({"updates": [update]}).encode())
            return self.desk.updates("example", [parsed])[0]
        (parsed,) = broker.parse_plane_updates(json.dumps({"updates": [update]}).encode())
        with mock.patch.object(self.desk, "_rescope", return_value="failed_502"):
            failed = self.desk.updates("example", [parsed])[0]
        self.assertEqual((failed["result"], failed["why"]), ("failed", "rescope_failed_502"))
        self.assertFalse(self.plane.comments.get(wid(1)), "no comment, so the next tick sends it again")
        self.assertEqual((send()["rescope"], self.plane.items[wid(1)]["description_html"].endswith(own)), ("ok", True), "its own words unchanged")
        html = self.plane.items[wid(1)]["description_html"]
        self.assertTrue(html.startswith("<p><strong>Narrowed by VECTOR from app#12:</strong> Keep a file's last line</p>"), html)
        self.assertIn("is &lt;not&gt; there", html)
        send()
        self.assertEqual(self.plane.items[wid(1)]["description_html"], html, "once")
        for bad in ({**words, "from": "app"}, {**words, "done_when": "short"}, {**words, "more": "x"}, {"from": "app#12"}, "text"):
            self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [{**update, "rescope": bad}]}).encode()), bad)
        self.assertIs(self.items()["rescopes"], True)

    def test_the_words_request(self):
        request = {"request_id": "d" * 32, "business": "example", "kind": "words", "repo": "", "title": "Done when for ACME-1", "body": "a test passes.",
                   "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_words", "quote": "Done when for ACME-1"},
                   "agreement": "agreed", "decided_at": "2026-11-30T20:00:00Z", "target": "words", "key": f"plane/{wid(1)}", "decision": "done_when"}
        self.assertIsNotNone(broker.parse_lead_request(json.dumps(request).encode(), "example"))
        self.assertIsNotNone(broker.parse_lead_request(json.dumps({**request, "decision": "facts"}).encode(), "example"))
        for bad in ({"repo": "app"}, {"key": "plane/x"}, {"decision": "accept"}, {"paths": ["a"]}):
            self.assertIsNone(broker.parse_lead_request(json.dumps({**request, **bad}).encode(), "example"), bad)

    def test_the_parts_request(self):
        """docs/lead.md, "Grooming the backlog": the lead's parts of an item
        that names several repositories, or none, as `words` is shaped; the body is
        the parts, one a repository."""
        parts = [{"repo": "app", "title": "The app's half", "what": "The app shows the new field.", "done_when": "the app's test of the field passes."},
                 {"repo": "web", "title": "The site's half", "what": "The site sends the new field.", "done_when": "the site's form test sends the field."}]
        request = {"request_id": "d" * 32, "business": "example", "kind": "parts", "repo": "", "title": "Parts of ACME-1", "body": json.dumps(parts),
                   "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_parts", "quote": "Parts of ACME-1"},
                   "agreement": "agreed", "decided_at": "2026-11-30T20:00:00Z", "target": "parts", "key": f"plane/{wid(1)}", "decision": "parts"}
        self.assertIsNotNone(broker.parse_lead_request(json.dumps(request).encode(), "example"))
        for fewer in (parts[:1], [], [{**parts[0], "left": '"and the count"'}, parts[1]]):       # its one repository; work in none; and what no part covers
            self.assertIsNotNone(broker.parse_lead_request(json.dumps({**request, "body": json.dumps(fewer)}).encode(), "example"), fewer)

        def body(**change):
            return json.dumps([{**parts[0], **change}, parts[1]])
        long = [{**parts[0], "what": "x" * 1990}, {**parts[1], "what": "y" * 1990}, {**parts[0], "repo": "api", "what": "z" * 1990},
                {**parts[1], "repo": "ops", "what": "w" * 1990}]
        self.assertGreater(len(json.dumps(long)), broker.MAX_LEAD_BODY_CHARS)
        bad = [{"repo": "app"}, {"key": "plane/x"}, {"key": "keep/ACME-1/20261130T20"}, {"decision": "done_when"}, {"target": "words"}, {"paths": ["a"]},
               {"size": 2}, {"source": {**request["source"], "provenance": "lead_words"}}, {"agreement": "split"},
               {"body": json.dumps(long)}, {"body": ""}, {"body": json.dumps([parts[0], parts[0]])}, {"body": "not json"},
               {"body": json.dumps({"parts": parts})}, {"body": json.dumps(parts) + ', "more": 1'}, {"body": body(repo="../app")},
               {"body": body(repo="")}, {"body": body(title="")}, {"body": body(title="two\nlines")}, {"body": body(done_when="short")},
               {"body": body(done_when="x" * 401)}, {"body": body(what="")}, {"body": body(left="")}, {"body": body(left="two\nlines")}, {"body": body(extra="x")}, {"body": json.dumps([{**parts[0], "repo": f"r{n}"}
                                                                                                         for n in range(broker.MAX_LEAD_PARTS + 1)])}]
        for change in bad:
            self.assertIsNone(broker.parse_lead_request(json.dumps({**request, **change}).encode(), "example"), change)
        extra = dict(request, evidence="")
        self.assertIsNone(broker.parse_lead_request(json.dumps(extra).encode(), "example"))

    def update(self, n, repo="app", key="repo/app"):
        (parsed,) = broker.parse_plane_updates(json.dumps({"updates": [{"project": PROJECT, "item": wid(n), "key": key, "repo": repo, "links": [],
                                                                         "state": "", "text": "The lead set this item's repository."}]}).encode())
        return self.desk.updates("example", [parsed])[0]

    def test_the_repository_label(self):
        self.plane.add(1)
        self.assertEqual(self.update(1)["repo"], "ok")
        self.assertEqual(self.plane.items[wid(1)]["labels"], [REPO_APP])
        self.plane.add(2)
        self.assertEqual(self.update(2, repo="site", key="repo/site")["repo"], "ok")
        self.assertIn("repo:site", self.plane.labels.values(), "made when missing: a system label")
        self.plane.add(3, labels=[REPO_APP])
        self.assertEqual(self.update(3, repo="site", key="repo/site")["repo"], "unchanged", "a person's label is never replaced")
        for bad in ("../x", "a" * 46, 7):
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": "repo/x", "repo": bad, "links": [], "state": "", "text": "t"}]}
            self.assertIsNone(broker.parse_plane_updates(json.dumps(body).encode()), bad)


    def test_the_line_of_work(self):
        """ticket 365: each read row says the module it is in (or None), and an
        update adds an item in none to the catalog's module by name; a
        person's choice is never replaced."""
        parser, engine = "ffffffff-ffff-4fff-8fff-000000000001", "ffffffff-ffff-4fff-8fff-000000000002"
        self.plane.modules = [{"id": parser, "name": "Parser", "description": "The parser (acme/app)."}, {"id": engine, "name": "Engine"}]
        self.plane.module_items = {engine: [wid(2)]}
        self.plane.add(1)
        self.plane.add(2)
        document = self.items(backlog=True)
        self.assertTrue(document["modules"])
        rows = {row["sequence_id"]: row for row in document["projects"][0]["backlog"]}
        self.assertEqual((rows[1].get("module", "absent"), rows[2].get("module")), (None, "Engine"))

        def add(n, name):
            body = {"updates": [{"project": PROJECT, "item": wid(n), "key": f"module/{name}", "module": name, "links": [], "state": "",
                                 "text": "The lead put this item in its module."}]}
            (parsed,) = broker.parse_plane_updates(json.dumps(body).encode())
            return self.desk.updates("example", [parsed])[0]["module"]
        self.assertEqual(add(1, "parser"), "ok")
        self.assertEqual(self.plane.module_items[parser], [wid(1)])
        self.assertEqual(add(2, "Parser"), "unchanged", "already in a module")
        self.assertEqual(add(1, "Nope"), "unknown_module")
        for bad in ("a\nb", 7, "x" * 1000):
            body = {"updates": [{"project": PROJECT, "item": wid(1), "key": "module/x", "module": bad, "links": [], "state": "", "text": "t"}]}
            self.assertIsNone(broker.parse_plane_updates(json.dumps(body).encode()), bad)


if __name__ == "__main__":
    unittest.main()
