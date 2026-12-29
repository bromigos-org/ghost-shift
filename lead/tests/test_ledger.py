"""The commitments ledger (lead/ledger.py; docs/lead.md, "The commitments
ledger"): a promise is written at once with its id, a generic update never
closes it, only `close` does and only with evidence, and the turn's recap is
rendered from the open records by code.

    python3 -m unittest discover -s lead/tests -p test_ledger.py -v
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ledger  # noqa: E402
import test_lead  # noqa: E402
import test_work_request  # noqa: E402
from test_lead import INTAKE_TOKEN  # noqa: E402
from test_work_request import DRAFT, FEED_URL  # noqa: E402


class Ledger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "ledger.jsonl")
        self.ledger = ledger.Ledger(self.path, clock=lambda: 1800000000.0)

    def events(self) -> list:
        with open(self.path, encoding="ascii") as handle:
            return [json.loads(line) for line in handle]

    def test_a_promise_is_on_disk_at_once_with_its_id(self):
        first = self.ledger.promise("Release notes by Friday", source="$m1:brodec.ai", due="2027-01-15")
        second = self.ledger.promise("Fix the pricing page", source="$m2:brodec.ai")
        self.assertEqual((first, second), ("L-1", "L-2"))
        self.assertEqual([(e["event"], e["id"]) for e in self.events()], [("opened", "L-1"), ("opened", "L-2")])
        self.assertEqual(self.ledger.promise("Release notes, said again", source="$m1:brodec.ai"), "L-1", "the same message's promise once")
        with self.assertRaises(ledger.LedgerError):
            self.ledger.promise("   ")

    def test_a_generic_update_never_closes_a_record(self):
        ident = self.ledger.promise("Release notes by Friday")
        for fields in ({"state": "kept"}, {"state": "closed"}, {"status": "done"}, {"state": "dropped", "what": "x"}):
            with self.subTest(fields), self.assertRaises(ledger.ClosedByUpdate):
                self.ledger.update(ident, **fields)
        with self.assertRaises(ledger.LedgerError):
            self.ledger.update(ident, evidence="merged")
        self.assertEqual(self.ledger.get(ident)["state"], "open")
        self.assertEqual([e["event"] for e in self.events()], ["opened"], "a refused update writes nothing")
        changed = self.ledger.update(ident, what="Release notes by Thursday", due="2027-01-14")
        self.assertEqual((changed["what"], changed["due"], changed["state"]), ("Release notes by Thursday", "2027-01-14", "open"))

    def test_only_close_closes_and_only_with_evidence(self):
        ident = self.ledger.promise("Release notes by Friday")
        with self.assertRaises(ledger.LedgerError):
            self.ledger.close(ident, "  ")
        with self.assertRaises(ledger.LedgerError):
            self.ledger.close(ident, "posted", state="open")
        closed = self.ledger.close(ident, "posted: https://example.org/notes")
        self.assertEqual((closed["state"], closed["evidence"]), ("kept", "posted: https://example.org/notes"))
        with self.assertRaises(ledger.LedgerError):
            self.ledger.close(ident, "again")
        with self.assertRaises(ledger.LedgerError):
            self.ledger.update(ident, what="reopened by an edit")
        with self.assertRaises(ledger.LedgerError):
            self.ledger.close("L-99", "no such record")

    def test_a_restart_reads_the_same_records_back(self):
        kept = self.ledger.promise("Release notes by Friday")
        self.ledger.promise("Fix the pricing page")
        self.ledger.close(kept, "posted")
        again = ledger.Ledger(self.path)
        self.assertEqual([r["id"] for r in again.open_records()], ["L-2"])
        self.assertEqual(again.get(kept)["state"], "kept")
        self.assertEqual(again.promise("A third"), "L-3", "ids are never reused")

    def test_the_recap_cites_the_open_ids_oldest_first(self):
        self.assertEqual(self.ledger.recap(), "Open promises: none.")
        for n in range(1, 8):
            self.ledger.promise(f"Promise {n}", due="2027-01-15" if n == 1 else "")
        self.ledger.close("L-2", "done")
        self.assertEqual(self.ledger.recap(limit=3), "Open promises: L-1 Promise 1 (due 2027-01-15); L-3 Promise 3; L-4 Promise 4; and 3 more.")


class FollowedWork(test_work_request.MakesWork, test_lead.Base):
    """A request the lead follows is a promise on the ledger at once; its last
    step closes it, by code, with the step as the evidence."""

    # The stand-ins of test_work_request's Steps, without running its tests again.
    feed = test_work_request.Steps.feed
    report = test_work_request.Steps.report
    answer_broker = test_work_request.Steps.answer_broker

    def test_a_followed_request_opens_a_promise_and_going_live_keeps_it(self):
        self.make_work()
        (record,) = self.lead.ledger.open_records()
        self.assertEqual((record["id"], record["what"], record["source"]), ("L-1", DRAFT["title"], "$request:brodec.ai"))
        self.report(1, self.taken[0]["request_id"], "filed", "tracker_items", ref="EX-12")
        self.assertEqual(self.lead.promises()["recap"], f"Open promises: L-1 {DRAFT['title']}.")
        entry = {"repo": "site", "issue": 9, "plane_url": f"{FEED_URL}EX-12/", "pr": 15, "pr_url": "https://github.com/example-org/site/pull/15"}
        self.status_feed = self.feed(recent=[dict(entry, outcome="merged", flow_step="live")])
        self.lead.follow_feed_once()
        closed = self.lead.ledger.get("L-1")
        self.assertEqual(closed["state"], "kept")
        self.assertTrue(closed["evidence"].startswith("live: "), closed["evidence"])
        self.assertEqual(self.lead.promises(), {"schema": 1, "open": [], "recap": "Open promises: none."})

    def test_a_refiled_ask_stays_one_promise_and_not_filed_drops_it(self):
        self.make_work()
        self.report(1, self.taken[0]["request_id"], "never", "tracker-items-off")
        self.assertEqual(len(self.taken), 2, "refiled as a proposal")
        self.assertEqual([r["id"] for r in self.lead.ledger.open_records()], ["L-1"])
        self.report(2, self.taken[1]["request_id"], "never", "tracker-items.proposals_per_day")
        self.assertEqual(self.lead.ledger.get("L-1")["state"], "dropped")

    def test_a_restart_keeps_the_promise(self):
        self.make_work()
        self.assertEqual([r["id"] for r in self.make().ledger.open_records()], ["L-1"])


class Http(test_lead.HttpCase):
    def test_the_promises_need_the_bridges_token(self):
        self.lead.ledger.promise("Release notes by Friday")
        status, body = self.call("GET", "/v1/promises", token=INTAKE_TOKEN)
        self.assertEqual((status, [r["id"] for r in body["open"]], body["recap"]), (200, ["L-1"], "Open promises: L-1 Release notes by Friday."))
        for token in ("", "wrong-token-" + "w" * 40):
            self.assertEqual(self.call("GET", "/v1/promises", token=token), (403, {"error": "forbidden"}))


if __name__ == "__main__":
    unittest.main()
