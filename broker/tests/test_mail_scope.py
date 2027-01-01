"""The founder's read scope (mail_desk.py `read_scope`, `read_as`; docs/mail.md,
"Read scope"): with the founder's choice recorded, a scheduled job (its
observe job) or a ghost (its session grant) reads the allowed mail through
the broker, and nothing outside the choice; `off` stops the keeper too.
Gmail is a stand-in (test_mail_desk.FakeGmail); nothing here reaches Google.

    python3 -m unittest discover -s broker/tests -v
"""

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
from test_broker import sign  # noqa: E402
from test_mail_desk import BODY, CONFIG, CUSTOMER_BODY, SUBJECT, FakeGmail, mailbox, setUpModule  # noqa: E402,F401
from test_observe import observe_claims  # noqa: E402
from test_session_grant import SessionCase  # noqa: E402

IN_SCOPE, OUTSIDE, CUSTOMER, SENT = "a000000000000001", "a000000000000003", "a000000000000002", "a000000000000005"
OUTSIDE_WORDS = "Wire the money today"


def choose(switch_dir, scope, account="default", raw=None):
    """The file the lab mounts from the founder's choice (sessions/connect.py `mail_switch`, `switch: read`)."""
    entry = "example@mail-read" + ("" if account == "default" else f"-{account}")
    os.makedirs(os.path.join(switch_dir, entry), exist_ok=True)
    with open(os.path.join(switch_dir, entry, "mail_read"), "w", encoding="utf-8") as handle:
        handle.write(raw if raw is not None else json.dumps({**scope, "at": "2026-12-11T10:00:00Z"}))


def desk(directory, switch_dir, fake):
    sites = gd.parse_google_config(json.dumps(CONFIG), {"example"})
    return md.MailDesk(gd.GoogleDesk(sites, directory, send=fake, monotonic=lambda: 1000.0), switch_dir=switch_dir)


