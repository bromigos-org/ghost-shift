"""Every company document in one index (docs/sessions.md, "Documents"):
`documents.synced` from the broker's documents reporter, the store's
`document_index` (migration 065), and GET /v1/documents. The shape checks need
no database; the rest need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import documents as D  # noqa: E402
import sessions as S  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, VIEWER, DatabaseCase  # noqa: E402

DOC = "application/vnd.google-apps.document"


def drive_file(n, title="Formation papers", mime=DOC, modified="2026-12-01T10:00:00Z", customer=False, **more):
    file_id = f"file{n:08d}abc"
    item = {"id": file_id, "title": None if customer else f"{title} {n}", "mime": mime, "modified": modified,
            "url": f"https://docs.google.com/document/d/{file_id}/edit", "customer_data": customer}
    item.update(more)
    return item


def synced(files, account="default", stamp="20261202T180000Z", page=0, anchor=D.ANCHOR, key=None, kind="documents"):
    return {"type": "documents.synced", "session": {"anchor": anchor, "kind": kind, "title": "Documents"},
            "occurred_at": "2026-12-02T18:00:00Z", "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "documents", "key": key or f"documents/{account}/{stamp}/{page}"}, "class": "index",
            "payload": {"account": account, "pass": stamp, "page": page, "source": "google_drive", "files": files}}


class Shape(unittest.TestCase):
    def check(self, ev):
        return D.check_payload(ev["type"], ev["payload"], ev["session"]["anchor"], ev["source"]["key"])

    def test_a_good_pass(self):
        self.assertEqual(self.check(synced([drive_file(1), drive_file(2, customer=True)])), "")

    def test_key_names_the_account_and_pass(self):
        self.assertEqual(self.check(synced([], key="documents/nick/20261202T180000Z/0")), "documents_key_names_another_account")
        self.assertEqual(self.check(synced([], key="documents/default/20261202T180001Z/0")), "documents_key_names_another_pass")
        self.assertEqual(self.check(synced([], key="documents/default/today/0")), "documents_key_not_valid")
        self.assertEqual(self.check(synced([], anchor="connections:lab")), "documents_events_need_the_documents_anchor")

    def test_files(self):
        self.assertEqual(self.check(synced([drive_file(1), drive_file(1)])), "document_twice")
        self.assertEqual(self.check(synced([drive_file(1, url="https://example.com/x")])), "document_url_not_googles")
        bad = drive_file(1, customer=True)
        bad["title"] = "Customer list"
        self.assertEqual(self.check(synced([bad])), "customer_document_has_no_title")
        self.assertEqual(self.check(synced([dict(drive_file(1), id="short")])), "document_not_valid")

    def test_kinds(self):
        self.assertEqual(D.kind_of(DOC), "doc")
        self.assertEqual(D.kind_of("application/vnd.google-apps.spreadsheet"), "sheet")
        self.assertEqual(D.kind_of("application/pdf"), "pdf")
        self.assertEqual(D.kind_of("image/png"), "image")
        self.assertEqual(D.kind_of("application/octet-stream"), "file")

    def test_named_accounts_are_owners_only(self):
        self.assertEqual(D.audience_of("default"), "members")
        self.assertEqual(D.audience_of("nick"), "owners")

    def test_the_relays_alone(self):
        self.assertIn("documents", S.PROFILES["relay"]["adapters"])
        for name, profile in S.PROFILES.items():
            if name != "relay":
                self.assertNotIn("documents", profile["adapters"], name)
                self.assertNotIn("documents.synced", profile["types"], name)
        self.assertTrue(S.ids.valid_anchor("documents:lab"))
        self.assertFalse(S.ids.valid_anchor("documents:other"))

    def test_query(self):
        self.assertEqual(D.check_query({}), {"q": "", "account": None, "limit": 200})
        self.assertEqual(D.check_query({"q": " formation ", "account": "nick", "limit": "50"}), {"q": "formation", "account": "nick", "limit": 50})
        self.assertIsNone(D.check_query({"limit": "501"}))
        self.assertIsNone(D.check_query({"account": "Nick"}))
        self.assertIsNone(D.check_query({"q": "x" * 101}))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Index(DatabaseCase):
    def receipt(self, events, writer="writer_broker", tenant="bromigos"):
        status, answer = self.post(events, writer=writer, tenant=tenant)
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    def documents(self, query="", sub=OWNER):
        status, answer = self.get("/v1/documents" + (f"?{query}" if query else ""), token=KEYS.token(sub=sub))
        self.assertEqual(status, 200, answer)
        return answer

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        status, answer = cls.post(cls, [
            synced([drive_file(1, modified="2026-12-01T10:00:00Z"), drive_file(2, title="Brand kit", modified="2026-12-02T09:00:00Z"),
                    drive_file(3, customer=True, modified="2026-12-02T10:00:00Z")]),
            synced([drive_file(10, title="Founder notes", modified="2026-12-02T11:00:00Z")], account="nick"),
        ])
        assert status == 200 and [r["status"] for r in answer["receipts"]] == ["appended", "appended"], answer
        status, answer = cls.post(cls, [synced([drive_file(20, title="Other company deck")])], tenant="example-co")
        assert status == 200 and answer["receipts"][0]["status"] == "appended", answer

    def test_a_repeat_is_unchanged_and_a_change_is_kept(self):
        again = synced([drive_file(1, modified="2026-12-01T10:00:00Z")], stamp="20261202T181500Z")
        self.assertEqual(self.receipt([again])[0]["status"], "unchanged")
        self.assertEqual(self.receipt([synced([], stamp="20261202T181500Z", page=1)])[0]["status"], "unchanged")
        moved = synced([drive_file(4, title="Renamed", modified="2026-11-30T10:00:00Z")], stamp="20261202T183000Z")
        self.assertEqual(self.receipt([moved])[0]["status"], "appended")
        self.assertIn("Renamed 4", [d["title"] for d in self.documents("q=renamed")["documents"]])

    def test_the_owner_sees_every_account_newest_first(self):
        answer = self.documents()
        ids = [d["id"] for d in answer["documents"] if d["company"] == "bromigos"]
        self.assertEqual(ids[:4], [drive_file(10)["id"], drive_file(3)["id"], drive_file(2)["id"], drive_file(1)["id"]])
        founder = next(d for d in answer["documents"] if d["account"] == "nick")
        self.assertTrue(founder["owners_only"])
        self.assertEqual(founder["kind"], "doc")
        self.assertLessEqual({("default", False), ("nick", True)}, {(a["account"], a["owners_only"]) for a in answer["accounts"]})
        # Only the companies the owner belongs to.
        self.assertEqual({d["company"] for d in answer["documents"]}, {"bromigos"})
        self.assertEqual([c["slug"] for c in answer["companies"]], ["bromigos"])

    def test_members_and_viewers_never_see_a_founders_account(self):
        for sub in (MEMBER, VIEWER):
            answer = self.documents(sub=sub)
            self.assertFalse([d for d in answer["documents"] if d["account"] == "nick"], sub)
            self.assertEqual([a["account"] for a in answer["accounts"]], ["default"], sub)
            self.assertEqual(self.documents("account=nick", sub=sub)["documents"], [], sub)
            self.assertEqual(self.documents("q=founder", sub=sub)["documents"], [], sub)

    def test_customer_files_have_no_title_and_are_never_found(self):
        row = next(d for d in self.documents()["documents"] if d["id"] == drive_file(3)["id"])
        self.assertIsNone(row["title"])
        self.assertTrue(row["customer_data"])
        self.assertEqual(self.documents("q=formation%20papers%203")["documents"], [])

    def test_filters(self):
        self.assertEqual([d["id"] for d in self.documents("q=BRAND")["documents"]], [drive_file(2)["id"]])
        self.assertEqual({d["account"] for d in self.documents("account=nick")["documents"]}, {"nick"})
        self.assertEqual(self.documents("companies=example-co")["documents"], [])
        self.assertEqual(self.documents("q=%25")["documents"], [], "a % is a character, not a wildcard")
        limited = self.documents("limit=1")
        self.assertEqual(len(limited["documents"]), 1)
        self.assertTrue(limited["truncated"])

    def test_merged_per_membership(self):
        answer = self.documents(sub=OUTSIDER)
        self.assertEqual([d["title"] for d in answer["documents"]], ["Other company deck 20"])
        self.assertEqual(answer["documents"][0]["company"], "example-co")

    def test_bad_queries_and_no_service_route(self):
        for query in ("limit=0", "account=NOPE", "colour=red", "companies=a%20b"):
            status, _answer = self.get(f"/v1/documents?{query}")
            self.assertEqual(status, 400, query)
        status, *_ = self.service.handle("GET", "/v1/svc/documents", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")
        self.assertEqual(status, 404)

    def test_the_standing_session_is_for_owners_and_never_work(self):
        conn = self.connect()
        try:
            rows = conn.execute("SELECT s.kind, s.audience, w.origin FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                                "WHERE s.anchor = 'documents:lab'").fetchall()
        finally:
            conn.close()
        self.assertEqual(set(rows), {("documents", "owners", "documents")})
        status, answer = self.get("/v1/t/bromigos/sessions?limit=100")
        self.assertEqual(status, 200, answer)
        self.assertFalse([s for s in answer.get("sessions", []) if s.get("kind") == "documents"])

    def test_refused_for_another_writer_or_anchor(self):
        receipts = self.receipt([synced([drive_file(30)], stamp="20261202T190000Z")], writer="writer_lead_bromigos")
        self.assertEqual(receipts[0]["status"], "refused")
        wrong = synced([drive_file(31)], stamp="20261202T190000Z")
        wrong["source"]["adapter"] = "connections"
        self.assertEqual(self.receipt([wrong])[0]["status"], "refused")
        extra = synced([drive_file(32)], stamp="20261202T190000Z")
        extra["payload"]["files"][0]["text"] = "the file's words"
        self.assertEqual(self.receipt([extra])[0]["status"], "refused")

    def test_each_account_keeps_its_newest(self):
        with mock.patch.object(D, "MAX_KEPT", 2):
            self.receipt([synced([drive_file(n, title="Old", modified=f"2026-10-0{n - 40}T00:00:00Z") for n in (41, 42, 43)], account="archive",
                                 stamp="20261202T200000Z")])
        kept = [d["id"] for d in self.documents("account=archive")["documents"]]
        self.assertEqual(kept, [drive_file(43)["id"], drive_file(42)["id"]])


if __name__ == "__main__":
    unittest.main()
