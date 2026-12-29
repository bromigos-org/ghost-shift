"""A Claude Team export made into company documents (docs/google.md,
"Claude's pages from the call"): the zip read in memory by its files'
shapes, never by their names, every member capped; the members' list
counted and never written; each conversation one Google Doc in the
company's Claude folder, secrets masked, matched to the call it belongs to;
the artifacts list one Doc of titles and links; once per version, across a
restart; a call's record naming its documents; a customer-marked export
never read. Against a synthetic export and the Google stand-in; never the
real ones.

    python3 -m unittest discover -s broker/tests -p 'test_claude_import.py' -v
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
import zipfile
from datetime import datetime, timezone
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import claudeexport  # noqa: E402
import claudeimport  # noqa: E402
import google_desk as gd  # noqa: E402
from test_google import CUSTOMERS, ROOT, FakeGoogle, desk, write_credentials  # noqa: E402
from test_meet_calls import meet_config  # noqa: E402

FOLDER = "folder-claude-01"
EXPORT_ZIP = "file-export-zip01"
LA = ZoneInfo("America/Los_Angeles")
KEY = "sk-ant-" + "k" * 30
MEMBER_NAME, MEMBER_MAIL = "Jane Member", "jane@team.example.com"
OTHER_NAME, OTHER_MAIL = "Omar Other", "omar@team.example.com"     # another member of the Team: never brought in by Jane

# The founders' call of the stand-in: 2026-11-30, 13:00 to 14:00 in Los Angeles (21:00 to 22:00 UTC).
CONVERSATIONS = [
    {"uuid": "conv-0001-aaaa", "name": "Instagram to paid funnel", "created_at": "2026-11-30T21:05:00Z", "updated_at": "2026-11-30T21:40:00Z",
     "account": {"uuid": "acct-1"},
     "chat_messages": [
         {"sender": "human", "created_at": "2026-11-30T21:05:00Z", "content": [{"type": "text", "text": f"Map the funnel. Our key is {KEY}"}]},
         {"sender": "assistant", "created_at": "2026-11-30T21:06:00Z",
          "content": [{"type": "text", "text": "Here is the page."},
                      {"type": "tool_use", "name": "artifacts", "input": {"id": "funnel", "command": "create", "title": "Funnel map", "content": "Step 1: reels"}},
                      {"type": "tool_use", "name": "artifacts", "input": {"id": "funnel", "command": "update", "old_str": "reels", "new_str": "reels and stories"}}]}]},
    {"uuid": "conv-0002-bbbb", "name": "Holiday plans", "created_at": "2026-11-20T10:00:00Z", "updated_at": "2026-11-20T10:05:00Z",
     "account": {"uuid": "acct-1"}, "chat_messages": [{"sender": "human", "created_at": "2026-11-20T10:00:00Z", "content": [{"type": "text", "text": "Beach or mountains?"}]}]},
    {"uuid": "conv-0003-cccc", "name": "Founders call follow-up", "created_at": "2026-11-30T23:55:00Z", "updated_at": "2026-12-01T00:10:00Z",
     "account": {"uuid": "acct-1"}, "chat_messages": [{"sender": "human", "created_at": "2026-12-01T00:10:00Z", "content": [{"type": "text", "text": "password: hunter2 and the agenda"}]}]},
    {"uuid": "conv-0004-dddd", "name": "Empty", "created_at": "2026-11-30T21:00:00Z", "account": {"uuid": "acct-1"}, "chat_messages": []},
    {"uuid": "conv-0005-eeee", "name": "Omar's salary talk", "created_at": "2026-11-30T21:10:00Z", "updated_at": "2026-11-30T21:20:00Z",
     "account": {"uuid": "acct-2"},
     "chat_messages": [{"sender": "human", "created_at": "2026-11-30T21:10:00Z", "content": [{"type": "text", "text": "Private: my raise"}]}]},
]
USERS = [{"uuid": "acct-1", "full_name": MEMBER_NAME, "email_address": MEMBER_MAIL, "verified_phone_number": "+15555550100"},
         {"uuid": "acct-2", "full_name": OTHER_NAME, "email_address": OTHER_MAIL}]
ARTIFACTS = [{"title": "Q1 plan", "type": "document", "description": "The plan. token=abc123secret", "created_at": "2026-11-30T21:20:00Z",
              "url": "https://claude.ai/artifacts/plan-123", "created_by": MEMBER_MAIL, "shared_with": 2},
             {"title": "Omar's offer letter", "type": "document", "created_at": "2026-11-30T21:25:00Z",
              "url": "https://claude.ai/artifacts/offer-456", "created_by": OTHER_MAIL}]
PROJECTS = [{"uuid": "p1", "name": "Growth", "prompt_template": "", "docs": []}]


def export_zip(extra=None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("data-2026-12-08/conversations.json", json.dumps(CONVERSATIONS))
        archive.writestr("data-2026-12-08/users.json", json.dumps(USERS))
        archive.writestr("data-2026-12-08/artifacts list.json", json.dumps({"artifacts": ARTIFACTS}))
        archive.writestr("data-2026-12-08/projects.json", json.dumps(PROJECTS))
        archive.writestr("data-2026-12-08/readme.txt", "not JSON")
        archive.writestr("../../escape.json", json.dumps({"x": 1}))
        for name, body in (extra or {}).items():
            archive.writestr(name, body)
    return buffer.getvalue()


class ExportGoogle(FakeGoogle):
    """The stand-in with the company's Claude folder: a download gives a
    file's bytes as they are, a search by name finds that name only, and a
    Doc's content can be replaced."""

    def __init__(self, raw: bytes, parent: str = ROOT):
        super().__init__()
        self.files[FOLDER] = {"name": "Claude export", "mimeType": gd.FOLDER, "parents": [parent]}
        self.files[EXPORT_ZIP] = {"name": "data-2026-12-08-batch-0000.zip", "mimeType": "application/zip", "parents": [FOLDER],
                                  "size": str(len(raw)), "text": "", "raw": raw, "md5Checksum": "md5-one",
                                  "lastModifyingUser": {"emailAddress": MEMBER_MAIL}}
        self.replaced = []

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        if parts.path.startswith("/drive/v3/files/") and query.get("alt") == "media" and "raw" in self.files.get(parts.path.rsplit("/", 1)[1], {}):
            self.calls.append((method, url, dict(headers), body))
            return 200, {}, self.files[parts.path.rsplit("/", 1)[1]]["raw"]
        if parts.path == "/drive/v3/files" and method == "GET" and " and name = '" in query.get("q", ""):
            self.calls.append((method, url, dict(headers), body))
            name = query["q"].split(" and name = '", 1)[1].rstrip("'")
            parent = query["q"].split("'", 2)[1]
            return self.ok({"files": [{"id": f} for f, v in self.files.items() if v["name"] == name and parent in v["parents"]]})
        if parts.path.startswith("/upload/drive/v3/files/") and method == "PATCH":
            self.calls.append((method, url, dict(headers), body))
            file_id = parts.path.rsplit("/", 1)[1]
            boundary = headers["Content-Type"].split("boundary=")[1]
            chunks = body.split(f"--{boundary}".encode())
            self.files[file_id]["text"] = chunks[2].split(b"\r\n\r\n", 1)[1][:-2].decode()
            self.replaced.append(file_id)
            return self.ok(self.meta(file_id))
        return super().__call__(method, url, headers, body, timeout)

    def made_docs(self):
        return {v["name"]: v for v in self.files.values() if v.get("mimeType") == gd.GOOGLE_DOC and v["name"].startswith("Claude ")}


