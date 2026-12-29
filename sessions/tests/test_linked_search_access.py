"""Linked search keeps a Dossier's links to those who may open it
(ticket 3395; docs/sessions.md, "Links"): `GET /graph?node=` answers 404
with no links for a start page that is missing, deleted or not the
reader's to open, leaves out every neighbour Dossier the reader may not
open, and checks the start page and reads its links from one snapshot.
Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timezone
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import links as L  # noqa: E402
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER  # noqa: E402

READ = ("openid", "lab:read")
SEND = ("openid", "lab:read", "ghosts:send")
# A page ref no page was ever saved under: no reader can open it, so it is no neighbour.
NEVER = "page:pg_3123456789abcdefghjkmnpqrs"


def page_body(n: int, name: str, audience: str) -> dict:
    return {"schema": 1, "key": f"{n:032x}", "name": name, "title": f"Dossier {name}", "audience": audience,
            "widgets": [{"id": "why", "kind": "note", "title": "Why", "options": {"text": "Notes."}}]}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LinkedSearchAccess(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.open_page = "page:" + cls.make(3395, "links-open", "members")
        cls.secret = "page:" + cls.make(3396, "links-secret", "owners")
        cls.gone = "page:" + cls.make(3397, "links-gone", "members")
        status, answer = cls.send("POST", f"/v1/t/bromigos/pages/{cls.gone[5:]}/delete", {"schema": 1})
        assert (status, answer["status"]) == (200, "deleted"), answer
        status, answer = cls.write([
            {"from": cls.open_page, "to": "pr:app#3395", "kind": "discusses"},
            {"from": cls.secret, "to": "pr:app#3395", "kind": "discusses"},
            {"from": cls.gone, "to": "pr:app#3395", "kind": "discusses"},
            {"from": NEVER, "to": "pr:app#3395", "kind": "discusses"},
            {"from": "pr:app#3395", "to": "tracker:ticket 3395", "kind": "implements"},
            {"from": cls.secret, "to": "tracker:ticket 9", "kind": "decided_by"},
            {"from": cls.gone, "to": "tracker:ticket 9", "kind": "decided_by"},
            {"from": "call:meeting/2026-12-22/L0001", "to": cls.open_page, "kind": "made_from"},
            {"from": "call:meeting/2026-12-22/L0001", "to": cls.secret, "kind": "made_from"},
            {"from": "call:meeting/2026-12-22/L0001", "to": cls.gone, "kind": "made_from"},
            {"from": "call:meeting/2026-12-22/L0001", "to": NEVER, "kind": "made_from"},
        ])
        assert status == 200 and all(r["result"] == "linked" for r in answer["results"]), answer

    @classmethod
    def make(cls, n, name, audience):
        status, answer = cls.send("POST", "/v1/t/bromigos/pages", page_body(n, name, audience))
        assert status == 200, answer
        return answer["page_id"]

    @classmethod
    def send(cls, method, path, body=None, sub=OWNER, scp=SEND):
        answer = cls.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    @classmethod
    def write(cls, links, writer="writer_lead_bromigos"):
        headers = {"authorization": f"Bearer {cls.tokens[writer]}", "session-tenant": "bromigos"}
        answer = cls.writer.handle("POST", "/v1/links", headers, "192.0.2.1", json.dumps({"schema": 1, "links": links}).encode())
        return answer[0], answer[1]

    def node(self, node, sub=OWNER):
        answer = self.reader.handle("GET", f"/v1/t/bromigos/graph?node={quote(node, safe='')}", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=READ)}"},
                                    "192.0.2.4", b"")
        return answer[0], answer[1]

    def test_a_member_sees_only_the_dossiers_they_may_open(self):
        status, seen = self.node("pr:app#3395", sub=MEMBER)
        self.assertEqual(status, 200, seen)
        self.assertEqual([i["from"]["ref"] for i in seen["in"]], [self.open_page[5:]])
        self.assertNotIn(self.secret[5:], json.dumps(seen), "an owners' Dossier is not named to a member")
        self.assertNotIn(NEVER[5:], json.dumps(seen), "a page ref no Dossier was saved under is not named")
        self.assertNotIn(self.gone[5:], json.dumps(seen), "a deleted Dossier is not named")
        status, seen = self.node("call:meeting/2026-12-22/L0001", sub=MEMBER)
        self.assertEqual(status, 200, seen)
        self.assertEqual([o["to"]["ref"] for o in seen["out"]], [self.open_page[5:]])

    def test_an_owner_sees_every_dossier_that_is_not_deleted(self):
        status, seen = self.node("pr:app#3395")
        self.assertEqual(status, 200, seen)
        self.assertEqual(sorted(i["from"]["ref"] for i in seen["in"]), sorted([self.open_page[5:], self.secret[5:]]))
        status, seen = self.node("call:meeting/2026-12-22/L0001")
        self.assertEqual(sorted(o["to"]["ref"] for o in seen["out"]), sorted([self.open_page[5:], self.secret[5:]]))
        status, seen = self.node(self.secret)
        self.assertEqual(status, 200, seen)
        self.assertEqual([(o["kind"], o["to"]["ref"]) for o in seen["out"]], [("decided_by", "ticket 9"), ("discusses", "app#3395")])
        self.assertEqual([i["from"]["ref"] for i in seen["in"]], ["meeting/2026-12-22/L0001"])

    def test_a_start_dossier_the_reader_may_not_open_is_not_found_with_no_links(self):
        status, answer = self.node(self.secret, sub=MEMBER)
        self.assertEqual(status, 404, answer)
        self.assertNotIn("out", answer)
        self.assertNotIn("in", answer)
        for start in (self.gone, NEVER):
            for sub in (OWNER, MEMBER):
                with self.subTest(start=start, sub=sub):
                    status, answer = self.node(start, sub=sub)
                    self.assertEqual(status, 404, answer)
                    self.assertNotIn("out", answer)
        self.assertEqual(self.node(self.secret, sub=VIEWER)[0], 404)
        status, seen = self.node(self.open_page, sub=MEMBER)
        self.assertEqual(status, 200, seen)
        self.assertEqual([o["to"]["ref"] for o in seen["out"]], ["app#3395"])

    def test_an_owners_dossier_removed_for_good_keeps_its_links_hidden(self):
        # The store's clock removes a deleted page past its restore window for good (pages.purge), and the graph keeps
        # its links. The page row is gone then, so its audience is too: a ref with no saved page is shown to nobody,
        # or an owners' Dossier would be named to members once it was purged.
        purged = "page:" + self.make(3399, "links-purged", "owners")
        status, answer = self.write([{"from": purged, "to": "pr:app#3399", "kind": "discusses"},
                                     {"from": "call:meeting/2026-12-22/L0002", "to": purged, "kind": "made_from"}])
        assert status == 200 and all(r["result"] == "linked" for r in answer["results"]), answer
        status, answer = self.send("POST", f"/v1/t/bromigos/pages/{purged[5:]}/delete", {"schema": 1})
        self.assertEqual((status, answer["status"]), (200, "deleted"), answer)
        with self.store.pool.connection() as conn:
            conn.execute("UPDATE page SET restore_until = now() - interval '1 day', deleted_at = now() - interval '31 days' WHERE id = %s",
                         (purged[5:],))
        owner = self.connect()
        try:
            removed = P.purge(owner, datetime.now(timezone.utc), lambda **f: None)
        finally:
            owner.close()
        self.assertIn(purged[5:], removed)
        for sub in (MEMBER, OWNER):
            with self.subTest(sub=sub):
                status, seen = self.node("pr:app#3399", sub=sub)
                self.assertEqual((status, seen["in"]), (200, []), seen)
                status, seen = self.node("call:meeting/2026-12-22/L0002", sub=sub)
                self.assertEqual((status, seen["out"]), (200, []), seen)
                status, answer = self.node(purged, sub=sub)
                self.assertEqual(status, 404, answer)
                self.assertNotIn("in", answer)

    def test_the_start_check_and_the_links_are_read_from_one_snapshot(self):
        # Between the start page's check and the reads of its links, another writer links it again and commits: the
        # answer is the one snapshot the check was made in, so the new link is not in it; the next read has it.
        start = "page:" + self.make(3398, "links-snapshot", "members")
        self.assertEqual(self.write([{"from": start, "to": "pr:app#1", "kind": "discusses"}])[1]["results"][0]["result"], "linked")
        checked = L.start_readable

        def check_then_write(conn, tenant_id, node, readable):
            ok = checked(conn, tenant_id, node, readable)
            status, answer = self.write([{"from": start, "to": "pr:app#2", "kind": "discusses"}])
            assert status == 200 and answer["results"][0]["result"] == "linked", answer
            return ok

        L.start_readable = check_then_write
        try:
            status, seen = self.node(start, sub=MEMBER)
        finally:
            L.start_readable = checked
        self.assertEqual(status, 200, seen)
        self.assertEqual([o["to"]["ref"] for o in seen["out"]], ["app#1"])
        self.assertEqual(sorted(o["to"]["ref"] for o in self.node(start, sub=MEMBER)[1]["out"]), ["app#1", "app#2"])


if __name__ == "__main__":
    unittest.main()
