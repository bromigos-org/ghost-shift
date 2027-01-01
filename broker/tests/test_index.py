"""POST /v1/plane/index (docs/sessions.md, "The tracker"): the metadata of
the business's Plane projects for the session store's tracker projection,
for the tick's identity, and never a description, a comment or an address."""

import json
import os
import sys
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import (DONE, GUEST, ITEM_A, ITEM_B, ITEM_D, MEMBER, PLANE_TOKEN, PLANE_URL, PROJECT, FakePlane, sign, stamp,  # noqa: E402
                         tick_claims)
from test_observe import observe_claims  # noqa: E402

GHOST_USER = "55555555-5555-4555-8555-555555555553"
SHARED_BOT = "55555555-5555-4555-8555-555555555554"
CYCLE = "77777777-7777-4777-8777-777777777771"
OLD_CYCLE = "77777777-7777-4777-8777-777777777772"
MODULE = "88888888-8888-4888-8888-888888888881"
PROPOSAL = "99999999-9999-4999-8999-999999999991"


def day(now: float, days: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now + days * 86400))


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class IndexPlane(FakePlane):
    """FakePlane with assignees, dates, priorities, a cycle, a module and an
    intake proposal, as Plane 1.5.1 answers them."""

    def __init__(self, now):
        super().__init__(now)
        self.items[0].update(assignees=[MEMBER, GHOST_USER], priority="high", target_date=day(now, 5), start_date=day(now, 1),
                             updated_at=stamp(now - 60), description_html="<p>secret body</p>", name="Fix the parser " + "y" * 200)
        self.items[1].update(assignees=[SHARED_BOT, "not-a-member"], priority="bogus", updated_at=stamp(now - 30))
        self.items[2].update(updated_at=stamp(now - 40 * 86400))   # done long ago: left out
        self.items[3].update(updated_at=stamp(now - 7200))
        self.closed_recently = {"id": "66666666-6666-4666-8666-66666666666e", "name": "Done this week", "sequence_id": 11, "labels": [],
                                "state": DONE, "updated_at": stamp(now - 86400)}
        self.items.append(self.closed_recently)
        self.intake_status = 200
        self.proposals = {}                # an item's status in the intake; none: not a proposal
        self.now = now

    def __call__(self, method, url, headers, body, timeout):
        path = url[len(PLANE_URL + "/api/v1/workspaces/acme/"):]
        route = path.split("?", 1)[0]

        def page(results):
            self.calls.append((method, url, dict(headers), body))
            return 200, json.dumps({"results": results, "next_page_results": False, "next_cursor": "500:1:0"}).encode()

        if route == "members/":
            self.calls.append((method, url, dict(headers), body))
            return 200, json.dumps([
                {"id": MEMBER, "display_name": "nick", "role": 20, "email": "nick@example.org"},
                {"id": GUEST, "display_name": "visitor", "role": 5, "email": "v@example.org"},
                {"id": GHOST_USER, "display_name": "Deepwire", "role": 15, "email": "bot_ghost_deepwire_acme@bots.invalid"},
                {"id": SHARED_BOT, "display_name": "ghosts", "role": 15, "email": "bot_ghosts_acme@bots.invalid"},
            ]).encode()
        if route == f"projects/{PROJECT}/cycles/":
            return page([{"id": CYCLE, "name": "Cycle 2", "start_date": day(self.now, -5), "end_date": day(self.now, 9) + "T07:59:59Z", "total_issues": 12,
                          "completed_issues": 5},
                         {"id": OLD_CYCLE, "name": "Cycle 0", "start_date": day(self.now, -120), "end_date": day(self.now, -100), "total_issues": 3,
                          "completed_issues": 3}])
        if route == f"projects/{PROJECT}/cycles/{CYCLE}/cycle-issues/":
            return page([{"id": ITEM_A}, {"id": ITEM_D}])
        if route == f"projects/{PROJECT}/cycles/{OLD_CYCLE}/cycle-issues/":
            raise AssertionError("an old cycle's members are not read")
        if route == f"projects/{PROJECT}/modules/":
            return page([{"id": MODULE, "name": "Command Center", "status": "in-progress", "start_date": day(self.now, -9), "target_date": day(self.now, 21),
                          "total_issues": 20, "completed_issues": 4, "lead": MEMBER}])
        if route == f"projects/{PROJECT}/modules/{MODULE}/module-issues/":
            return page([{"id": ITEM_A}, {"id": ITEM_B}])
        if route.startswith(f"projects/{PROJECT}/intake-issues/") and route.count("/") == 4:
            self.calls.append((method, url, dict(headers), body))
            status = self.proposals.get(route.split("/")[3])
            return (404, b'{"error": "The requested resource does not exist."}') if status is None else (200, json.dumps({"status": status}).encode())
        if route == f"projects/{PROJECT}/intake-issues/":
            if self.intake_status != 200:
                self.calls.append((method, url, dict(headers), body))
                return self.intake_status, b'{"error": "Intake is not enabled"}'
            return page([{"id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "issue": PROPOSAL, "status": -2, "created_by": GHOST_USER,
                          "created_at": "2026-11-29T10:00:00Z", "issue_detail": {"id": PROPOSAL, "name": "Proposal: cache the index", "sequence_id": 40,
                                                                                "description_html": "<p>body</p>"}},
                         {"id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaab", "issue": PROPOSAL, "status": 7}])
        if method == "GET" and "fields=id,name," in path and route.startswith(f"projects/{PROJECT}/work-items/") and route.count("/") == 4:
            self.calls.append((method, url, dict(headers), body))
            return 200, json.dumps(next(i for i in self.items if i["id"] == route.split("/")[3])).encode()
        if route == f"projects/{PROJECT}/work-items/":
            assert "description" not in path, "the index never asks for a description"
            return page(self.items)
        return super().__call__(method, url, headers, body, timeout)