class ReadExport(unittest.TestCase):
    def test_every_part_known_by_its_shape_never_by_its_name(self):
        found = claudeexport.read_export(export_zip())
        self.assertEqual([c["uuid"] for c in found["conversations"]], [c["uuid"] for c in CONVERSATIONS])
        self.assertEqual([a["title"] for a in found["artifacts"]], ["Q1 plan", "Omar's offer letter"], "a list wrapped in an object is still found")
        self.assertEqual((found["members"], found["projects"]), (2, 1), "the members are counted; their addresses only tell whose each part is")
        self.assertNotIn(MEMBER_MAIL, json.dumps({k: v for k, v in found.items() if k not in ("artifacts", "accounts")}),
                         "the members' addresses only in `accounts`, to tell whose each part is (by_member)")
        self.assertIn(("readme.txt", "not a JSON file"), found["passed"])
        self.assertIn("escape.json", found["files"], "a member's path is never used: its name only, and nothing is unpacked")

    def test_a_loose_conversations_file_and_anything_else(self):
        self.assertEqual(len(claudeexport.read_export(json.dumps(CONVERSATIONS).encode())["conversations"]), len(CONVERSATIONS))
        for bad in (b"PK\x03\x04 broken", b"\xff\xfe not text", b""):
            with self.assertRaises(ValueError):
                claudeexport.read_export(bad)

    def test_a_member_larger_than_its_cap_is_passed_over_whatever_its_header_says(self):
        raw = export_zip({"big.json": json.dumps(["x" * 5000])})
        with mock.patch.object(claudeexport, "MAX_MEMBER_BYTES", 4000):
            found = claudeexport.read_export(raw)
        self.assertIn(("big.json", "too large"), found["passed"])
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("conversations.json", "[" + " " * 3_000_000 + "]")
        self.assertLess(len(bomb.getvalue()), 20_000, "highly compressed")
        with mock.patch.object(claudeexport, "MAX_MEMBER_BYTES", 1_000_000):
            self.assertIn(("conversations.json", "too large"), claudeexport.read_export(bomb.getvalue())["passed"])

    def test_an_encrypted_member_is_never_opened(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("conversations.json", json.dumps(CONVERSATIONS))
        raw = bytearray(buffer.getvalue())
        raw[6] |= 0x1                               # the local header's flags: encrypted
        central = raw.index(b"PK\x01\x02")
        raw[central + 8] |= 0x1                     # and the central directory's
        found = claudeexport.read_export(bytes(raw))
        self.assertEqual((found["conversations"], found["passed"]), ([], [("conversations.json", "encrypted")]))

    def test_a_conversation_as_a_document(self):
        call = {"title": "Founders call", "start": datetime(2026, 11, 30, 13, 0, tzinfo=LA), "end": datetime(2026, 11, 30, 14, 0, tzinfo=LA)}
        title, text = claudeexport.conversation_document(CONVERSATIONS[0], LA, call)
        self.assertEqual(title, "Claude · 2026-11-30 · Instagram to paid funnel")
        self.assertIn("From the call: Founders call, 2026-11-30 13:00 to 14:00", text)
        self.assertIn("**Person** (13:05): Map the funnel.", text)
        self.assertIn("## Page Claude made: Funnel map\n\nStep 1: reels and stories", text)
        self.assertNotIn(KEY, text)
        self.assertIn("[masked]", text)
        self.assertIsNone(claudeexport.conversation_document(CONVERSATIONS[3], LA))
        _title, listed = claudeexport.artifacts_document(ARTIFACTS, LA, "2026-12-08")
        self.assertIn("https://claude.ai/artifacts/plan-123", listed)
        self.assertNotIn("abc123secret", listed)
        self.assertNotIn(MEMBER_MAIL, listed, "never who made or shared it")


class Keeper(unittest.TestCase):
    NOW = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc).timestamp()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.state)

    def keeper(self, fake):
        self.desk = desk(config=meet_config(claude_export_folder=FOLDER), fake=fake, directory=self.tmp.name, now=self.NOW)
        return claudeimport.ClaudeImports(self.desk, clock=lambda: self.NOW, state_dir=self.state)

    def test_each_conversation_one_document_matched_to_its_call_once(self):
        fake = ExportGoogle(export_zip())
        keeper = self.keeper(fake)
        counts = keeper.check("example")
        self.assertEqual(counts, {"files": 1, "written": 4, "matched": 2, "passed": 0, "others": 1},
                         "Jane's three conversations and her artifacts list; Omar's conversation counted, never read")
        made = fake.made_docs()
        self.assertEqual(sorted(made), ["Claude artifacts", "Claude · 2026-11-20 · Holiday plans",
                                        "Claude · 2026-11-30 · Founders call follow-up", "Claude · 2026-11-30 · Instagram to paid funnel"])
        folder = next(f for f, v in fake.files.items() if v["name"] == claudeimport.FOLDER_NAME)
        self.assertEqual(fake.files[folder]["parents"], [FOLDER])
        self.assertTrue(all(v["parents"] == [folder] for v in made.values()), "in the company's Claude folder, as Google Docs")
        funnel = made["Claude · 2026-11-30 · Instagram to paid funnel"]["text"]
        self.assertIn("From the call: Founders call, 2026-11-30 13:00 to 14:00", funnel, "matched by its messages' time")
        self.assertIn("From the call: Founders call", made["Claude · 2026-11-30 · Founders call follow-up"]["text"], "matched by its name, within a day")
        self.assertNotIn("From the call", made["Claude · 2026-11-20 · Holiday plans"]["text"])
        everything = json.dumps({k: v.get("text") for k, v in fake.files.items()})
        for never in (KEY, "hunter2", "abc123secret", MEMBER_NAME, MEMBER_MAIL, "+15555550100", OTHER_NAME, OTHER_MAIL, "my raise", "Omar", "offer-456"):
            self.assertNotIn(never, everything)
        with open(os.path.join(self.state, claudeimport.STATE_NAME), encoding="utf-8") as handle:
            kept = handle.read()
        self.assertNotIn("Map the funnel", kept, "the state keeps where, never a word")
        uploads = len([c for c in fake.calls if "/upload/" in c[1]])
        self.assertEqual(keeper.check("example")["written"], 0)
        again = claudeimport.ClaudeImports(self.desk, clock=lambda: self.NOW, state_dir=self.state)
        self.assertEqual(again.check("example")["written"], 0, "a restart remembers what was taken")
        self.assertEqual(len([c for c in fake.calls if "/upload/" in c[1]]), uploads)

        # The call's side: its record names its documents, with their text.
        start, end = datetime(2026, 11, 30, 21, 0, tzinfo=timezone.utc), datetime(2026, 11, 30, 22, 0, tzinfo=timezone.utc)
        self.assertEqual([d["title"] for d in keeper.docs_for("example", start, end, "Founders call")],
                         ["Claude · 2026-11-30 · Founders call follow-up", "Claude · 2026-11-30 · Instagram to paid funnel"])
        self.desk.claude_docs = keeper.docs_for
        parts = self.desk._claude_parts("example", self.desk.sites["example"], {}, start, end, "Founders call")
        self.assertEqual(len(parts), 2)
        self.assertTrue(parts[1].startswith("# Claude: Claude · 2026-11-30 · Instagram to paid funnel\n\nDocument: https://docs.google.com/"))

    def test_a_new_version_rewrites_only_what_changed(self):
        fake = ExportGoogle(export_zip())
        keeper = self.keeper(fake)
        keeper.check("example")
        changed = json.loads(json.dumps(CONVERSATIONS))
        changed[1]["updated_at"] = "2026-12-07T10:00:00Z"
        changed[1]["chat_messages"].append({"sender": "assistant", "created_at": "2026-12-07T10:00:00Z", "content": [{"type": "text", "text": "Mountains."}]})
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("conversations.json", json.dumps(changed))
            archive.writestr("users.json", json.dumps(USERS))
        fake.files[EXPORT_ZIP].update(raw=buffer.getvalue(), md5Checksum="md5-two", size=str(len(buffer.getvalue())))
        self.assertEqual(keeper.check("example")["written"], 1)
        self.assertEqual(len(fake.replaced), 1, "the conversation's own document, replaced in place")
        self.assertIn("Mountains.", fake.files[fake.replaced[0]]["text"])

    def test_an_export_marked_as_customer_data_is_never_read(self):
        fake = ExportGoogle(export_zip(), parent=CUSTOMERS)
        keeper = self.keeper(fake)
        self.assertEqual(keeper.check("example"), {"files": 0, "written": 0, "matched": 0, "passed": 1})
        self.assertEqual(fake.made_docs(), {})
        self.assertFalse(any("alt=media" in c[1] for c in fake.calls), "not even downloaded")

    def test_an_export_nobody_is_named_for_is_never_written(self):
        fake = ExportGoogle(export_zip())
        del fake.files[EXPORT_ZIP]["lastModifyingUser"]
        self.assertEqual(self.keeper(fake).check("example"), {"files": 1, "written": 0, "matched": 0, "passed": 1})
        self.assertEqual(fake.made_docs(), {})

    def test_another_members_upload_brings_in_theirs_alone(self):
        fake = ExportGoogle(export_zip())
        fake.files[EXPORT_ZIP]["lastModifyingUser"] = {"emailAddress": OTHER_MAIL.upper()}
        counts = self.keeper(fake).check("example")
        self.assertEqual((counts["written"], counts["others"]), (2, 4), "Omar's conversation and artifacts list; Jane's four counted")
        self.assertEqual(sorted(fake.made_docs()), ["Claude artifacts", "Claude · 2026-11-30 · Omar's salary talk"])
        self.assertNotIn("Q1 plan", fake.made_docs()["Claude artifacts"]["text"])

    def test_a_part_too_large_is_named_and_passed_over(self):
        fake = ExportGoogle(export_zip())
        fake.files[EXPORT_ZIP]["size"] = str(claudeimport.MAX_EXPORT_BYTES + 1)
        self.assertEqual(self.keeper(fake).check("example")["passed"], 1)
        self.assertEqual(fake.made_docs(), {})


