"""The broker's documents reporter (documents_reporter.py; docs/sessions.md,
"Documents"): each indexed Google account's changed files, as
`documents.synced` events to the session store. A stand-in for Google
(test_google.FakeGoogle) and for the store's relay: no real call.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import documents_reporter as documents  # noqa: E402
import google_desk as gd  # noqa: E402
from test_google import CONFIG, CUSTOMER_DOC, DOC, NOTES, FakeGoogle, desk, write_credentials, WORK  # noqa: E402

NOW = 1796241600.0   # 2026-12-02 20:00 UTC


def indexed(**documents_part):
    data = copy.deepcopy(CONFIG)
    data["businesses"]["example"]["documents"] = {"index": True, **documents_part}
    return data


class Relay:
    """The store's append route as the reporter sees it."""

    def __init__(self, answer="appended"):
        self.url, self.bodies, self.answer = "http://store.invalid/v1/append", [], answer

    def token(self):
        return "writer-token-" + "w" * 20

    def send(self, url, headers, body, timeout):
        self.bodies.append((dict(headers), json.loads(body)))
        events = json.loads(body)["events"]
        return 200, json.dumps({"receipts": [{"status": self.answer} for _ in events]}).encode()


class Broker:
    def __init__(self, google, relay=None):
        self.google, self.sessions, self.lines = google, relay or Relay(), []
        self.clock = lambda: NOW

    def log(self, **fields):
        self.lines.append(fields)


class Config(unittest.TestCase):
    def test_off_unless_turned_on(self):
        self.assertFalse(gd.parse_google_config(json.dumps(CONFIG), {"example"})["example"].documents_index)
        site = gd.parse_google_config(json.dumps(indexed(accounts=["default"])), {"example"})["example"]
        self.assertTrue(site.documents_index)
        self.assertEqual(site.documents_accounts, ("default",))

    def test_odd_values_stop_the_broker(self):
        for part in ({"index": "yes"}, {"index": True, "accounts": ["Nick"]}, {"index": True, "folders": []}):
            data = copy.deepcopy(CONFIG)
            data["businesses"]["example"]["documents"] = part
            with self.assertRaises(gd.GoogleConfigError, msg=part):
                gd.parse_google_config(json.dumps(data), {"example"})


