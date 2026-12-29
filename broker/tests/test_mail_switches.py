"""The founders' switches (mail_desk.py; docs/mail.md, "Send and delete" and
"Sending"). `delete` (business-wide, off until a founder turns it on) lets
the desk use Gmail's own 30-day trash, undoable. Sending is per mailbox,
`drafts` until the founder's own command sets it: `drafts` refuses every
send; `ask` makes an ask the founder taps Send on (through the store and the
broker, never the keeper's port); `auto` sends by itself only under a rule
the founder listed, by code, within his daily budget. Customers' or flagged
mail is never sent to. Delete for ever stays impossible. Gmail is a
stand-in; nothing here reaches Google.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import mail_desk as md  # noqa: E402
from test_mail_acts import THREAD, ActGmail  # noqa: E402
from test_mail_desk import mailbox, make  # noqa: E402
from test_mail_drafts import DRAFT  # noqa: E402


FOLLOW_UP = "a000000000000009"      # our own message to cases@vendor.example, unanswered


class SwitchGmail(ActGmail):
    def __init__(self):
        super().__init__()
        self.trashed, self.sent = [], []
        self.sent_before = {}      # address -> the thread ids of our earlier mail to it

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
        if method == "GET" and path.split("?")[0].startswith("drafts/"):
            self.calls.append((method, url, dict(headers), body))
            draft_id = path.split("?")[0].split("/")[1]
            if draft_id not in self.drafts:
                return 404, {}, b"{}"
            mime = self.mime(draft_id)
            return self.ok({"id": draft_id, "message": {"id": "d000000000000001", "payload": {"headers": [
                {"name": name, "value": str(mime[name])} for name in ("To", "Cc") if mime[name]]}}})
        if method == "GET" and path.split("?")[0] == "messages":
            self.calls.append((method, url, dict(headers), body))
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["q"][0]
            address = q.split("to:", 1)[1]
            return self.ok({"messages": [{"id": "f00000000000000" + str(i), "threadId": t} for i, t in enumerate(self.sent_before.get(address, []))]})
        return super().__call__(method, url, headers, body, timeout)


class Switches(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = SwitchGmail()
        self.fake.threads[THREAD] = [THREAD]            # Bob's message, unanswered: a reply
        self.switches = os.path.join(self.tmp.name, "admin")
        self.desk = make(self.tmp.name, self.fake)
        self.desk.switch_dir = self.switches
        self.desk.read("example", "mail_thread", {"thread_id": THREAD})
        self.desk.read("example", "mail_thread", {"thread_id": FOLLOW_UP})
        self.n = 0

    def turn_on(self, name):
        folder = os.path.join(self.switches, f"example@mail-{name}")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"mail_{name}"), "w") as handle:
            handle.write("2026-12-03T05:00:00Z")

    def set_send(self, value, account="default"):
        folder = os.path.join(self.switches, "example@mail-send" + ("" if account == "default" else f"-{account}"))
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "mail_send"), "w") as handle:
            handle.write(value if isinstance(value, str) else json.dumps(value))

    def act(self, op, **args):
        self.n += 1
        return self.desk.act("example", op, {"key": f"sw/{op}/{self.n:04d}", **args})

    def draft(self, thread=THREAD):
        return self.act("draft_create", thread_id=thread, text=DRAFT if thread == THREAD else "Hello again, any news on our case?")

    def test_delete_starts_off_and_sending_starts_drafts(self):
        self.assertFalse(self.desk.switch("example", "delete"))
        self.assertEqual(self.desk.send_setting("example", "default")["mode"], "drafts")
        with self.assertRaises(gd.Refusal) as caught:
            self.act("trash", thread_id=THREAD)
        self.assertIn("switch is off", caught.exception.why)
        made = self.draft()
        with self.assertRaises(gd.Refusal) as caught:
            self.act("send_request", draft_id=made["draft_id"])
        self.assertIn("is drafts", caught.exception.why)
        self.assertEqual((self.fake.trashed, self.fake.sent), ([], []))

    def test_the_keeper_has_no_send_of_its_own(self):
        self.assertNotIn("draft_send", md.ACTS)
        with self.assertRaises(gd.Refusal):
            self.act("draft_send", draft_id="r-100")
        with self.assertRaises(gd.GoogleError):
            self.desk._write("example", "POST", "drafts/send", {"id": "r-999"})     # not this desk's draft
        self.assertEqual(self.fake.sent, [])

    def test_the_switch_file_is_read_strictly(self):
        for raw, mode in (("2026-12-03T05:00:00Z", "ask"), ("{}", "ask"), (json.dumps({"mode": "auto"}), "ask"),
                          (json.dumps({"mode": "auto", "auto": ["everything"]}), "ask"), (json.dumps({"mode": "auto", "auto": ["follow_ups"], "per_day": 0}), "ask"),
                          (json.dumps({"mode": "drafts"}), "ask"), (json.dumps({"mode": "auto", "auto": ["follow_ups"]}), "auto")):
            self.assertEqual(md.parse_send_setting(raw)["mode"], mode, raw)
        self.assertEqual(md.parse_send_setting(json.dumps({"mode": "auto", "auto": ["follow_ups"]}))["per_day"], md.DEFAULT_AUTO_PER_DAY)
        self.set_send({"mode": "ask"}, account="nick")
        self.assertEqual((self.desk.send_setting("example", "nick")["mode"], self.desk.send_setting("example", "default")["mode"]), ("ask", "drafts"),
                         "per mailbox")
        self.assertEqual(self.desk.send_setting("example", "../x")["mode"], "drafts")

    def test_ask_waits_for_the_founders_tap(self):
        self.set_send({"mode": "ask"})
        made = self.draft()
        asked = self.act("send_request", draft_id=made["draft_id"])
        self.assertEqual((asked["asked"], asked["kind"], asked["recipients"], self.fake.sent), (True, "reply", 1, []))
        self.assertEqual(self.act("send_request", draft_id=made["draft_id"])["ask_id"], asked["ask_id"], "one ask a draft")
        self.assertEqual([a["ask_id"] for a in self.desk.asks("example")], [asked["ask_id"]])
        with self.assertRaises(gd.Refusal):
            self.desk.answer_ask("example", "default", "k0000000000000000", "send")
        sent = self.desk.answer_ask("example", "default", asked["ask_id"], "send")
        self.assertEqual((sent["sent"], sent["by"], self.fake.sent), (True, "founder", [made["draft_id"]]))
        self.assertEqual(self.desk.asks("example"), [])
        with self.assertRaises(gd.Refusal):
            self.desk.answer_ask("example", "default", asked["ask_id"], "send")      # gone: sent once

    def test_not_now_keeps_the_draft_and_drafts_stops_a_tap(self):
        self.set_send({"mode": "ask"})
        one, two = self.draft(), self.draft()
        first = self.act("send_request", draft_id=one["draft_id"])
        second = self.act("send_request", draft_id=two["draft_id"])
        self.assertFalse(self.desk.answer_ask("example", "default", first["ask_id"], "not_now")["sent"])
        self.assertIn(one["draft_id"], self.fake.drafts, "the draft stays in Gmail")
        os.remove(os.path.join(self.switches, "example@mail-send", "mail_send"))
        with self.assertRaises(gd.Refusal) as caught:
            self.desk.answer_ask("example", "default", second["ask_id"], "send")
        self.assertIn("is drafts", caught.exception.why)
        self.assertEqual(self.fake.sent, [])

    def test_auto_sends_only_under_a_listed_rule(self):
        self.set_send({"mode": "auto", "auto": ["follow_ups"], "per_day": 1})
        reply = self.draft()
        asked = self.act("send_request", draft_id=reply["draft_id"])
        self.assertTrue(asked["asked"], "a reply is not a follow-up: asked")
        self.assertIn("no auto rule", asked["why"])
        follow = self.draft(FOLLOW_UP)
        sent = self.act("send_request", draft_id=follow["draft_id"])
        self.assertEqual((sent["sent"], sent["by"], sent["rule"], sent["kind"]), (True, "auto", "follow_ups", "follow_up"))
        again = self.draft(FOLLOW_UP)
        spent = self.act("send_request", draft_id=again["draft_id"])
        self.assertTrue(spent["asked"], "the founder's budget of one a day is spent: asked")
        self.assertEqual(self.fake.sent, [follow["draft_id"]])

    def test_auto_known_contacts_by_gmails_own_sent_mail(self):
        self.set_send({"mode": "auto", "auto": ["known_contacts"]})
        made = self.draft()
        self.assertTrue(self.act("send_request", draft_id=made["draft_id"])["asked"], "never written to before")
        self.fake.sent_before["bob@partner.example"] = [THREAD]
        again = self.draft()
        self.assertTrue(self.act("send_request", draft_id=again["draft_id"])["asked"], "only this thread: not known before")
        self.fake.sent_before["bob@partner.example"] = [THREAD, "a0000000000000ff"]
        third = self.draft()
        sent = self.act("send_request", draft_id=third["draft_id"])
        self.assertEqual((sent.get("sent"), sent.get("rule")), (True, "known_contacts"))

    def test_customers_and_flagged_mail_is_never_sent_to(self):
        self.set_send({"mode": "auto", "auto": ["follow_ups", "known_contacts"]})
        made = self.draft()
        self.fake.messages["a000000000000002"]["threadId"] = THREAD
        self.fake.threads[THREAD] = self.fake.threads[THREAD] + ["a000000000000002"]
        with self.assertRaises(gd.Refusal) as caught:
            self.act("send_request", draft_id=made["draft_id"])
        self.assertIn("customers", caught.exception.why)
        self.assertEqual(self.fake.sent, [])

    def test_delete_is_gmails_trash_and_undoable(self):
        self.turn_on("delete")
        done = self.act("trash", thread_id=THREAD)
        self.assertEqual((self.fake.trashed, done["reverse"]), ([(THREAD, "trash")], "untrash"))
        self.act("undo", act_id=done["act_id"])
        self.assertEqual(self.fake.trashed[-1], (THREAD, "untrash"))
        with self.assertRaises(gd.GoogleError):
            self.desk._write("example", "DELETE", f"threads/{THREAD}", {})

    def test_an_undo_of_a_trash_waits_for_the_switch(self):
        self.turn_on("delete")
        done = self.act("trash", thread_id=THREAD)
        os.remove(os.path.join(self.switches, "example@mail-delete", "mail_delete"))
        with self.assertRaises(gd.Refusal):
            self.act("undo", act_id=done["act_id"])

    def test_asks_outlive_a_restart_and_hold_no_address(self):
        self.set_send({"mode": "ask"})
        made = self.draft()
        asked = self.act("send_request", draft_id=made["draft_id"])
        kept = self.desk.snapshot(0)
        self.assertNotIn("@", json.dumps(kept))
        other = make(self.tmp.name, self.fake)
        other.restore(json.loads(json.dumps(kept)), 0)
        self.assertEqual([a["ask_id"] for a in other.asks("example")], [asked["ask_id"]])


if __name__ == "__main__":
    unittest.main()
