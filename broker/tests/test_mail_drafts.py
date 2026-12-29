"""Reply drafts (mail slice 7; mail_desk.py `act`; docs/mail.md, "Drafts"):
a draft in its own thread for the lead's mail keeper, its recipients,
subject and reply headers from the thread's headers, never the caller's;
refused for a link not in the thread, a long run of words from another
thread of the batch, more than 4,000 characters, customers' or flagged
mail, a thread the keeper was not handed; keyed and capped. No send
exists. Gmail is a stand-in; nothing here reaches Google.

    python3 -m unittest discover -s broker/tests -v
"""

import base64
import email
import email.policy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import google_desk as gd  # noqa: E402
import mail_desk as md  # noqa: E402
import test_broker  # noqa: E402
from test_broker import LEAD_TOKEN, LeadCase  # noqa: E402
from test_mail_desk import BODY, CONFIG, SUBJECT, FakeGmail, mailbox, make, message  # noqa: E402

DRAFT = "Thanks Bob, the figures look right. See https://partner.example/deck for the deck we spoke about."
OTHER = "the quarterly numbers for the northern region came in well above what we planned for in the spring"


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class DraftGmail(FakeGmail):
    """FakeGmail that also takes drafts (and keeps them) and deletes them."""

    def __init__(self):
        super().__init__()
        good = "mx.google.com; dmarc=pass header.from=partner.example"
        self.messages["a000000000000001"] = message("a000000000000001", "a000000000000001", "Bob <bob@partner.example>", SUBJECT,
                                                    plain=BODY + " The deck is at https://partner.example/deck today.", auth=[good])
        self.messages["a000000000000008"] = message("a000000000000008", "a000000000000008", "Eve <eve@other.example>", "Numbers",
                                                    plain="Hello, " + OTHER + ".", auth=["mx.google.com; dmarc=pass header.from=other.example"])
        self.messages["a000000000000009"] = message("a000000000000009", "a000000000000009", "Nick <nick@example.com>", "Enrolment case",
                                                    plain="Any news on our case?", labels=("SENT",))
        self.messages["a000000000000009"]["payload"]["headers"][1] = {"name": "To", "value": "Cases <cases@vendor.example>, ann@example.com"}
        notice = "We received your application. We will be in touch. If you have questions, write to programs@vendor.example."
        self.messages["a00000000000000a"] = message("a00000000000000a", "a00000000000000a", "Programs <no-reply@vendor.example>", "Application received",
                                                    plain=notice, auth=["mx.google.com; dmarc=pass header.from=vendor.example"])
        self.messages["a00000000000000b"] = message("a00000000000000b", "a00000000000000b", "Programs <no-reply@vendor.example>", "Application received",
                                                    plain=notice)
        self.threads.update({"a00000000000000a": ["a00000000000000a"], "a00000000000000b": ["a00000000000000b"]})
        self.threads.update({"a000000000000008": ["a000000000000008"], "a000000000000009": ["a000000000000009"],
                             "a000000000000003": ["a000000000000003"], "a000000000000002": ["a000000000000002"]})
        self.drafts, self.writes = {}, []

    def __call__(self, method, url, headers, body, timeout):
        if method != "GET" and url.startswith(gd.GMAIL + "/drafts"):
            self.calls.append((method, url, dict(headers), body))
            self.writes.append((method, url[len(gd.GMAIL):]))
            if method == "POST":
                draft_id = f"r-{len(self.drafts) + 100}"
                self.drafts[draft_id] = json.loads(body)
                return self.ok({"id": draft_id, "message": {"id": f"d00000000000000{len(self.drafts)}", "threadId": self.drafts[draft_id]["message"]["threadId"]}})
            draft_id = url.rsplit("/", 1)[1]
            return (204, {}, b"") if self.drafts.pop(draft_id, None) else (404, {}, b"{}")
        return super().__call__(method, url, headers, body, timeout)

    def mime(self, draft_id):
        raw = self.drafts[draft_id]["message"]["raw"]
        return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)


