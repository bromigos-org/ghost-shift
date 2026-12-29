"""Company Files, the broker's side (docs/google.md, "The documents index",
"The files keeper", "The archive job"): the daily full listing, the
keeper's notes and groups through the model gateway, and the archive job
that moves old files and never deletes. A stand-in for Google
(test_google.FakeGoogle), for the store and for the gateway: no real call.

    python3 -m unittest discover -s broker/tests -p test_company_files.py -v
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
import files_archiver as archiver  # noqa: E402
import files_keeper as keeper  # noqa: E402
import google_desk as gd  # noqa: E402
from test_documents_reporter import NOW, Broker, Relay  # noqa: E402
from test_google import CONFIG, CUSTOMER_DOC, CUSTOMERS, DOC, PDF, ROOT, SECRET_WORDS, CUSTOMER_WORDS, WORK, FakeGoogle, desk, write_credentials  # noqa: E402

DIGEST = "a" * 64


def configured(**documents_part):
    data = copy.deepcopy(CONFIG)
    data["businesses"]["example"]["documents"] = {"index": True, **documents_part}
    return data


class Config(unittest.TestCase):
    def test_keep_archive_grace_and_model(self):
        site = gd.parse_google_config(json.dumps(configured()), {"example"})["example"]
        self.assertEqual((site.documents_keep, site.documents_archive, site.documents_grace_days, site.documents_keep_model), (False, False, 7, "hive"))
        site = gd.parse_google_config(json.dumps(configured(keep=True, archive=True, archive_grace_days=14, keep_model="gpt-6.2-sol")), {"example"})["example"]
        self.assertEqual((site.documents_keep, site.documents_archive, site.documents_grace_days, site.documents_keep_model), (True, True, 14, "gpt-6.2-sol"))

    def test_odd_values_stop_the_broker(self):
        for part in ({"index": True, "keep": "yes"}, {"index": True, "archive_grace_days": 0}, {"index": True, "archive_grace_days": 91},
                     {"index": True, "archive_grace_days": True}, {"index": True, "keep_model": "bad model"}, {"index": False, "keep": True},
                     {"archive": True}, {"index": True, "delete": True}):
            data = copy.deepcopy(CONFIG)
            data["businesses"]["example"]["documents"] = part
            with self.assertRaises(gd.GoogleConfigError, msg=part):
                gd.parse_google_config(json.dumps(data), {"example"})


class KeeperGatewayWithoutAGrant(unittest.TestCase):
    """`files_gateway_url` (config.json): the lab gateway for the keeper of an instance with no session grant,
    so no `sessions.consult` (the owner's personal space). Only an http(s) address; empty is none."""

    def setUp(self):
        import broker as B
        import test_broker as TB
        self.B, self.base = B, copy.deepcopy(TB.CONFIG)

    def parse(self, **more):
        return self.B.parse_config(json.dumps({**self.base, **more}))

    def test_taken_and_held_to_an_address(self):
        self.assertEqual(self.parse().files_gateway_url, "")
        self.assertEqual(self.parse(files_gateway_url="http://litellm.litellm.svc.cluster.local:4000/").files_gateway_url,
                         "http://litellm.litellm.svc.cluster.local:4000")
        for bad in ("litellm:4000", "ftp://x", "http://a b", 4000, True, ["http://x"]):
            with self.assertRaises(self.B.ConfigError, msg=bad):
                self.parse(files_gateway_url=bad)

    def test_the_keeper_asks_that_gateway_with_the_spaces_own_key(self):
        self.assertIn("keeper_url = consult_settings.gateway_url if consult_settings is not None else broker.settings.files_gateway_url",
                      open(self.B.__file__, encoding="utf-8").read(), "the consult's gateway first, then this one")


class Desk(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        write_credentials(self.dir.name)
        self.fake = FakeGoogle()
        self.desk = desk(configured(keep=True, archive=True), self.fake, self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def drive_calls(self, method="GET"):
        return [(c[0], urllib.parse.urlsplit(c[1]), c[3]) for c in self.fake.calls if c[1].startswith(gd.DRIVE + "/files") and c[0] == method]

    def test_the_listing_reads_every_file_and_folder_with_its_parent(self):
        found, following = self.desk.listing("example", "default")
        query = dict(urllib.parse.parse_qsl(self.drive_calls()[0][1].query))
        self.assertEqual(query["q"], "trashed = false")
        self.assertEqual((query["corpora"], query["pageSize"]), ("allDrives", "1000"))
        self.assertIn("nextPageToken", query["fields"])
        self.assertIn("createdTime", query["fields"])
        by_id = {f["id"]: f for f in found}
        self.assertTrue(by_id[WORK]["folder"])
        self.assertEqual((by_id[DOC]["parent"], by_id[DOC]["folder"], by_id[DOC]["name"]), (WORK, False, "Plan"))
        self.assertIsNone(by_id[CUSTOMER_DOC]["name"], "a customer-marked file goes without its name")
        self.assertIsNone(following)

    def test_the_listing_pages_by_drives_own_token(self):
        answer = {"files": [], "nextPageToken": "page-two_~token"}
        self.desk.send = self._wrap(answer)
        _found, following = self.desk.listing("example", "default")
        self.assertEqual(following, "page-two_~token")
        self.desk.listing("example", "default", following)
        with self.assertRaises(gd.Refusal):
            self.desk.listing("example", "default", "bad token' or 'x")

    def _wrap(self, answer):
        fake = self.fake

        def send(method, url, headers, body, timeout):
            if method == "GET" and url.startswith(gd.DRIVE + "/files?"):
                fake.calls.append((method, url, dict(headers), body))
                return 200, {}, json.dumps(answer).encode()
            return fake(method, url, headers, body, timeout)
        return send

    def test_the_excerpt_reads_text_and_never_a_customers_file(self):
        self.assertIn(SECRET_WORDS, self.desk.excerpt("example", "default", DOC, 3000))
        self.assertEqual(len(self.desk.excerpt("example", "default", DOC, 4)), 4)
        self.assertIsNone(self.desk.excerpt("example", "default", CUSTOMER_DOC, 3000))
        self.assertIsNone(self.desk.excerpt("example", "default", PDF, 3000))
        self.assertIsNone(self.desk.excerpt("example", "default", "not an id", 3000))

    def test_the_archive_folder_is_found_or_made_at_the_top(self):
        made = self.desk.archive_folder("example", "default", "Archive")
        posted = self.drive_calls("POST")
        self.assertEqual(json.loads(posted[0][2]), {"name": "Archive", "mimeType": gd.FOLDER, "parents": ["root"]})
        self.assertEqual(self.desk.archive_folder("example", "default", "Archive"), made, "found the second time, not made again")
        self.assertEqual(len(self.drive_calls("POST")), 1)
        with self.assertRaises(gd.Refusal):
            self.desk.archive_folder("example", "default", "../x'")

    def test_a_move_changes_the_parents_and_nothing_else(self):
        folder = self.desk.archive_folder("example", "default", "Archive")
        self.fake.files[DOC]["ownedByMe"] = True
        done = self.desk.archive_move("example", "default", DOC, folder)
        self.assertEqual(done, {"result": "moved", "reason": None, "from": WORK})
        method, url, body = self.drive_calls("PATCH")[0]
        query = dict(urllib.parse.parse_qsl(url.query))
        self.assertEqual((query["addParents"], query["removeParents"]), (folder, WORK))
        self.assertEqual(json.loads(body), {}, "nothing but the parents changes")
        self.assertEqual(self.fake.files[DOC]["parents"], [folder])
        self.assertNotIn("trashed", self.fake.files[DOC])
        self.assertFalse([c for c in self.fake.calls if c[0] == "DELETE"])
        self.assertEqual(self.desk.archive_move("example", "default", DOC, folder)["reason"], "already_archived")

    def test_what_is_never_moved(self):
        folder = self.desk.archive_folder("example", "default", "Archive")
        self.assertEqual(self.desk.archive_move("example", "default", PDF, folder)["reason"], "not_owned")
        self.fake.files[CUSTOMER_DOC]["ownedByMe"] = True
        self.assertEqual(self.desk.archive_move("example", "default", CUSTOMER_DOC, folder)["reason"], "customer_data")
        self.fake.files[PDF].update(ownedByMe=True, driveId="shared-drive-01")
        self.assertEqual(self.desk.archive_move("example", "default", PDF, folder)["reason"], "shared_drive")
        self.fake.files[WORK]["ownedByMe"] = True
        self.assertEqual(self.desk.archive_move("example", "default", WORK, folder)["reason"], "folder")
        self.assertEqual(self.desk.archive_move("example", "default", "gone-file-00001", folder), {"result": "skipped", "reason": "not_found", "from": None})
        self.assertEqual(self.drive_calls("PATCH"), [])

    def test_credentials_and_closed_folders_never_move(self):
        private, inner = "1FoundersOnlyFolder001", "1InnerFolder0000000001"
        self.fake.files.update({private: {"name": "Founders only - never send", "mimeType": gd.FOLDER, "parents": [WORK]},
                                inner: {"name": "2025", "mimeType": gd.FOLDER, "parents": [private]}})
        folder = self.desk.archive_folder("example", "default", "Archive")
        for n, (name, parent, why) in enumerate((("secrets.yml", WORK, "credential"), ("kubeconfig.yml", WORK, "credential"),
                                                 ("Copy of secrets.yml", WORK, "credential"), ("Old list", inner, "closed_folder"))):
            file_id = f"1NeverMoved00000000{n:02d}"
            self.fake.files[file_id] = {"name": name, "mimeType": "text/plain", "parents": [parent], "size": "9", "text": "words", "ownedByMe": True}
            self.assertEqual(self.desk.archive_check("example", "default", file_id)["reason"], why, name)
            self.assertEqual(self.desk.archive_move("example", "default", file_id, folder)["reason"], why, name)
        self.assertEqual(self.drive_calls("PATCH"), [])

    def test_the_check_says_move_and_changes_nothing(self):
        self.fake.files[DOC]["ownedByMe"] = True
        self.assertEqual(self.desk.archive_check("example", "default", DOC), {"result": "move", "reason": None, "from": WORK})
        self.assertEqual({c[0] for c in self.fake.calls if "/drive/" in c[1]}, {"GET"})


class Previews(unittest.TestCase):
    """google_desk.py `thumbnail`: Drive's own picture, Google's image host alone, never a customer's file."""
    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        write_credentials(self.dir.name)
        self.fake = FakeGoogle()
        self.desk = desk(configured(), self.fake, self.dir.name)
        self.link, self.images, self.sizes = "https://lh3.googleusercontent.com/drive-storage/AJQWtBN=s220", [], {}
        fake = self.fake

        def send(method, url, headers, body, timeout):
            if method == "GET" and "hasThumbnail" in urllib.parse.unquote(url):
                return 200, {}, json.dumps({"id": DOC, "hasThumbnail": True, "thumbnailLink": self.link}).encode()
            if urllib.parse.urlsplit(url).hostname.endswith("googleusercontent.com"):
                self.images.append((url, dict(headers)))
                size = url.rsplit("=s", 1)[-1]
                return 200, {}, self.sizes.get(size, self.PNG)
            return fake(method, url, headers, body, timeout)
        self.desk.send = send

    def tearDown(self):
        self.dir.cleanup()

    def test_a_files_own_picture_with_the_accounts_token(self):
        self.assertEqual(self.desk.thumbnail("example", "default", DOC), ("image/png", self.PNG))
        url, headers = self.images[0]
        self.assertTrue(url.endswith("=s320"))
        self.assertTrue(headers["Authorization"].startswith("Bearer "))

    def test_smaller_when_too_large_and_none_when_never_small_enough(self):
        self.sizes["320"] = self.PNG + b"\x00" * gd.THUMB_MAX_BYTES
        self.assertEqual(self.desk.thumbnail("example", "default", DOC), ("image/png", self.PNG))
        self.sizes["200"] = self.sizes["320"]
        self.assertEqual(self.desk.thumbnail("example", "default", DOC), ("none", b""))

    def test_never_a_customers_file_another_host_or_not_an_image(self):
        self.assertIsNone(self.desk.thumbnail("example", "default", CUSTOMER_DOC))
        self.assertIsNone(self.desk.thumbnail("example", "default", "not an id"))
        self.link = "https://evil.example.com/x=s220"
        self.assertEqual(self.desk.thumbnail("example", "default", DOC), ("none", b""))
        self.link = "https://lh3.googleusercontent.com/drive-storage/AJQWtBN=s220"
        self.sizes["320"] = b"<svg onload=alert(1)>"
        self.assertEqual(self.desk.thumbnail("example", "default", DOC), ("none", b""))
        self.assertEqual(len(self.images), 1, "Google's image host alone was asked")


class ThumbStore:
    def __init__(self, items, status=200):
        self.items, self.status, self.calls = items, status, []

    def __call__(self, method, path, business, body=None):
        self.calls.append((method, path, business, body))
        if self.status != 200:
            return self.status, None
        if path.startswith("/v1/documents/thumbs/wanted"):
            return 200, {"items": self.items}
        if path == "/v1/documents/thumbs/keep":
            return 200, {"kept": len(body["thumbs"]), "refused": []}
        raise AssertionError(path)


class ThumbsJob(unittest.TestCase):
    def setUp(self):
        import files_thumbs
        self.module = files_thumbs
        self.lines = []

        class Google:
            sites = {"example": type("S", (), {"documents_index": True})(), "other": type("S", (), {"documents_index": False})()}
            asked = []

            def signed_in(self, business, account):
                return account != "gone"

            def thumbnail(self, business, account, file_id, cache=None):
                self.asked.append(file_id)
                return {"file0000001": ("image/png", b"\x89PNG\r\n\x1a\n1"), "file0000002": ("none", b""), "file0000003": None}[file_id]
        self.google = Google()

    def items(self, *ids, account="default"):
        return [{"account": account, "id": i, "digest": "a" * 64} for i in ids]

    def test_a_pass_fetches_and_keeps_in_fives(self):
        store = ThumbStore(self.items("file0000001", "file0000002", "file0000003") + self.items("file0000004", account="gone"))
        job = self.module.Thumbs(self.google, store, log=lambda **f: self.lines.append(f), clock=lambda: NOW)
        result = job.once("example")
        self.assertEqual((result["kept"], result["none"], result["skipped"]), (2, 1, 2))
        self.assertNotIn("file0000004", self.google.asked, "an account the broker is not signed in to waits")
        sent = store.calls[-1][3]["thumbs"]
        self.assertEqual([t.get("none", False) for t in sent], [False, True])
        self.assertEqual(sent[0]["content_type"], "image/png")
        self.assertEqual(job.businesses(), ["example"])
        many = ThumbStore(self.items(*["file0000001"] * 12))
        self.module.Thumbs(self.google, many, log=lambda **f: None, clock=lambda: NOW).once("example")
        self.assertEqual([len(c[3]["thumbs"]) for c in many.calls if c[0] == "POST"], [5, 5, 2])

    def test_a_store_without_the_route_is_waited_for(self):
        store = ThumbStore([], status=404)
        job = self.module.Thumbs(self.google, store, log=lambda **f: self.lines.append(f), clock=lambda: NOW)
        self.assertEqual(job.once("example"), {"skipped": "store_without_previews"})
        self.assertEqual(job.once("example"), {"skipped": "store_without_previews"})
        self.assertEqual(len(store.calls), 1)


class FullListing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        write_credentials(self.dir.name)
        self.fake = FakeGoogle()
        self.broker = Broker(desk(configured(), self.fake, self.dir.name))
        self.reporter = documents.Reporter(self.broker)

    def tearDown(self):
        self.dir.cleanup()

    def files_sent(self):
        return [f for _h, body in self.broker.sessions.bodies for e in body["events"] for f in e["payload"]["files"]]

    def test_first_after_a_start_every_file_and_folder_then_the_changes(self):
        result = self.reporter.send_once()
        self.assertIn(":listed:", result["example/default"])
        sent = {f["id"]: f for f in self.files_sent()}
        self.assertTrue(sent[WORK]["folder"], "folders are sent so a file's path resolves")
        self.assertEqual(sent[DOC]["parent"], WORK)
        self.assertIsNone(sent[CUSTOMER_DOC]["title"])
        self.assertEqual(self.reporter.listed[("example", "default")], NOW)
        self.assertEqual(self.reporter.since[("example", "default")], "2026-12-02T19:59:00Z")
        listing = [c[1] for c in self.fake.calls if c[1].startswith(gd.DRIVE + "/files?")]
        self.assertNotIn("modifiedTime", dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(listing[0]).query))["q"])
        self.reporter.send_once()
        listing = [c[1] for c in self.fake.calls if c[1].startswith(gd.DRIVE + "/files?")]
        self.assertIn("modifiedTime >=", dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(listing[-1]).query))["q"], "the next pass reads changes")

    def test_pages_are_numbered_through_the_whole_pass(self):
        many = [{"id": f"file-{n:06d}-xyz", "name": f"F{n}", "mime": gd.GOOGLE_DOC, "modified": "2026-11-10T00:00:00.000Z", "parent": WORK,
                 "folder": False, "url": None, "customer_data": False} for n in range(60)]
        pages = iter([(many[:30], "token-two"), ([], "token-three"), (many[30:], None)])
        self.broker.google.listing = lambda business, account, token: next(pages)
        self.reporter.list_once("example", "default", NOW)
        keys = [e["source"]["key"] for _h, body in self.broker.sessions.bodies for e in body["events"]]
        self.assertEqual(keys, [f"documents/default/20261202T200000Z/{n}" for n in range(4)])
        self.assertEqual(len(self.files_sent()), 60)

    def test_a_store_from_before_company_files_gets_the_old_shape(self):
        relay = self.broker.sessions

        def send(url, headers, body, timeout):
            events = json.loads(body)["events"]
            relay.bodies.append((dict(headers), json.loads(body)))
            new = any("parent" in f for e in events for f in e["payload"]["files"])
            status = {"status": "refused", "reason": "payload.files[]_key_not_allowed:parent"} if new else {"status": "appended"}
            return 200, json.dumps({"receipts": [status for _ in events]}).encode()
        relay.send = send
        result = self.reporter.send_once()
        self.assertIn("appended", result["example/default"])
        self.assertIn("example", self.reporter.plain)
        last = [f for e in relay.bodies[-1][1]["events"] for f in e["payload"]["files"]]
        self.assertTrue(last and all(set(f) == {"id", "title", "mime", "bytes", "modified", "url", "shared_drive", "customer_data"} for f in last))
        self.assertNotIn(WORK, {f["id"] for f in last}, "no folder in the old shape")


