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
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402

URL = "https://plane.example.test"
PROJECT = "11111111-1111-4111-8111-111111111111"
SHARED = "shared-token-" + "s" * 30
TODO, DOING, DONE, CANCELLED = ("22222222-2222-4222-8222-00000000000" + str(n) for n in (1, 2, 3, 4))
READY, LEAD_LANE, REPO_APP = ("33333333-3333-4333-8333-00000000000" + str(n) for n in (1, 2, 3))
MEMBER, SHARED_MEMBER, VECTOR = ("44444444-4444-4444-8444-00000000000" + str(n) for n in (1, 2, 3))
NOW = 1800000000.0
OLD, RECENT = "2026-11-01T00:00:00Z", "2027-01-15T07:00:00Z"   # NOW is 2027-01-15T08:00:00Z


def wid(n: int) -> str:
    return f"aaaaaaaa-aaaa-4aaa-8aaa-{n:012d}"


class Plane:
    def __init__(self):
        self.labels = {READY: "ghost-ready", LEAD_LANE: "for:lead", REPO_APP: "repo:app"}
        self.items, self.comments, self.calls = {}, {}, []
        # Plane 1.5.1's relations, as its GET answers them (grouped by type),
        # and its cycles with their items.
        self.blocked = {}
        self.cycles, self.cycle_items = [], {}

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
                         {"id": DONE, "name": "Done", "group": "completed"}, {"id": CANCELLED, "name": "Cancelled", "group": "cancelled"}])
        if route == base + "labels/":
            if method == "POST":
                label = f"cccccccc-cccc-4ccc-8ccc-{len(self.labels) + 1:012d}"
                self.labels[label] = sent["name"]
                return 201, json.dumps({"id": label, "name": sent["name"]}).encode()
            return page([{"id": i, "name": n} for i, n in self.labels.items()])
        if route == base + "cycles/" and method == "GET":
            return page(self.cycles)
        for cycle in self.cycles:
            if route == f"{base}cycles/{cycle['id']}/cycle-issues/" and method == "GET":
                return page([{"id": f"dddddddd-dddd-4ddd-8ddd-{n:012d}", "issue": work} for n, work in enumerate(self.cycle_items.get(cycle["id"], []))])
        if route == base + "work-items/" and method == "GET":
            # Plane answers only the fields asked for (live, 2 Dec 2026: no
            # `external_id` unless the list names it).
            asked = next((part[len("fields="):].split(",") for part in query.split("&") if part.startswith("fields=")), None)
            return page([{k: v for k, v in item.items() if k != "description_html" and (asked is None or k in asked)}
                         for item in self.items.values()])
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
                return page([])
            if route == one + "relations/" and method == "GET":
                return 200, json.dumps({"blocking": [], "blocked_by": list(self.blocked.get(work, [])), "duplicate": [], "relates_to": []}).encode()
            if route == one + "relations/" and method == "POST":
                if sent.get("relation_type") != "blocked_by" or not isinstance(sent.get("issues"), list):
                    return 400, b'{"error": "bad"}'
                self.blocked.setdefault(work, [])
                self.blocked[work] += [i for i in sent["issues"] if i not in self.blocked[work]]
                return 201, b"[]"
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
        self.assertEqual(sorted(n for n, row in rows.items() if "description_html" in row), [2, 4, 5, 6])
        self.assertEqual(rows[2]["description_html"], "<p>Text of 2.</p>")
        self.assertEqual([(w["id"], w["role"]) for w in rows[2]["written_by"]], [(MEMBER, 20)])
        self.assertEqual((rows[3]["labels"], rows[4]["assignees"][0]["ghost"], rows[6]["system"]), (["for:lead"], "vector", True))
        self.assertEqual(rows[2]["state"], {"name": "Todo", "group": "unstarted"})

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

    def test_system_builder_handoffs_are_read_on_the_coordinator_lane(self):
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
            second = self.items(backlog=True, offset=2)["projects"][0]["backlog"]
        self.assertEqual({r["sequence_id"]: r["description_html"] for r in first if "description_html" in r},
                         {n: f"<p>Text of {n}.</p>" for n in (1, 2)})
        self.assertEqual({r["sequence_id"]: r["description_html"] for r in second if "description_html" in r},
                         {n: f"<p>Text of {n}.</p>" for n in (3, 4)})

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

    def test_the_words_request(self):
        request = {"request_id": "d" * 32, "business": "example", "kind": "words", "repo": "", "title": "Done when for ACME-1", "body": "a test passes.",
                   "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_words", "quote": "Done when for ACME-1"},
                   "agreement": "agreed", "decided_at": "2026-11-30T20:00:00Z", "target": "words", "key": f"plane/{wid(1)}", "decision": "done_when"}
        self.assertIsNotNone(broker.parse_lead_request(json.dumps(request).encode(), "example"))
        for bad in ({"repo": "app"}, {"key": "plane/x"}, {"decision": "accept"}, {"paths": ["a"]}):
            self.assertIsNone(broker.parse_lead_request(json.dumps({**request, **bad}).encode(), "example"), bad)

    def test_the_parts_request(self):
        """docs/lead.md, "Grooming the backlog": the lead's parts of an item
        that names several repositories, as `words` is shaped; the body is
        the parts, one a repository."""
        parts = [{"repo": "app", "title": "The app's half", "what": "The app shows the new field.", "done_when": "the app's test of the field passes."},
                 {"repo": "web", "title": "The site's half", "what": "The site sends the new field.", "done_when": "the site's form test sends the field."}]
        request = {"request_id": "d" * 32, "business": "example", "kind": "parts", "repo": "", "title": "Parts of ACME-1", "body": json.dumps(parts),
                   "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_parts", "quote": "Parts of ACME-1"},
                   "agreement": "agreed", "decided_at": "2026-11-30T20:00:00Z", "target": "parts", "key": f"plane/{wid(1)}", "decision": "parts"}
        self.assertIsNotNone(broker.parse_lead_request(json.dumps(request).encode(), "example"))

        def body(**change):
            return json.dumps([{**parts[0], **change}, parts[1]])
        long = [{**parts[0], "what": "x" * 1990}, {**parts[1], "what": "y" * 1990}, {**parts[0], "repo": "api", "what": "z" * 1990},
                {**parts[1], "repo": "ops", "what": "w" * 1990}]
        self.assertGreater(len(json.dumps(long)), broker.MAX_LEAD_BODY_CHARS)
        bad = [{"repo": "app"}, {"key": "plane/x"}, {"key": "keep/ACME-1/20261130T20"}, {"decision": "done_when"}, {"target": "words"}, {"paths": ["a"]},
               {"size": 2}, {"source": {**request["source"], "provenance": "lead_words"}}, {"agreement": "split"},
               {"body": json.dumps(long)}, {"body": json.dumps(parts[:1])}, {"body": json.dumps([parts[0], parts[0]])}, {"body": "not json"},
               {"body": json.dumps({"parts": parts})}, {"body": json.dumps(parts) + ', "more": 1'}, {"body": body(repo="../app")},
               {"body": body(repo="")}, {"body": body(title="")}, {"body": body(title="two\nlines")}, {"body": body(done_when="short")},
               {"body": body(done_when="x" * 401)}, {"body": body(what="")}, {"body": body(extra="x")}, {"body": json.dumps([{**parts[0], "repo": f"r{n}"}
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


if __name__ == "__main__":
    unittest.main()