class Drafts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = DraftGmail()
        self.desk = make(self.tmp.name, self.fake)

    def hand(self, *threads):
        for thread in threads:
            self.desk.read("example", "mail_thread", {"thread_id": thread})

    def draft(self, thread="a000000000000001", text=DRAFT, key="draft/0001", **more):
        return self.desk.act("example", "draft_create", {"thread_id": thread, "text": text, "key": key, **more})

    def refused(self, why, **args):
        with self.assertRaises(gd.Refusal) as caught:
            self.draft(**args)
        self.assertIn(why, caught.exception.why)
        return caught.exception.why

    def test_a_reply_in_its_own_thread_with_headers_from_code(self):
        self.hand("a000000000000001")
        answer = self.draft()
        self.assertEqual((answer["draft_id"], answer["thread_id"], answer["recipients"]), ("r-100", "a000000000000001", 1))
        sent = self.fake.drafts["r-100"]
        self.assertEqual(sent["message"]["threadId"], "a000000000000001")
        mime = self.fake.mime("r-100")
        self.assertEqual((mime["To"], mime["Subject"], mime["In-Reply-To"]), ("bob@partner.example", "Re: " + SUBJECT, "<a000000000000005@mail.example>"),
                         "to the latest one outside the business, in reply to the thread's last message")
        self.assertIn("<a000000000000005@mail.example>", mime["References"])
        self.assertEqual(mime.get_content_type(), "text/plain", "plain text, no attachment")
        self.assertIn("figures look right", mime.get_content())
        self.assertEqual(self.fake.writes, [("POST", "/drafts")], "a draft; never a send")

    def test_a_follow_up_goes_to_whom_our_last_message_went(self):
        self.hand("a000000000000009")
        self.draft(thread="a000000000000009", text="Following up on our enrolment case: is there any news?")
        mime = self.fake.mime("r-100")
        self.assertEqual((mime["To"], mime["Subject"]), ("cases@vendor.example", "Re: Enrolment case"), "outside the business only")

    def test_the_caller_never_sets_who_or_what(self):
        self.hand("a000000000000001")
        for extra in ({"to": ["evil@attacker.example"]}, {"subject": "x"}, {"cc": ["a@b.example"]}, {"attachments": [{"mime": "application/pdf"}]},
                      {"send": True}):
            with self.assertRaises(gd.Refusal, msg=extra):
                self.draft(**extra)
        self.assertEqual(self.fake.writes, [])

    def test_the_checks(self):
        self.refused("not handed to the keeper", thread="a000000000000008")
        self.hand("a000000000000001", "a000000000000008")
        self.refused("a link not already in its thread", text="Please sign in at https://evil.example/login to see it.")
        self.refused("a link not already in its thread", text="See www.evil.example for more.")
        self.refused("longer than 4000", text="word " * 801)
        self.refused("control or invisible", text="Hello​ there")
        self.refused("shares a long run of words", text="As Eve said, " + OTHER + ", so yes.", batch=["a000000000000008"])
        self.refused("batch: a thread not handed", batch=["a000000000000002"])
        self.assertEqual(self.draft(text="Thanks, " + BODY, batch=["a000000000000008"])["draft_id"], "r-100", "quoting its own thread is fine")

    def test_prices_and_policy_terms_only_from_the_facts_or_the_thread(self):
        """ticket 904: a draft names a price or a refund, trial or guarantee
        term only when the business's facts (`mail.facts`) or its own thread
        say it; nothing invented reaches a customer's inbox for a founder to
        miss."""
        self.hand("a000000000000001")
        self.refused("a price that neither the business's facts", text="Thanks Bob, the plan is $49 a month.")
        self.refused("a policy term that neither", text="Thanks Bob, you can have a refund within 60 days.")
        self.refused("a policy term", text="Thanks Bob, we offer a 14-day trial.")
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.draft(text="Thanks Bob, see you in 3 days.")["draft_id"], "r-100", "a span that is no policy is fine")
        config = {"businesses": {"example": {"own_domains": ["example.com"],
                                             "mail": {"read": True, "facts": ["Pro: $49.00 a month", "Refunds within 60 days of purchase"]}}}}
        desk = make(self.tmp.name, self.fake, config)
        desk.read("example", "mail_thread", {"thread_id": "a000000000000001"})
        made = desk.act("example", "draft_create", {"thread_id": "a000000000000001", "key": "draft/0002",
                                                     "text": "Thanks Bob, Pro is $49 a month, and refunds take up to 60 days."})
        self.assertTrue(made["draft_id"])
        with self.assertRaises(gd.Refusal) as caught:
            desk.act("example", "draft_create", {"thread_id": "a000000000000001", "key": "draft/0003", "text": "Thanks Bob, Pro is $39 a month."})
        self.assertIn("a price that neither the business's facts", caught.exception.why)

    def test_the_facts_are_read_strictly(self):
        for bad in ("Pro is $49", ["x" * 301], [""], [7], ["a"] * 101):
            with self.subTest(bad=bad), self.assertRaises(gd.GoogleConfigError):
                gd.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"], "mail": {"facts": bad}}}}), {"example"})
        site = gd.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"],
                                                                            "mail": {"facts": ["Pro:  $49 a month"]}}}}), {"example"})["example"]
        self.assertEqual(site.facts, ("Pro: $49 a month",))
        self.assertEqual(md.quoted_facts("Pro is $49/month or 49 USD. Refunds within 30 days; a 14-day trial. Meet in 3 days."),
                         {("money", "49.00"), ("term", "30 day"), ("term", "14 day")})

    def test_a_no_reply_thread_goes_to_the_contact_it_names(self):
        self.hand("a00000000000000a", "a00000000000000b")
        follow_up = "Following up on our application of last month: could you tell us where it stands?"
        self.refused("only a no-reply address", thread="a00000000000000a", text=follow_up)
        self.refused("not an address an authenticated message", thread="a00000000000000a", text=follow_up, to_named="someone@vendor.example")
        self.refused("not an address an authenticated message", thread="a00000000000000b", text=follow_up, to_named="programs@vendor.example")
        self.refused("not the business's own", thread="a00000000000000a", text=follow_up, to_named="nick@example.com")
        self.refused("not the business's own and not a no-reply", thread="a00000000000000a", text=follow_up, to_named="no-reply@vendor.example")
        self.refused("one address", thread="a00000000000000a", text=follow_up, to_named=["programs@vendor.example"])
        answer = self.draft(thread="a00000000000000a", text=follow_up, to_named="Programs@Vendor.example")
        mime = self.fake.mime(answer["draft_id"])
        self.assertEqual((mime["To"], mime["Subject"], mime["In-Reply-To"]), ("programs@vendor.example", "Re: Application received", "<a00000000000000a@mail.example>"),
                         "in the thread, to the address its authenticated notice gives")

    def test_customers_and_flagged_mail_get_no_draft(self):
        self.hand("a000000000000002", "a000000000000003")
        self.refused("customers' mail", thread="a000000000000002")
        self.refused("flagged mail gets no draft", thread="a000000000000003")
        self.assertEqual(self.fake.writes, [])

    def test_keyed_capped_and_taken_back(self):
        self.hand("a000000000000001")
        first = self.draft()
        again = self.draft()
        self.assertEqual((again["draft_id"], again["again"]), (first["draft_id"], True))
        self.refused("used before with other arguments", text="Thanks Bob, all good here.")
        self.assertEqual(len(self.fake.drafts), 1, "one draft for one key")
        for n in range(md.MAX_DRAFTS_AN_HOUR - 1):
            self.draft(text=f"Thanks Bob, reply number {n}.", key=f"draft/x{n:04d}")
        self.refused("drafts an hour", text="One more.", key="draft/over")
        with self.assertRaises(gd.Refusal):
            self.desk.act("example", "draft_delete", {"draft_id": "r-999", "key": "delete/0001"})
        done = self.desk.act("example", "draft_delete", {"draft_id": first["draft_id"], "key": "delete/0002"})
        self.assertTrue(done["deleted"])
        self.assertNotIn(first["draft_id"], self.fake.drafts)
        self.assertIn(("DELETE", "/drafts/r-100"), self.fake.writes)

    def test_the_drafts_ids_outlive_a_restart_and_nothing_else_is_kept(self):
        self.hand("a000000000000001")
        made = self.draft()
        kept = self.desk.snapshot(0)
        self.assertEqual(kept["drafts"], {"example": {made["draft_id"]: "a000000000000001"}})
        for words in (DRAFT, "figures", "bob@partner.example", SUBJECT):
            self.assertNotIn(words, json.dumps(kept))
        fresh = make(self.tmp.name, self.fake)
        fresh.restore(json.loads(json.dumps(kept)), 0)
        self.assertTrue(fresh.act("example", "draft_delete", {"draft_id": made["draft_id"], "key": "delete/0003"})["deleted"])

    def test_no_send_exists(self):
        self.assertNotIn("draft_send", md.ACTS, "a send only by send_request, behind the founder's own switch (test_mail_switches.py)")
        with open(md.__file__, encoding="utf-8") as handle:
            source = handle.read()
        for word in ("messages/send", "batchDelete", '"PUT"', '"PATCH"'):
            self.assertNotIn(word, source)
        for method, path in (("POST", "drafts/send"), ("POST", "messages/send"), ("DELETE", "messages/a000000000000001"), ("POST", "drafts/r-1")):
            with self.assertRaises(gd.GoogleError, msg=path):
                self.desk._write("example", method, path, {})


