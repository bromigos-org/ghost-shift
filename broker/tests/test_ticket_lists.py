"""When the session store last took a company's ticket list, by the store's own
receipts as the relay passes them (broker.py `TicketLists`)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402

KEY = "tracker/plane/BROMI/synced/" + "a" * 64


def batch(*events):
    return json.dumps({"schema": 1, "events": [{"type": t, "source": {"adapter": "tracker", "key": k}} for t, k in events]}).encode()


class Lists(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.lists = broker.TicketLists(clock=lambda: self.now)

    def one(self):
        (found,) = self.lists.observed("bromigos", True)["lists"]
        return found

    def test_a_taken_pass_then_refused_ones(self):
        body = batch(("tracker.item", "tracker/plane/BROMI/item/x/" + "b" * 64), ("tracker.synced", KEY))
        for status in ("appended", "unchanged", "duplicate"):
            self.now += 60
            self.lists.note("bromigos", body, [{"status": "appended"}, {"status": status}])
            self.assertEqual((self.one()["synced_at"], self.one()["reason"]), (broker._utc(self.now), None))
        taken = self.now
        self.now += 900
        self.lists.note("bromigos", body, [{"status": "unchanged"}, {"status": "conflict", "reason": "same_key_other_content"}])
        found = self.one()
        self.assertEqual((found["synced_at"], found["refused_at"], found["reason"]), (broker._utc(taken), broker._utc(self.now), "same_key_other_content"))
        self.assertEqual(self.lists.observed("northwind", True)["lists"], [], "each company its own")

    def test_anything_else_says_nothing(self):
        for body, receipts in ((batch(("tracker.item", KEY)), [{"status": "appended"}]), (batch(("tracker.synced", "other")), [{"status": "appended"}]),
                               (b'not json "tracker.synced"', []), (batch(("tracker.synced", KEY)), [])):
            self.lists.note("bromigos", body, receipts)
        self.assertEqual(self.lists.observed("bromigos", False), {"schema": 1, "now": broker._utc(self.now), "since": broker._utc(self.now), "expected": False, "lists": []})

    def send(self, word, complete, *entries):
        """One pass: its entries as (id, ref, receipt), then its closing record."""
        events = [{"type": "tracker.item", "source": {"adapter": "tracker", "key": f"tracker/plane/BROMI/item/{n}/" + "b" * 64},
                   "payload": {"ref": ref, "pass": word}} for n, ref, _ in entries]
        self.lists.note("bromigos", json.dumps({"events": events}).encode(), [receipt for *_, receipt in entries])
        closing = [{"type": "tracker.synced", "source": {"adapter": "tracker", "key": KEY}, "payload": {"pass": word, "complete": complete}}]
        self.lists.note("bromigos", json.dumps({"events": closing}).encode(), [{"status": "appended"}])
        return self.one()

    def test_a_pass_that_is_never_whole_says_since_when_and_what_was_refused(self):
        bad, good = {"status": "refused", "reason": "payload_key_not_allowed:the_owners_words"}, {"status": "unchanged"}
        started = self.now
        found = self.send("p1", False, ("x", "ticket 7", bad), ("y", "ticket 8", bad), ("z", "ticket 9", good))
        self.assertEqual((found["not_whole_since"], found["entries_refused"]), (broker._utc(started), 2))
        self.now += 600
        found = self.send("p2", False, ("x", "ticket 7", bad), ("z", "ticket 9", good))
        self.assertEqual(found["synced_at"], broker._utc(self.now), "it is fresh all the same")
        self.assertEqual(found["not_whole_since"], broker._utc(started), "since the first of them")
        self.assertEqual(found["refused_entries"], [{"ref": "ticket 7", "what": "item", "reason": "payload_key_not_allowed"}], "ticket 8 is not named any more")
        found = self.send("p3", True, ("x", "ticket 7", good))
        self.assertEqual((found["not_whole_since"], found["entries_refused"], found["refused_entries"]), (None, 0, []))

    def test_a_ticket_taken_when_sent_again_is_not_refused(self):
        self.lists.note("bromigos", json.dumps({"events": [{"type": "tracker.item", "payload": {"ref": "ticket 7", "pass": "p1"}, "source": {
            "key": "tracker/plane/BROMI/item/x/" + "c" * 64}}]}).encode(), [{"status": "refused", "reason": "payload_key_not_allowed:filed"}])
        self.assertEqual(self.lists.observed("bromigos", True)["lists"], [], "no pass closed yet")
        self.assertEqual(self.send("p1", False, ("x", "ticket 7", {"status": "appended"}))["refused_entries"], [])

    def test_every_refusal_of_a_pass_is_counted_and_the_next_pass_has_its_own(self):
        refused = {"status": "refused", "reason": "payload_key_not_allowed:filed"}
        for word, first in (("p1", 1), ("p2", 5000)):
            found = self.send(word, False, *((f"n{n}", f"BROMI-{n}", refused) for n in range(first, first + 2700)))
            self.assertEqual((found["entries_refused"], len(found["refused_entries"])), (2700, 5))
            self.assertEqual(found["refused_entries"][0], {"ref": f"BROMI-{first}", "what": "item", "reason": "payload_key_not_allowed:filed"})

    def test_two_passes_at_once_keep_their_own_refusals(self):
        def entry(word, status):
            body = {"events": [{"type": "tracker.item", "payload": {"ref": "ticket 7", "pass": word}, "source": {"key": "tracker/plane/BROMI/item/x/" + "c" * 64}}]}
            self.lists.note("bromigos", json.dumps(body).encode(), [{"status": status, "reason": "x"}])
        entry("p1", "refused")
        entry("p2", "unchanged")
        self.assertEqual(self.send("p2", True)["entries_refused"], 0)
        self.assertEqual(self.send("p1", False)["entries_refused"], 1)
        for n in range(9):
            entry(f"never-closed-{n}", "refused")
        self.assertEqual(self.one()["entries_refused"], 1, "a pass still coming in says nothing yet")
        self.assertLessEqual(len(self.lists._seen["bromigos"]["plane", "BROMI"]["open"]), broker.MAX_LIST_PASSES)


if __name__ == "__main__":
    unittest.main()