class Personal(unittest.TestCase):
    def test_contact_details_and_secrets_are_masked(self):
        said = claudeexport.mask_personal(f"Write to jane.doe@example.com or call (661) 555-0134, key {KEY}, on 2026-12-08 at 10:30, v2.1.334")
        self.assertEqual(said, "Write to [email] or call [phone], key [masked], on 2026-12-08 at 10:30, v2.1.334")

    def test_outside_addresses_phones_and_streets_go_the_companys_own_stay_and_are_counted(self):
        counts = {}
        said = claudeexport.redact("Ask buyer@shop.example and nick@bromigos.example (sales@eu.bromigos.example too), call +1 661-555-0134, "
                                   "ship to 4500 W Avenue L, Lancaster, CA 93536 or PO Box 77. Version 2 way better; 3 Drives in Q1.",
                                   ("bromigos.example",), counts)
        self.assertEqual(said, "Ask [email] and nick@bromigos.example (sales@eu.bromigos.example too), call [phone], "
                               "ship to [address] or [address]. Version 2 way better; 3 Drives in Q1.")
        self.assertEqual(counts, {"email": 1, "phone": 1, "address": 2})
        item = claudeexport.flatten({"uuid": "c-1-xxxxxxxx", "name": "Customer list", "chat_messages": [
            {"sender": "human", "created_at": "2026-11-30T21:05:00Z", "content": [{"type": "text", "text": "Mail ann@buyer.example, cc me@bromigos.example"}]}]},
            ("bromigos.example",))
        self.assertEqual(item["messages"][0]["text"], "Mail [email], cc me@bromigos.example")
        self.assertEqual(item["redacted"], {"email": 1})
        _title, text = claudeexport.flat_document(item, LA, None, ("bromigos.example",))
        self.assertIn("me@bromigos.example", text)
        self.assertIn("Taken out before it reached the lab (a customer's personal data stays out): 1 e-mail address.", text)

    def test_a_team_export_split_by_whose_each_part_is(self):
        export = claudeexport.read_export(export_zip())
        self.assertEqual(export["accounts"], {"acct-1": MEMBER_MAIL, "acct-2": OTHER_MAIL})
        split = claudeexport.by_member(export, {MEMBER_MAIL.upper()})
        self.assertEqual([c["uuid"] for c in split["conversations"]], ["conv-0001-aaaa", "conv-0002-bbbb", "conv-0003-cccc", "conv-0004-dddd"])
        self.assertEqual([a["title"] for a in split["artifacts"]], ["Q1 plan"])
        self.assertEqual(split["others"], {"members": 1, "conversations": 1, "artifacts": 1})
        self.assertEqual(split["per_member"], {MEMBER_MAIL: {"conversations": 4, "artifacts": 1}})
        nobody = claudeexport.by_member({"conversations": [{"uuid": "x"}], "artifacts": [], "accounts": {}}, {MEMBER_MAIL})
        self.assertEqual((nobody["conversations"], nobody["unknown"]["conversations"]), ([], 1), "whose it is not said: never brought in")

    def test_flatten_keeps_people_unnamed_and_fits_the_store(self):
        item = claudeexport.flatten(CONVERSATIONS[0])
        self.assertEqual([m["who"] for m in item["messages"]], ["person", "claude"])
        self.assertEqual(item["pages"], [{"title": "Funnel map", "text": "Step 1: reels and stories"}])
        self.assertNotIn(KEY, json.dumps(item))
        self.assertNotIn("account", item, "nothing but the item's fields")
        long = json.loads(json.dumps(CONVERSATIONS[0]))
        long["chat_messages"] = [{"sender": "human", "created_at": "2026-11-30T21:05:00Z", "content": [{"type": "text", "text": "word " * 4000}]}] * 200
        big = claudeexport.flatten(long)
        self.assertLessEqual(len(json.dumps(big, separators=(",", ":"), ensure_ascii=True)), claudeexport.MAX_ITEM_BYTES)
        self.assertTrue(all(len(m["text"]) <= 20_000 for m in big["messages"]))
        self.assertIsNone(claudeexport.flatten(CONVERSATIONS[3]))


