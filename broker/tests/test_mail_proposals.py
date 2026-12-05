"""The mail keeper's "Make this a filter?" (mail_ledger.py `report` and
`decisions`; docs/mail.md, "Learning"): a pass's proposals become
`mail.proposed` in the mailbox's session, on a thread handed to the keeper
and never with an address; the owners' answers come back from the store to
the keeper, which tells how each went; and an answer wakes a waiting keeper.
Gmail and the store are stand-ins.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mail_ledger as ml  # noqa: E402
import test_broker  # noqa: E402
from test_mail_acts import THREAD, ActGmail  # noqa: E402
from test_mail_desk import mailbox, make  # noqa: E402
from test_mail_ledger import FakeStore, Relay  # noqa: E402

PROPOSAL = "p0123456789abcdef"
DECISION = "mpr_" + "1" * 24


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class DecidingStore(FakeStore):
    """The store's writers' port, with the owners' answers to proposals."""

    def __init__(self):
        super().__init__()
        self.decisions, self.decided = [], {}

    def __call__(self, url, headers, body, timeout, method="POST"):
        if url.endswith("/v1/mail/decisions") and method == "GET":
            self.calls.append((method, url, headers.get("Session-Tenant")))
            return 200, json.dumps({"decisions": self.decisions}).encode()
        if "/v1/mail/decisions/" in url and url.endswith("/done"):
            self.calls.append((method, url, headers.get("Session-Tenant")))
            self.decided[url.split("/")[-2]] = json.loads(body)
            return 200, b'{"status": "done"}'
        return super().__call__(url, headers, body, timeout, method)


class Proposals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = ActGmail()
        self.desk = make(self.tmp.name, self.fake)
        self.desk.read("example", "mail_thread", {"thread_id": THREAD})
        self.store = DecidingStore()
        self.ledger = ml.MailLedger(Relay(self.store, ""), self.desk)

    def report(self, **proposal):
        item = {"proposal_id": PROPOSAL, "thread_id": THREAD, "category": "newsletter", "label": "Ghosts/Newsletters", "archive": True, "cases": 3,
                "why": "3 of this sender's mails were newsletters: a filter could keep future ones out of the inbox", **proposal}
        return self.ledger.report("example", {"account": "default", "pass": "20261203T040000Z", "dry_run": False,
                                              "counts": {"seen": 1, "acted": 1, "would": 0, "needs_you": 0}, "would": [], "proposals": [item]})

    def test_a_proposal_goes_to_the_store_without_an_address(self):
        status, answer = self.report()
        self.assertEqual((status, answer["events"]), (200, 2), answer)
        proposed = self.store.events[-1]
        self.assertEqual(proposed["type"], "mail.proposed")
        self.assertEqual(proposed["source"]["key"], f"mail/default/proposed/{PROPOSAL}")
        self.assertEqual(proposed["payload"]["thread"], THREAD)
        self.assertNotIn("@", json.dumps(proposed))

    def test_a_proposal_is_checked(self):
        self.assertEqual(self.report(thread_id="b000000000000009")[0], 422, "a thread not handed to the keeper")
        self.assertEqual(self.report(label="INBOX")[0], 422, "only a Ghosts/ label")
        self.assertEqual(self.report(category="needs_reply")[0], 422)
        self.assertEqual(self.report(why="from bob@x.example")[0], 422, "never an address")
        self.assertEqual(self.report(sender="bob@x.example")[0], 422, "no other field")

    def test_answers_reach_the_keeper_and_how_they_went_reaches_the_store(self):
        self.store.decisions = [{"decision_id": DECISION, "proposal_id": PROPOSAL, "account": "default", "choice": "make", "thread": THREAD,
                                 "category": "newsletter", "label": "Ghosts/Newsletters", "archive": True, "decided_at": "2026-12-03T05:00:00Z"},
                                {"decision_id": "mpr_" + "2" * 24, "proposal_id": PROPOSAL, "account": "elsewhere", "choice": "make"}]
        status, answer = self.ledger.decisions("example", [])
        self.assertEqual(status, 200, answer)
        self.assertEqual([d["decision_id"] for d in answer["decisions"]], [DECISION], "only this business's mailboxes")
        self.assertNotIn("decided_at", answer["decisions"][0])
        status, answer = self.ledger.decisions("example", [{"decision_id": DECISION, "result": "done", "why": "filter made"}])
        self.assertEqual((status, answer["told"]), (200, 1))
        self.assertEqual(self.store.decided[DECISION], {"result": "done", "why": "filter made"})
        self.assertEqual(self.ledger.decisions("example", [{"decision_id": "x", "result": "done"}])[0], 400)

    def test_an_answer_wakes_a_waiting_keeper(self):
        self.desk.read("example", "mail_changes", {})          # the cursor starts
        self.assertFalse(self.desk.wait("example", 0.01)["new"])
        self.store.decisions = [{"decision_id": DECISION, "proposal_id": PROPOSAL, "account": "default", "choice": "not_now"}]
        self.ledger.undo_once(["example"])
        answer = self.desk.wait("example", 0.01)
        self.assertEqual((answer["new"], answer.get("decisions")), (True, True))
        self.assertFalse(self.desk.wait("example", 0.01)["new"], "once")


if __name__ == "__main__":
    unittest.main()
