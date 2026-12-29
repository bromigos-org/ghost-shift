"""Who may see a company's numbers when its people change (docs/pages.md,
"When someone joins"): a person the configuration
makes a member (new, or a viewer made a member) is held from the company's
members-audience page sources until an owner answers one question, once;
"keep them for members" lets them see, "owners only" makes the sources
owners-only for everyone. The rule itself needs nothing; the store tests
need a Postgres (SESSIONS_TEST_DSN). The people and sources are made up."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import audience_review as A  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import COFOUNDER, DSN, KEYS, MEMBER, OWNER, VIEWER  # noqa: E402

READ = ("openid", "lab:read")
SEND = ("openid", "lab:read", "ghosts:send")
ANSWER = ("openid", "lab:read", "ghosts:answer")
NEWCOMER, SECOND, NEW_VIEWER = "uid-newcomer-0101", "uid-second-0102", "uid-new-viewer-0103"

REGISTRY = [{"name": "admin.signups", "about": "Signups per day", "params": {"days": [7]}, "keys": ["days", "date", "signups"], "every": 300,
             "audience": "members", "min_group": 0},
            {"name": "admin.visits", "about": "Visits per day", "params": {}, "keys": ["days", "date", "visits"], "every": 300,
             "audience": "members", "min_group": 0},
            {"name": "admin.money", "about": "Revenue a day", "params": {}, "keys": ["days", "date", "revenue"], "every": 300, "audience": "owners",
             "min_group": 0}]
SIGNUPS = {"days": [{"date": "2026-12-10", "signups": 4}]}


class ReviewRuleTest(unittest.TestCase):
    """The rule: who is asked about, and which sources are listed."""

    def test_who_is_reviewed(self):
        self.assertTrue(A.reviewed(None, "member"), "a new member")
        self.assertTrue(A.reviewed("viewer", "member"), "a viewer made a member")
        self.assertFalse(A.reviewed(None, "owner"), "a new owner sees everything anyway")
        self.assertFalse(A.reviewed(None, "viewer"), "a viewer opens no members' page")
        self.assertFalse(A.reviewed("owner", "member"), "an owner made a member gains nothing")
        self.assertFalse(A.reviewed("member", "member"), "nothing changed")
        self.assertFalse(A.reviewed("member", "viewer"), "a member made a viewer gains nothing")

    def test_members_sources_and_overrides(self):
        self.assertEqual(A.members_sources(REGISTRY), ["admin.signups", "admin.visits"])
        self.assertEqual(A.members_sources(None), [])
        laid = A.with_overrides(REGISTRY, {"admin.signups"})
        self.assertEqual([e["audience"] for e in laid], ["owners", "members", "owners"])
        self.assertEqual(REGISTRY[0]["audience"], "members", "the broker's own entry is not changed")


BEFORE = [(OWNER, "owner"), (COFOUNDER, "owner"), (MEMBER, "member"), (VIEWER, "viewer")]


class ReviewCase(T.DatabaseCase):
    """A company with a broker registry and a reading, then re-seeded with
    `cls.after` as its people, the way the store's start seeds them."""
    after: list = []

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        status, answer = cls.readings(cls, REGISTRY, [{"source": "admin.signups", "params": {"days": 7}, "state": "ok", "data": SIGNUPS,
                                                        "as_of": "2026-12-10T12:00:00Z"}])
        assert status == 200, answer
        cls.reseed(cls, cls.after)

    def reseed(self, members):
        """The store starting with `members` as the company's people: its seeding, and the configuration every port reads."""
        self.config.tenants["bromigos"] = dataclasses.replace(self.config.tenants["bromigos"], members=tuple(members))
        conn = self.connect()
        try:
            S.seed(conn, self.config, log=lambda **f: self.logs.append(f), store=self.store)
        finally:
            conn.close()
        self.bromigos = self.config.tenants["bromigos"]

    def readings(self, registry, readings):
        body = {"schema": 1, "readings": readings, "registry": registry}
        answer = self.writer.handle("POST", "/v1/pages/readings", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", json.dumps(body).encode())
        return answer[0], answer[1]

    def send(self, method, path, body=None, sub=OWNER, scp=SEND, role=None):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def reviews(self):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            rows = conn.execute("SELECT id, short_id, state, requester, eligible, options FROM request WHERE tenant_id = %s AND source_adapter = 'audience' "
                                "ORDER BY short_id", (self.bromigos.id,)).fetchall()
        return [{"id": r[0], "short_id": r[1], "state": r[2], "requester": r[3], "eligible": r[4], "options": [o["id"] for o in r[5]]} for r in rows]

    def review_of(self, sub):
        found = [r for r in self.reviews() if r["requester"]["for"] == sub]
        self.assertEqual(len(found), 1, f"one question for {sub}")
        return found[0]

    def answer(self, request_id, choice, sub=OWNER):
        return self.send("POST", f"/v1/t/bromigos/requests/{request_id}/answer",
                         {"schema": 1, "version": 1, "choice": choice, "note": None, "answer_key": os.urandom(16).hex(),
                          "device": {"id": "pixel", "surface": "phone"}}, sub=sub, scp=ANSWER)

    def page(self, n, audience="members"):
        body = {"schema": 1, "key": f"{n:032x}", "name": f"numbers-{n}", "title": "Numbers", "audience": audience, "widgets": [
            {"id": "signups", "kind": "series", "title": "Signups", "source": {"name": "admin.signups", "params": {"days": 7}},
             "map": {"select": "days", "x": "date", "y": "signups"}}]}
        status, made = self.send("POST", "/v1/t/bromigos/pages", body)
        self.assertEqual(status, 200, made)
        return made["page_id"]

    def signups(self, pid, sub):
        status, live = self.send("GET", f"/v1/t/bromigos/pages/{pid}/live", sub=sub, scp=READ)
        self.assertEqual(status, 200, live)
        reading = next(w for w in live["widgets"] if w["id"] == "signups")["reading"]
        return reading["state"], reading.get("why")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class NewMemberTest(ReviewCase):
    after = BEFORE + [(NEWCOMER, "member"), (NEW_VIEWER, "viewer")]

    def test_adding_a_member_asks_an_owner_once(self):
        review = self.review_of(NEWCOMER)
        self.assertEqual(review["requester"]["sources"], ["admin.signups", "admin.visits"], "every members' source, never the owners' one")
        self.assertEqual((review["state"], review["eligible"], review["options"]), ("open", {"roles": ["owner"], "subs": []}, ["members", "owners"]))
        self.assertEqual([r["requester"]["for"] for r in self.reviews()], [NEWCOMER], "no one else is asked about: not a new viewer, not anyone kept")
        # The store starts again with the same people: nothing more is asked.
        self.reseed(self.after)
        self.assertEqual(len(self.reviews()), 1)
        # Only an owner answers it: not the member, not the newcomer.
        for sub in (MEMBER, NEWCOMER):
            status, refused = self.answer(review["id"], "members", sub=sub)
            self.assertEqual((status, refused["error"]["code"]), (403, "not_eligible"), sub)

    def test_pending_holds_the_new_member_only(self):
        pid = self.page(1)
        self.assertEqual(self.signups(pid, NEWCOMER), ("not_allowed", A.HELD_WHY), "held from the newcomer while the owners decide")
        self.assertEqual(self.signups(pid, MEMBER)[0], "ok", "a member who was there still reads it")
        self.assertEqual(self.signups(pid, OWNER)[0], "ok")
        self.assertEqual(self.review_of(NEWCOMER)["state"], "open")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OwnerDecidesTest(ReviewCase):
    after = BEFORE + [(NEWCOMER, "member"), (SECOND, "member")]

    def test_owner_decides(self):
        pid, owners_page = self.page(2), self.page(3, audience="owners")
        first, second = self.review_of(NEWCOMER), self.review_of(SECOND)
        # Keep them for members: the newcomer reads them like any member.
        status, answered = self.answer(first["id"], "members")
        self.assertEqual(status, 200, answered)
        self.assertEqual(self.signups(pid, NEWCOMER)[0], "ok")
        self.assertEqual(self.signups(pid, SECOND), ("not_allowed", A.HELD_WHY), "the other newcomer still waits on their own question")
        # Owners only: the listed sources are for owners from now on, for every member.
        status, answered = self.answer(second["id"], "owners")
        self.assertEqual(status, 200, answered)
        for sub in (MEMBER, NEWCOMER, SECOND):
            self.assertEqual(self.signups(pid, sub), ("not_allowed", "this source is for the company's owners only"), sub)
        self.assertEqual(self.signups(owners_page, OWNER)[0], "ok", "owners still read it, on their own page")
        self.assertEqual(self.send("GET", f"/v1/t/bromigos/pages/{owners_page}/live", sub=MEMBER, scp=READ)[0], 404)
        # The broker sends its registry again, still saying members: the owners' answer holds.
        self.assertEqual(self.readings(REGISTRY, [])[0], 200)
        self.assertEqual(self.signups(pid, MEMBER), ("not_allowed", "this source is for the company's owners only"))
        status, refused = self.answer(second["id"], "members")
        self.assertEqual((status, refused["error"]["code"]), (409, "already_answered"), "answered once")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class RoleChangeTest(ReviewCase):
    # The viewer is made a member; the cofounder goes from owner to member; the member becomes a viewer.
    after = [(OWNER, "owner"), (COFOUNDER, "member"), (MEMBER, "viewer"), (VIEWER, "member")]

    def test_role_change_viewer_made_member_is_asked_about_and_held(self):
        self.assertEqual([r["requester"]["for"] for r in self.reviews()], [VIEWER], "only the viewer made a member")
        review = self.review_of(VIEWER)
        self.assertEqual((review["requester"]["from"], review["requester"]["sources"]), ("viewer", ["admin.signups", "admin.visits"]))
        pid = self.page(4)
        self.assertEqual(self.signups(pid, VIEWER), ("not_allowed", A.HELD_WHY))
        self.assertEqual(self.signups(pid, COFOUNDER)[0], "ok", "an owner made a member gains nothing and is not held")
        status, answered = self.answer(review["id"], "members")
        self.assertEqual(status, 200, answered)
        self.assertEqual(self.signups(pid, VIEWER)[0], "ok")


if __name__ == "__main__":
    unittest.main()
