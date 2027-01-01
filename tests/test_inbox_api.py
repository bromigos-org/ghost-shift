"""One inbox across companies: the HTTP endpoints of
agents/inbox over real conversation databases, two companies each in its
own file, filled by the real ingester (agents/mail). No stand-in: the
records are what `ingest` writes, and the requests go over a socket.

    python3 -m unittest discover -s tests -p test_inbox_api.py -v
"""

import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# A business's engine copy takes tests/ but not agents/ (scripts/engine.py
# ENGINE_DIRS), so only a tree without the business packages skips. Where
# agents/ is present the inbox must be too: a missing agents/inbox fails the
# import below instead of skipping the suite (as tests/test_business_packages.py).
HAVE_PACKAGES = (ROOT / "agents").is_dir()
if HAVE_PACKAGES:
    from agents.conversations import Store
    from agents.inbox import Inbox, Invalid, open_inbox, serve
    # The ingester's own configuration parser (agents/mail/__init__.py:56,
    # keys in _KEYS at :49), not agents.inbox.parse_config: the mailboxes
    # are filled exactly as the real ingester fills them.
    from agents.mail import Invalid as MailInvalid, ingest
    from agents.mail import parse_config as mail_config
    from agents.inbox import parse_config as inbox_config

HOUR = 3600.0
T0 = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc).timestamp()