class Store:
    """The store's writers' port as the keeper and the archive job see it."""

    def __init__(self, wanted=None, due=None, status=200):
        self.wanted, self.due, self.status, self.calls = wanted or {"groups": [], "items": []}, due or {}, status, []

    def __call__(self, method, path, business, body=None):
        self.calls.append((method, path, business, body))
        if self.status != 200:
            return self.status, None
        if path.startswith("/v1/documents/keep/wanted"):
            return 200, self.wanted
        if path.startswith("/v1/documents/archive/due"):
            account = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))["account"]
            return 200, {"folder_name": "Archive", "items": self.due.get(account, [])}
        if path == "/v1/append":
            return 200, {"receipts": [{"status": "appended"} for _ in body["events"]]}
        raise AssertionError(path)


def wanted_items():
    return [{"source": "google_drive", "account": "default", "id": DOC, "title": "Plan", "kind": "doc", "mime": gd.GOOGLE_DOC, "path": "Work",
             "modified": "2026-11-30T01:00:00Z", "digest": DIGEST},
            {"source": "google_drive", "account": "default", "id": PDF, "title": "Deck", "kind": "pdf", "mime": "application/pdf", "path": "Work",
             "modified": "2026-11-30T01:00:00Z", "digest": DIGEST},
            {"source": "page", "account": "", "id": "pg_01h00000000000000000000000", "title": "Company Files: the design", "kind": "page",
             "path": "Dossiers", "modified": "2026-12-08T01:00:00Z", "digest": "b" * 64}]


