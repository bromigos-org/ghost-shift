"""Reversible acts and Undo (mail slice 6; mail_desk.py `act`; docs/mail.md,
"Acts and Undo"): a `Ghosts/` label made, added or removed, a thread
archived, marked read or starred, and each back again; each keyed, capped,
refused on a thread not handed to the keeper in the last 24 hours, and kept
with its reverse, which `undo` runs once. Gmail is a stand-in; nothing here
reaches Google.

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
import test_broker  # noqa: E402
from test_broker import LEAD_TOKEN, LeadCase  # noqa: E402
from test_mail_desk import CONFIG, mailbox, make  # noqa: E402
from test_mail_drafts import DraftGmail  # noqa: E402

THREAD = "a000000000000001"


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class ActGmail(DraftGmail):
    """DraftGmail that also takes thread label changes and label writes."""

    def __init__(self):
        super().__init__()
        self.modified, self.made = [], []

    def __call__(self, method, url, headers, body, timeout):
        path = url[len(gd.GMAIL) + 1:] if url.startswith(gd.GMAIL) else ""
        if method == "POST" and path.startswith("threads/") and path.endswith("/modify"):
            self.calls.append((method, url, dict(headers), body))
            self.modified.append((path.split("/")[1], json.loads(body)))
            return self.ok({"id": path.split("/")[1]})
        if method == "POST" and path == "labels":
            self.calls.append((method, url, dict(headers), body))
            name = json.loads(body)["name"]
            label = {"id": f"Label_{900 + len(self.made)}", "name": name, "type": "user"}
            self.labels.append(label)
            self.made.append(label["id"])
            return self.ok(label)
        if method == "DELETE" and path.startswith("labels/"):
            self.calls.append((method, url, dict(headers), body))
            label_id = path.split("/")[1]
            self.labels[:] = [l for l in self.labels if l["id"] != label_id]
            return 204, {}, b""
        return super().__call__(method, url, headers, body, timeout)


class Acts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = ActGmail()
        self.desk = make(self.tmp.name, self.fake)
        self.desk.read("example", "mail_thread", {"thread_id": THREAD})
        self.n = 0

    def act(self, op, **args):
        self.n += 1
        return self.desk.act("example", op, {"key": f"act/{op}/{self.n:04d}", **args})

    def refused(self, why, op, **args):
        with self.assertRaises(gd.Refusal) as caught:
            self.act(op, **args)
        self.assertIn(why, caught.exception.why)

    def test_each_act_is_gmails_own_label_change_and_undo_puts_it_back(self):
        for op, add, remove in (("archive", [], ["INBOX"]), ("mark_read", [], ["UNREAD"]), ("star", ["STARRED"], []),
                                ("unarchive", ["INBOX"], []), ("mark_unread", ["UNREAD"], []), ("unstar", [], ["STARRED"])):
            self.fake.modified.clear()
            done = self.act(op, thread_id=THREAD)
            self.assertEqual(self.fake.modified, [(THREAD, {"addLabelIds": add, "removeLabelIds": remove})], op)
            self.assertEqual(done["reverse"], md.REVERSE[op])
            undone = self.act("undo", act_id=done["act_id"])
            self.assertEqual((undone["undone"], self.fake.modified[-1]), (op, (THREAD, {"addLabelIds": remove, "removeLabelIds": add})), op)
            self.refused("undone already", "undo", act_id=done["act_id"])

    def test_ghosts_labels_only(self):
        made = self.act("label_create", label="Ghosts/Receipts")
        self.assertEqual(made["label_id"], "Label_900")
        added = self.act("label_add", thread_id=THREAD, label="Ghosts/Receipts")
        self.assertEqual(self.fake.modified[-1], (THREAD, {"addLabelIds": ["Label_900"], "removeLabelIds": []}))
        self.act("undo", act_id=added["act_id"])
        self.assertEqual(self.fake.modified[-1], (THREAD, {"addLabelIds": [], "removeLabelIds": ["Label_900"]}))
        self.refused("a label under Ghosts/", "label_create", label="Receipts")
        self.refused("a label under Ghosts/", "label_add", thread_id=THREAD, label="INBOX")
        self.refused("there is one by that name already", "label_create", label="Ghosts/Receipts")
        self.refused("no such label", "label_add", thread_id=THREAD, label="Ghosts/Nothing")
        self.act("undo", act_id=made["act_id"])
        self.assertNotIn("Label_900", [l["id"] for l in self.fake.labels], "the undo of a label made deletes it")

    def test_bounded(self):
        self.refused("not handed to the keeper", "archive", thread_id="a000000000000008")
        self.refused("not an id", "archive", thread_id="../../settings")
        self.refused("not an argument", "archive", thread_id=THREAD, label="Ghosts/X")
        self.refused("not an act of this desk", "undo", act_id="a" + "0" * 16)
        first = self.desk.act("example", "archive", {"thread_id": THREAD, "key": "act/same/0001"})
        again = self.desk.act("example", "archive", {"thread_id": THREAD, "key": "act/same/0001"})
        self.assertEqual((again["act_id"], again.get("again")), (first["act_id"], True), "a key answers once")
        with self.assertRaises(gd.Refusal):
            self.desk.act("example", "star", {"thread_id": THREAD, "key": "act/same/0001"})
        self.desk._acted_at["example"] = [self.desk.monotonic()] * md.MAX_ACTS_AN_HOUR
        self.refused(f"at most {md.MAX_ACTS_AN_HOUR} acts an hour", "star", thread_id=THREAD)

    def test_the_ledger_outlives_a_restart_and_holds_no_words(self):
        done = self.act("archive", thread_id=THREAD)
        made = self.act("label_create", label="Ghosts/Later")
        kept = json.loads(json.dumps(self.desk.snapshot(0)))
        self.assertEqual(kept["acts"]["example"][done["act_id"]]["op"], "archive")
        self.assertEqual(kept["labels"], {"example": ["Label_900"]})
        for words in ("bob@partner.example", "Quarterly", "figures"):
            self.assertNotIn(words, json.dumps(kept))
        fresh = make(self.tmp.name, self.fake)
        fresh.restore(kept, 0)
        self.assertEqual(fresh.act("example", "undo", {"act_id": done["act_id"], "key": "undo/after/0001"})["undone"], "archive")
        fresh.act("example", "undo", {"act_id": made["act_id"], "key": "undo/after/0002"})
        self.assertEqual([a["op"] for a in fresh.acts("example")], ["label_create", "archive"], "newest first")

    def test_never_a_send_a_delete_of_mail_or_a_setting(self):
        for method, path in (("POST", "messages/send"), ("DELETE", "messages/a000000000000001"), ("DELETE", "threads/a000000000000001"),
                             ("POST", "settings/forwardingAddresses"), ("PUT", "labels/Label_1"), ("POST", "messages/a000000000000001/modify")):
            with self.assertRaises(gd.GoogleError, msg=path):
                self.desk._write("example", method, path, {})
        self.desk._made_labels.clear()
        with self.assertRaises(gd.Refusal):
            self.desk._apply("example", "label_delete", None, "Label_1")


class LeadPort(LeadCase):
    def setUp(self):
        super().setUp()
        mailbox(self.dir.name)
        self.fake = ActGmail()
        sites = gd.parse_google_config(json.dumps(CONFIG), {"example", "empty"})
        self.port.mail = md.MailDesk(gd.GoogleDesk(sites, self.dir.name, send=self.fake, monotonic=lambda: 1000.0))

    def call(self, payload):
        return self.port.handle("POST", "/v1/lead/mail/act", {"authorization": f"Bearer {LEAD_TOKEN}"}, "192.0.2.60", json.dumps(payload).encode())

    def test_an_act_and_its_undo_through_the_leads_port(self):
        self.port.handle("POST", "/v1/lead/mail/read", {"authorization": f"Bearer {LEAD_TOKEN}"}, "192.0.2.60",
                         json.dumps({"schema": 1, "op": "mail_thread", "args": {"thread_id": THREAD}}).encode())
        status, answer = self.call({"schema": 1, "op": "archive", "args": {"thread_id": THREAD, "key": "port/archive/1"}})
        self.assertEqual((status, answer["reverse"]), (200, "unarchive"), answer)
        status, undone = self.call({"schema": 1, "op": "undo", "args": {"act_id": answer["act_id"], "key": "port/undo/1"}})
        self.assertEqual((status, undone["undone"]), (200, "archive"))
        status, refused = self.call({"schema": 1, "op": "trash", "args": {"thread_id": THREAD, "key": "port/trash/1"}})
        self.assertEqual((status, refused["why"]), (422, "trash: the founders' delete switch is off"), "no trash while the switch is off")


if __name__ == "__main__":
    unittest.main()
