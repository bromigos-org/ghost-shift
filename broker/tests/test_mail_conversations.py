"""Conversations (mail_desk.py `conversation`; docs/mail.md, "Conversations"):
a company mailbox's threads tracked by code alone: each thread's kind, who
waits on whom and for how many days, its urgency and reasons, whether it
needs a reply and whether a draft waits in it, shown on a page as counts
and cards. Never a subject or a body: Gmail is asked for metadata only, and
nothing of a message is in the answer, a log line or a page. Gmail is a
stand-in (`ThreadsGmail`); nothing here reaches Google.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import mail_desk as md  # noqa: E402
import pagereads  # noqa: E402
from test_mail_desk import SUBJECT, BODY, CUSTOMER_SUBJECT, FakeGmail, mailbox, message  # noqa: E402

DAY = 86400.0
NOW = 1_796_000_000.0           # the desk's clock in these tests
RULES = {"kinds": {"partner": {"domains": ["partner.example"]}, "vendor": {"addresses": ["cases@apple.example"]},
                   "support": {"to": ["support@example.com"]}, "lead": {"labels": ["Leads"]}},
         "urgent": {"domains": ["bigstudio.example"]}}
CONFIG = {"businesses": {"example": {"own_domains": ["example.com"], "mail": {"read": True, "conversations": RULES},
                                     "pages": {"mail": {"every": 600}}}}}


def rules(**more):
    return gd.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"],
                                                                          "mail": {"read": True, "conversations": {**RULES, **more}}}}}),
                                  {"example"})["example"].conversations


def fact(sender, days_ago, ours=False, to=("nick@example.com",), labels=(), automated=False, customer=False, draft=False):
    return {"at": NOW - days_ago * DAY, "ours": ours, "sender": sender, "recipients": list(to), "labels": set(labels), "draft": draft, "gone": False,
            "automated": automated, "customer": customer}


def track(messages, **more):
    found = rules(**more)
    return md.conversation("t000000000000001", md.thread_facts(messages, ("example.com",), found), found, NOW)


class Config(unittest.TestCase):
    def test_defaults_and_strictness(self):
        site = gd.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"], "mail": {"read": True}}}}),
                                      {"example"})["example"]
        self.assertEqual((site.conversations["reply_days"], site.conversations["new_senders"], site.conversations["kinds"]), (2, "lead", {}))
        found = rules()
        self.assertEqual(found["kinds"]["partner"]["domains"], ("partner.example",))
        self.assertEqual(found["urgent"]["domains"], ("bigstudio.example",))
        for bad in ({"kinds": {"investor": {}}}, {"kinds": {"lead": {"domains": ["Not a domain"]}}}, {"urgent": {"labels": ["x"]}},
                    {"reply_days": 0}, {"reply_days": 9, "urgent_days": 3}, {"new_senders": "partner"}, {"subjects": ["invoice"]},
                    {"kinds": {"vendor": {"to": ["nobody"]}}}):
            with self.assertRaises(gd.GoogleConfigError, msg=bad):
                rules(**bad)

    def test_the_page_source_needs_mail_on(self):
        with self.assertRaises(gd.GoogleConfigError):
            gd.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"], "pages": {"mail": {}}}}}), {"example"})
        site = gd.parse_google_config(json.dumps(CONFIG), {"example"})["example"]
        self.assertEqual((site.pages, site.page_mail_accounts), ({"mail": 600}, ("default",)), "the company's own mailbox unless others are named")
        for bad in ({"every": 600, "accounts": []}, {"every": 600, "accounts": ["Nick!"]}, {"every": 600, "titles": True}):
            with self.assertRaises(gd.GoogleConfigError, msg=bad):
                gd.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"], "mail": {"read": True},
                                                                               "pages": {"mail": bad}}}}), {"example"})


class ByCode(unittest.TestCase):
    """The kind, the wait and the urgency, from facts alone."""

    def test_kinds(self):
        cases = (
            ([fact("bob@partner.example", 1)], "partner"),
            ([fact("cases@apple.example", 3)], "vendor"),
            ([fact("anyone@else.example", 1, to=("support@example.com",))], "support"),
            ([fact("anyone@else.example", 1, labels=("Leads",))], "lead"),
            ([fact("someone@new.example", 1)], "lead"),                                  # an outside sender started it: new_senders
            ([fact("nick@example.com", 3, ours=True, to=("x@new.example",)), fact("x@new.example", 1)], "other"),
            ([fact("jane@customer.example", 1, customer=True)], "customer"),
            ([fact("bob@partner.example", 1, customer=True)], "customer"),               # the customer marking first
        )
        for messages, kind in cases:
            self.assertEqual(track(messages)["kind"], kind, messages)
        self.assertEqual(track([fact("someone@new.example", 1)], new_senders="other")["kind"], "other")

    def test_not_a_conversation(self):
        self.assertEqual(track([fact("ann@example.com", 1)])["skip"], "internal", "only our own people")
        self.assertEqual(track([fact("news@list.example", 1, automated=True)])["skip"], "automated", "a list's mail we never answered")
        answered = track([fact("alerts@vendor.example", 3, automated=True), fact("nick@example.com", 2, ours=True, to=("alerts@vendor.example",))])
        self.assertNotIn("skip", answered, "a machine's mail we answered is a conversation")
        self.assertEqual(track([fact("nick@example.com", 1, ours=True, draft=True, to=("x@new.example",))])["skip"], "internal", "a lone draft")

    def test_waiting_and_urgency(self):
        on_us = track([fact("someone@new.example", 1)])
        self.assertEqual((on_us["waiting"], on_us["days"], on_us["urgency"], on_us["needs_reply"], on_us["draft"]), ("on_us", 1, "none", True, "needed"))
        self.assertEqual(track([fact("someone@new.example", 3)])[("urgency")], "due")
        self.assertEqual(track([fact("someone@new.example", 3)])["reasons"], ["reply_due"])
        overdue = track([fact("someone@new.example", 6)])
        self.assertEqual((overdue["urgency"], overdue["reasons"]), ("high", ["reply_overdue"]))
        urgent = track([fact("ceo@bigstudio.example", 0)])
        self.assertEqual((urgent["urgency"], urgent["reasons"]), ("high", ["urgent_sender"]), "a sender marked urgent: at once")
        replied = track([fact("x@new.example", 5), fact("nick@example.com", 4, ours=True, to=("x@new.example",)), fact("x@new.example", 0)])
        self.assertEqual((replied["urgency"], replied["reasons"], replied["started_by"], replied["messages"]), ("due", ["answered_us"], "them", 3),
                         "an answer to our reply is due today")
        on_them = track([fact("cases@apple.example", 40), fact("nick@example.com", 3, ours=True, to=("cases@apple.example",))])
        self.assertEqual((on_them["waiting"], on_them["urgency"], on_them["needs_reply"], on_them["draft"]), ("on_them", "none", False, "none"))
        follow = track([fact("nick@example.com", 8, ours=True, to=("cases@apple.example",))])
        self.assertEqual((follow["urgency"], follow["reasons"], follow["needs_reply"]), ("due", ["follow_up_due"], True), "a follow-up is due")
        stale = track([fact("cases@apple.example", 40), fact("nick@example.com", 30, ours=True, to=("cases@apple.example",))])
        self.assertEqual((stale["kind"], stale["urgency"], stale["reasons"]), ("vendor", "high", ["follow_up_overdue"]),
                         "a vendor case unanswered for weeks")

    def test_a_promised_reply_waits_on_them(self):
        """The Apple case: two notices from a program's no-reply address, the
        first saying they will be in touch; marked Ghosts/Waiting by the keeper,
        the thread waits on them and a follow-up comes due."""
        notices = [fact("no-reply@programs.example", 35, automated=True), fact("no-reply@programs.example", 30, automated=True, labels=("Ghosts/Waiting",))]
        self.assertEqual(track(notices[:1])["skip"], "automated", "an unmarked machine's notice is no conversation")
        waits = track(notices)
        self.assertEqual((waits["waiting"], waits["urgency"], waits["reasons"], waits["needs_reply"], waits["draft"]),
                         ("on_them", "high", ["follow_up_overdue", "promised_reply_overdue"], True, "needed"))
        self.assertEqual(md.card(waits, "default")["detail"], "no answer for weeks, they said they would answer, and have not, draft needed")
        fresh = track([fact("ann@vendor.example", 1, labels=("Ghosts/Waiting",))])
        self.assertEqual((fresh["waiting"], fresh["urgency"], fresh["needs_reply"]), ("on_them", "none", False), "not due yet")
        answered = track([fact("ann@vendor.example", 9, labels=("Ghosts/Waiting",)), fact("ann@vendor.example", 1)])
        self.assertEqual((answered["waiting"], answered["reasons"]), ("on_us", []), "their newer message, unmarked, is theirs to be answered")

    def test_a_draft_waits_for_a_founders_yes(self):
        waiting = track([fact("someone@new.example", 3), fact("nick@example.com", 0, ours=True, draft=True, to=("someone@new.example",))])
        self.assertEqual((waiting["draft"], waiting["waiting"], waiting["needs_reply"]), ("waiting", "on_us", True), "a draft is not a reply")
        old = track([fact("nick@example.com", 5, ours=True, draft=True), fact("someone@new.example", 3)])
        self.assertEqual(old["draft"], "needed", "a draft older than their last message answers nothing newer")
        card = md.card(waiting, "default")
        self.assertEqual((card["title"], card["detail"], card["state"]), ("Lead, waiting on us 3 days", "reply due, draft waiting for approval", "due"))
        self.assertEqual(card["link"], "https://mail.google.com/mail/u/0/#all/t000000000000001")


class ThreadsGmail(FakeGmail):
    """FakeGmail with the thread list and each message's date."""

    def __init__(self):
        super().__init__()
        self.messages["a000000000000001"]["internalDate"] = str(int((NOW - 4 * DAY) * 1000))
        self.messages["a000000000000005"]["internalDate"] = str(int((NOW - 3 * DAY) * 1000))
        self.messages["a000000000000002"]["internalDate"] = str(int((NOW - 2 * DAY) * 1000))
        self.messages["a000000000000006"] = message("a000000000000006", "a000000000000006", "Lea <lea@bigstudio.example>", SUBJECT, plain=BODY)
        self.messages["a000000000000006"]["internalDate"] = str(int((NOW - 0.5 * DAY) * 1000))
        self.messages["a000000000000007"] = message("a000000000000007", "a000000000000007", "News <news@list.example>", SUBJECT, plain=BODY)
        self.messages["a000000000000007"]["payload"]["headers"].append({"name": "List-Unsubscribe", "value": "<mailto:u@list.example>"})
        self.messages["a000000000000007"]["internalDate"] = str(int((NOW - DAY) * 1000))
        self.threads.update({"a000000000000002": ["a000000000000002"], "a000000000000006": ["a000000000000006"],
                             "a000000000000007": ["a000000000000007"]})
        self.versions = {t: "500" for t in self.threads}

    def __call__(self, method, url, headers, body, timeout):
        if url.startswith(gd.GMAIL + "/threads?"):
            self.calls.append((method, url, dict(headers), body))
            return self.ok({"threads": [{"id": t, "historyId": self.versions[t]} for t in self.threads]})
        return super().__call__(method, url, headers, body, timeout)