class Scope(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gdir, self.switches = os.path.join(self.tmp.name, "google"), os.path.join(self.tmp.name, "admin")
        os.makedirs(self.switches)
        mailbox(self.gdir)
        self.fake = FakeGmail()
        # The one message under the label the founder picks.
        self.fake.messages[IN_SCOPE]["labelIds"].append("Label_9")
        self.desk = desk(self.gdir, self.switches, self.fake)

    def ghost(self, op, **args):
        return self.desk.read_as("example", "ghost", op, args)

    def test_the_choice_as_the_receiver_writes_it(self):
        self.assertIsNone(self.desk.read_scope("example", "default"), "no file: no choice recorded")
        for raw, scope in (('{"scope": "all", "at": "x"}', {"scope": "all", "labels": []}),
                           ('{"scope": "labels", "labels": ["Ghosts/Check", "Ghosts/Check"]}', {"scope": "labels", "labels": ["Ghosts/Check"]}),
                           ('{"scope": "off"}', {"scope": "off", "labels": []}),
                           ('{"scope": "labels", "labels": []}', {"scope": "off", "labels": []}),
                           ('{"scope": "all", "labels": ["INBOX"]}', {"scope": "off", "labels": []}),
                           ('{"scope": "everything"}', {"scope": "off", "labels": []}),
                           ("on", {"scope": "off", "labels": []})):
            choose(self.switches, None, raw=raw)
            self.assertEqual(self.desk.read_scope("example", "default"), scope, raw)

    def test_no_choice_a_ghost_or_job_reads_nothing_and_the_keeper_as_before(self):
        for reader in ("ghost", "job"):
            with self.assertRaises(gd.GoogleError) as caught:
                self.desk.read_as("example", reader, "mail_list", {})
            self.assertEqual(caught.exception.reason, "no_mailbox")
        self.assertEqual(self.desk.read("example", "mail_labels", {})["mailboxes"][0]["account"], "default")
        self.assertEqual(self.fake.full_reads(), [])

    def test_off_no_one_reads_the_keeper_included(self):
        choose(self.switches, {"scope": "off"})
        self.assertEqual((self.desk.mailboxes("example"), self.desk.mailboxes("example", "ghost")), ([], []))
        for read in (lambda: self.desk.read("example", "mail_message", {"message_id": IN_SCOPE}), lambda: self.ghost("mail_message", message_id=IN_SCOPE),
                     lambda: self.desk.page("example", 30)):
            with self.assertRaises(gd.GoogleError) as caught:
                read()
            self.assertEqual(caught.exception.reason, "no_mailbox")
        self.assertEqual(self.fake.full_reads(), [])

    def test_all_a_ghost_reads_everything_but_customers_mail(self):
        choose(self.switches, {"scope": "all"})
        listed = self.ghost("mail_list")["mailboxes"][0]
        self.assertEqual({m["id"] for m in listed["messages"]}, set(self.fake.messages))
        self.assertEqual(self.ghost("mail_message", message_id=OUTSIDE)["message"]["subject"], OUTSIDE_WORDS)
        customer = self.ghost("mail_message", message_id=CUSTOMER)["message"]
        self.assertEqual((customer["customer"], customer["withheld"]), (True, "customer_domain"), "the customer marking still holds")
        self.assertNotIn(CUSTOMER, self.fake.full_reads())
        self.assertEqual(len(self.ghost("mail_labels")["mailboxes"][0]["labels"]), 3)

    def test_labels_only_the_chosen_labels(self):
        choose(self.switches, {"scope": "labels", "labels": ["Ghosts/Check"]})
        listed = self.ghost("mail_list")["mailboxes"][0]
        self.assertEqual([m["id"] for m in listed["messages"]], [IN_SCOPE], "only messages under the chosen label are listed")
        self.assertTrue(all(q.get("labelIds") == "Label_9" for p, q in self.fake.paths() if p.endswith("/messages")), "Gmail is asked by the label")
        self.assertEqual([l["name"] for l in self.ghost("mail_labels")["mailboxes"][0]["labels"]], ["Ghosts/Check"])
        self.assertEqual(self.ghost("mail_message", message_id=IN_SCOPE)["message"]["subject"], SUBJECT)
        outside = self.ghost("mail_message", message_id=OUTSIDE)["message"]
        self.assertEqual(outside, {"id": OUTSIDE, "thread_id": OUTSIDE, "labels": [], "customer": False, "withheld": "outside_scope"})
        thread = self.ghost("mail_thread", thread_id=IN_SCOPE)["messages"]
        self.assertEqual([m.get("withheld") for m in thread], [None, "outside_scope"], "a message in the thread without the label is withheld")
        self.assertEqual(self.fake.full_reads(), [IN_SCOPE, IN_SCOPE], "nothing outside the scope was read whole")
        with self.assertRaises(gd.Refusal):
            self.ghost("mail_list", label="INBOX")
        with self.assertRaises(gd.Refusal):
            self.ghost("mail_list", label="Nope")
        self.assertEqual(self.ghost("mail_list", label="Ghosts/Check", days=30)["mailboxes"][0]["days"], 30)
        # The keeper too: new mail outside the scope is not new mail to it, and no draft goes in a thread it cannot read.
        self.desk.read("example", "mail_changes", {})
        self.fake.arrive(IN_SCOPE, labels=("INBOX", "Label_9"))
        self.fake.arrive(OUTSIDE)
        self.assertEqual([m["id"] for m in self.desk.read("example", "mail_changes", {})["mailboxes"][0]["messages"]], [IN_SCOPE])
        self.desk.read("example", "mail_thread", {"thread_id": IN_SCOPE})
        with self.assertRaises(gd.Refusal) as caught:
            self.desk.act("example", "draft_create", {"thread_id": IN_SCOPE, "text": "Thanks, Bob.", "key": "draft-scope-1"})
        self.assertIn("read scope", caught.exception.why)
        self.assertNotIn(OUTSIDE_WORDS, json.dumps(self.ghost("mail_thread", thread_id=IN_SCOPE)))

    def test_a_guest_never_moves_the_keepers_cursor_or_hands_a_thread(self):
        choose(self.switches, {"scope": "all"})
        self.ghost("mail_thread", thread_id=IN_SCOPE)
        self.desk.read_as("example", "job", "mail_list", {"days": 1})
        self.assertEqual((self.desk._cursors, self.desk._handed), ({}, {}))
        for op in ("mail_changes", "mail_conversations", "mail_filters", "mail_marked"):
            with self.assertRaises(gd.Refusal):
                self.ghost(op)
        with self.assertRaises(gd.Refusal):
            self.desk.read_as("example", "keeper", "mail_list", {})
        with self.assertRaises(gd.Refusal):
            self.ghost("mail_list", days=2)

    def test_a_named_account_has_its_own_choice(self):
        choose(self.switches, {"scope": "all"})
        mailbox(self.gdir, "example@nick", refresh="1//nick-refresh")
        self.assertEqual(self.desk.mailboxes("example", "ghost"), ["default"], "nick's mailbox: no choice of its own")
        with self.assertRaises(gd.GoogleError):
            self.desk.read_as("example", "ghost", "mail_list", {}, ("nick",))
        choose(self.switches, {"scope": "labels", "labels": ["Ghosts/Check"]}, account="nick")
        self.assertEqual(self.desk.mailboxes("example", "ghost"), ["default", "nick"])


class Routes(SessionCase):
    """The doors: a ghost's session grant and a schedule's observe job,
    each within the scope, each writing no word of a mail anywhere."""

    def setUp(self):
        super().setUp()
        self.gdir, self.switches = os.path.join(self.dir.name, "google"), os.path.join(self.dir.name, "admin")
        os.makedirs(self.switches)
        mailbox(self.gdir)
        self.fake = FakeGmail()
        mail = desk(self.gdir, self.switches, self.fake)
        self.broker.google, self.broker.mail = mail.google, mail
        self.gport = broker.GooglePort(desk=self.broker.ghost_sessions, google=self.broker.google, book=self.broker.book, clock=lambda: self.now,
                                       log=lambda **f: self.lines.append(f), mail=mail)
        self.grants = broker.GrantPort(broker.MediaPort(desk=self.broker.media, log=lambda **f: None), self.port, self.gport)

    def ghost(self, grant, op, args):
        return self.grants.handle("POST", "/v1/session/google", {"authorization": f"Bearer {grant}"}, "192.0.2.30",
                                  json.dumps({"op": op, "args": args, "key": "k1"}).encode())

    def observe(self, reads):
        self.now += 1
        token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        status, payload = self.broker.handle("POST", "/v1/google/read", {"authorization": f"Bearer {token}"}, "192.0.2.50",
                                             json.dumps({"schema": 1, "reads": reads}).encode())
        return status, json.loads(payload) if isinstance(payload, bytes) else payload

    def test_a_ghost_reads_within_the_scope(self):
        grant = self.grant()
        status, answer = self.ghost(grant, "mail_message", {"message_id": IN_SCOPE})
        self.assertEqual((status, answer["reason"]), (404, "no_mailbox"), "no choice recorded")
        choose(self.switches, {"scope": "labels", "labels": ["Ghosts/Check"]})
        self.fake.messages[IN_SCOPE]["labelIds"].append("Label_9")
        status, answer = self.ghost(grant, "mail_message", {"message_id": IN_SCOPE})
        self.assertEqual((status, answer["message"]["subject"]), (200, SUBJECT), answer)
        status, answer = self.ghost(grant, "mail_message", {"message_id": OUTSIDE})
        self.assertEqual((status, answer["message"]["withheld"]), (200, "outside_scope"))
        self.assertEqual(self.ghost(grant, "mail_changes", {})[0], 422, "never the keeper's cursor")
        self.assertEqual(self.ghost(grant, "mail_list", {"days": 2})[0], 422)
        line = [entry for entry in self.lines if entry.get("op") == "mail_message"][-1]
        self.assertEqual((line["event"], line["messages"], line["withheld"]), ("google", 1, 1))
        logged = json.dumps(self.lines)
        for words in (SUBJECT, BODY, "Kumquat", OUTSIDE_WORDS, "bob@partner.example"):
            self.assertNotIn(words, logged, "the log has counts, never a word")

    def test_a_schedules_observe_job_reads_within_the_scope(self):
        reads = [{"op": "mail_list", "args": {}}, {"op": "mail_message", "args": {"message_id": OUTSIDE}},
                 {"op": "mail_message", "args": {"message_id": CUSTOMER}}]
        status, answer = self.observe(reads)
        self.assertEqual((status, [r["status"] for r in answer["results"]]), (200, ["failed"] * 3))
        self.assertEqual(answer["results"][0]["why"], "no_mailbox", "no choice recorded")
        choose(self.switches, {"scope": "all"})
        status, answer = self.observe(reads)
        self.assertEqual([r["status"] for r in answer["results"]], ["ok"] * 3, answer)
        self.assertEqual(answer["results"][1]["data"]["message"]["subject"], OUTSIDE_WORDS)
        self.assertEqual(answer["results"][2]["data"]["message"]["withheld"], "customer_domain")
        self.assertNotIn(CUSTOMER_BODY, json.dumps(answer))
        self.assertEqual(self.observe([{"op": "mail_changes", "args": {}}])[0], 400, "never the keeper's reads")
        line = [entry for entry in self.lines if entry.get("event") == "google_read" and entry.get("decision") == "answered"][-1]
        self.assertEqual((line["ok"], line["mail_messages"], line["mail_withheld"]), (3, 7, 1), "five listed, two read, one withheld")
        logged = json.dumps(self.lines)
        for words in (SUBJECT, OUTSIDE_WORDS, "Please wire it", "ceo@example.com"):
            self.assertNotIn(words, logged)


if __name__ == "__main__":
    unittest.main()
