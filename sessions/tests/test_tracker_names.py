"""A tracker project's display name in the store (docs/sessions.md, "The
tracker"): a Plane project's name and a Linear team's arrive on the
project's closing `tracker.synced` (`name`, at most 80 characters), are kept
in `tracker_project` and come back in `GET /v1/tracker`'s `projects`. A pass
that says no name keeps the store's answer `null`; a renamed project is
written, the same name again is `unchanged`.

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import tracker as K  # noqa: E402
import test_tracker as TT  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_tracker import PT, event, item  # noqa: E402

COUNTS = {"complete": True, "items": 1, "cycles": 0, "modules": 0, "timezone": PT}
LINEAR_ITEM = "99999999-9999-4999-8999-999999999991"


def linear_item(pass_="pass-1") -> dict:
    return event("tracker.item", {"item": LINEAR_ITEM, "ref": "ENG-7", "title": "Linear ENG-7", "state": "Todo", "group": "unstarted",
                                  "assignees": [], "link_only": True, "url": "https://linear.app/globex/issue/ENG-7"},
                 project="ENG", tracker="linear", pass_=pass_)


class NameCheckTest(unittest.TestCase):
    def setUp(self):
        self.tenant = S.Tenant("bromigos", ids.tenant_id("bromigos"), (), dict(S.DEFAULT_RETENTION))
        self.relay = S.Writer("broker", "relay", "/w", ("bromigos",))

    def test_a_name_is_taken_and_one_too_long_refused(self):
        for tracker, project, name in (("plane", "ACME", "Acme roadmap"), ("linear", "ENG", "Globex Engineering")):
            raw = event("tracker.synced", {**COUNTS, "name": name}, project=project, tracker=tracker)
            checked = S.check_event(raw, self.tenant, self.relay)
            self.assertEqual(checked.payload["name"], name)
            self.assertIsNone(K.check_payload(raw["type"], checked.payload, checked.anchor, checked.key, frozenset()))
        with self.assertRaises(S.Invalid) as caught:
            S.check_event(event("tracker.synced", {**COUNTS, "name": "x" * 81}), self.tenant, self.relay)
        self.assertTrue(caught.exception.reason.startswith("payload.name"), caught.exception.reason)

    def test_what_a_pass_says_includes_its_name_only_when_it_has_one(self):
        self.assertNotIn("name", K.said_of({**COUNTS, "pass": "p"}), "a pass from before names keeps the digest it had")
        self.assertEqual(K.said_of({**COUNTS, "name": "Acme roadmap", "pass": "p"})["name"], "Acme roadmap")


class NameStoreTest(TT.TrackerTest):
    """Runs only this file's own tests on the tracker's database case."""

    def projects(self) -> dict:
        status, answer = self.get("/v1/tracker?companies=bromigos")
        self.assertEqual(status, 200, answer)
        return {(p["tracker"], p["project"]): p.get("name") for p in answer["projects"]}

    def test_plane_and_linear_names_are_stored_and_read_back(self):
        sent = self.receipts([item(project="NAMED", ref="NAMED-1"), event("tracker.synced", {**COUNTS, "name": "Named roadmap"}, project="NAMED"),
                              linear_item(), event("tracker.synced", {**COUNTS, "name": "Globex Engineering"}, project="ENG", tracker="linear")])
        self.assertEqual([r["status"] for r in sent], ["appended"] * 4, sent)
        shown = self.projects()
        self.assertEqual((shown[("plane", "NAMED")], shown[("linear", "ENG")]), ("Named roadmap", "Globex Engineering"))
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            rows = dict(((t, p), n) for t, p, n in conn.execute(
                "SELECT tracker, project, name FROM tracker_project WHERE tenant_id = %s AND project IN ('NAMED', 'ENG')", (self.bromigos.id,)).fetchall())
        self.assertEqual(rows, {("plane", "NAMED"): "Named roadmap", ("linear", "ENG"): "Globex Engineering"})

    def test_a_rename_is_written_and_the_same_name_again_is_not(self):
        P = "RENAME"
        self.receipts([item(project=P, ref="RENAME-1"), event("tracker.synced", {**COUNTS, "name": "Old name"}, project=P)])
        again = self.receipts([item(project=P, ref="RENAME-1", pass_="pass-2"), event("tracker.synced", {**COUNTS, "name": "Old name"}, project=P, pass_="pass-2")])
        self.assertEqual([r["status"] for r in again], ["unchanged"] * 2, again)
        renamed = self.receipts([item(project=P, ref="RENAME-1", pass_="pass-3"), event("tracker.synced", {**COUNTS, "name": "New name"}, project=P, pass_="pass-3")])
        self.assertEqual([r["status"] for r in renamed], ["unchanged", "appended"], renamed)
        self.assertEqual(self.projects()[("plane", P)], "New name")

    def test_a_pass_without_a_name_reads_null(self):
        P = "NONAME"
        self.receipts([item(project=P, ref="NONAME-1"), event("tracker.synced", COUNTS, project=P)])
        self.assertIsNone(self.projects()[("plane", P)])
        self.assertIn(("plane", P), self.projects())


# The tracker's own tests run in test_tracker.py; here only this file's.
for _name in [n for n in vars(TT.TrackerTest) if n.startswith("test_")]:
    setattr(NameStoreTest, _name, None)
del _name

if __name__ == "__main__":
    unittest.main()
