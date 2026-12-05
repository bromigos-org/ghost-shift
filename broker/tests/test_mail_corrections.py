"""The founder's own corrections (mail_desk.py `_corrections`, mail_ledger.py
`corrected`; docs/mail.md, "Corrections"): the history poll sees a move in
Gmail that takes back a live act of the keeper's on that thread (back to the
inbox, a `Ghosts/` label removed, marked unread, unstarred), answers it once
in `mail_changes`, and the broker writes it to the store as
`mail.corrected`. The desk's own acts and undos are never a correction.
Gmail and the store are stand-ins.

    python3 -m unittest discover -s broker/tests -v
"""

import ast
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mail_desk as md  # noqa: E402
import mail_ledger as ml  # noqa: E402
import test_broker  # noqa: E402
from test_mail_acts import THREAD, ActGmail  # noqa: E402
from test_mail_desk import mailbox, make  # noqa: E402
from test_mail_ledger import FakeStore, Relay  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Corrections(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = ActGmail()
        self.desk = make(self.tmp.name, self.fake)
        self.desk.read("example", "mail_changes", {})          # the cursor starts here
        self.desk.read("example", "mail_thread", {"thread_id": THREAD})
        self.n = 0

    def act(self, op, **args):
        self.n += 1
        return self.desk.act("example", op, {"key": f"cor/{op}/{self.n:04d}", **args})

    def moved(self, added=(), removed=(), thread=THREAD):
        """The founder's own move in Gmail, as a history record."""
        self.fake.history_id += 3
        record = {"id": str(self.fake.history_id)}
        message = {"id": thread, "threadId": thread}
        if added:
            record["labelsAdded"] = [{"message": message, "labelIds": list(added)}]
        if removed:
            record["labelsRemoved"] = [{"message": message, "labelIds": list(removed)}]
        self.fake.history.append(record)
        return record["id"]

    def corrections(self):
        return self.desk.read("example", "mail_changes", {})["mailboxes"][0].get("corrections", [])

    def test_back_to_the_inbox_takes_back_an_archive_once(self):
        done = self.act("archive", thread_id=THREAD)
        self.moved(removed=("INBOX",))                          # the desk's own archive, in the history: not a correction
        self.assertEqual(self.corrections(), [])
        record = self.moved(added=("INBOX",))
        self.assertEqual(self.corrections(), [{"thread_id": THREAD, "did": "unarchived", "history": record, "act_id": done["act_id"]}])
        self.moved(added=("INBOX",))
        self.assertEqual(self.corrections(), [], "an act is corrected once")
        self.assertTrue(self.desk.acts("example")[0]["corrected"])

    def test_each_kind_of_correction(self):
        self.act("label_create", label="Ghosts/FYI")
        label_id = next(l["id"] for l in self.fake.labels if l["name"] == "Ghosts/FYI")
        self.act("label_add", thread_id=THREAD, label="Ghosts/FYI")
        self.act("mark_read", thread_id=THREAD)
        self.act("star", thread_id=THREAD)
        self.moved(removed=(label_id,))
        self.moved(added=("UNREAD",))
        self.moved(removed=("STARRED",))
        self.assertEqual(sorted(c["did"] for c in self.corrections()), ["label_removed", "marked_unread", "unstarred"])

    def test_an_undone_act_and_another_thread_are_no_correction(self):
        done = self.act("archive", thread_id=THREAD)
        self.act("undo", act_id=done["act_id"])                 # the desk's own undo puts it back in the inbox
        self.moved(added=("INBOX",))
        self.moved(added=("INBOX",), thread="b000000000000002")
        self.assertEqual(self.corrections(), [])

    def test_a_label_the_keeper_never_added_is_no_correction(self):
        self.act("archive", thread_id=THREAD)
        self.moved(removed=("Label_7",), added=("STARRED",))
        self.assertEqual(self.corrections(), [])

    def test_a_corrected_act_survives_a_restart(self):
        done = self.act("archive", thread_id=THREAD)
        self.moved(added=("INBOX",))
        self.assertEqual(len(self.corrections()), 1)
        again = make(self.tmp.name, self.fake)
        again.restore(self.desk.snapshot(0), 0)
        self.assertTrue(next(a for a in again.acts("example") if a["act_id"] == done["act_id"])["corrected"])

    def test_the_history_asks_for_label_changes_too(self):
        self.desk.read("example", "mail_changes", {})
        (asked,) = [c[1] for c in self.fake.calls if "/history?" in c[1]][-1:]
        for kind in ("messageAdded", "labelAdded", "labelRemoved"):
            self.assertIn(f"historyTypes={kind}", asked)

    def test_the_store_hears_each_correction_by_its_history_and_thread(self):
        store = FakeStore()
        ledger = ml.MailLedger(Relay(store, ""), self.desk)
        self.act("archive", thread_id=THREAD)
        record = self.moved(added=("INBOX",))
        answer = self.desk.read("example", "mail_changes", {})
        self.assertEqual(ledger.corrected("example", answer), "appended")
        (event,) = store.events
        self.assertEqual(event["type"], "mail.corrected")
        self.assertEqual(event["source"]["key"], f"mail/default/corrected/{record}/{THREAD}")
        self.assertEqual(event["payload"], {"account": "default", "thread": THREAD, "did": "unarchived"})
        self.assertEqual(event["session"]["anchor"], "mail:default")
        self.assertEqual(ledger.corrected("example", {"mailboxes": [{"account": "default", "corrections": [{"thread_id": "x", "did": "unarchived",
                                                                                                           "history": "1"}]}]}), "nothing")

    def test_the_words_are_the_stores(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sessions", "mailstore.py")
        with open(path, encoding="utf-8") as handle:
            line = next(l for l in handle if l.startswith("CORRECTIONS = "))
        self.assertTrue({did for _label, _added, did in md.CORRECTS.values()} <= set(ast.literal_eval(line.split("=", 1)[1].strip())))


if __name__ == "__main__":
    unittest.main()
