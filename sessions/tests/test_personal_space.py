"""A personal space's contents are its owner's alone (ticket 2496, the rest of
control#2786): its ghosts, its Board, its Pages and its schedules.

A personal space is a company in the store whose one member is its owner
(docs/setup.md, "A control repository on a person's own account"; the
router's `personal` space, lead/route.py). The store walls it like any
company (docs/sessions.md, "Command Center": a company is read only if the
person is a member, `tenants_of`, and one that is not theirs is simply
absent). These tests hold that wall with local fixtures: the owner sees the
space's contents in its own listings and in the listings across companies;
anyone else (an owner of another company the owner shares, a member of it,
an outsider, a stranger) sees them in neither and is refused direct reads
with the same 404 as for something that does not exist.

Like the other store tests, they need a Postgres (SESSIONS_TEST_DSN). With
SESSIONS_REQUIRE_DB=1 (as the sessions workflow runs them) and no database,
this file fails instead of skipping."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_overview import _config_source, iso, job  # noqa: E402
from test_sessions import COFOUNDER, DSN, KEYS, MEMBER, OUTSIDER, OWNER, REQUIRE_DB, STRANGER, VIEWER, DatabaseCase, fleet_event  # noqa: E402

UTC = timezone.utc
SPACE = "personal"
READ = ("openid", "lab:read")
SEND = ("openid", "lab:read", "ghosts:send")
# Everyone but the space's owner: a co-founder (an owner of the company
# both share), a member and a viewer of it, another company's member, and
# someone in no company at all.
# Of those, the ones who belong to the company the owner shares, and so read its lists.
SHARED_MEMBERS = {"cofounder", "member", "viewer"}
NOT_OWNERS = {"cofounder": COFOUNDER, "member": MEMBER, "viewer": VIEWER, "outsider": OUTSIDER, "stranger": STRANGER}


def personal_config(token_dir: str) -> S.Config:
    """The tests' configuration, with a personal space beside the companies:
    one member, its owner, who is also an owner of `bromigos`. The relay
    writes for it as for any company; the Lab board's reader stays on
    `bromigos` alone, as the chart configures a business's board."""
    cfg = _config_source(token_dir)
    cfg["tenants"][SPACE] = {"name": "Personal", "members": [{"sub": OWNER, "role": "owner"}]}
    cfg["writers"]["broker"]["tenants"].append(SPACE)
    return S.parse_config(json.dumps(cfg))


def note_page(n: int, name: str) -> dict:
    return {"schema": 1, "key": f"{n:032x}", "name": name, "title": "Passport renewal",
            "widgets": [{"id": "why", "kind": "note", "title": "Why", "options": {"text": "Renew before **March**."}}]}


@unittest.skipUnless(REQUIRE_DB and not DSN, "only when a database is required")
class PersonalSpaceNeedsADatabaseTest(unittest.TestCase):
    """The personal space's tests must run where a database is required, never be skipped."""

    def test_the_database_tests_ran(self):
        self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the personal space's database tests did not run")