class FromStore(unittest.TestCase):
    """What a founder sent with `bromigos import claude-export`: taken from
    the store as the relay writer, written as documents, the store told."""
    NOW = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc).timestamp()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.said = []
        self.held = [{"import_id": "cim_" + "a" * 24, "kind": "conversation", "key": "conv-0001-aaaa", "version": "1" * 64,
                      "item": claudeexport.flatten(CONVERSATIONS[0])},
                     {"import_id": "cim_" + "b" * 24, "kind": "artifacts", "key": "list-0123456789abcdef", "version": "2" * 64,
                      "item": {"artifacts": claudeexport.flat_artifacts(ARTIFACTS[:1])}}]

    def store(self, method, path, business, body=None):
        if method == "GET":
            return 200, {"imports": list(self.held)}
        self.said.append((path, body))
        self.held = [h for h in self.held if h["import_id"] not in path]
        return 200, {"status": body["result"]}

    def test_written_matched_and_said_then_read_by_a_job(self):
        fake = ExportGoogle(export_zip())
        clock = [self.NOW]
        google = desk(config=meet_config(), fake=fake, directory=self.tmp.name, now=self.NOW)
        keeper = claudeimport.ClaudeImports(google, clock=lambda: clock[0], state_dir=self.tmp.name, store=self.store)
        self.assertEqual(keeper.from_store("example"), {"written": 2, "refused": 0})
        made = fake.made_docs()
        self.assertEqual(sorted(made), ["Claude artifacts", "Claude · 2026-11-30 · Instagram to paid funnel"])
        folder = next(f for f, v in fake.files.items() if v["name"] == claudeimport.FOLDER_NAME)
        self.assertEqual(fake.files[folder]["parents"], ["root"], "no Claude folder: the account's own Drive")
        self.assertIn("From the call: Founders call", made["Claude · 2026-11-30 · Instagram to paid funnel"]["text"])
        self.assertEqual([p.rsplit("/", 2)[1] for p, _b in self.said], ["cim_" + "a" * 24, "cim_" + "b" * 24])
        self.assertTrue(all(b["result"] == "written" and b["url"].startswith("https://docs.google.com/") for _p, b in self.said), self.said)
        self.assertEqual(self.said[0][1]["version"], "1" * 64, "the version it read, so one replaced meanwhile waits")
        self.assertEqual(keeper.from_store("example"), {"written": 0, "refused": 0})

        # A job's `claude` read: what came in since its last digest, each read as a file is.
        google.claude_new = keeper.new_since
        listed = google.read("example", "claude", {})
        self.assertEqual([d["kind"] for d in listed["docs"]], ["conversation", "artifacts"])
        self.assertTrue(all(d["read"] and d["fingerprint"] and d["taken"] == "2026-12-08T18:00:00Z" for d in listed["docs"]))
        self.assertIn("Funnel map", listed["docs"][0]["text"])
        self.assertEqual(google.read("example", "claude", {"since": "2026-12-08T18:00:01Z"})["docs"], [], "nothing since its mark")
        with self.assertRaises(gd.Refusal):
            google.read("example", "claude", {"since": "yesterday"})

    def test_an_item_drive_refuses_is_refused_and_the_rest_go_on(self):
        fake = ExportGoogle(export_zip())
        google = desk(config=meet_config(), fake=fake, directory=self.tmp.name, now=self.NOW)
        keeper = claudeimport.ClaudeImports(google, clock=lambda: self.NOW, state_dir=self.tmp.name, store=self.store)
        real = keeper._conversation

        def broken(*args, **kwargs):
            raise gd.GoogleError("forbidden")
        keeper._conversation = broken
        self.assertEqual(keeper.from_store("example"), {"written": 1, "refused": 1})
        self.assertEqual(self.said[0][1]["result"], "refused")
        keeper._conversation = real


if __name__ == "__main__":
    unittest.main()
