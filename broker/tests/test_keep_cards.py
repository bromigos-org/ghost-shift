"""The card keeper, the broker's side (docs/lead.md, "Keeping the cards true";
broker.py `PlaneDesk._keep`, `parse_lead_request`): the owner's open items
and intake proposals listed when the tick asks, a few texts in turn, the
items finished or cancelled lately, and the lead's `keep` request taken in
exactly its shape.

The stand-in Plane of test_groom_backlog.py, with an intake."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_groom_backlog as g  # noqa: E402

OWNER_LANE, COORD_LANE = "33333333-3333-4333-8333-000000000009", "33333333-3333-4333-8333-000000000008"


class Plane(g.Plane):
    def __init__(self):
        super().__init__()
        self.labels.update({OWNER_LANE: "needs-owner", COORD_LANE: "for:coordinator"})
        self.intake = []

    def __call__(self, method, url, headers, body, timeout):
        path = url.split("/api/v1/workspaces/acme/", 1)[1]
        route = path.partition("?")[0]
        if route == f"projects/{g.PROJECT}/intake-issues/" and method == "GET":
            self.calls.append((method, route, ""))
            return 200, json.dumps({"results": self.intake, "next_page_results": False}).encode()
        return super().__call__(method, url, headers, body, timeout)


class Keep(unittest.TestCase):
    items = g.Backlog.items

    def setUp(self):
        g.Backlog.setUp(self)
        self.plane = Plane()
        self.desk._send = self.plane

    def test_the_request(self):
        def parse(**extra):
            return broker.parse_plane_items_request(json.dumps({"projects": ["ACME"], "label": "ghost-ready", **extra}).encode())
        self.assertEqual(parse(keep=True, offset=8)[2], {"accounts": {}, "start": (), "intake": False, "keep": True, "offset": 8})
        self.assertEqual(parse(keep=False)[2], {"accounts": {}, "start": (), "intake": False})
        self.assertIsNone(parse(keep="yes"))

    def test_the_owners_cards_and_what_closed(self):
        self.plane.add(1, labels=[OWNER_LANE])                       # the owner's: listed, its text read
        self.plane.add(2, labels=[OWNER_LANE, COORD_LANE])           # another lane too: not his
        self.plane.add(3)                                            # nobody's lane: not a card
        self.plane.add(4, state=g.DONE, updated=g.RECENT)            # finished lately
        self.plane.add(5, state=g.DONE, updated=g.OLD)               # finished long ago
        self.plane.intake = [{"status": -2, "issue_detail": {"id": g.wid(6), "sequence_id": 6, "name": "A proposal", "labels": [],
                                                              "created_at": g.RECENT, "updated_at": g.RECENT}},
                             {"status": 1, "issue_detail": {"id": g.wid(7), "sequence_id": 7, "name": "Accepted", "labels": []}},
                             {"status": -2, "issue_detail": {"id": g.wid(8), "sequence_id": 8, "name": "The lead's", "labels": [g.LEAD_LANE]}}]
        document = self.items(keep=True)
        self.assertIs(document["keep"], True)
        (project,) = document["projects"]
        cards = {c["ref"]: c for c in project["keep"]["cards"]}
        self.assertEqual(sorted(cards), ["ACME-1", "ACME-6"])
        self.assertEqual((cards["ACME-1"]["intake"], cards["ACME-6"]["intake"], cards["ACME-1"]["group"]), (False, True, "unstarted"))
        self.assertEqual(cards["ACME-1"]["description_html"], "<p>Text of 1.</p>")
        self.assertEqual([c["ref"] for c in project["keep"]["closed"]], ["ACME-4"])
        self.assertNotIn("backlog", project, "the backlog only when asked")

    def test_without_keep_nothing_changes(self):
        self.plane.add(1, labels=[OWNER_LANE])
        (project,) = self.items()["projects"]
        self.assertNotIn("keep", project)

    def test_the_keep_request(self):
        request = {"request_id": "d" * 32, "business": "example", "kind": "keep", "repo": "", "title": "Card ACME-1: Item 1", "body": "Shipped in app#4.",
                   "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_keep", "quote": "Card ACME-1"},
                   "agreement": "agreed", "decided_at": "2026-11-30T20:00:00Z", "target": "keep", "key": "keep/ACME-1/20261130T18", "decision": "done",
                   "evidence": "app#4", "lane": ""}
        self.assertIsNotNone(broker.parse_lead_request(json.dumps(request).encode(), "example"))
        self.assertIsNotNone(broker.parse_lead_request(json.dumps({**request, "decision": "agent", "evidence": "", "lane": "coordinator"}).encode(), "example"))
        for bad in ({"evidence": ""}, {"decision": "owner"}, {"decision": "agent", "evidence": ""}, {"lane": "lead"}, {"repo": "app"},
                    {"key": "keep/ACME-1/today"}, {"agreement": "split"}):
            self.assertIsNone(broker.parse_lead_request(json.dumps({**request, **bad}).encode(), "example"), bad)


if __name__ == "__main__":
    unittest.main()