class _PersonalSpaceCase(DatabaseCase):
    """The store with the personal space configured, and the reads the tests make."""

    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = personal_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.now = datetime.now(UTC).replace(microsecond=0)
        cls.space = cls.config.tenants[SPACE]
        cls.bromigos = cls.config.tenants["bromigos"]

    def receipts_for(self, events, tenant):
        status, answer = DatabaseCase.post(self, events, tenant=tenant)
        assert status == 200, answer
        refused = [r for r in answer["receipts"] if r["status"] not in ("appended", "unchanged", "duplicate")]
        assert not refused, refused
        return answer["receipts"]

    def call(self, method, path, body=None, sub=OWNER, scp=READ):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.5",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def svc(self, path):
        answer = self.service.handle("GET", path, {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")
        return answer[0], answer[1]

    def ok(self, path, sub=OWNER) -> dict:
        status, answer = self.call("GET", path, sub=sub)
        self.assertEqual(status, 200, (path, answer))
        return answer

    def slugs(self, answer) -> list:
        return [c["slug"] for c in answer["companies"]]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class PersonalSpaceAccessTest(_PersonalSpaceCase):
    """The space itself, with nothing in it: no work, no job, no page. Its
    owner finds it in their companies (`/v1/me`), in its own listing and in
    the listings across companies; nobody else finds it anywhere, and every
    direct read of it is the 404 of a company that does not exist."""

    def test_the_space_is_listed_for_its_owner_alone(self):
        self.assertIn({"slug": SPACE, "role": "owner"}, self.ok("/v1/me")["tenants"])
        for who, sub in NOT_OWNERS.items():
            with self.subTest(who=who):
                self.assertNotIn(SPACE, [t["slug"] for t in self.ok("/v1/me", sub=sub)["tenants"]])

    def test_the_empty_space_opens_for_its_owner_alone(self):
        # The owner: its own lists answer, empty, and the views across companies name it.
        self.assertEqual(self.ok(f"/v1/t/{SPACE}/sessions")["sessions"], [])
        self.assertEqual(self.ok(f"/v1/t/{SPACE}/pages")["pages"], [])
        # Its people and graph views open for the owner, so the 404s below are a refusal, not a missing route.
        self.assertEqual([(p["role"], p["me"]) for p in self.ok(f"/v1/t/{SPACE}/people")["people"]], [("owner", True)])
        self.assertEqual(self.ok(f"/v1/t/{SPACE}/graph")["edges"], [])
        for path in ("/v1/command", "/v1/crew", "/v1/schedules"):
            self.assertIn(SPACE, self.slugs(self.ok(path)), path)
        for who, sub in NOT_OWNERS.items():
            with self.subTest(who=who):
                for path in (f"/v1/t/{SPACE}/sessions", f"/v1/t/{SPACE}/pages", f"/v1/t/{SPACE}/people", f"/v1/t/{SPACE}/graph"):
                    self.assertEqual(self.call("GET", path, sub=sub)[0], 404, path)
                for path in ("/v1/command", "/v1/crew", "/v1/schedules", f"/v1/command?companies={SPACE}"):
                    self.assertNotIn(SPACE, self.slugs(self.ok(path, sub=sub)), path)
        # The 404 is the same as for a company nobody configured: no oracle.
        self.assertEqual(self.call("GET", "/v1/t/no-such-space/sessions", sub=COFOUNDER)[0], 404)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class PersonalSpaceContentsTest(_PersonalSpaceCase):
    """The space's contents: its ghosts' work, its Board card, its page and its job."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A ghost's work in the personal space: assigned, started, and now stuck on the owner.
        cls.work_anchor = "github:77#501"
        cls.work_id = ids.session_id(cls.space.id, cls.work_anchor)
        assigned = fleet_event("ghost.assigned", key="7701/1/ghost", anchor=cls.work_anchor,
                               payload={"repo": "life", "issue": 501, "id": "builder", "assigned_by": "role", "roster": "public"})
        assigned["occurred_at"] = iso(cls.now - timedelta(hours=6))
        attempt = fleet_event("attempt.started", key="7701/1", anchor=cls.work_anchor, attempt={"native": "ghrun:501", "mode": "new"})
        attempt["occurred_at"] = iso(cls.now - timedelta(hours=6))
        stuck = fleet_event("state.changed", key=f"state/{cls.work_id}/{'5' * 64}", anchor=cls.work_anchor,
                            payload={"lane": "needs_you", "phrase": "Stuck · fix rounds used up", "next_actor": "owner"})
        stuck["source"]["adapter"] = "feed"
        stuck["occurred_at"] = iso(cls.now - timedelta(hours=1))
        # A job of the personal space, which ran this morning.
        chore = job("personal-chores", "daily 07:00", at=cls.now - timedelta(hours=3), result="filed", ghost="reviewer",
                    occurred=iso(cls.now - timedelta(hours=2)))
        cls.receipts_for(cls, [assigned, attempt, stuck, chore], SPACE)
        # The shared company has work of its own, so a non-owner's listings are not simply empty.
        cls.receipts_for(cls, [fleet_event(key="7702/1", anchor="github:42#7702"), job("company-brief", "weekdays 09:00")], "bromigos")
        cls.company_work_id = ids.session_id(cls.bromigos.id, "github:42#7702")
        # A page the owner makes in the personal space.
        status, made = cls.call(cls, "POST", f"/v1/t/{SPACE}/pages", note_page(1, "passport"), scp=SEND)
        assert status == 200, made
        cls.page_id = made["page_id"]

    # -- its ghosts --------------------------------------------------------------

    def test_ghosts_and_their_work_are_the_owners_alone(self):
        # The owner: the space's own list, the session, and the crew across companies.
        listed = self.ok(f"/v1/t/{SPACE}/sessions")["sessions"]
        row = next(r for r in listed if r["session_id"] == self.work_id)
        self.assertEqual((row["address"], row["ghost"]["id"]), (f"{SPACE}/{self.work_id}", "builder"))
        self.assertEqual(self.ok(f"/v1/t/{SPACE}/sessions/{self.work_id}")["ghost"]["id"], "builder")
        crew = self.ok("/v1/crew?days=7")
        self.assertIn(SPACE, self.slugs(crew))
        mine = [c for c in crew["crew"] if c["company"] == SPACE]
        self.assertIn("builder", [c["ghost"] for c in mine])
        self.assertIn("personal-chores", next(c for c in mine if c["ghost"] == "reviewer")["schedules"])
        # The routes denied below answer the owner, so their 404 is the wall, not a route broken for everyone.
        events = self.ok(f"/v1/t/{SPACE}/sessions/{self.work_id}/events")["events"]
        self.assertEqual({e["session_id"] for e in events}, {self.work_id})
        self.assertIn("ghost.assigned", [e["type"] for e in events])
        self.assertEqual(self.ok(f"/v1/t/{SPACE}/resolve?ref={self.work_id}")["session_id"], self.work_id)
        for who, sub in NOT_OWNERS.items():
            with self.subTest(who=who):
                # Neither listed in the space nor across companies, even when asked for by name.
                self.assertEqual(self.call("GET", f"/v1/t/{SPACE}/sessions", sub=sub)[0], 404)
                for path in ("/v1/crew", f"/v1/crew?companies={SPACE}", f"/v1/crew?companies={SPACE},bromigos"):
                    crew = self.ok(path, sub=sub)
                    self.assertNotIn(SPACE, self.slugs(crew), path)
                    self.assertNotIn(SPACE, {c["company"] for c in crew["crew"]}, path)
                # Direct reads: 404, the same as for nothing at all.
                for path in (f"/v1/t/{SPACE}/sessions/{self.work_id}", f"/v1/t/{SPACE}/sessions/{self.work_id}/events",
                             f"/v1/t/{SPACE}/resolve?ref={self.work_id}"):
                    self.assertEqual(self.call("GET", path, sub=sub)[0], 404, path)
        # The session id asked of a company the co-founder does belong to: 404 too, never the space's.
        for path in (f"/v1/t/bromigos/sessions/{self.work_id}", f"/v1/t/bromigos/resolve?ref={self.work_id}"):
            self.assertEqual(self.call("GET", path, sub=COFOUNDER)[0], 404, path)
        # And the company's own list never carries it.
        self.assertNotIn(self.work_id, [r["session_id"] for r in self.ok("/v1/t/bromigos/sessions", sub=COFOUNDER)["sessions"]])

    # -- its Board -----------------------------------------------------------

    def test_board_shows_its_cards_to_the_owner_alone(self):
        cc = self.ok("/v1/command")
        self.assertIn(SPACE, self.slugs(cc))
        self.assertIn((SPACE, self.work_id), [(n["company"], n.get("session_id")) for n in cc["needs_you"]])
        counts = self.ok("/v1/command?view=counts")
        self.assertGreaterEqual(counts["by_company"][SPACE]["needs_you"], 1)
        for who, sub in NOT_OWNERS.items():
            with self.subTest(who=who):
                for path in ("/v1/command", f"/v1/command?companies={SPACE}", f"/v1/command?companies={SPACE},bromigos"):
                    cc = self.ok(path, sub=sub)
                    self.assertNotIn(SPACE, self.slugs(cc), path)
                    seen = json.dumps({k: cc[k] for k in ("needs_you", "now", "upcoming", "done", "others") if k in cc})
                    self.assertNotIn(self.work_id, seen, path)
                    self.assertNotIn(f'"company": "{SPACE}"', seen, path)
                counts = self.ok(f"/v1/command?view=counts&companies={SPACE}", sub=sub)
                self.assertNotIn(SPACE, counts["by_company"])
                self.assertEqual(self.call("GET", f"/v1/t/{SPACE}/graph", sub=sub)[0], 404)
        # The co-founder's Board still has the shared company's work: the wall is the space's, not an empty answer.
        self.assertIn("bromigos", self.slugs(self.ok("/v1/command", sub=COFOUNDER)))
        # The Lab board reads the company it is configured for, never the space.
        status, board = self.svc(f"/v1/svc/command?companies={SPACE},bromigos")
        self.assertEqual((status, self.slugs(board)), (200, ["bromigos"]))
        self.assertNotIn(self.work_id, json.dumps(board))
        self.assertEqual(self.svc(f"/v1/t/{SPACE}/sessions")[0], 404)

    # -- its Pages -------------------------------------------------------------

    def test_pages_are_the_owners_alone(self):
        self.assertEqual(self.page_id, P.page_id(self.space.id, "page:company/passport"))
        self.assertIn(self.page_id, [p["page_id"] for p in self.ok(f"/v1/t/{SPACE}/pages")["pages"]])
        self.assertEqual(self.ok(f"/v1/t/{SPACE}/pages/{self.page_id}")["page"]["title"], "Passport renewal")
        # Every route denied below answers the owner, so its 404 is the wall, not a missing route or version.
        denied = (f"/v1/t/{SPACE}/pages", f"/v1/t/{SPACE}/pages/{self.page_id}", f"/v1/t/{SPACE}/pages/{self.page_id}/live",
                  f"/v1/t/{SPACE}/pages/{self.page_id}/card", f"/v1/t/{SPACE}/pages/{self.page_id}/versions/1")
        for path in denied:
            self.assertEqual(self.call("GET", path)[0], 200, path)
        self.assertEqual(self.ok(f"/v1/t/{SPACE}/pages/{self.page_id}/card")["page_id"], self.page_id)
        self.assertEqual(self.ok(f"/v1/t/{SPACE}/pages/{self.page_id}/versions/1")["declaration"]["title"], "Passport renewal")
        for who, sub in NOT_OWNERS.items():
            with self.subTest(who=who):
                for path in denied:
                    self.assertEqual(self.call("GET", path, sub=sub)[0], 404, path)
                # Nor may they write one into the space.
                status, _ = self.call("POST", f"/v1/t/{SPACE}/pages", note_page(2, "intruder"), sub=sub, scp=SEND)
                self.assertEqual(status, 404)
                # The shared company's people read its page list, and the space's page is not in it;
                # anyone else is refused that list as well.
                status, listed = self.call("GET", "/v1/t/bromigos/pages", sub=sub)
                if who in SHARED_MEMBERS:
                    self.assertEqual(status, 200, listed)
                    self.assertNotIn(self.page_id, [p["page_id"] for p in listed["pages"]])
                else:
                    self.assertEqual(status, 404)
                # Asked of their own company by its id: 404, never the space's page.
                self.assertEqual(self.call("GET", f"/v1/t/bromigos/pages/{self.page_id}", sub=sub)[0], 404)
        self.assertEqual(self.svc(f"/v1/t/{SPACE}/pages/{self.page_id}/live")[0], 404, "the Lab board never reads the space's page")
        # The refused write left nothing behind: the owner's list holds only the owner's page.
        self.assertEqual([p["page_id"] for p in self.ok(f"/v1/t/{SPACE}/pages")["pages"]], [self.page_id])

    # -- its schedules ---------------------------------------------------------

    def test_schedules_are_the_owners_alone(self):
        rows = self.ok("/v1/schedules")["schedules"]
        self.assertIn((SPACE, "personal-chores"), [(s["company"], s["id"]) for s in rows])
        board = self.ok("/v1/schedules/board")
        self.assertIn("personal-chores", json.dumps(board))
        frm, to = iso(self.now - timedelta(days=1)), iso(self.now + timedelta(days=2))
        calendar = self.ok(f"/v1/calendar?from={frm}&to={to}")
        self.assertIn((SPACE, "personal-chores"), [(i["company"], i.get("schedule_id")) for i in calendar["items"]])
        self.assertEqual(self.call("GET", f"/v1/t/{SPACE}/schedules/personal-chores")[0], 200)
        for who, sub in NOT_OWNERS.items():
            with self.subTest(who=who):
                for path in ("/v1/schedules", f"/v1/schedules?companies={SPACE}", "/v1/schedules/board", f"/v1/schedules/board?companies={SPACE}",
                             f"/v1/calendar?from={frm}&to={to}", f"/v1/calendar?from={frm}&to={to}&companies={SPACE},bromigos",
                             f"/v1/schedules/runs?from={frm}&to={to}"):
                    answer = self.ok(path, sub=sub)
                    self.assertNotIn("personal-chores", json.dumps(answer), path)
                    self.assertNotIn(SPACE, self.slugs(answer), path)
                self.assertEqual(self.call("GET", f"/v1/t/{SPACE}/schedules/personal-chores", sub=sub)[0], 404)
                self.assertEqual(self.call("GET", "/v1/t/bromigos/schedules/personal-chores", sub=sub)[0], 404)
        # The shared company's own job is still there for its people: the wall is the space's.
        self.assertIn("company-brief", [s["id"] for s in self.ok("/v1/schedules", sub=COFOUNDER)["schedules"]])
        status, board = self.svc("/v1/svc/schedules")
        self.assertEqual((status, self.slugs(board)), (200, ["bromigos"]))
        self.assertNotIn("personal-chores", [s["id"] for s in board["schedules"]])


if __name__ == "__main__":
    unittest.main()