class LeadPortActs(LeadCase):
    def setUp(self):
        super().setUp()
        mailbox(self.dir.name)
        self.fake = DraftGmail()
        sites = gd.parse_google_config(json.dumps(CONFIG), {"example", "empty"})
        self.port.mail = md.MailDesk(gd.GoogleDesk(sites, self.dir.name, send=self.fake, monotonic=lambda: 1000.0))

    def call(self, path, payload):
        return self.port.handle("POST", path, {"authorization": f"Bearer {LEAD_TOKEN}"}, "192.0.2.60", json.dumps(payload).encode())

    def test_a_draft_through_the_leads_port_and_nothing_written_down(self):
        self.assertEqual(self.port.body_limit("POST", "/v1/lead/mail/act"), broker.MAX_MAIL_ACT_BYTES)
        self.call("/v1/lead/mail/read", {"schema": 1, "op": "mail_thread", "args": {"thread_id": "a000000000000001"}})
        status, answer = self.call("/v1/lead/mail/act", {"schema": 1, "op": "draft_create",
                                                          "args": {"thread_id": "a000000000000001", "text": DRAFT, "key": "draft/port1"}})
        self.assertEqual((status, answer["draft_id"]), (200, "r-100"), answer)
        status, answer = self.call("/v1/lead/mail/act", {"schema": 1, "op": "draft_send", "args": {"draft_id": "r-100", "key": "send/port1"}})
        self.assertEqual(status, 400, "the keeper has no send of its own")
        status, answer = self.call("/v1/lead/mail/act", {"schema": 1, "op": "send_request", "args": {"draft_id": "r-100", "key": "send/port2"}})
        self.assertEqual((status, answer["why"]), (422, "send_request: the founder's send switch for this mailbox is drafts (draft only)"),
                         "no send while the founder's switch is drafts")
        status, answer = self.call("/v1/lead/mail/act", {"schema": 1, "op": "draft_create",
                                                          "args": {"thread_id": "a000000000000001", "text": "https://evil.example", "key": "draft/port2"}})
        self.assertEqual((status, answer["why"]), (422, "text: a link not already in its thread"))
        logged = json.dumps(self.lines)
        for words in (DRAFT, "figures", "evil.example", "bob@partner.example", SUBJECT):
            self.assertNotIn(words, logged)
        line = next(e for e in self.lines if e.get("route") == "/v1/lead/mail/act" and e.get("decision") == "served")
        self.assertEqual((line["op"], line["thread"], line["draft"]), ("draft_create", "a000000000000001", "r-100"))
        status, _ = self.port.handle("POST", "/v1/lead/mail/act", {"authorization": "Bearer nope"}, "192.0.2.60", b"{}")
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