class Desk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = ThreadsGmail()
        sites = gd.parse_google_config(json.dumps(CONFIG), {"example"})
        self.desk = md.MailDesk(gd.GoogleDesk(sites, self.tmp.name, send=self.fake, monotonic=lambda: 1000.0), clock=lambda: NOW)

    def test_a_mailbox_as_conversations_from_metadata_alone(self):
        answer = self.desk.read("example", "mail_conversations", {})["mailboxes"][0]
        found = {r["thread_id"]: r for r in answer["conversations"]}
        self.assertEqual(set(found), {"a000000000000001", "a000000000000002", "a000000000000006"})
        self.assertEqual((found["a000000000000001"]["kind"], found["a000000000000001"]["waiting"], found["a000000000000001"]["days"]),
                         ("partner", "on_them", 3), "our reply was the last word")
        self.assertEqual((found["a000000000000002"]["kind"], found["a000000000000002"]["urgency"], found["a000000000000002"]["draft"]),
                         ("customer", "due", "by_hand"), "customers' mail is never read, so never drafted for")
        self.assertEqual((found["a000000000000006"]["urgency"], found["a000000000000006"]["reasons"]), ("high", ["urgent_sender"]))
        self.assertEqual(answer["conversations"][0]["thread_id"], "a000000000000006", "most urgent first")
        self.assertEqual(answer["skipped"], {"automated": 1, "internal": 0})
        self.assertEqual((answer["counts"]["total"], answer["counts"]["needs_reply"], answer["counts"]["high"]), (3, 2, 1))
        self.assertEqual(self.fake.full_reads(), [], "no message is read in full")
        for path, query in self.fake.paths():
            self.assertNotIn("subject", json.dumps(query).lower(), "the subject is never asked for")
        text = json.dumps(answer)
        for words in (SUBJECT, BODY, CUSTOMER_SUBJECT, "bob@partner.example", "jane@customer.example", "lea@bigstudio.example", "Lea"):
            self.assertNotIn(words, text, "codes and numbers only")

    def test_a_thread_is_read_again_only_when_it_changed(self):
        self.desk.read("example", "mail_conversations", {})
        reads = lambda: sum(1 for path, _q in self.fake.paths() if "/threads/" in path)  # noqa: E731
        first = reads()
        self.desk.read("example", "mail_conversations", {"days": 7})
        self.assertEqual(reads(), first, "unchanged threads are kept, codes only")
        self.fake.versions["a000000000000006"] = "501"
        self.desk.read("example", "mail_conversations", {})
        self.assertEqual(reads(), first + 1)
        self.assertNotIn("_kept", json.dumps(self.desk.snapshot(0)), "never in the state file")

    def test_googles_limit_in_the_middle_loses_nothing_already_read(self):
        """2026-12-24: after a restart every read began again at the first thread, and none came to its end."""
        real, left = self.fake.__class__.__call__, [2]
        limit = {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "Quota exceeded for a@example.com",
                           "errors": [{"domain": "usageLimits", "reason": "rateLimitExceeded"}]}}

        def send(method, url, headers, body, timeout):
            if "/threads/" in url:
                if left[0] == 0:
                    return 403, {}, json.dumps(limit).encode()
                left[0] -= 1
            return real(self.fake, method, url, headers, body, timeout)
        self.desk.google.send = send
        reads = lambda: sum(1 for path, _q in self.fake.paths() if "/threads/" in path)  # noqa: E731
        with self.assertRaises(gd.GoogleError) as said:
            self.desk.read("example", "mail_conversations", {})
        self.assertEqual((said.exception.reason, said.exception.detail), ("google_busy", "PERMISSION_DENIED: Quota exceeded for <address>"))
        left[0] = len(self.fake.threads) - 2
        answer = self.desk.read("example", "mail_conversations", {})["mailboxes"][0]
        self.assertEqual(reads(), len(self.fake.threads), "each thread read once: the second read went on where the first stopped")
        self.assertEqual(answer["counts"]["total"], 3)

    def test_only_googles_limit_is_busy(self):
        body = lambda **error: json.dumps({"error": {"code": 403, **error}}).encode()  # noqa: E731
        self.assertTrue(gd.too_fast(body(errors=[{"reason": "userRateLimitExceeded"}])))
        self.assertTrue(gd.too_fast(body(details=[{"reason": "RATE_LIMIT_EXCEEDED"}])))
        for no in (body(errors=[{"reason": "forbidden"}]), body(errors=[{"reason": "accessNotConfigured", "domain": "usageLimits"}]),
                   body(message="rateLimitExceeded"), body(errors="rateLimitExceeded"), body(errors=[None, {"reason": ["x"]}]), b"[]", b"not json"):
            self.assertFalse(gd.too_fast(no), no)

    def test_arguments(self):
        for bad in ({"days": 5}, {"days": True}, {"subject": "x"}):
            with self.assertRaises(gd.Refusal, msg=bad):
                self.desk.read("example", "mail_conversations", bad)

    def test_the_page_source(self):
        data = self.desk.page("example", 30)
        self.assertEqual([c["urgency"] for c in data["cards"]], ["high", "due"], "a card for each that needs a reply, most urgent first")
        self.assertEqual(data["cards"][0]["title"], "Lead, waiting on us today")
        self.assertEqual(data["cards"][0]["draft"], "needed")
        self.assertEqual(data["by_urgency"], [{"key": "high", "count": 1}, {"key": "due", "count": 1}])
        self.assertIn({"key": "partner", "count": 1}, data["by_kind"])
        for words in (SUBJECT, BODY, CUSTOMER_SUBJECT, "partner.example", "bigstudio", "customer.example"):
            self.assertNotIn(words, json.dumps(data))

    def test_a_page_never_reads_a_persons_own_mailbox(self):
        mailbox(self.tmp.name, "example@nick", refresh="1//nick-refresh")
        self.assertEqual(self.desk.mailboxes("example"), ["default", "nick"], "the keeper reads both")
        self.assertEqual(self.desk.page("example", 30)["mailboxes"], 1, "the page only the company's own, as marked")
        config = json.loads(json.dumps(CONFIG))
        config["businesses"]["example"]["pages"]["mail"]["accounts"] = ["sales"]
        desk = md.MailDesk(gd.GoogleDesk(gd.parse_google_config(json.dumps(config), {"example"}), self.tmp.name, send=self.fake,
                                         monotonic=lambda: 1000.0), clock=lambda: NOW)
        with self.assertRaises(gd.GoogleError) as caught:
            desk.page("example", 30)
        self.assertEqual(caught.exception.reason, "no_mailbox", "a named mailbox that is not connected shows nothing")

    def test_the_reader_lists_it_for_owners_and_reads_it(self):
        from test_pages import FakeRelay, PAGE_CONFIG
        import admin

        relay, lines = FakeRelay(), []
        relay.due = [{"source": "google.mail", "params": {"days": 30}, "every": 600}, {"source": "google.mail", "params": {"days": 3}, "every": 600}]
        sites = admin.parse_admin_config(json.dumps(PAGE_CONFIG), {"example"})
        reader = pagereads.PageReader(relay, admin.AdminDesk(sites, ""), lambda **f: lines.append(f), google=self.desk.google, mail=self.desk)
        reader.once("example")
        body = [b for url, _h, b in relay.calls if url.endswith("/readings")][-1]
        entry = next(e for e in body["registry"] if e["name"] == "google.mail")
        self.assertEqual((entry["audience"], entry["people"], entry["every"]), ("owners", False, 600))
        self.assertEqual([(r["params"], r["state"]) for r in body["readings"]], [({"days": 30}, "ok"), ({"days": 3}, "not_listed")])
        self.assertEqual(body["readings"][0]["data"]["counts"]["total"], 3)
        self.assertNotIn(SUBJECT, json.dumps(lines) + json.dumps(body))
        off = pagereads.PageReader(relay, admin.AdminDesk(sites, ""), lambda **f: None, google=types.SimpleNamespace(sites={}), mail=None)
        self.assertEqual(off._read("example", "google.mail", {"days": 30})["status"], "not_listed")


if __name__ == "__main__":
    unittest.main()