def email(sender, to, message_id, at, extra=""):
    date = datetime.fromtimestamp(at, timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    return (f"From: {sender}\r\nTo: {to}\r\nSubject: Hello\r\nDate: {date}\r\nMessage-ID: {message_id}\r\n{extra}"
            "Content-Type: text/plain\r\n\r\nA body nobody reads.\r\n").encode()


@unittest.skipUnless(HAVE_PACKAGES, "engine copies omit business packages")
class InboxApi(unittest.TestCase):
    """Bromigos: `sales` and `alerts` in one database. NORTHWIND: `hello` in
    another. Five conversations, newest first:
      hello   cust   a customer wrote             T0+5h  needs_you (no contact)
      hello   dee    we wrote a vendor            T0+4h  waiting_on_them
      sales   bob    we wrote a partner           T0+3h  waiting_on_them
      hello   cy     a lead wrote                 T0+2h  needs_you
      sales   ada    a lead wrote                 T0+1h  needs_you
    """

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.bromigos_db = os.path.join(cls.dir.name, "bromigos.db")
        cls.northwind_db = os.path.join(cls.dir.name, "northwind.db")
        bromigos = mail_config({"own_domains": ["bromigos.example"], "companies": {"partnerco.example": "Partner Co"}})
        northwind = mail_config({"own_domains": ["northwind.example"], "customers": {"domains": ["customer.example"]}})
        now = T0 + 6 * HOUR
        with_store = Store(cls.bromigos_db)
        ingest(with_store, email("Ada <ada@acme-robotics.example>", "sales@bromigos.example", "<1@acme-robotics.example>", T0 + HOUR),
               "sales", bromigos, thread="aa00000000000001", now=now)
        ingest(with_store, email("sales@bromigos.example", "Bob <bob@partnerco.example>", "<2@bromigos.example>", T0 + 3 * HOUR),
               "sales", bromigos, thread="aa00000000000002", now=now)
        with_store.close()
        other = Store(cls.northwind_db)
        ingest(other, email("Cy <cy@studio.example>", "hello@northwind.example", "<3@studio.example>", T0 + 2 * HOUR),
               "hello", northwind, thread="bb00000000000003", now=now)
        ingest(other, email("hello@northwind.example", "Dee <dee@vendor.example>", "<4@northwind.example>", T0 + 4 * HOUR),
               "hello", northwind, thread="bb00000000000004", now=now)
        ingest(other, email("Pat <pat@customer.example>", "hello@northwind.example", "<5@customer.example>", T0 + 5 * HOUR),
               "hello", northwind, thread="bb00000000000005", now=now)
        other.close()
        cls.inbox = open_inbox({"mailboxes": [
            {"mailbox": "sales", "company": "Bromigos", "name": "Bromigos sales", "database": cls.bromigos_db},
            {"mailbox": "alerts", "company": "Bromigos", "name": "Ghosts' alerts", "database": cls.bromigos_db},
            {"mailbox": "hello", "company": "NORTHWIND", "name": "NORTHWIND hello", "database": cls.northwind_db},
        ]})
        cls.server = serve(cls.inbox)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        for box in cls.inbox._boxes.values():
            box["store"].close()    # two mailboxes share one store: sqlite closes a closed connection quietly
        cls.dir.cleanup()

    def get(self, path, method="GET"):
        request = urllib.request.Request(self.base + path, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.status, json.loads(answer.read()), answer.headers
        except urllib.error.HTTPError as error:
            body = error.read()
            return error.code, json.loads(body) if body else None, error.headers

    def contacts(self, body):
        return [(i["mailbox"], i["contact"]) for i in body["items"]]

    # -- the two configurations are the real parsers, each strict

    def test_setup_uses_the_ingesters_config_and_both_parsers_refuse_the_others_keys(self):
        self.assertIsNot(mail_config, inbox_config)
        with self.assertRaises(MailInvalid):
            mail_config({"own_domains": ["bromigos.example"], "database": "x.db"})
        with self.assertRaises(Invalid):
            inbox_config({"mailboxes": [{"own_domains": ["bromigos.example"]}]})

    # -- aggregation

    def test_one_list_across_companies_newest_first(self):
        status, body, headers = self.get("/v1/inbox")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(self.contacts(body), [("hello", None), ("hello", "dee@vendor.example"), ("sales", "bob@partnerco.example"),
                                               ("hello", "cy@studio.example"), ("sales", "ada@acme-robotics.example")])
        first = body["items"][0]
        self.assertEqual((first["company"], first["mailbox_name"], first["customer"]), ("NORTHWIND", "NORTHWIND hello", True))
        bob = body["items"][2]
        self.assertEqual((bob["company"], bob["their_company"], bob["split"], bob["stage"]),
                         ("Bromigos", "Partner Co", "waiting_on_them", "contacted"))
        self.assertEqual(body["counts"], {"total": 5, "needs_you": 3, "waiting_on_them": 2, "high": 0, "due": 0})
        self.assertIsNone(body["next"])

    def test_counts_per_company_and_mailbox(self):
        _, body, _ = self.get("/v1/inbox?company=NORTHWIND")
        self.assertEqual(body["companies"], [
            {"name": "Bromigos", "total": 2, "needs_you": 1, "waiting_on_them": 1, "high": 0, "due": 0},
            {"name": "NORTHWIND", "total": 3, "needs_you": 2, "waiting_on_them": 1, "high": 0, "due": 0}])
        self.assertEqual([(m["mailbox"], m["name"], m["company"], m["total"]) for m in body["mailboxes"]],
                         [("sales", "Bromigos sales", "Bromigos", 2), ("alerts", "Ghosts' alerts", "Bromigos", 0),
                          ("hello", "NORTHWIND hello", "NORTHWIND", 3)])
        self.assertEqual(body["counts"]["total"], 3)

    def test_filters_by_company(self):
        _, body, _ = self.get("/v1/inbox?company=Bromigos")
        self.assertEqual(self.contacts(body), [("sales", "bob@partnerco.example"), ("sales", "ada@acme-robotics.example")])
        _, body, _ = self.get("/v1/inbox?company=NORTHWIND")
        self.assertEqual({i["company"] for i in body["items"]}, {"NORTHWIND"})
        self.assertEqual(len(body["items"]), 3)

    def test_filters_by_mailbox_and_split(self):
        _, body, _ = self.get("/v1/inbox?mailbox=hello&split=needs_you")
        self.assertEqual(self.contacts(body), [("hello", None), ("hello", "cy@studio.example")])
        _, body, _ = self.get("/v1/inbox?split=waiting_on_them")
        self.assertEqual(self.contacts(body), [("hello", "dee@vendor.example"), ("sales", "bob@partnerco.example")])
        _, body, _ = self.get("/v1/inbox?mailbox=alerts")
        self.assertEqual(body["items"], [])
        self.assertEqual(body["counts"]["total"], 0)

    def test_pages_with_a_cursor(self):
        seen, path = [], "/v1/inbox?limit=2"
        for _ in range(5):
            status, body, _ = self.get(path)
            self.assertEqual(status, 200)
            self.assertLessEqual(len(body["items"]), 2)
            seen += self.contacts(body)
            if body["next"] is None:
                break
            path = f"/v1/inbox?limit=2&cursor={body['next']}"
        _, whole, _ = self.get("/v1/inbox")
        self.assertEqual(seen, self.contacts(whole))

    # -- the other routes

    def test_mailboxes_route(self):
        status, body, _ = self.get("/v1/inbox/mailboxes")
        self.assertEqual(status, 200)
        self.assertEqual([c["name"] for c in body["companies"]], ["Bromigos", "NORTHWIND"])
        self.assertEqual([m["mailbox"] for m in body["mailboxes"]], ["sales", "alerts", "hello"])

    def test_one_thread_with_its_timeline(self):
        status, body, _ = self.get("/v1/inbox/threads/sales/aa00000000000001")
        self.assertEqual(status, 200)
        self.assertEqual((body["company"], body["contact"], body["split"]), ("Bromigos", "ada@acme-robotics.example", "needs_you"))
        self.assertEqual([e["event"] for e in body["timeline"] if e["event"] == "message"], ["message"])
        self.assertEqual(body["timeline"][0]["direction"], "in")

    def test_a_thread_of_another_mailbox_is_not_found(self):
        # Thread aa..01 is the sales mailbox's; asked under NORTHWIND's it is not there.
        status, body, _ = self.get("/v1/inbox/threads/hello/aa00000000000001")
        self.assertEqual(status, 404)
        for path in ("/v1/inbox/threads/nobody/aa00000000000001", "/v1/inbox/threads/sales/not-a-thread",
                     "/v1/inbox/threads/sales", "/v1/inbox/elsewhere", "/v2/inbox"):
            self.assertEqual(self.get(path)[0], 404, path)

    # -- refusals

    def test_refuses_unknown_parameter(self):
        status, body, _ = self.get("/v1/inbox?companies=Bromigos")
        self.assertEqual(status, 400)
        self.assertIn("unknown parameter: companies", body["error"])
        self.assertEqual(self.get("/v1/inbox/mailboxes?company=Bromigos")[0], 400)

    def test_refuses_bad_values(self):
        for query in ("company=Acme", "mailbox=support", "split=fyi", "company=NORTHWIND&mailbox=sales", "limit=0", "limit=201",
                      "limit=ten", "limit=-1", "cursor=nonsense", "cursor=", "company=Bromigos&company=NORTHWIND"):
            status, body, _ = self.get("/v1/inbox?" + query)
            self.assertEqual(status, 400, query)
            self.assertTrue(body["error"], query)

    def test_refuses_malformed_cursors(self):
        import base64

        def cursor(text):
            return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")
        _, body, _ = self.get("/v1/inbox?limit=1")
        good = body["next"]
        self.assertEqual(self.get(f"/v1/inbox?limit=1&cursor={good}")[0], 200)
        for bad in (good + "!", "!" + good, good[:4] + "*" + good[4:],     # characters base64 would silently drop
                    cursor('[NaN,"sales","aa00000000000001"]'), cursor('[Infinity,"sales","aa00000000000001"]'),
                    cursor('[1e400,"sales","aa00000000000001"]'), cursor("[" + "9" * 400 + ',"sales","aa00000000000001"]'),
                    cursor('[true,"sales","aa00000000000001"]')):
            status, response, _ = self.get("/v1/inbox?cursor=" + bad)
            self.assertEqual(status, 400, bad)
            self.assertIn("cursor", response["error"], bad)

    def test_refuses_other_verbs(self):
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "PROPFIND"):
            status, _, headers = self.get("/v1/inbox", method=method)
            self.assertEqual(status, 405, method)
            self.assertEqual(headers["Allow"], "GET")


@unittest.skipUnless(HAVE_PACKAGES, "engine copies omit business packages")
class InboxConfig(unittest.TestCase):
    def test_refuses_a_mailbox_named_twice_or_an_unknown_key(self):
        with tempfile.TemporaryDirectory() as folder:
            database = os.path.join(folder, "c.db")
            box = {"mailbox": "sales", "company": "Bromigos", "name": "Sales", "database": database}
            with self.assertRaises(Invalid):
                open_inbox({"mailboxes": [box, dict(box, company="NORTHWIND")]})
            with self.assertRaises(Invalid):
                open_inbox({"mailboxes": [dict(box, colour="green")]})
            with self.assertRaises(Invalid):
                open_inbox({"mailboxes": [dict(box, mailbox="Sales Box")]})
            with self.assertRaises(Invalid):
                open_inbox({"mailboxes": []})
            with self.assertRaises(Invalid):
                Inbox([{"mailbox": "sales", "company": "Bromigos", "name": "Sales", "store": object()}])


if __name__ == "__main__":
    unittest.main()
