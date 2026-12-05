"""The founders' send and delete switches (mail slice 13; mail_desk.py;
docs/mail.md, "Send and delete"): both off until a founder turns one on
(a file the lab mounts from Vault). `delete` lets the desk use Gmail's own
30-day trash, undoable; `send` lets it send one of its own drafts, in its
own thread, at most 5 a day. Delete for ever stays impossible. Gmail is a
stand-in; nothing here reaches Google.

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
from test_mail_acts import THREAD, ActGmail  # noqa: E402
from test_mail_desk import mailbox, make  # noqa: E402
from test_mail_drafts import DRAFT  # noqa: E402


class SwitchGmail(ActGmail):
    def __init__(self):
        super().__init__()
        self.trashed, self.sent = [], []

    def __call__(self, method, url, headers, body, timeout):
        path = url[len(gd.GMAIL) + 1:] if url.startswith(gd.GMAIL) else ""
        if method == "POST" and path.startswith("threads/") and path.rsplit("/", 1)[1] in ("trash", "untrash"):
            self.calls.append((method, url, dict(headers), body))
            self.trashed.append((path.split("/")[1], path.rsplit("/", 1)[1]))
            return self.ok({"id": path.split("/")[1]})
        if method == "POST" and path == "drafts/send":
            self.calls.append((method, url, dict(headers), body))
            self.sent.append(json.loads(body)["id"])
            return self.ok({"id": "e000000000000001", "threadId": THREAD})
        return super().__call__(method, url, headers, body, timeout)


class Switches(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = SwitchGmail()
        self.switches = os.path.join(self.tmp.name, "admin")
        self.desk = make(self.tmp.name, self.fake)
        self.desk.switch_dir = self.switches
        self.desk.read("example", "mail_thread", {"thread_id": THREAD})
        self.n = 0

    def turn_on(self, name):
        folder = os.path.join(self.switches, f"example@mail-{name}")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"mail_{name}"), "w") as handle:
            handle.write("2026-12-03T05:00:00Z")

    def act(self, op, **args):
        self.n += 1
        return self.desk.act("example", op, {"key": f"sw/{op}/{self.n:04d}", **args})

    def test_both_start_off(self):
        self.assertFalse(self.desk.switch("example", "send") or self.desk.switch("example", "delete"))
        for op, args in (("trash", {"thread_id": THREAD}), ("draft_send", {"draft_id": "r-100"})):
            with self.assertRaises(gd.Refusal) as caught:
                self.act(op, **args)
            self.assertIn("switch is off", caught.exception.why)
        self.assertEqual((self.fake.trashed, self.fake.sent), ([], []))

    def test_delete_is_gmails_trash_and_undoable(self):
        self.turn_on("delete")
        done = self.act("trash", thread_id=THREAD)
        self.assertEqual((self.fake.trashed, done["reverse"]), ([(THREAD, "trash")], "untrash"))
        self.act("undo", act_id=done["act_id"])
        self.assertEqual(self.fake.trashed[-1], (THREAD, "untrash"))
        with self.assertRaises(gd.GoogleError):
            self.desk._write("example", "DELETE", f"threads/{THREAD}", {})

    def test_send_only_its_own_draft_at_most_five_a_day(self):
        self.turn_on("send")
        made = self.act("draft_create", thread_id=THREAD, text=DRAFT)
        sent = self.act("draft_send", draft_id=made["draft_id"])
        self.assertEqual((sent["sent"], self.fake.sent), (True, [made["draft_id"]]))
        with self.assertRaises(gd.Refusal):
            self.act("draft_send", draft_id=made["draft_id"])          # sent: not a draft any more
        with self.assertRaises(gd.Refusal):
            self.act("draft_send", draft_id="r-999")                   # not this desk's
        with self.assertRaises(gd.GoogleError):
            self.desk._write("example", "POST", "drafts/send", {"id": "r-999"})
        self.desk._sent_at["example"] = [self.desk.monotonic()] * md.MAX_SENDS_A_DAY
        again = self.act("draft_create", thread_id=THREAD, text=DRAFT)
        with self.assertRaises(gd.Refusal) as caught:
            self.act("draft_send", draft_id=again["draft_id"])
        self.assertIn("at most 5 a day", caught.exception.why)

    def test_an_undo_of_a_trash_waits_for_the_switch(self):
        self.turn_on("delete")
        done = self.act("trash", thread_id=THREAD)
        os.remove(os.path.join(self.switches, "example@mail-delete", "mail_delete"))
        with self.assertRaises(gd.Refusal):
            self.act("undo", act_id=done["act_id"])


if __name__ == "__main__":
    unittest.main()
