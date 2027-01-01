"""The mail keeper's record in the store, and the founders' Undo
(mail_ledger.py; docs/mail.md, "In the store"): each reversible act the
desk does becomes `mail.acted` in `mail:<account>`, a pass's report its
counts and the acts a dry run would have done, and an Undo the store kept is
run on the desk and answered. The store and Gmail are stand-ins.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import mail_desk as md  # noqa: E402
import mail_ledger as ml  # noqa: E402
import test_broker  # noqa: E402
from test_broker import LEAD_TOKEN, LeadCase  # noqa: E402
from test_mail_acts import THREAD, ActGmail  # noqa: E402
from test_mail_desk import CONFIG, mailbox, make  # noqa: E402

TOKEN = "w" * 40


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class FakeStore:
    """The session store's writers' port: appends, Undo requests, and their answers."""

    def __init__(self):
        self.events, self.calls, self.pending, self.done = [], [], [], {}

    def __call__(self, url, headers, body, timeout, method="POST"):
        self.calls.append((method, url, headers.get("Session-Tenant")))
        if url.endswith("/v1/append"):
            events = json.loads(body)["events"]
            self.events += events
            return 200, json.dumps({"receipts": [{"status": "appended"} for _ in events]}).encode()
        if url.endswith("/v1/mail/undo") and method == "GET":
            return 200, json.dumps({"undo": self.pending}).encode()
        if "/v1/mail/undo/" in url and url.endswith("/done"):
            self.done[url.split("/")[-2]] = json.loads(body)
            return 200, b'{"status": "done"}'
        if url.endswith("/v1/mail/sends") and method == "GET":
            return 200, json.dumps({"sends": getattr(self, "sends", [])}).encode()
        if "/v1/mail/sends/" in url and url.endswith("/done"):
            self.done[url.split("/")[-2]] = json.loads(body)
            return 200, b'{"status": "done"}'
        return 404, b"{}"


class Relay:
    def __init__(self, store, token_file):
        self.url, self.token_file, self.send = "http://store.test:8091/v1/append", token_file, store

    def token(self):
        return TOKEN


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = ActGmail()
        self.desk = make(self.tmp.name, self.fake)
        self.desk.read("example", "mail_thread", {"thread_id": THREAD})
        self.store = FakeStore()
        self.ledger = ml.MailLedger(Relay(self.store, ""), self.desk)

    def test_an_act_is_recorded_with_its_reverse_and_why(self):
        answer = self.desk.act("example", "archive", {"thread_id": THREAD, "key": "led/0001"})
        self.assertEqual(self.ledger.acted("example", answer, "archive", "a receipt, nothing to answer"), "appended")
        (event,) = self.store.events
        self.assertEqual((event["type"], event["session"]["anchor"], event["source"]["key"]),
                         ("mail.acted", f"mail:{answer['account']}", f"mail/{answer['account']}/acted/{answer['act_id']}"))
        self.assertEqual({k: event["payload"][k] for k in ("op", "thread", "reverse", "why", "by", "dry_run")},
                         {"op": "archive", "thread": THREAD, "reverse": "unarchive", "why": "a receipt, nothing to answer", "by": "keeper", "dry_run": False})

    def test_a_pass_report_with_what_a_dry_run_would_do(self):
        account = self.desk.mailboxes("example")[0]
        status, answer = self.ledger.report("example", {"account": account, "pass": "20261203T040000Z", "dry_run": True,
                                                         "counts": {"seen": 4, "acted": 0, "would": 1, "needs_you": 1},
                                                         "would": [{"op": "archive", "thread_id": THREAD, "why": "a newsletter"}]})
        self.assertEqual((status, answer["events"]), (200, 2), answer)
        triaged, would = self.store.events
        self.assertEqual((triaged["type"], triaged["payload"]["needs_you"]), ("mail.triaged", 1))
        self.assertEqual((would["payload"]["dry_run"], would["payload"]["op"]), (True, "archive"))
        bad = {"account": account, "pass": "20261203T040000Z", "dry_run": True, "counts": {"seen": 1, "acted": 0, "would": 1, "needs_you": 0}}
        self.assertEqual(self.ledger.report("example", dict(bad, would=[{"op": "archive", "thread_id": "a000000000000008"}]))[0], 422, "not handed")
        self.assertEqual(self.ledger.report("example", dict(bad, would=[{"op": "draft_send", "thread_id": THREAD}]))[0], 422, "not an undoable act")
        self.assertEqual(self.ledger.report("example", dict(bad, would=[{"op": "archive", "thread_id": THREAD, "why": "mail bob@x.example"}]))[0], 422,
                         "never an address in the reason")
        self.assertEqual(self.ledger.report("example", dict(bad, account="nobody"))[0], 422)

    def test_an_undo_the_store_kept_is_run_and_answered(self):
        answer = self.desk.act("example", "archive", {"thread_id": THREAD, "key": "led/0002"})
        self.store.pending = [{"undo_id": "mud_" + "1" * 24, "act_id": answer["act_id"], "account": answer["account"]},
                              {"undo_id": "mud_" + "2" * 24, "act_id": "a" + "0" * 16, "account": answer["account"]}]
        self.assertEqual(self.ledger.undo_once(["example"]), {"example": ["done", "refused"]})
        self.assertEqual(self.fake.modified[-1], (THREAD, {"addLabelIds": ["INBOX"], "removeLabelIds": []}), "the reverse ran on Gmail")
        self.assertEqual(self.store.done["mud_" + "1" * 24], {"result": "done", "why": "undone: archive"})
        self.assertEqual(self.store.done["mud_" + "2" * 24]["result"], "refused")
        (record,) = [e for e in self.store.events if e["payload"].get("by") == "undo"]
        self.assertEqual((record["payload"]["op"], record["payload"]["undoes"]), ("unarchive", answer["act_id"]))
        self.assertIn(("GET", "http://store.test:8091/v1/mail/undo", "example"), self.store.calls)

    def test_an_ask_is_recorded_and_the_founders_tap_sends_it(self):
        from test_mail_switches import SwitchGmail
        self.fake = SwitchGmail()
        self.fake.threads[THREAD] = [THREAD]
        self.desk = make(self.tmp.name, self.fake)
        self.ledger = ml.MailLedger(Relay(self.store, ""), self.desk)
        self.desk.switch_dir = os.path.join(self.tmp.name, "admin")
        os.makedirs(os.path.join(self.desk.switch_dir, "example@mail-send"))
        with open(os.path.join(self.desk.switch_dir, "example@mail-send", "mail_send"), "w") as handle:
            handle.write('{"mode": "ask"}')
        self.desk.read("example", "mail_thread", {"thread_id": THREAD})
        made = self.desk.act("example", "draft_create", {"thread_id": THREAD, "text": "Thanks Bob, that works for us.", "key": "led/d001"})
        self.assertEqual(self.ledger.drafted("example", made), "appended")
        asked = self.desk.act("example", "send_request", {"draft_id": made["draft_id"], "key": "led/s001"})
        self.assertEqual(self.ledger.send_requested("example", asked), "appended")
        drafted, ask = self.store.events
        self.assertEqual((drafted["payload"]["op"], drafted["payload"]["thread"]), ("draft_create", THREAD))
        self.assertEqual((ask["type"], ask["source"]["key"], ask["payload"]["draft"], ask["payload"]["kind"]),
                         ("mail.asked", f"mail/default/asked/{asked['ask_id']}", made["draft_id"], "reply"))
        self.assertNotIn("@", json.dumps(self.store.events), "never an address")
        self.store.sends = [{"send_id": "msa_" + "0" * 24, "ask_id": asked["ask_id"], "account": "default", "choice": "send"}]
        self.assertEqual(self.ledger.sends_once("example"), ["done"])
        self.assertEqual(self.fake.sent, [made["draft_id"]])
        self.assertEqual(self.store.done["msa_" + "0" * 24], {"result": "done", "why": "sent"})
        sent = self.store.events[-1]
        self.assertEqual((sent["type"], sent["payload"]["by"], sent["source"]["key"]), ("mail.sent", "founder", f"mail/default/sent/{made['draft_id']}"))
        self.store.sends = [{"send_id": "msa_" + "1" * 24, "ask_id": asked["ask_id"], "account": "default", "choice": "send"}]
        self.assertEqual(self.ledger.sends_once("example"), ["refused"], "sent once: the ask is gone")
        self.assertEqual(len(self.fake.sent), 1)

    def test_why_is_plain_words(self):
        self.assertEqual(ml.check_why(""), "")
        for bad in ("x" * 161, "line\nbreak", "ask bob@example.com", 5):
            with self.assertRaises(ValueError, msg=bad):
                ml.check_why(bad)


class LeadPortRecords(LeadCase):
    def setUp(self):
        super().setUp()
        mailbox(self.dir.name)
        self.fake = ActGmail()
        sites = gd.parse_google_config(json.dumps(CONFIG), {"example", "empty"})
        self.port.mail = md.MailDesk(gd.GoogleDesk(sites, self.dir.name, send=self.fake, monotonic=lambda: 1000.0))
        self.store = FakeStore()
        self.port.ledger = ml.MailLedger(Relay(self.store, ""), self.port.mail)

    def call(self, path, payload):
        return self.port.handle("POST", path, {"authorization": f"Bearer {LEAD_TOKEN}"}, "192.0.2.60", json.dumps(payload).encode())

    def test_the_act_through_the_leads_port_lands_in_the_store(self):
        self.call("/v1/lead/mail/read", {"schema": 1, "op": "mail_thread", "args": {"thread_id": THREAD}})
        status, answer = self.call("/v1/lead/mail/act", {"schema": 1, "op": "star", "args": {"thread_id": THREAD, "key": "port/star/1", "why": "from a partner"}})
        self.assertEqual(status, 200, answer)
        self.assertEqual([e["payload"]["why"] for e in self.store.events], ["from a partner"])
        status, answer = self.call("/v1/lead/mail/act", {"schema": 1, "op": "star", "args": {"thread_id": THREAD, "key": "port/star/1", "why": "from a partner"}})
        self.assertEqual(len(self.store.events), 1, "the same key again: recorded once")
        status, refused = self.call("/v1/lead/mail/act", {"schema": 1, "op": "archive", "args": {"thread_id": THREAD, "key": "port/arch/1", "why": "x\ny"}})
        self.assertEqual(status, 422)
        status, said = self.call("/v1/lead/mail/report", {"schema": 1, "account": self.port.mail.mailboxes("example")[0], "pass": "20261203T050000Z",
                                                          "dry_run": False, "counts": {"seen": 3, "acted": 1, "would": 0, "needs_you": 0}, "would": []})
        self.assertEqual((status, said["events"]), (200, 1), said)


if __name__ == "__main__":
    unittest.main()