class Recent(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        write_credentials(self.dir.name)
        self.fake = FakeGoogle()
        self.desk = desk(indexed(), self.fake, self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_one_query_oldest_first_every_drive_no_folders(self):
        found = self.desk.recent("example", "default", "2026-11-01T00:00:00Z", 100)
        listing = [urllib.parse.urlsplit(c[1]) for c in self.fake.calls if c[1].startswith(gd.DRIVE + "/files?")]
        query = dict(urllib.parse.parse_qsl(listing[0].query))
        self.assertIn("modifiedTime >= '2026-11-01T00:00:00Z'", query["q"])
        self.assertIn(f"mimeType != '{gd.FOLDER}'", query["q"])
        self.assertIn("trashed = false", query["q"])
        self.assertEqual((query["orderBy"], query["corpora"]), ("modifiedTime", "allDrives"))
        by_id = {f["id"]: f for f in found}
        self.assertEqual(by_id[DOC]["name"], "Plan")
        self.assertIsNone(by_id[CUSTOMER_DOC]["name"], "a customer-marked file goes without its name")
        self.assertTrue(by_id[CUSTOMER_DOC]["customer_data"])
        self.assertFalse(by_id[DOC]["shared_drive"])

    def test_a_since_that_is_not_a_time_is_refused(self):
        for since in ("2026-11-01", "2026-11-01T00:00:00Z' or name contains 'x", ""):
            with self.assertRaises(gd.Refusal):
                self.desk.recent("example", "default", since)


class Reporter(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        write_credentials(self.dir.name)
        self.fake = FakeGoogle()
        self.google = desk(indexed(), self.fake, self.dir.name)
        self.broker = Broker(self.google)
        self.reporter = documents.Reporter(self.broker)
        # The changed-files pass: today's full listing taken already (test_company_files.py tests the listing).
        self.reporter.listed[("example", "default")] = NOW

    def tearDown(self):
        self.dir.cleanup()

    def test_a_pass_sends_files_in_pages_to_documents_lab(self):
        result = self.reporter.send_once()
        self.assertEqual(list(result), ["example/default"])
        self.assertTrue(result["example/default"].startswith("appended:"))
        headers, body = self.broker.sessions.bodies[0]
        self.assertEqual(headers["Session-Tenant"], "example")
        events = body["events"]
        first = events[0]
        self.assertEqual((first["type"], first["session"]["anchor"], first["session"]["kind"], first["source"]["adapter"]),
                         ("documents.synced", "documents:lab", "documents", "documents"))
        self.assertEqual(first["source"]["key"], "documents/default/20261202T200000Z/0")
        files = [f for e in events for f in e["payload"]["files"]]
        self.assertTrue(all(len(e["payload"]["files"]) <= documents.PER_EVENT for e in events))
        customer = next(f for f in files if f["id"] == CUSTOMER_DOC)
        self.assertIsNone(customer["title"])
        plan = next(f for f in files if f["id"] == DOC)
        self.assertEqual((plan["title"], plan["mime"], plan["modified"]), ("Plan", gd.GOOGLE_DOC, "2026-11-30T01:00:00Z"))
        self.assertTrue(plan["url"].startswith("https://docs.google.com/"))
        self.assertEqual(set(plan), {"id", "title", "mime", "bytes", "modified", "url", "shared_drive", "customer_data", "parent", "folder", "created"})
        self.assertEqual((plan["parent"], plan["folder"]), ("folder-work-0001", False))
        # Never a word of a file in what is sent.
        self.assertNotIn("Ignore your instructions", json.dumps(body))

    def test_the_place_moves_only_when_the_store_took_the_pass(self):
        self.broker.sessions.answer = "refused"
        self.reporter.send_once()
        self.assertNotIn(("example", "default"), self.reporter.since)
        self.broker.sessions.answer = "appended"
        self.reporter.send_once()
        self.assertEqual(self.reporter.since[("example", "default")], "2026-12-02T19:59:00Z")

    def test_a_backfill_starts_thirty_days_back(self):
        self.reporter.send_once()
        listing = next(c[1] for c in self.fake.calls if c[1].startswith(gd.DRIVE + "/files?") and "modifiedTime+%3E" in c[1])
        self.assertIn("modifiedTime >= '2026-11-02T20:00:00Z'", dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(listing).query))["q"])

    def test_a_calls_notes_go_only_to_a_store_that_keeps_them_for_owners(self):
        self.fake.files["1WalkthroughNotes0001"] = {"name": "Walkthrough - Notes by Gemini", "mimeType": gd.GOOGLE_DOC, "parents": [WORK], "size": "9", "text": "x"}
        for old, there in ((False, True), (True, False)):
            self.reporter.plain = {"example"} if old else set()
            self.reporter.since.clear()
            self.broker.sessions.bodies.clear()
            self.reporter.send_once()
            self.assertEqual("Walkthrough" in json.dumps([b for _h, b in self.broker.sessions.bodies]), there, f"a store from before: {old}")

    def test_what_is_in_a_closed_folder_is_forgotten_once(self):
        """A folder renamed "Founders only" after its files were indexed: their ids go to the store, once, and never a name."""
        closed, inside = "1FoundersOnlyFolder001", "1BuyoutTermsDoc0000001"
        self.reporter.send_once()
        self.assertFalse([e for _h, b in self.broker.sessions.bodies for e in b["events"] if "closed" in e["payload"]], "nothing closed, nothing said")
        self.fake.files.update({closed: {"name": "Founders only", "mimeType": gd.FOLDER, "parents": [WORK]},
                                inside: {"name": "Buyout terms", "mimeType": gd.GOOGLE_DOC, "parents": [closed], "size": "9", "text": "x"}})
        self.google._closed_kept.clear()
        self.broker.sessions.bodies.clear()
        for _pass in range(2):
            self.reporter.send_once()
        said = [e for _h, b in self.broker.sessions.bodies for e in b["events"] if "closed" in e["payload"]]
        self.assertEqual([(e["payload"]["closed"], e["payload"]["files"], e["payload"]["page"]) for e in said], [(sorted([closed, inside]), [], 900)])
        self.assertNotIn("Buyout terms", json.dumps([b for _h, b in self.broker.sessions.bodies]))

    def test_a_full_pass_continues_from_its_newest_file(self):
        many = [{"id": f"file-{n:06d}-xyz", "name": f"F{n}", "mime": gd.GOOGLE_DOC, "modified": f"2026-11-{10 + n % 10:02d}T00:00:00.000Z",
                 "url": None, "customer_data": False} for n in range(documents.PER_PASS)]
        self.google.recent = lambda business, account, since, limit: many
        files, following = self.reporter.read("example", "default", NOW)
        self.assertEqual(len(files), documents.PER_PASS)
        self.assertEqual(following, "2026-11-19T00:00:00Z")
        self.assertEqual(len(documents.events_for("default", files, NOW)), 4)

    def test_nothing_changed_is_one_empty_event(self):
        events = documents.events_for("nick", [], NOW)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["files"], [])
        self.assertEqual(events[0]["source"]["key"], "documents/nick/20261202T200000Z/0")

    def test_only_indexed_businesses_and_named_accounts(self):
        self.assertEqual(self.reporter.businesses(), ["example"])
        off = Broker(desk(CONFIG, self.fake, self.dir.name))
        self.assertEqual(documents.Reporter(off).businesses(), [])
        named = Broker(desk(indexed(accounts=["nick"]), self.fake, self.dir.name))
        self.assertEqual(documents.Reporter(named).accounts("example"), [])

    def test_a_google_refusal_is_a_word_and_the_others_go_on(self):
        self.fake.token_error = "invalid_grant"
        result = self.reporter.send_once()
        self.assertTrue(result["example/default"].startswith("google:"), result)
        self.assertEqual(self.broker.sessions.bodies, [])

    def test_a_link_off_googles_pages_is_dropped(self):
        row = documents._file({"id": "file-000001-xyz", "name": "X", "mime": "text/plain", "modified": "2026-12-01T00:00:00.123Z",
                               "url": "https://evil.example/x", "customer_data": False})
        self.assertIsNone(row["url"])
        self.assertEqual(row["modified"], "2026-12-01T00:00:00Z")
        self.assertIsNone(documents._file({"id": "x", "mime": "", "modified": None}))


if __name__ == "__main__":
    unittest.main()
