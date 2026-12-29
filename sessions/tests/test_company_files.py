"""Company Files (docs/sessions.md, "Company Files"): the files keeper's
`documents.kept`, the archive job's `documents.archived`, people's groups and
marks, the writers' reads for the broker and GET /v1/files. The shape checks
need no database; the rest need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import base64
import json
import os
import sys
import threading
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import companyfiles as F  # noqa: E402
import documents as D  # noqa: E402
import sessions as S  # noqa: E402
from test_documents import drive_file, synced  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, VIEWER, DatabaseCase  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send")
FOLDER = "application/vnd.google-apps.folder"
PASS = "20261216T180000Z"


def kept(groups=(), notes=(), stamp=PASS, page=0, key=None):
    return {"type": "documents.kept", "session": {"anchor": D.ANCHOR, "kind": "documents", "title": "Documents"},
            "occurred_at": "2026-12-16T18:00:00Z", "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "documents", "key": key or f"documents-kept/{stamp}/{page}"}, "class": "index",
            "payload": {"pass": stamp, "page": page, "groups": list(groups), "notes": list(notes)}}


def archived(moves, account="default", folder="archivefolder01", stamp=PASS, page=0):
    return {"type": "documents.archived", "session": {"anchor": D.ANCHOR, "kind": "documents", "title": "Documents"},
            "occurred_at": "2026-12-16T18:00:00Z", "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "documents", "key": f"documents-archived/{account}/{stamp}/{page}"}, "class": "index",
            "payload": {"account": account, "pass": stamp, "page": page, "folder": folder, "moves": list(moves)}}


def group(gid, name, kind="part", **more):
    return {"id": gid, "kind": kind, "name": name, "about": f"Files about {name.lower()}", "icon": "legal", **more}


def note(file_id, digest, account="default", source="google_drive", **more):
    return {"source": source, "account": account, "id": file_id, "digest": digest, "what": "A company paper.", "groups": [], "important": False,
            "archive": False, **more}


class Shape(unittest.TestCase):
    def check(self, ev):
        return D.check_payload(ev["type"], ev["payload"], ev["session"]["anchor"], ev["source"]["key"])

    def test_kept(self):
        self.assertEqual(self.check(kept([group("legal", "Legal")], [note(drive_file(1)["id"], "a" * 64, groups=["legal"])])), "")
        self.assertEqual(self.check(kept(key="documents-kept/20261216T180001Z/0")), "documents_key_names_another_pass")
        self.assertEqual(self.check(kept([group("Legal!", "Legal")])), "document_group_not_valid")
        self.assertEqual(self.check(kept([group("legal", "Legal"), group("legal", "Law")])), "document_group_twice")
        self.assertEqual(self.check(kept(notes=[note("short", "a" * 64)])), "document_note_not_valid")
        self.assertEqual(self.check(kept(notes=[note("pg_" + "a" * 26, "a" * 64, source="page")])), "document_note_not_valid", "a page has no account")
        self.assertEqual(self.check(kept(notes=[note("pg_" + "a" * 26, "a" * 64, source="page", account="")])), "")
        self.assertEqual(self.check(kept(notes=[note("call:2026-12-08", "a" * 64, source="call", account=None)])), "")
        self.assertEqual(self.check(kept(notes=[note(drive_file(1)["id"], "nope")])), "document_note_not_valid")

    def test_merges(self):
        ok = kept(notes=[])
        ok["payload"]["merges"] = [{"from": "ops-admin", "into": "ops"}, {"from": "ops-workflows", "into": "ops"}]
        self.assertEqual(self.check(ok), "")
        for merges, why in (([{"from": "ops", "into": "ops"}], "document_merge_not_valid"), ([{"from": "Ops!", "into": "ops"}], "document_merge_not_valid"),
                            ([{"from": "a", "into": "b"}, {"from": "a", "into": "c"}], "document_merge_twice"),
                            ([{"from": "a", "into": "b"}, {"from": "b", "into": "c"}], "document_merge_chain")):
            bad = kept(notes=[])
            bad["payload"]["merges"] = merges
            self.assertEqual(self.check(bad), why, merges)

    def test_archived(self):
        self.assertEqual(self.check(archived([{"id": drive_file(1)["id"], "result": "moved"}])), "")
        bad = archived([])
        bad["source"]["key"] = f"documents-archived/nick/{PASS}/0"
        self.assertEqual(self.check(bad), "documents_key_names_another_account")
        self.assertEqual(self.check(archived([], folder="x")), "document_archive_folder_not_valid")

    def test_the_relay_alone_and_the_routes(self):
        for kind in (F.KEPT, F.ARCHIVED):
            self.assertIn(kind, S.PROFILES["relay"]["types"])
            self.assertIn(kind, S.PAYLOADS)
        self.assertEqual(S.WRITER_ROUTES["/v1/documents/keep/wanted"], "GET")
        self.assertEqual(S.WRITER_ROUTES["/v1/documents/archive/due"], "GET")

    def test_queries(self):
        self.assertEqual(F.check_query({})["view"], "everything")
        self.assertIsNone(F.check_query({"view": "secret"}))
        self.assertIsNone(F.check_query({"place": "drive:Nick"}))
        self.assertEqual(F.check_query({"place": "drive:nick", "group": "legal"})["place"], "drive:nick")
        self.assertEqual(F.check_wanted_query({}), F.DEFAULT_WANTED)
        self.assertIsNone(F.check_wanted_query({"limit": "61"}))
        self.assertIsNone(F.check_due_query({}))
        self.assertEqual(F.check_due_query({"account": "nick", "grace_days": "1"})["grace_days"], 1)
        self.assertEqual(F.check_due_query({"account": "nick", "grace_days": "0"})["grace_days"], 0, "the list a person reads before the first run")
        self.assertIsNone(F.check_due_query({"account": "nick", "grace_days": "91"}))
        self.assertEqual(F.check_report_query({"accounts": "default,nick"}), ["default", "nick"])
        self.assertIsNone(F.check_report_query({"accounts": "Nick"}))
        self.assertIsNone(F.check_report_query({}))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Files(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        legal_folder = drive_file(90, title="Legal", mime=FOLDER, folder=True)
        marks_folder = drive_file(91, title="Trademarks", mime=FOLDER, folder=True, parent=legal_folder["id"])
        meet_folder = drive_file(92, title="Meet Recordings", mime=FOLDER, folder=True)
        status, answer = cls.post(cls, [
            synced([legal_folder, marks_folder, meet_folder,
                    drive_file(1, title="Trademark application", parent=marks_folder["id"], modified="2026-12-10T10:00:00Z"),
                    drive_file(2, title="Old logo draft", modified="2026-01-02T09:00:00Z"),
                    drive_file(3, customer=True, modified="2026-12-02T10:00:00Z"),
                    drive_file(4, title="Founders call notes", parent=meet_folder["id"], modified="2026-12-08T10:00:00Z")],
                   stamp="20261216T170000Z"),
            synced([drive_file(10, title="Founder notes", modified="2026-12-02T11:00:00Z")], account="nick", stamp="20261216T170000Z"),
        ])
        assert status == 200 and {r["status"] for r in answer["receipts"]} == {"appended"}, answer

    def broker(self, path):
        answer = self.writer.handle("GET", path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}, "192.0.2.1")
        return answer[0], answer[1]

    def files(self, query="", sub=OWNER):
        status, answer = self.get("/v1/files" + (f"?{query}" if query else ""), token=KEYS.token(sub=sub))
        self.assertEqual(status, 200, answer)
        return answer

    def send(self, path, body, sub=OWNER):
        answer = self.reader.handle("POST", path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=SEND)}"}, "192.0.2.4", json.dumps(body).encode())
        return answer[0], answer[1]

    def item(self, file_id, sub=OWNER):
        return next(i for i in self.files(sub=sub)["items"] if i["id"] == file_id)

    def test_01_wanted_lists_unnoted_items_but_never_customer_files_or_folders(self):
        status, answer = self.broker("/v1/documents/keep/wanted?limit=60")
        self.assertEqual(status, 200, answer)
        ids = [i["id"] for i in answer["items"]]
        self.assertIn(drive_file(1)["id"], ids)
        self.assertIn(drive_file(10)["id"], ids, "the keeper reads every account")
        self.assertNotIn(drive_file(3)["id"], ids)
        self.assertNotIn(drive_file(90)["id"], ids)
        mark = next(i for i in answer["items"] if i["id"] == drive_file(1)["id"])
        self.assertEqual(mark["path"], "Legal 90 › Trademarks 91")
        self.assertEqual(self.broker("/v1/documents/keep/wanted?limit=0")[0], 400)

    def test_02_kept_notes_groups_and_the_view(self):
        wanted = {i["id"]: i for i in self.broker("/v1/documents/keep/wanted")[1]["items"]}
        one, two = drive_file(1)["id"], drive_file(2)["id"]
        status, answer = self.post([kept([group("legal", "Legal & formation"), group("brand", "Brand", icon="brand")],
                                         [note(one, wanted[one]["digest"], groups=["legal"], important=True, important_why="A filing"),
                                          note(two, wanted[two]["digest"], groups=["brand"], archive=True, archive_why="An old draft")])])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        again = [i["id"] for i in self.broker("/v1/documents/keep/wanted")[1]["items"]]
        self.assertNotIn(one, again)
        view = self.files()
        row = next(i for i in view["items"] if i["id"] == one)
        self.assertEqual((row["what"], row["groups"], row["important"], row["path"]), ("A company paper.", ["legal"], True, "Legal 90 › Trademarks 91"))
        self.assertEqual(row["place"], "drive:default")
        meet = next(i for i in view["items"] if i["id"] == drive_file(4)["id"])
        self.assertEqual(meet["place"], "meetings")
        old = next(i for i in view["items"] if i["id"] == two)
        self.assertTrue(old["archive_candidate"])
        self.assertTrue(old["archive_due"])
        legal = next(g for g in view["groups"] if g["id"] == "legal")
        self.assertEqual((legal["files"], legal["important"], legal["name"]), (1, 1, "Legal & formation"))
        place = next(p for p in view["places"] if p["place"] == "drive:default")
        self.assertEqual((place["label"], place["documents"], place["owners_only"]), ("bromigos · company", 3, False))
        self.assertEqual(next(p for p in view["places"] if p["place"] == "meetings")["documents"], 1)
        self.assertNotIn(drive_file(90)["id"], [i["id"] for i in view["items"]], "folders are never items")
        self.assertEqual([i["id"] for i in self.files("view=important")["items"]], [one])
        self.assertEqual([i["id"] for i in self.files("group=brand")["items"]], [two])
        self.assertEqual([i["id"] for i in self.files("q=trademark")["items"]], [one])

    def test_03_people_rename_pin_and_mark_and_the_keeper_never_writes_over_them(self):
        status, answer = self.send("/v1/t/bromigos/files/groups/legal", {"name": "Legal", "pinned": True}, sub=MEMBER)
        self.assertEqual(status, 200, answer)
        self.post([kept([group("legal", "Legal and formation papers")], stamp="20261216T190000Z")])
        legal = next(g for g in self.files()["groups"] if g["id"] == "legal")
        self.assertEqual((legal["name"], legal["pinned"]), ("Legal", True))
        self.assertEqual(self.send("/v1/t/bromigos/files/groups/legal", {"name": None})[0], 200)
        # The keeper's own name as it first gave it: it never renames a group once people have seen it (2026-12-18).
        self.assertEqual(next(g for g in self.files()["groups"] if g["id"] == "legal")["name"], "Legal & formation")
        status, made = self.send("/v1/t/bromigos/files/groups", {"name": "Lab & operations", "kind": "project"})
        self.assertEqual((status, made["id"]), (200, "lab-operations"))
        status, _ = self.send("/v1/t/bromigos/files/items", {"source": "google_drive", "account": "default", "id": drive_file(1)["id"],
                                                             "pinned": True, "add_group": "lab-operations"})
        self.assertEqual(status, 200)
        row = self.item(drive_file(1)["id"])
        self.assertTrue(row["pinned"])
        self.assertEqual(row["groups"], ["legal", "lab-operations"])
        self.assertEqual(self.send("/v1/t/bromigos/files/groups/nope", {"pinned": True})[0], 404)
        self.assertEqual(self.send("/v1/t/bromigos/files/groups/legal", {"pinned": "yes"})[0], 400)
        self.assertEqual(self.send("/v1/t/bromigos/files/groups/legal", {"pinned": True}, sub=VIEWER)[0], 403)

    def test_04_owners_only_items(self):
        founder = drive_file(10)["id"]
        for sub in (MEMBER, VIEWER):
            self.assertNotIn(founder, [i["id"] for i in self.files(sub=sub)["items"]], sub)
            self.assertNotIn("drive:nick", [p["place"] for p in self.files(sub=sub)["places"]], sub)
        self.assertEqual(self.send("/v1/t/bromigos/files/items", {"source": "google_drive", "account": "nick", "id": founder, "pinned": True},
                                   sub=MEMBER)[0], 404)
        self.assertEqual(self.send("/v1/t/bromigos/files/items", {"source": "google_drive", "account": "nick", "id": founder, "keep": True})[0], 200)
        nick = next(p for p in self.files()["places"] if p["place"] == "drive:nick")
        self.assertEqual((nick["label"], nick["owners_only"]), ("bromigos · Nick", True))
        customer = self.item(drive_file(3)["id"])
        self.assertIsNone(customer["title"])
        self.assertIsNone(customer["what"])
        self.assertEqual(self.files(sub=OUTSIDER)["items"], [])

    def test_05_archive_due_then_moved_once(self):
        two = drive_file(2)["id"]
        status, due = self.broker("/v1/documents/archive/due?account=default")
        self.assertEqual(status, 200, due)
        self.assertEqual(due["items"], [], "within the grace days")
        conn = self.connect()
        try:
            conn.execute("UPDATE document_note SET noted_at = noted_at - interval '8 days' WHERE item_id = %s", (two,))
            conn.commit()
        finally:
            conn.close()
        due = self.broker("/v1/documents/archive/due?account=default")[1]
        self.assertEqual(([i["id"] for i in due["items"]], due["folder_name"]), ([two], "Archive"))
        self.assertEqual(due["items"][0]["archive_why"], "An old draft")
        parents = ",".join(f"parentfolder{n:04d}x" for n in range(20))
        status, answer = self.post([archived([{"id": two, "from": parents, "result": "moved"},
                                              {"id": drive_file(4)["id"], "result": "skipped", "reason": "shared_drive"}])])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        self.assertEqual(self.broker("/v1/documents/archive/due?account=default")[1]["items"], [])
        view = self.files()
        self.assertEqual({(e["title"], e["result"], e["reason"]) for e in view["archive_log"][:2]},
                         {("Old logo draft 2", "moved", None), ("Founders call notes 4", "skipped", "shared_drive")})
        row = next(i for i in view["items"] if i["id"] == two)
        self.assertTrue(row["archived"])
        self.assertFalse(row["archive_candidate"])
        self.assertEqual(self.broker("/v1/documents/archive/due")[0], 400)

    def test_06_a_kept_item_is_never_due(self):
        one = drive_file(1)["id"]
        digest = next(i for i in self.broker("/v1/documents/keep/wanted?limit=60")[1]["items"] + [{"id": one, "digest": "b" * 64}]
                      if i["id"] == one)["digest"]
        self.post([kept(notes=[note(one, digest, archive=True)], stamp="20261216T200000Z")])
        conn = self.connect()
        try:
            conn.execute("UPDATE document_note SET noted_at = noted_at - interval '30 days' WHERE item_id = %s", (one,))
            conn.commit()
        finally:
            conn.close()
        self.assertNotIn(one, [i["id"] for i in self.broker("/v1/documents/archive/due?account=default")[1]["items"]], "pinned by a person")

    def test_07_a_group_of_owners_files_is_not_shown_to_members(self):
        founder, shared = drive_file(10)["id"], drive_file(4)["id"]
        wanted = {i["id"]: i for i in self.broker("/v1/documents/keep/wanted?limit=60")[1]["items"]}
        self.post([kept([group("buyout", "Buyout talks", kind="project"), group("calls", "Founders calls", kind="meeting")],
                        [note(founder, wanted[founder]["digest"], account="nick", groups=["buyout", "calls"]),
                         note(shared, wanted[shared]["digest"], groups=["calls"])], stamp="20261216T210000Z")])
        mine = {g["id"]: g for g in self.files()["groups"]}
        self.assertEqual((mine["buyout"]["files"], mine["calls"]["files"], mine["calls"]["about"]), (1, 2, "Files about founders calls"))
        theirs = {g["id"]: g for g in self.files(sub=MEMBER)["groups"]}
        self.assertNotIn("buyout", theirs, "a member never learns an owners' group is there")
        self.assertEqual((theirs["calls"]["files"], theirs["calls"]["about"]), (1, None), "why, written from a founder's file too, is the owners'")

    def test_08_a_credential_file_is_flagged_and_never_due(self):
        status, answer = self.post([synced([drive_file(93, title="Founders only - never send", mime=FOLDER, folder=True)], stamp="20261216T213000Z")])
        private = drive_file(93)["id"]
        files = [dict(drive_file(20, modified="2026-06-05T20:26:32Z"), title="secrets.yml", mime="application/x-yaml"),
                 dict(drive_file(21, modified="2026-07-29T21:07:52Z"), title="kubeconfig.yml", mime="application/x-yaml"),
                 dict(drive_file(22, modified="2026-07-29T21:07:52Z"), title="Old list", parent=private)]
        status, answer = self.post([synced(files, stamp="20261216T220000Z")])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        # Even if a note called them old: marked as candidates, thirty days ago.
        self.post([kept(notes=[note(f["id"], "c" * 64, archive=True, archive_why="old") for f in files], stamp="20261216T221000Z")])
        conn = self.connect()
        try:
            conn.execute("UPDATE document_note SET noted_at = noted_at - interval '30 days' WHERE item_id = ANY(%s)", ([f["id"] for f in files],))
            conn.commit()
        finally:
            conn.close()
        for grace in ("0", "7"):
            due = self.broker(f"/v1/documents/archive/due?account=default&grace_days={grace}")[1]["items"]
            self.assertFalse({f["id"] for f in files} & {i["id"] for i in due}, "a credential file, or one in a private folder, is never due")
        for f in files[:2]:
            row = self.item(f["id"], sub=MEMBER)
            self.assertEqual((row["kind"], row["important"], row["archive_candidate"], row["what"]), ("credential", True, False, F.CREDENTIAL_WHAT))
        status, listed = self.get("/v1/documents?limit=500", token=KEYS.token(sub=OWNER))
        self.assertEqual({d["kind"] for d in listed["documents"] if d["id"] in [f["id"] for f in files[:2]]}, {"credential"})

    def test_085_a_folder_closed_later_is_forgotten(self):
        """Its files' names, notes, marks and the titles of its moves go; everything else stays."""
        soon = dict(drive_file(30, modified="2026-12-01T00:00:00Z"), title="Buyout terms")
        self.post([synced([soon], stamp="20261216T230000Z")])
        self.post([kept(notes=[note(soon["id"], "d" * 64)], stamp="20261216T230100Z")])
        self.post([archived([{"id": soon["id"], "result": "moved"}], stamp="20261216T230200Z")])
        self.assertIn("Buyout terms", json.dumps(self.files()))
        closing = synced([], stamp="20261216T231500Z", page=900)
        closing["payload"]["closed"] = [soon["id"], drive_file(31)["id"]]
        status, answer = self.post([closing])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        self.assertNotIn("Buyout terms", json.dumps(self.files()))
        conn = self.connect()
        try:
            for table, column in (("document_index", "file_id"), ("document_note", "item_id")):
                self.assertIsNone(conn.execute(f"SELECT 1 FROM {table} WHERE {column} = %s", (soon["id"],)).fetchone(), table)
        finally:
            conn.close()
        again = synced([], stamp="20261216T233000Z", page=900)
        again["payload"]["closed"] = [soon["id"]]
        self.assertEqual(self.post([again])[1]["receipts"][0]["status"], "unchanged", "nothing left to forget")
        bad = synced([], stamp="20261216T234500Z", page=900)
        bad["payload"]["closed"] = ["x"]
        self.assertEqual(self.post([bad])[1]["receipts"][0]["status"], "refused")

    def test_086_the_report_counts_a_founders_call_notes_and_never_names_them(self):
        mine = dict(drive_file(32, modified="2026-12-14T00:00:00Z"), title="Founders call - Notes by Gemini")
        self.post([synced([mine], account="nick", stamp="20261217T000000Z")])
        self.post([kept([group("weekly", "Weekly calls", kind="meeting")], [note(mine["id"], "e" * 64, account="nick", groups=["weekly"])], stamp="20261217T000100Z")])
        report = self.broker("/v1/documents/keep/report?accounts=default,nick")[1]
        weekly = next(g for g in report["groups"] if g["name"] == "Weekly calls")
        self.assertEqual((weekly["files"], weekly["samples"]), (1, []))
        self.assertNotIn("Founders call -", json.dumps(report))
        closing = synced([], account="nick", stamp="20261217T000200Z", page=900)
        closing["payload"]["closed"] = [mine["id"]]
        self.post([closing])

    def test_087_a_calls_notes_in_the_companys_account_are_for_owners(self):
        ours = dict(drive_file(33, modified="2026-12-14T00:00:00Z"), title="Walkthrough - 2026/11/09 - Notes by Gemini")
        self.post([synced([ours], stamp="20261217T010000Z")])
        self.post([archived([{"id": ours["id"], "result": "skipped", "reason": "not_owned"}], stamp="20261217T010100Z")])
        self.assertTrue(self.item(ours["id"])["owners_only"])
        for sub in (MEMBER, VIEWER):
            self.assertNotIn("Walkthrough", json.dumps(self.files(sub=sub)), "not in the list, a search or the archive log")
            self.assertNotIn("Walkthrough", json.dumps(self.get("/v1/documents?limit=500", token=KEYS.token(sub=sub))[1]))
        self.assertEqual(self.files("q=walkthrough", sub=MEMBER)["items"], [])
        closing = synced([], stamp="20261217T010200Z", page=900)
        closing["payload"]["closed"] = [ours["id"]]
        self.post([closing])

    def test_088_a_folder_named_after_a_call_is_never_in_a_members_path(self):
        call = dict(drive_file(94, mime=FOLDER, folder=True), title="Walkthrough - 2026/11/09 21:59 UTC")
        deck = dict(drive_file(34, modified="2026-12-14T00:00:00Z", parent=call["id"]), title="Pricing deck")
        self.post([synced([call, deck], stamp="20261217T020000Z")])
        self.assertIn("Walkthrough", self.item(deck["id"])["path"])
        self.assertEqual(self.item(deck["id"], sub=MEMBER)["path"], "", "the file is theirs to see, the call's name is not")
        self.assertNotIn("Walkthrough", json.dumps(self.files(sub=MEMBER)))
        closing = synced([], stamp="20261217T020100Z", page=900)
        closing["payload"]["closed"] = [call["id"], deck["id"]]
        self.post([closing])

    def test_09_the_report_counts_what_is_there(self):
        status, report = self.broker("/v1/documents/keep/report?accounts=default,nick")
        self.assertEqual(status, 200, report)
        # test_08's "Old list" sits in a folder closed by its name: never shown or counted, until the broker forgets it.
        self.assertEqual({a["account"]: a["files"] for a in report["accounts"]}, {"default": 6, "nick": 1})
        self.assertEqual(sorted(c["title"] for c in report["credentials"]), ["kubeconfig.yml", "secrets.yml"])
        calls = next(g for g in report["groups"] if g["name"] == "Founders calls")
        self.assertEqual((calls["files"], len(calls["samples"])), (2, 2))
        self.assertGreaterEqual(report["noted"], report["grouped"])
        only = self.broker("/v1/documents/keep/report?accounts=default")[1]
        self.assertNotIn("Buyout talks", [g["name"] for g in only["groups"]], "an account not asked for adds nothing")
        self.assertEqual(self.broker("/v1/documents/keep/report")[0], 400)

    def test_14_the_keeper_folds_its_overlapping_groups_and_never_renames_one(self):
        """Near duplicates folded into one: their notes and people's marks follow, the one folded away is hidden and
        never named again; a person's group, a renamed or pinned one is never folded; a keeper's group keeps its first name."""
        a, b, c = drive_file(40, modified="2026-12-18T01:00:00Z"), drive_file(41, modified="2026-12-18T01:00:00Z"), drive_file(42, modified="2026-12-18T01:00:00Z")
        self.post([synced([a, b, c], stamp="20261218T010000Z")])
        self.post([kept([group("ops-processes", "Ops & Processes"), group("ops-admin", "Ops & Admin"), group("ops-flows", "Ops & Workflows"),
                         group("kept-name", "Kept name")],
                        [note(a["id"], "1" * 64, groups=["ops-admin", "ops-processes"], reasons=[{"group": "ops-admin", "why": "an admin task"}]),
                         note(b["id"], "2" * 64, groups=["ops-admin"], reasons=[{"group": "ops-admin", "why": "the filing calendar"}]),
                         note(c["id"], "3" * 64, groups=["ops-flows"])], stamp="20261218T010100Z")])
        self.assertEqual(self.send("/v1/t/bromigos/files/items", {"schema": 1, "source": "google_drive", "account": "default", "id": c["id"],
                                                                  "add_group": "ops-admin"})[0], 200)
        self.assertEqual(self.send("/v1/t/bromigos/files/groups/ops-flows", {"schema": 1, "pinned": True})[0], 200)
        merge = kept([group("kept-name", "A new name the keeper tried")], stamp="20261218T010200Z")
        merge["payload"]["merges"] = [{"from": "ops-admin", "into": "ops-processes"}, {"from": "ops-flows", "into": "ops-processes"}]
        status, answer = self.post([merge])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        groups = {g["id"]: g for g in self.files()["groups"]}
        self.assertTrue(groups["ops-admin"]["hidden"], "folded away")
        self.assertFalse(groups["ops-flows"]["hidden"], "a pinned group is never folded")
        self.assertEqual(groups["kept-name"]["name"], "Kept name", "renames are a person's alone")
        self.assertEqual([(lb["id"], lb["why"]) for lb in self.item(a["id"])["labels"]], [("ops-processes", "an admin task")], "one label, its reason kept")
        self.assertEqual([lb["id"] for lb in self.item(b["id"])["labels"]], ["ops-processes"])
        self.assertEqual(sorted(lb["id"] for lb in self.item(c["id"])["labels"]), ["ops-flows", "ops-processes"], "a person's mark follows the fold")
        self.assertEqual(groups["ops-processes"]["files"], 3)

    def test_15_a_persons_removal_of_a_folded_group_never_takes_the_other_away(self):
        d, e = drive_file(43, modified="2026-12-18T02:00:00Z"), drive_file(44, modified="2026-12-18T02:00:00Z")
        self.post([synced([d, e], stamp="20261218T020000Z")])
        self.post([kept([group("brand", "Brand"), group("brand-assets", "Brand assets")],
                        [note(d["id"], "4" * 64, groups=["brand-assets", "brand"]), note(e["id"], "5" * 64, groups=["brand-assets"])],
                        stamp="20261218T020100Z")])
        for item in (d, e):
            self.assertEqual(self.send("/v1/t/bromigos/files/items", {"schema": 1, "source": "google_drive", "account": "default", "id": item["id"],
                                                                      "remove_group": "brand-assets"})[0], 200)
        fold = kept(stamp="20261218T020200Z")
        fold["payload"]["merges"] = [{"from": "brand-assets", "into": "brand"}]
        self.assertEqual(self.post([fold])[1]["receipts"][0]["status"], "appended")
        self.assertEqual([lb["id"] for lb in self.item(d["id"])["labels"]], ["brand"], "it was in Brand already: it stays")
        self.assertEqual(self.item(e["id"])["labels"], [], "the person took it out; the fold does not put it back")

    # ------------------------------------------------------------ folders, previews and labels (migration 104)

    def keep_thumbs(self, thumbs):
        body = json.dumps({"schema": 1, "thumbs": thumbs}).encode()
        answer = self.writer.handle("POST", "/v1/documents/thumbs/keep", {"authorization": f"Bearer {self.tokens['writer_broker']}",
                                                                          "session-tenant": "bromigos"}, "192.0.2.1", body)
        return answer[0], answer[1]

    def test_10_folders_to_browse_and_the_folder_filter(self):
        view = self.files()
        legal, marks = drive_file(90)["id"], drive_file(91)["id"]
        folders = {f["id"]: f for f in view["folders"]}
        self.assertEqual((folders[legal]["name"], folders[legal]["parent"], folders[legal]["folders"]), ("Legal 90", None, 1))
        self.assertEqual((folders[marks]["parent"], folders[marks]["path"], folders[marks]["files"]), (legal, "Legal 90 › Trademarks 91", 1))
        self.assertEqual(self.item(drive_file(1)["id"])["folder"], marks)
        inside = self.files(f"folder=default:{marks}")
        self.assertEqual([i["id"] for i in inside["items"]], [drive_file(1)["id"]])
        self.assertEqual(inside["query"]["folder"], f"default:{marks}")
        self.assertEqual(self.files(f"folder=default:{legal}")["items"], [], "only what sits directly in it")
        self.assertEqual(self.get("/v1/files?folder=nope", token=KEYS.token(sub=OWNER))[0], 400)
        # A folder closed by its name, and every folder and file under it, is never shown, whoever reads.
        closed = dict(drive_file(95, mime=FOLDER, folder=True), title="Founders only - never send")
        under = dict(drive_file(96, mime=FOLDER, folder=True, parent=closed["id"]), title="Taxes")
        paper = dict(drive_file(35, modified="2026-12-15T00:00:00Z", parent=under["id"]), title="Cap table")
        self.post([synced([closed, under, paper], stamp="20261217T030000Z")])
        for sub in (OWNER, MEMBER):
            text = json.dumps(self.files(sub=sub))
            for word in ("Founders only", "Taxes", "Cap table"):
                self.assertNotIn(word, text, (sub, word))
        self.assertNotIn(paper["id"], [i["id"] for i in self.broker("/v1/documents/thumbs/wanted?limit=60")[1]["items"]])
        closing = synced([], stamp="20261217T030100Z", page=900)
        closing["payload"]["closed"] = [closed["id"], under["id"], paper["id"]]
        self.post([closing])

    def test_11_previews_kept_served_and_withheld(self):
        status, wanted = self.broker("/v1/documents/thumbs/wanted?limit=60")
        self.assertEqual(status, 200, wanted)
        ids = {i["id"]: i for i in wanted["items"]}
        one = drive_file(1)["id"]
        self.assertIn(one, ids)
        for never in (drive_file(3)["id"], drive_file(90)["id"]):
            self.assertNotIn(never, ids, "never customer data or a folder")
        credentials = {i["id"] for i in self.files()["items"] if i["kind"] == "credential"}
        self.assertTrue(credentials)
        self.assertFalse(credentials & set(ids), "never a credential file")
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        status, answer = self.keep_thumbs([{"account": "default", "id": one, "digest": ids[one]["digest"], "content_type": "image/png",
                                            "data": base64.b64encode(png).decode()}])
        self.assertEqual((status, answer["kept"], answer["refused"]), (200, 1, []), answer)
        self.assertNotIn(one, [i["id"] for i in self.broker("/v1/documents/thumbs/wanted?limit=60")[1]["items"]])
        bad = self.keep_thumbs([{"account": "default", "id": drive_file(2)["id"], "digest": "0" * 64, "content_type": "image/png",
                                 "data": base64.b64encode(png).decode()}])[1]
        self.assertEqual(bad["refused"][0]["reason"], "gone_or_changed")
        lie = self.keep_thumbs([{"account": "default", "id": drive_file(2)["id"], "digest": ids[drive_file(2)["id"]]["digest"], "content_type": "image/png",
                                 "data": base64.b64encode(b"<svg onload=x>").decode()}])[1]
        self.assertEqual(lie["refused"][0]["reason"], "not_an_image")
        none = self.keep_thumbs([{"account": "default", "id": drive_file(2)["id"], "digest": ids[drive_file(2)["id"]]["digest"], "none": True}])[1]
        self.assertEqual(none["kept"], 1, "Drive has none: not asked again until the file changes")
        self.assertIsNone(self.item(drive_file(2)["id"])["thumb"])
        self.assertEqual(self.keep_thumbs([])[0], 400)
        path = self.item(one)["thumb"]
        self.assertRegex(path, r"^/v1/t/bromigos/files/thumb/default/" + one + r"\?v=[0-9a-f]{16}$")
        for sub in (OWNER, MEMBER, VIEWER):
            got = self.reader.handle("GET", path, {"authorization": f"Bearer {KEYS.token(sub=sub)}"}, "192.0.2.2")
            self.assertEqual((got[0], got[1], got[2]["Content-Type"]), (200, png, "image/png"), sub)
        etag = got[2]["ETag"]
        self.assertEqual(self.reader.handle("GET", path, {"authorization": f"Bearer {KEYS.token()}", "if-none-match": etag}, "192.0.2.2")[0], 304)
        self.assertEqual(self.reader.handle("GET", path, {"authorization": f"Bearer {KEYS.token(sub=OUTSIDER)}"}, "192.0.2.2")[0], 404)
        self.assertEqual(self.reader.handle("GET", f"/v1/t/bromigos/files/thumb/default/{drive_file(2)['id']}", {"authorization": f"Bearer {KEYS.token()}"},
                                            "192.0.2.2")[0], 404)
        # A founder's own account: its previews are the owners' alone.
        mine = drive_file(10)["id"]
        digest = {i["id"]: i for i in self.broker("/v1/documents/thumbs/wanted?limit=60")[1]["items"]}[mine]["digest"]
        self.assertEqual(self.keep_thumbs([{"account": "nick", "id": mine, "digest": digest, "content_type": "image/png",
                                            "data": base64.b64encode(png).decode()}])[1]["kept"], 1)
        theirs = f"/v1/t/bromigos/files/thumb/nick/{mine}"
        self.assertEqual(self.reader.handle("GET", theirs, {"authorization": f"Bearer {KEYS.token(sub=OWNER)}"}, "192.0.2.2")[0], 200)
        self.assertEqual(self.reader.handle("GET", theirs, {"authorization": f"Bearer {KEYS.token(sub=MEMBER)}"}, "192.0.2.2")[0], 404)
        # The file changes: its old preview is not served, and it is wanted again.
        self.post([synced([drive_file(1, title="Trademark application", parent=drive_file(91)["id"], modified="2026-12-17T10:00:00Z")],
                          stamp="20261217T040000Z")])
        self.assertIsNone(self.item(one)["thumb"])
        self.assertIn(one, [i["id"] for i in self.broker("/v1/documents/thumbs/wanted?limit=60")[1]["items"]])
        # Forgotten with its file.
        closing = synced([], stamp="20261217T040100Z", page=900)
        closing["payload"]["closed"] = [one]
        self.post([closing])
        conn = self.connect()
        try:
            self.assertIsNone(conn.execute("SELECT 1 FROM document_thumb WHERE file_id = %s", (one,)).fetchone())
        finally:
            conn.close()

    def test_115_a_full_post_of_previews_from_the_brokers_own_client_over_a_socket(self):
        """The whole way: the broker's job and store client, the store's listeners with their body limits, and a
        person's read of the picture. A handler called directly skips the limit (the route had none of its own at first)."""
        import broker as B
        import files_thumbs
        import google_desk
        self.assertEqual((files_thumbs.MAX_A_POST, google_desk.THUMB_MAX_BYTES), (F.MAX_THUMBS_A_POST, F.THUMB_MAX_BYTES), "the sender's figures are the store's")
        files = [drive_file(n, title="Large picture", mime="image/png", modified="2026-12-18T10:00:00Z") for n in range(200, 200 + F.MAX_THUMBS_A_POST)]
        self.post([synced(files, stamp="20261218T100000Z")])
        picture = b"\x89PNG\r\n\x1a\n" + os.urandom(F.THUMB_MAX_BYTES - 8)
        wanted = {f["id"] for f in files}

        class Google:
            sites = {"bromigos": type("Site", (), {"documents_index": True})()}

            def signed_in(self, _business, _account):
                return True

            def thumbnail(self, _business, _account, file_id, _cache=None):
                return ("image/png", picture) if file_id in wanted else None

        servers = []
        for app, limits in ((self.writer, S.WRITER_LIMITS), (self.reader, S.READER_LIMITS)):
            server = S.Server(("127.0.0.1", 0), app, **limits)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            servers.append(server.server_address[1])
        relay = B.SessionsRelay(url=f"http://127.0.0.1:{servers[0]}/v1/append", token_file=os.path.join(self.dir.name, "writer_broker"))
        result = files_thumbs.Thumbs(Google(), B.claude_store(relay), log=lambda **f: None).once("bromigos")
        self.assertEqual((result["sent"], result["kept"], result["refused"]), ("kept", F.MAX_THUMBS_A_POST, 0), result)
        request = urllib.request.Request(f"http://127.0.0.1:{servers[1]}" + self.item(files[0]["id"])["thumb"],
                                         headers={"Authorization": f"Bearer {KEYS.token(sub=MEMBER)}"})
        with urllib.request.urlopen(request, timeout=10) as answer:
            self.assertEqual((answer.status, answer.headers["Content-Type"], answer.read()), (200, "image/png", picture))

    def test_12_labels_carry_the_keepers_reasons_and_peoples_own(self):
        two = drive_file(2)["id"]
        wanted = {i["id"]: i for i in self.broker("/v1/documents/keep/wanted?limit=60")[1]["items"]}
        digest = wanted[two]["digest"] if two in wanted else "f" * 64
        self.post([kept([group("brand", "Brand", icon="brand"), group("launch", "Q1 launch", kind="project")],
                        [note(two, digest, groups=["brand", "launch"], reasons=[{"group": "brand", "why": "the old logo"}, {"group": "launch", "why": "made for the launch"}])],
                        stamp="20261217T050000Z")])
        labels = self.item(two)["labels"]
        self.assertEqual([(lb["id"], lb["kind"], lb["why"], lb["by"]) for lb in labels],
                         [("brand", "part", "the old logo", "keeper"), ("launch", "project", "made for the launch", "keeper")])
        self.assertEqual(self.send("/v1/t/bromigos/files/items", {"schema": 1, "source": "google_drive", "account": "default", "id": two,
                                                                  "add_group": "legal"})[0], 200)
        self.assertEqual(self.send("/v1/t/bromigos/files/groups/launch", {"schema": 1, "name": "Spring launch"})[0], 200)
        labels = {lb["id"]: lb for lb in self.item(two)["labels"]}
        self.assertEqual((labels["legal"]["by"], labels["legal"]["why"]), ("person", None))
        self.assertEqual(labels["launch"]["name"], "Spring launch")
        self.assertEqual(self.item(two, sub=MEMBER)["labels"][0]["why"], "the old logo")

    def test_13_a_dossiers_preview_is_its_layout_never_its_contents(self):
        preview = F._page_preview("  What we decided  ", ["costs", "fleet"], [
            {"id": "a", "kind": "note", "size": "large", "title": "The answer", "options": {"text": "secret words"}},
            {"id": "b", "kind": "table", "size": "huge", "title": None}, {"kind": "<script>"}, "nope"])
        self.assertEqual(preview, {"about": "What we decided", "topics": ["costs", "fleet"],
                                   "widgets": [{"kind": "note", "size": "large", "title": "The answer"}, {"kind": "table", "size": "standard", "title": None}]})
        self.assertNotIn("secret words", json.dumps(preview))
        self.assertEqual(F._page_preview(None, None, None), {"about": None, "topics": [], "widgets": []})


if __name__ == "__main__":
    unittest.main()
