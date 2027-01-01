"""The mail keeper's guards (docs/mail.md): sign-in material is taken out of
mail before any reader has it (mail_desk.py `withhold_sign_in`, "Sign-in
material"): one-time codes, password-reset links and sign-in links never
reach the mail keeper, the lab's model or a ghost; and the founders' stop
halts the keeper's acts at once ("The stop"). Gmail is a stand-in; nothing
here reaches Google.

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
from test_broker import LEAD_TOKEN, LeadCase  # noqa: E402
from test_mail_acts import THREAD, ActGmail  # noqa: E402
from test_mail_desk import CONFIG, FakeGmail, mailbox, make, message, setUpModule  # noqa: E402,F401

CODE, RESET = "482913", "https://accounts.example.net/reset?token=Zq81kLm0pQ"


class Words(unittest.TestCase):
    def test_codes_near_sign_in_words_are_withheld(self):
        cases = (
            (f"Your verification code is {CODE}.", "Your verification code is [code withheld]."),
            (f"Your sign-in code:\n\n{CODE}\n\nIt expires in 10 minutes.", "Your sign-in code:\n\n[code withheld]\n\nIt expires in 10 minutes."),
            ("Use 482 913 to log in.", "Use [code withheld] to log in."),
            ("Your one-time passcode: K7Q2ZP", "Your one-time passcode: [code withheld]"),
            ("Enter 123-456 to verify your account", "Enter [code withheld] to verify your account"),
        )
        for text, withheld in cases:
            self.assertEqual(md.withhold_sign_in(text), (withheld, True), text)

    def test_ordinary_numbers_stay(self):
        for text in ("Lunch on Thursday at 12:30?", "Invoice 20261201 is attached, total $1,250.00.",
                     "The meeting moved to room 4012.", "Call me on 415 555 0100 tomorrow.", "Version 2.4.1 shipped."):
            self.assertEqual(md.withhold_sign_in(text), (text, False), text)

    def test_sign_in_links_are_withheld_and_others_stay(self):
        text = f"Reset it here: {RESET}\nOur deck: https://docs.example.net/deck/q4 and the site https://example.net/"
        out, withheld = md.withhold_sign_in(text)
        self.assertTrue(withheld)
        self.assertNotIn("Zq81kLm0pQ", out)
        self.assertIn("Reset it here: [link withheld]", out)
        self.assertIn("https://docs.example.net/deck/q4", out, "a link that signs nothing in stays")
        for link in ("https://app.example.net/login?next=/x", "https://x.example.net/magic/abc123", "https://x.example.net/verify-email/abc",
                     "https://x.example.net/auth/callback?code=abc", "https://x.example.net/invite/accept/9f8e"):
            self.assertEqual(md.withhold_sign_in(f"Go: {link}")[0], "Go: [link withheld]", link)

    def test_every_link_in_a_mail_about_signing_in(self):
        out, withheld = md.withhold_sign_in("Click https://example.net/x/AbCdEf123 to continue.", "Your magic link")
        self.assertEqual((out, withheld), ("Click [link withheld] to continue.", True))


class Desk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = FakeGmail()
        self.desk = make(self.tmp.name, self.fake)

    def test_a_message_is_answered_without_its_code_or_link(self):
        self.fake.messages["a000000000000006"] = message(
            "a000000000000006", "a000000000000006", "Service <no-reply@service.example>", f"{CODE} is your verification code",
            plain=f"Hi Nick,\nYour verification code is {CODE}.\nOr reset your password: {RESET}\nThanks")
        found = self.desk.read("example", "mail_message", {"message_id": "a000000000000006"})["message"]
        self.assertTrue(found["sign_in_withheld"])
        for secret in (CODE, "Zq81kLm0pQ"):
            self.assertNotIn(secret, found["text"])
            self.assertNotIn(secret, found["subject"])
        self.assertEqual(found["subject"], "[code withheld] is your verification code")
        self.assertEqual(found["flags"], [], "withheld sign-in material is not a reason for the founder's check")

    def test_an_ordinary_message_says_nothing_was_withheld(self):
        found = self.desk.read("example", "mail_message", {"message_id": "a000000000000001"})["message"]
        self.assertFalse(found["sign_in_withheld"])

    def test_a_thread_read_withholds_too(self):
        self.fake.messages["a000000000000005"] = message("a000000000000005", "a000000000000001", "Nick <nick@example.com>", "Re: hi",
                                                         plain=f"The login code was {CODE}", labels=("SENT",))
        answer = self.desk.read("example", "mail_thread", {"thread_id": "a000000000000001"})
        self.assertTrue(all(CODE not in m.get("text", "") for m in answer["messages"]))
        self.assertTrue(answer["messages"][1]["sign_in_withheld"])


class Stop(LeadCase):
    """A founder's stop (from the phone, Connections or the desktop) refuses
    every mail act on the lead's port at once; lifted, the keeper goes on."""

    class Stops:
        def __init__(self):
            self.on = False

        def stopped(self, business):
            return self.on

    def setUp(self):
        super().setUp()
        mailbox(self.dir.name)
        self.fake = ActGmail()
        sites = gd.parse_google_config(json.dumps(CONFIG), {"example", "empty"})
        self.port.mail = md.MailDesk(gd.GoogleDesk(sites, self.dir.name, send=self.fake, monotonic=lambda: 1000.0))
        self.port.acts = self.Stops()

    def call(self, path, payload):
        return self.port.handle("POST", path, {"authorization": f"Bearer {LEAD_TOKEN}"}, "192.0.2.60", json.dumps(payload).encode())

    def test_a_stop_halts_every_mail_act_at_once(self):
        self.call("/v1/lead/mail/read", {"schema": 1, "op": "mail_thread", "args": {"thread_id": THREAD}})
        self.port.acts.on = True
        writes = len([c for c in self.fake.calls if c[0] != "GET"])
        for op, args in (("archive", {"thread_id": THREAD, "key": "stop/archive/1"}), ("label_add", {"thread_id": THREAD, "label": "Ghosts/FYI", "key": "stop/label/1"}),
                         ("draft_create", {"thread_id": THREAD, "text": "Thanks!", "key": "stop/draft/1"})):
            status, answer = self.call("/v1/lead/mail/act", {"schema": 1, "op": op, "args": args})
            self.assertEqual((status, answer["error"]), (409, "stopped"), op)
        self.assertEqual(len([c for c in self.fake.calls if c[0] != "GET"]), writes, "nothing reached Gmail while stopped")
        self.port.acts.on = False
        status, answer = self.call("/v1/lead/mail/act", {"schema": 1, "op": "archive", "args": {"thread_id": THREAD, "key": "stop/archive/2"}})
        self.assertEqual((status, answer["reverse"]), (200, "unarchive"), answer)


if __name__ == "__main__":
    unittest.main()