class PlaneIndex(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.plane_dir = os.path.join(self.dir.name, "plane")
        os.makedirs(os.path.join(self.plane_dir, "example"))
        with open(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(PLANE_TOKEN + "\n")
        self.fake = IndexPlane(self.now)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example", "empty"})
        self.broker.plane = broker.PlaneDesk(sites, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def index(self, body=None, token=None, authorization=None):
        body = json.dumps({"projects": ["ACME"]} if body is None else body).encode()
        return self.broker.handle("POST", "/v1/plane/index", {"authorization": authorization or f"Bearer {token or sign(tick_claims())}"},
                                  "192.0.2.11", body)

    def document(self) -> dict:
        status, payload = self.index()
        self.assertEqual(status, 200, self.lines[-1])
        for character in b"`<>&@":
            self.assertNotIn(bytes([character]), payload)
        return json.loads(payload)

    def test_any_ghost_only_when_a_person_handed_it_over(self):
        """The shared "any ghost" account on an open item counts as handed over only when Plane's
        activity log shows a person adding it: a project's default assignee has no entry, and a
        ghost (a bot) assigning it is not a person's decision."""
        item = lambda doc: next(i for i in doc["projects"][0]["items"] if i["item"] == ITEM_B)  # noqa: E731
        self.fake.items[1]["updated_at"] = stamp(self.now - 600)      # Plane has had time to write its activity log
        first = item(self.document())
        self.assertIs(first["handed"], False, "the default assignee: no activity entry")
        self.assertNotIn("handed", next(i for i in self.document()["projects"][0]["items"] if i["item"] == ITEM_A), "only items on the shared account")
        reads = [c for c in self.fake.calls if f"work-items/{ITEM_B}/activities/" in c[1]]
        self.assertEqual(len(reads), 1, "read once per item and change")
        self.fake.activities[ITEM_B] = [{"field": "assignees", "verb": "updated", "new_identifier": SHARED_BOT, "actor": GHOST_USER,
                                         "created_at": stamp(self.now - 20)}]
        self.fake.items[1]["updated_at"] = stamp(self.now - 20)
        self.assertIs(item(self.document())["handed"], False, "a ghost assigning it is not a person handing it over")
        self.fake.activities[ITEM_B].append({"field": "assignees", "verb": "updated", "new_identifier": SHARED_BOT, "actor": MEMBER,
                                             "created_at": stamp(self.now - 10)})
        self.fake.items[1]["updated_at"] = stamp(self.now - 10)
        self.assertIs(item(self.document())["handed"], True, "a member handed it to any ghost")

    def test_an_early_no_is_asked_again(self):
        """Plane writes its activity log from a queue: for an item that changed a moment ago, a "no"
        is not kept, and the next index asks again (then finds the person's assignment)."""
        item = lambda doc: next(i for i in doc["projects"][0]["items"] if i["item"] == ITEM_B)  # noqa: E731
        self.fake.items[1]["updated_at"] = stamp(self.now - 5)
        self.assertIs(item(self.document())["handed"], False)
        self.fake.activities[ITEM_B] = [{"field": "assignees", "verb": "updated", "new_identifier": SHARED_BOT, "actor": MEMBER,
                                         "created_at": stamp(self.now - 5)}]
        self.assertIs(item(self.document())["handed"], True, "the same change, asked again once the log has it")

    def test_any_ghost_reads_are_capped_per_call(self):
        original = broker.MAX_INDEX_HANDED_READS
        broker.MAX_INDEX_HANDED_READS = 0
        try:
            self.assertNotIn("handed", next(i for i in self.document()["projects"][0]["items"] if i["item"] == ITEM_B), "unknown, not guessed")
        finally:
            broker.MAX_INDEX_HANDED_READS = original

    def test_metadata_of_the_projects(self):
        document = self.document()
        self.assertEqual((document["schema"], document["kind"], document["workspace"]), (1, "plane", "acme"))
        [project] = document["projects"]
        self.assertTrue(project["complete"])
        # Open items first, newest change first; then what closed within 30 days.
        self.assertEqual([item["ref"] for item in project["items"]], ["ACME-8", "ACME-7", "ACME-10", "ACME-11"])
        first = project["items"][1]
        self.assertEqual(len(first["title"]), broker.MAX_INDEX_TITLE_CHARS)
        self.assertEqual((first["state"], first["group"], first["priority"], first["due"], first["start"]), ("Todo", "unstarted", "high", day(self.now, 5),
                                                                                                        day(self.now, 1)))
        self.assertEqual(first["assignees"], [{"kind": "ghost", "ghost": "deepwire", "name": None}, {"kind": "person", "ghost": None, "name": "nick"}])
        self.assertEqual((first["cycle"], first["modules"], first["labels"]), (CYCLE, [MODULE], ["ghost-ready"]))
        self.assertEqual(first["url"], "https://plane.example/acme/browse/ACME-7/")
        second = project["items"][0]
        self.assertEqual(second["assignees"], [{"kind": "ghost", "ghost": None, "name": None}], "the shared bot is any ghost; a stranger is left out")
        self.assertIsNone(second["priority"])
        self.assertEqual(project["cycles"][0], {"cycle": CYCLE, "name": "Cycle 2", "start": day(self.now, -5), "end": day(self.now, 9), "total": 12,
                                                     "done": 5})
        self.assertEqual(project["modules"], [{"module": MODULE, "name": "Command Center", "status": "in-progress", "start": day(self.now, -9),
                                               "target": day(self.now, 21), "total": 20, "done": 4,
                                               "lead": {"kind": "person", "ghost": None, "name": "nick"}}])
        [proposal] = project["intake"]
        self.assertEqual((proposal["item"], proposal["ref"], proposal["status"], proposal["title"], proposal["by"]["ghost"]),
                         (PROPOSAL, "ACME-40", "pending", "Proposal: cache the index", "deepwire"))

    def test_a_project_carries_its_display_name(self):
        [project] = self.document()["projects"]
        self.assertEqual((project["identifier"], project["name"]), ("ACME", "Acme"))
        self.assertEqual(len([url for _m, url, _h, _b in self.fake.calls if "/projects/?" in url]), 1, "read with the project's id, no call more")

    def test_a_project_without_a_name_has_no_such_key(self):
        # The store takes the key only since control#5446, and an empty name is no name.
        for said in ("  ", None, 42):
            fake = IndexPlane(self.now)
            projects = json.dumps({"results": [{"id": PROJECT, "identifier": "ACME", "name": said}], "next_page_results": False}).encode()
            answers = lambda method, url, *rest, fake=fake: (200, projects) if "/projects/?" in url else fake(method, url, *rest)  # noqa: E731
            with mock.patch.object(self.broker.plane, "_send", answers), mock.patch.object(self.broker.plane, "_cache", {}):
                self.assertNotIn("name", self.document()["projects"][0], said)

    def test_a_hub_mirror_says_which_external_ticket(self):
        linear_id = "9d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e"
        self.fake.items[0].update(external_source="linear", external_id=linear_id)
        self.fake.items[1].update(external_source="ghosts", external_id=linear_id)   # the system's own comments' source: not a mirror
        items = {item["ref"]: item for item in self.document()["projects"][0]["items"]}
        self.assertEqual(items["ACME-7"]["mirror_of"], {"tracker": "linear", "item": linear_id})
        self.assertIs(items["ACME-7"]["link_only"], False, "no link-only label")
        self.assertNotIn("mirror_of", items["ACME-8"])
        self.assertTrue(any("external_source" in call[1] for call in self.fake.calls), "the index asks Plane for the mirror's fields")

    def test_each_item_says_the_day_it_was_filed(self):
        self.fake.items[0]["created_at"] = "2026-12-08T23:10:00.123456Z"
        self.fake.items[1]["created_at"] = None
        project = self.document()["projects"][0]
        items = {item["ref"]: item for item in project["items"]}
        self.assertEqual((items["ACME-7"]["filed"], items["ACME-8"]["filed"]), ("2026-12-08", None))
        self.assertEqual(project["intake"][0]["filed"], "2026-11-29")

    def test_a_parent_says_how_many_of_its_parts_are_done(self):
        """GS-909: "2 of 4 parts done" on the parent's card. Its parts are its
        sub-items from the whole listing (one done long ago counts too); a
        cancelled one is no part."""
        from test_broker import ITEM_A, ITEM_C
        for n in (1, 3):
            self.fake.items[n]["parent"] = ITEM_A
        self.fake.items[2]["parent"] = ITEM_A                     # done 40 days ago: not listed, still counted
        self.fake.closed_recently["parent"] = ITEM_A
        self.fake.items.append({"id": "66666666-6666-4666-8666-66666666666f", "name": "Dropped", "sequence_id": 12, "labels": [], "parent": ITEM_A,
                                "state": ITEM_C, "updated_at": stamp(self.now - 60)})   # no state the project has: not counted
        items = {item["ref"]: item for item in self.document()["projects"][0]["items"]}
        self.assertEqual(items["ACME-7"]["parts"], {"total": 4, "done": 2})
        self.assertNotIn("parts", items["ACME-8"], "an item with no sub-items says nothing")
        self.assertTrue(any("parent" in call[1] for call in self.fake.calls if "work-items/?" in call[1]), "the index asks Plane for the parent")

    def test_never_a_description_a_comment_or_an_address(self):
        status, payload = self.index()
        text = payload.decode()
        for word in ("secret body", "description", "example.org", "bots.invalid", "<p>", "body"):
            self.assertNotIn(word, text)
        self.assertEqual({method for method, *_ in self.fake.calls}, {"GET"}, "it writes nothing")
        line = [entry for entry in self.lines if entry.get("event") == "plane_index"][-1]
        self.assertEqual((line["decision"], line["items"], line["cycles"], line["modules"], line["intake"]), ("served", 4, 2, 1, 1))
        self.assertNotIn("parser", json.dumps(self.lines))
        self.assertNotIn(PLANE_TOKEN, json.dumps(self.lines))

    def test_a_project_without_intake_has_no_proposals(self):
        self.fake.intake_status = 404
        [project] = self.document()["projects"]
        self.assertEqual(project["intake"], [])
        self.assertEqual(len(project["items"]), 4)

    def test_cut_at_the_cap_is_not_complete(self):
        broker_cap = broker.MAX_INDEX_ITEMS
        broker.MAX_INDEX_ITEMS = 2
        try:
            [project] = self.document()["projects"]
        finally:
            broker.MAX_INDEX_ITEMS = broker_cap
        self.assertEqual((len(project["items"]), project["complete"]), (2, False))

    def test_a_long_list_is_read_whole_and_then_only_what_changed(self):
        """2026-12-16: BROMI passed 2,500 items. Five pages were read and called
        `complete`, so the store took the older open items for deleted."""
        row = {**self.fake.items[0], "assignees": [], "labels": []}
        rows = [{**row, "id": f"66666666-6666-4666-8666-{n:012d}", "sequence_id": n, "created_at": stamp(self.now - 40000 + 10 * n), "updated_at": stamp(self.now - 40000 + 10 * n)}
                for n in range(1, 3201)]
        asked, plain = [], self.fake.__class__.__call__

        def paged(fake, method, url, headers, body, timeout):
            if f"projects/{PROJECT}/work-items/?" not in url:
                return plain(fake, method, url, headers, body, timeout)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(url.split("?", 1)[1]).items()}
            size, at = int(query["per_page"]), int(query.get("cursor", "0:0:0").split(":")[1])
            asked.append(size)
            listed = sorted(rows, key=lambda r: r[query["order_by"].lstrip("-")], reverse=query["order_by"].startswith("-"))
            more = (at + 1) * size < len(listed)
            return 200, json.dumps({"results": listed[at * size:(at + 1) * size], "total_count": len(listed), "next_page_results": more,
                                    "next_cursor": f"{size}:{at + 1}:0"}).encode()

        with mock.patch.object(self.fake.__class__, "__call__", paged):
            [project] = self.document()["projects"]
            self.assertEqual((len(project["items"]), project["listed"], project["complete"]), (3200, 3200, True))
            self.assertEqual(asked, [500] * 7)
            rows[5]["updated_at"], rows[5]["name"] = stamp(self.now), "Renamed"
            asked.clear()
            [project] = self.document()["projects"]
            self.assertEqual((project["items"][0]["title"], len(project["items"]), project["complete"]), ("Renamed", 3200, True))
            self.assertEqual(asked, [100], "one page: what changed since")

    def test_the_hourly_whole_read_is_beside_the_request(self):
        """2026-12-22: the company's 10 pages took 35 to 45 seconds, and every hour's first
        read failed on the 60-second deadline. Past the hour a request still reads only
        what changed; the whole list is read again beside it, on its own time."""
        row = {**self.fake.items[0], "assignees": [], "labels": []}
        rows = [{**row, "id": f"66666666-6666-4666-8666-{n:012d}", "sequence_id": n, "created_at": stamp(self.now - 40000 + 10 * n), "updated_at": stamp(self.now - 40000 + 10 * n)}
                for n in range(1, 1201)]
        asked, plain, spawned = [], self.fake.__class__.__call__, []
        self.broker.plane._spawn = spawned.append

        def paged(fake, method, url, headers, body, timeout):
            if f"projects/{PROJECT}/work-items/?" not in url:
                return plain(fake, method, url, headers, body, timeout)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(url.split("?", 1)[1]).items()}
            size, at = int(query["per_page"]), int(query.get("cursor", "0:0:0").split(":")[1])
            asked.append(size)
            listed = sorted(rows, key=lambda r: r[query["order_by"].lstrip("-")], reverse=query["order_by"].startswith("-"))
            more = (at + 1) * size < len(listed)
            return 200, json.dumps({"results": listed[at * size:(at + 1) * size], "total_count": len(listed), "next_page_results": more,
                                    "next_cursor": f"{size}:{at + 1}:0"}).encode()

        with mock.patch.object(self.fake.__class__, "__call__", paged):
            self.document()
            self.assertEqual(asked, [500] * 3, "the first read, with none held: whole")
            self.mono += broker.PLANE_LIST_REFRESH_SECONDS + 1
            asked.clear()
            rows[5]["updated_at"], rows[5]["name"] = stamp(self.now), "Renamed"
            [project] = self.document()["projects"]
            self.assertEqual((project["items"][0]["title"], asked), ("Renamed", [100]), "past the hour: only what changed, on the request")
            self.assertEqual(len(spawned), 1, "and the whole read beside it")
            self.document()
            self.assertEqual(len(spawned), 1, "once at a time")
            asked.clear()
            spawned.pop()()
            self.assertEqual(asked, [500] * 3)
            asked.clear()
            self.document()
            self.assertEqual((asked, spawned), ([100], []), "the list held is new again")
            # Held too long (the reads beside failing for hours): whole, on the request.
            self.mono += broker.PLANE_LIST_KEEP_SECONDS + 1
            asked.clear()
            self.document()
            self.assertEqual(asked[:3], [500] * 3)

    def test_a_whole_read_beside_never_takes_the_held_list_back(self):
        """A request's read of what changed lands while the whole read beside it
        runs: the newer row stays."""
        desk = self.broker.plane
        key = ("example", PROJECT, "id,updated_at")
        old_row = {"id": ITEM_A, "updated_at": stamp(self.now - 600)}
        new_row = {"id": ITEM_A, "updated_at": stamp(self.now - 5)}
        before = {"at": self.mono, "newest": 0.0, "rows": {ITEM_A: old_row}}
        desk._lists[key] = before

        def results(site, token, path, deadline, pages=5):
            desk._lists[key] = {**before, "rows": {ITEM_A: new_row}}      # the request's read, meanwhile
            return [old_row]
        with mock.patch.object(desk, "_all_pages", results):
            listed = desk._whole(key, desk.sites["example"], PLANE_TOKEN, PROJECT, "id,updated_at", self.mono + 60)
        self.assertEqual(desk._lists[key]["rows"][ITEM_A], new_row)
        self.assertEqual(listed, [new_row], "and the read's own answer is the newer row too")

    def test_a_pass_cut_at_the_cap_carries_the_newest_changes_closes_too(self):
        """2026-12-14: with more open items than the cap, open came first and
        no close reached the store: the owner's Needs you held 90 cards Plane
        had cancelled days before. The newest change goes first, open or
        closed, so a close is never starved."""
        broker_cap = broker.MAX_INDEX_ITEMS
        broker.MAX_INDEX_ITEMS = 2
        self.fake.items[3].update(updated_at=stamp(self.now - 20 * 86400))   # open, untouched for weeks
        self.fake.items[1].update(updated_at=stamp(self.now - 10 * 86400))   # open, untouched for days
        self.fake.items[0].update(updated_at=stamp(self.now - 5 * 86400))
        self.fake.closed_recently.update(updated_at=stamp(self.now - 60))   # cancelled a minute ago
        try:
            [project] = self.document()["projects"]
        finally:
            broker.MAX_INDEX_ITEMS = broker_cap
        self.assertEqual([i["ref"] for i in project["items"]], ["ACME-11", "ACME-7"], "the close first, then the newest open change")
        self.assertFalse(project["complete"])

    def test_only_the_ticks_identity(self):
        self.assertEqual(self.index(token=sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 403)
        self.assertEqual(self.index(authorization="Bearer nope")[0], 403)
        token = sign(tick_claims())
        self.assertEqual(self.index(token=token)[0], 200)
        self.assertEqual(self.index(token=token)[0], 403, "once per token")

    def test_the_session_store_s_run_too(self):
        """docs/sessions.md, "The session store's run": the session step moved
        to sessions-tick.yml; its job asks for the index as the tick's did."""
        self.assertEqual(self.index(token=sign(test_broker.sessions_claims()))[0], 200)
        self.assertEqual(self.index(token=sign(test_broker.sessions_claims(environment="agents")))[0], 403, "in no environment")

    def test_a_request_is_strict(self):
        for body in ({"projects": []}, {"projects": ["acme"]}, {"projects": ["ACME"], "label": "x"}, {"projects": ["ACME", "ACME"]}, {}):
            self.assertEqual(self.index(body)[0], 400, body)

    def test_one_card_by_its_number_is_what_the_index_says_of_it(self):
        """seatreads.py `card`: read for a builder asked for on a card filed since the last pass."""
        self.fake.items[0].update(labels=[])
        listed = next(i for i in self.document()["projects"][0]["items"] if i["item"] == ITEM_A)
        self.fake.calls.clear()
        found = self.broker.plane.card("example", listed["ref"])
        self.assertEqual(found, {**listed, "cycle": None, "modules": []}, "all but what only a pass counts")
        self.assertFalse([c for c in self.fake.calls if "/work-items/?" in c[1]], "never the project's whole list")
        self.assertNotIn("secret body", json.dumps(found))
        self.assertEqual({c[0] for c in self.fake.calls}, {"GET"})

    def test_a_card_that_is_no_open_card_of_this_company_is_none(self):
        ref = next(i for i in self.document()["projects"][0]["items"] if i["item"] == ITEM_A)["ref"]
        for other in ("ACME-9999", "OPS-1"):
            self.assertIsNone(self.broker.plane.card("example", other), other)
        self.assertIsNone(self.broker.plane.card("example", "ACME-11"), "closed")
        for status in (-2, -1, 0, 2, 7):
            self.fake.proposals = {ITEM_A: status}
            self.assertIsNone(self.broker.plane.card("example", ref), f"nobody accepted this proposal ({status})")
        self.fake.proposals = {ITEM_A: 1}
        self.assertEqual(self.broker.plane.card("example", ref)["ref"], ref)
        self.fake.items[0].update(external_source="linear", external_id=ITEM_B)
        self.assertIsNone(self.broker.plane.card("example", ref), "another tracker's ticket: the pass knows how it is shown")

    def test_a_card_with_a_label_made_since_the_names_were_read_is_not_told(self):
        """That label may be the one that says a founder decides it."""
        ref = next(i for i in self.document()["projects"][0]["items"] if i["item"] == ITEM_A)["ref"]
        self.fake.items[0]["labels"] = ["dddddddd-dddd-4ddd-8ddd-dddddddddddd"]
        with self.assertRaises(broker.PlaneError) as caught:
            self.broker.plane.card("example", ref)
        self.assertEqual(caught.exception.reason, "label_not_known")

    def test_no_plane_no_index(self):
        os.remove(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE))
        self.assertEqual(self.index()[0], 404)
        self.broker.plane = broker.PlaneDesk()
        self.assertEqual(self.index()[0], 404)

    def test_member_kinds(self):
        self.assertEqual(broker.plane_member_kind("bot_ghost_bacchus_fuze_acme@bots.invalid", "acme"), ("ghost", "bacchus_fuze"))
        self.assertEqual(broker.plane_member_kind("bot_ghost_deepwire_other@bots.invalid", "acme"), ("bot", None), "another workspace's ghost")
        self.assertEqual(broker.plane_member_kind("bot_ghosts_acme@bots.invalid", "acme"), ("ghost", None))
        self.assertEqual(broker.plane_member_kind("bot_ghosts_acme@example.org", "acme"), ("person", None))
        self.assertEqual(broker.plane_member_kind(None, "acme"), ("person", None))


if __name__ == "__main__":
    unittest.main()