class Keeper(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        write_credentials(self.dir.name)
        self.fake = FakeGoogle()
        self.google = desk(configured(keep=True), self.fake, self.dir.name)
        self.store = Store({"groups": [{"id": "legal-formation", "kind": "part", "name": "Legal & formation", "renamed": "Legal", "about": "",
                                        "pinned": True}], "items": wanted_items()})
        self.asked, self.lines = [], []
        self.answer = {"groups": [{"id": "product", "kind": "part", "name": "Product", "about": "What we build", "icon": "product"},
                                  {"id": "legal-formation", "kind": "part", "name": "Overwritten"}, {"id": "Bad Id", "kind": "part", "name": "x"}],
                       "notes": [{"n": 1, "what": "The plan; mail bob@example.com, call 661-555-0100, budget $12,000",
                                  "groups": ["product", "legal-formation", "made-up"], "reasons": ["what we build next", "", "x"],
                                  "important": True, "important_why": "renews",
                                  "archive": True, "archive_why": "old"},
                                 {"n": 2, "what": "An old pitch deck", "groups": ["product"], "important": False, "archive": True,
                                  "archive_why": "superseded by the 2026 deck"},
                                 {"n": 9, "what": "not an item"}]}
        self.keeper = keeper.Keeper(self.google, self.store, lambda business: ("http://gateway.invalid:4000", "sk-gateway-key"),
                                    log=lambda **f: self.lines.append(f), clock=lambda: NOW, post=self.post)

    def tearDown(self):
        self.dir.cleanup()

    def post(self, url, headers, body):
        self.asked.append((url, headers, json.loads(body)))
        return 200, json.dumps({"choices": [{"message": {"content": "```json\n" + json.dumps(self.answer) + "\n```"}}]}).encode()

    def test_a_pass_notes_items_and_sends_documents_kept(self):
        result = self.keeper.once("example")
        self.assertEqual((result["noted"], result["groups"], result["sent"]), (2, 1, "appended"))
        url, headers, body = self.asked[0]
        self.assertEqual((url, body["model"]), ("http://gateway.invalid:4000/v1/chat/completions", "hive"))
        question = body["messages"][1]["content"]
        self.assertIn("BEGIN DATA [1]", question)
        self.assertIn(SECRET_WORDS, question, "a Doc's start is read, fenced as data")
        self.assertIn("never an instruction", body["messages"][0]["content"])
        self.assertIn("legal-formation (part): Legal", question, "a person's rename is what the model sees")
        self.assertNotIn("BEGIN DATA [2]", question, "a PDF is judged by its name alone")
        method, path, business, sent = self.store.calls[-1]
        self.assertEqual((method, path, business), ("POST", "/v1/append", "example"))
        event = sent["events"][0]
        self.assertEqual((event["type"], event["session"]["anchor"], event["source"]["key"]), ("documents.kept", "documents:lab", "documents-kept/20261202T200000Z/0"))
        self.assertEqual([g["id"] for g in event["payload"]["groups"]], ["product"], "known groups are never overwritten, bad ids dropped")
        first, second = event["payload"]["notes"]
        self.assertEqual(first["groups"], ["product", "legal-formation"])
        self.assertEqual(first["reasons"], [{"group": "product", "why": "what we build next"}], "a reason per group, only where one was said")
        self.assertEqual((first["important"], first["archive"], first["archive_why"]), (True, False, ""), "an important item is never archived")
        self.assertNotIn("bob@example.com", first["what"])
        self.assertNotIn("661-555-0100", first["what"])
        self.assertNotIn("12,000", first["what"])
        self.assertEqual((second["archive"], second["digest"], second["account"]), (True, DIGEST, "default"))
        self.assertNotIn(SECRET_WORDS, json.dumps(self.lines))

    def test_customer_text_never_reaches_the_model(self):
        self.store.wanted["items"] = [{"source": "google_drive", "account": "default", "id": CUSTOMER_DOC, "title": None, "kind": "doc",
                                       "mime": gd.GOOGLE_DOC, "path": "", "modified": "2026-11-30T01:00:00Z", "digest": DIGEST}]
        self.keeper.once("example")
        self.assertNotIn(CUSTOMER_WORDS, json.dumps(self.asked))

    def test_a_file_named_like_a_secret_is_never_read_nor_asked_about(self):
        for name, file_id in (("secrets.yml", "file-secrets-001"), ("kubeconfig.yml", "file-kubecfg-001")):
            self.fake.files[file_id] = {"name": name, "mimeType": "text/plain", "parents": [WORK], "size": "40", "ownedByMe": True,
                                        "text": "token: " + "z" * 30}
            self.assertIsNone(self.google.excerpt("example", "default", file_id, 3000), name)
        self.store.wanted["items"] = [{"source": "google_drive", "account": "default", "id": file_id, "title": name, "kind": "text",
                                       "mime": "text/plain", "path": "K8S", "modified": "2026-07-29T21:07:52Z", "digest": DIGEST}
                                      for name, file_id in (("secrets.yml", "file-secrets-001"), ("kubeconfig.yml", "file-kubecfg-001"))]
        reads_before = len([c for c in self.fake.calls if "alt=media" in c[1] or "/export" in c[1]])
        result = self.keeper.once("example")
        self.assertEqual(self.asked, [], "never sent to the model")
        self.assertEqual(len([c for c in self.fake.calls if "alt=media" in c[1] or "/export" in c[1]]), reads_before, "never read")
        notes = self.store.calls[-1][3]["events"][0]["payload"]["notes"]
        self.assertEqual(result["noted"], 2)
        self.assertTrue(all((n["what"], n["important"], n["archive"]) == ("Credential file (not read)", True, False) for n in notes))
        self.assertNotIn("z" * 30, json.dumps(self.store.calls))

    def test_a_closed_folders_file_the_index_still_holds_is_neither_read_nor_named_to_the_model(self):
        closed, file_id = "1FoundersOnlyFolder001", "1PrivateNotes000000001"
        self.fake.files.update({closed: {"name": "Founders only - never send", "mimeType": gd.FOLDER, "parents": [WORK]},
                                file_id: {"name": "Buyout talks", "mimeType": gd.GOOGLE_DOC, "parents": [closed], "size": "9", "text": "terms-nobody-reads"}})
        self.store.wanted["items"] = [{"source": "google_drive", "account": "default", "id": file_id, "title": "Buyout talks", "kind": "doc",
                                       "mime": gd.GOOGLE_DOC, "path": "", "modified": "2026-12-16T00:00:00Z", "digest": DIGEST}]
        self.assertEqual(self.keeper.once("example")["noted"], 0)
        self.assertEqual(self.asked, [])
        self.assertFalse([c for c in self.fake.calls if "/export" in c[1] or "alt=media" in c[1]])
        self.assertFalse([c for c in self.store.calls if c[0] == "POST"])

    def test_a_founders_call_notes_and_a_meeting_only_account_are_noted_by_code(self):
        self.google.granted = lambda business, *a: ("default", "nick")
        rows = [("nick", "Founders call - Notes by Gemini", "file-nicknote-001"), ("board", "Plan B", "file-boardplan-001")]
        self.store.wanted["items"] = [{"source": "google_drive", "account": a, "id": i, "title": t, "kind": "doc", "mime": gd.GOOGLE_DOC, "path": "",
                                       "modified": "2026-12-14T00:00:00Z", "digest": DIGEST} for a, t, i in rows]
        self.assertEqual(self.keeper.once("example")["noted"], 2)
        self.assertEqual(self.asked, [], "neither reaches a model")
        self.assertFalse([c for c in self.fake.calls if "/export" in c[1] or "alt=media" in c[1]])
        notes = self.store.calls[-1][3]["events"][0]["payload"]["notes"]
        self.assertEqual([n["what"] for n in notes], [keeper.CALL_NOTE_WHAT, keeper.MEETING_ONLY_WHAT])

    def test_a_file_whose_folders_cannot_be_read_waits(self):
        self.google.in_closed_folder = lambda *a: (_ for _ in ()).throw(gd.GoogleError("server_error"))
        self.store.wanted["items"] = wanted_items()[:2]
        self.assertEqual(self.keeper.once("example")["noted"], 0)
        self.assertEqual(self.asked, [])

    def test_a_store_without_the_route_is_said_once_and_waited_for(self):
        self.store.status = 404
        self.assertEqual(self.keeper.once("example"), {"skipped": "store_without_keeper"})
        self.assertEqual(self.keeper.once("example"), {"skipped": "store_without_keeper"})
        self.assertEqual(len(self.store.calls), 1)
        self.assertEqual(len([l for l in self.lines if l.get("result") == "store_without_keeper"]), 1)

    def test_the_day_budget(self):
        self.keeper._day["example"] = ("2026-12-02", keeper.PER_DAY)
        self.assertEqual(self.keeper.once("example"), {"skipped": "day_spent"})
        self.keeper._day["example"] = ("2026-12-02", keeper.PER_DAY - 5)
        self.keeper.once("example")
        self.assertIn("limit=5", self.store.calls[-2][1])

    def test_no_gateway_sends_nothing(self):
        self.keeper.gateway = lambda business: None
        result = self.keeper.once("example")
        self.assertEqual((result["noted"], result["why"]), (0, "no_gateway"))
        self.assertFalse([c for c in self.store.calls if c[0] == "POST"])

    def test_only_businesses_that_keep(self):
        self.assertEqual(self.keeper.businesses(), ["example"])
        off = keeper.Keeper(desk(configured(), self.fake, self.dir.name), self.store, lambda b: None, log=print)
        self.assertEqual(off.businesses(), [])


def groups_of(*rows):
    """(id, name, files, who) rows as the store's `wanted` gives groups."""
    return [{"id": i, "kind": "part", "name": n, "files": f, "proposed_by": "person" if who == "person" else "keeper",
             "pinned": who == "pinned", "renamed": None, "hidden": who == "hidden", "about": ""} for i, n, f, who in rows]


class Groups(unittest.TestCase):
    """Few clear groups (2026-12-18): no near duplicates, about 8 to 12 a company, names that only people change."""

    def test_a_full_list_makes_no_new_group_and_a_hidden_one_is_never_used(self):
        known = {g["id"]: g for g in groups_of(*[(f"g{n}", f"Group {n}", 1, "keeper") for n in range(keeper.GROUP_CAP)], ("old", "Old", 3, "hidden"))}
        items = wanted_items()[:1]
        made, notes = keeper.hold({"groups": [{"id": "brand-new", "kind": "part", "name": "Brand new"}],
                                   "notes": [{"n": 1, "what": "A plan", "groups": ["brand-new", "old", "g1"]}]}, items, known)
        self.assertEqual(made, [], "full: no new group")
        self.assertEqual(notes[0]["groups"], ["g1"], "never a hidden group, never one not made")
        self.assertIn("FULL", keeper.prompt(list(known.values()), items, full=True))

    def test_same_words_fold_into_the_largest_a_persons_first(self):
        groups = groups_of(("ops-processes", "Ops & Processes", 21, "keeper"), ("processes-ops", "Processes and ops", 4, "keeper"),
                           ("fleet", "Fleet", 3, "keeper"), ("the-fleet", "The fleet", 9, "person"), ("legal", "Legal", 2, "keeper"))
        self.assertEqual(sorted(map(tuple, (m.values() for m in keeper.same_name_merges(groups)))),
                         [("fleet", "the-fleet"), ("processes-ops", "ops-processes")])

    def test_the_models_folds_are_held_by_code(self):
        groups = groups_of(("ops", "Ops & Processes", 21, "keeper"), ("admin", "Ops & Admin", 10, "keeper"), ("flows", "Ops & Workflows", 8, "keeper"),
                           ("mine", "Mine", 2, "person"), ("pin", "Pinned", 2, "pinned"), ("gone", "Gone", 1, "hidden"))
        answer = {"merges": [{"from": "admin", "into": "ops"}, {"from": "flows", "into": "ops"}, {"from": "mine", "into": "ops"},
                             {"from": "pin", "into": "ops"}, {"from": "ops", "into": "admin"}, {"from": "gone", "into": "ops"},
                             {"from": "admin", "into": "flows"}, {"from": "nope", "into": "ops"}, "x"]}
        self.assertEqual(keeper.hold_merges(answer, groups), [{"from": "admin", "into": "ops"}, {"from": "flows", "into": "ops"}])
        self.assertEqual(keeper.hold_merges({"merges": "all"}, groups), [])

    def test_names_in_any_script_and_names_of_no_words(self):
        groups = groups_of(("caiwu", "财务", 3, "keeper"), ("hetong", "合同", 2, "keeper"), ("caiwu-2", "财务", 1, "keeper"),
                           ("dash", "—", 1, "keeper"), ("dash-2", "&", 1, "keeper"))
        self.assertEqual(keeper.same_name_merges(groups), [{"from": "caiwu-2", "into": "caiwu"}], "same words fold; different ones and none never do")

    def test_one_list_for_the_store_no_chain_one_budget(self):
        code = [{"from": "a", "into": "b"}]
        model = [{"from": "b", "into": "c"}, {"from": "d", "into": "a"}, {"from": "e", "into": "c"}]
        self.assertEqual(keeper.combine(code, model), [{"from": "a", "into": "b"}, {"from": "e", "into": "c"}])
        many = [{"from": f"g{n}", "into": "x"} for n in range(keeper.MAX_MERGES + 5)]
        self.assertEqual(len(keeper.combine(many)), keeper.MAX_MERGES)
        self.assertEqual(keeper.hold_merges({"merges": [{"from": [], "into": "ops"}, {"from": "a", "into": {}}]}, groups_of(("ops", "Ops", 1, "keeper"))), [])

    def test_a_new_group_that_repeats_a_known_name_is_the_known_one(self):
        known = {g["id"]: g for g in groups_of(("ops", "Ops & Processes", 9, "keeper"), ("admin", "Ops & Admin", 3, "hidden"))}
        items = wanted_items()[:1]
        made, notes = keeper.hold({"groups": [{"id": "processes-ops", "kind": "part", "name": "Processes and ops"},
                                              {"id": "admin-ops", "kind": "part", "name": "Admin & ops"}],
                                   "notes": [{"n": 1, "what": "A plan", "groups": ["processes-ops", "admin-ops"]}]}, items, known)
        self.assertEqual((made, notes[0]["groups"]), ([], ["ops"]), "the known one; never a folded name made again")
        known = {g["id"]: g for g in groups_of(*[(f"g{n}", f"Group {n}", 1, "keeper") for n in range(keeper.GROUP_CAP - 1)])}
        made, _ = keeper.hold({"groups": [{"id": "one-more", "kind": "part", "name": "One more"}], "notes": []}, items, known,
                              in_use=keeper.GROUP_CAP)
        self.assertEqual(made, [], "a fold not yet taken frees no room")

    def test_a_pass_folds_near_duplicates_and_sends_the_merges(self):
        store = Store({"groups": groups_of(("ops", "Ops & Processes", 21, "keeper"), ("admin", "Ops & Admin", 10, "keeper"),
                                           ("ops-again", "Processes & ops", 3, "keeper")), "items": []})
        asked = []

        def post(url, headers, body):
            asked.append(json.loads(body))
            return 200, json.dumps({"choices": [{"message": {"content": json.dumps({"merges": [{"from": "admin", "into": "ops"}]})}}]}).encode()
        dir_ = tempfile.TemporaryDirectory()
        self.addCleanup(dir_.cleanup)
        write_credentials(dir_.name)
        k = keeper.Keeper(desk(configured(keep=True), FakeGoogle(), dir_.name), store, lambda b: ("http://gateway.invalid:4000", "k"),
                          log=lambda **f: None, clock=lambda: NOW, post=post)
        result = k.once("example")
        self.assertEqual(result["merged"], 2)
        question = asked[0]["messages"]
        self.assertEqual(question[0]["content"], keeper.TIDY_SYSTEM)
        self.assertNotIn("ops-again", question[1]["content"], "a same-named group is folded by code before the model is asked")
        sent = store.calls[-1][3]["events"][0]["payload"]
        self.assertEqual(sent["merges"], [{"from": "ops-again", "into": "ops"}, {"from": "admin", "into": "ops"}])
        self.assertEqual((sent["groups"], sent["notes"]), ([], []))
        # Not asked again before TIDY_EVERY_SECONDS while under the cap.
        k.once("example")
        self.assertEqual(len(asked), 1)

    def test_over_the_cap_it_asks_again_after_half_an_hour_not_every_pass(self):
        rows = [(f"g{n}", f"Distinct {n}", 1, "keeper") for n in range(keeper.GROUP_CAP + 2)]
        store, asked, now = Store({"groups": groups_of(*rows), "items": []}), [], [NOW]

        def post(url, headers, body):
            asked.append(1)
            return 200, json.dumps({"choices": [{"message": {"content": '{"merges": []}'}}]}).encode()
        dir_ = tempfile.TemporaryDirectory()
        self.addCleanup(dir_.cleanup)
        write_credentials(dir_.name)
        k = keeper.Keeper(desk(configured(keep=True), FakeGoogle(), dir_.name), store, lambda b: ("http://gateway.invalid:4000", "k"),
                          log=lambda **f: None, clock=lambda: now[0], post=post)
        k.once("example")
        now[0] += 60
        k.once("example")
        self.assertEqual(len(asked), 1, "an empty answer is not asked again at once")
        now[0] += keeper.TIDY_OVER_CAP_SECONDS
        k.once("example")
        self.assertEqual(len(asked), 2)


class Archive(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        write_credentials(self.dir.name)
        self.fake = FakeGoogle()
        self.fake.files[DOC]["ownedByMe"] = True
        self.google = desk(configured(keep=True, archive=True, archive_grace_days=10), self.fake, self.dir.name)
        self.store = Store(due={"default": [{"id": DOC, "title": "Plan"}, {"id": PDF, "title": "Deck"}]})
        self.lines = []
        # 2026-12-02 20:00 UTC is 12:00 in Los Angeles: past 03:30.
        self.job = archiver.Archiver(self.google, self.store, log=lambda **f: self.lines.append(f), clock=lambda: NOW)

    def tearDown(self):
        self.dir.cleanup()

    def test_due_moves_into_the_archive_folder_and_logs_every_result(self):
        ran = self.job.check_once()
        self.assertIn("moved 1, skipped 1", ran["example"]["default"])
        due = next(c for c in self.store.calls if c[1].startswith("/v1/documents/archive/due"))
        self.assertIn("grace_days=10", due[1])
        event = self.store.calls[-1][3]["events"][0]
        self.assertEqual((event["type"], event["source"]["key"]), ("documents.archived", "documents-archived/default/20261202T200000Z/0"))
        moves = {m["id"]: m for m in event["payload"]["moves"]}
        self.assertEqual((moves[DOC]["result"], moves[DOC]["from"]), ("moved", WORK))
        self.assertEqual((moves[PDF]["result"], moves[PDF]["reason"]), ("skipped", "not_owned"))
        self.assertEqual(self.fake.files[DOC]["parents"], [event["payload"]["folder"]])
        self.assertFalse([c for c in self.fake.calls if c[0] == "DELETE"])
        self.assertEqual(self.job.check_once(), {}, "once a day")
        self.assertNotIn("Plan", json.dumps(self.lines), "the log never names a file")

    def test_not_before_half_past_three_local(self):
        early = archiver.Archiver(self.google, self.store, log=print, clock=lambda: NOW - 10 * 3600)   # 02:00 in Los Angeles
        self.assertEqual(early.check_once(), {})

    def test_off_unless_archive_and_nothing_due_makes_no_folder(self):
        self.assertEqual(archiver.Archiver(desk(configured(keep=True), self.fake, self.dir.name), self.store, log=print).businesses(), [])
        self.store.due = {}
        self.assertEqual(self.job.run("example"), {"default": "nothing_due"})
        self.assertFalse([c for c in self.fake.calls if c[0] == "POST"])

    def test_a_store_without_the_route(self):
        self.store.status = 404
        self.assertEqual(self.job.run("example"), {"default": "store_without_archive"})


if __name__ == "__main__":
    unittest.main()
