"""A saved page reopens with a fresh aggregate (ticket 1281, control#3446, as
VECTOR narrowed it; docs/pages.md, "Sources" and "Recall and edit").

The proof, before meeting-agent creation or any other page feature is built
on it: a saved sandbox page (fixtures/sandbox_aggregate_page.json) with one
aggregate widget, a `number` over the store's own `store.stats` (pull
requests merged in the last 7 days), opened by a member of the company:

1. Seven synthetic pull requests have merged: the page shows 7.
2. Two more merge: the source's value is now 9.
3. The same page, reopened by its id once the store's one-minute statistics
   cache has passed (sessions/stats.py `Cache`, on a clock this test moves),
   shows 9, and is still the version that was saved.
4. No customer record is read on the way: the store computes `store.stats`
   from its own events, and the account broker, the only thing that reads
   the business's admin system for a page (broker/pagereads.py), is asked
   for nothing (`POST /v1/pages/wanted` lists no source) although its
   registry lists an admin source over customers. The control test shows
   that a widget over that admin source would be on that list.

What is real: the session store (sessions/sessions.py, its readers' and
writers' ports over a Postgres), its page routes and its statistics. What
is synthetic: the company (the test configuration's `bromigos`, in a
throwaway database) and its merged pull requests, written as the tick and
the relay write them (test_sessions.py `fleet_event`).

The fixture test runs anywhere; the database tests need a Postgres
(SESSIONS_TEST_DSN), as CI's sessions workflow gives it. With
SESSIONS_REQUIRE_DB=1 and no database, this file fails instead of skipping.

    python3 -m unittest discover -s sessions/tests -p test_page_reopen_fresh.py -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import stats  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, OWNER, REQUIRE_DB, fleet_event  # noqa: E402

FIXTURE = os.path.join(HERE, "fixtures", "sandbox_aggregate_page.json")
SEND = ("openid", "lab:read", "ghosts:send")
READ = ("openid", "lab:read")

# An admin source over the business's customers, as the broker's registry
# lists it (broker/pagereads.py `registry`: names and keys, never a value).
CUSTOMERS = {"name": "admin.customer_counts", "params": {"days": 7}}
REGISTRY = [{"name": CUSTOMERS["name"], "about": "Customers active in the window", "params": {"days": [7, 30]},
             "keys": ["customers", "previous", "days"], "every": 300, "audience": "members", "min_group": 0}]


def fixture() -> dict:
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)


class FixtureTest(unittest.TestCase):
    """The saved sandbox page: one aggregate widget over the store's own source."""

    def test_the_fixture_is_one_store_aggregate(self):
        page = fixture()
        # As the store checks a person's save (sessions/pages.py `check_save`).
        save = P.check_save({**page, "key": "0" * 31 + "1"}, lambda text: text)
        [widget] = save["declaration"]["widgets"]
        self.assertEqual((widget["kind"], widget["source"]["name"]), ("number", "store.stats"))
        # A store source, computed by the store itself: never one the broker reads from the admin system.
        self.assertIn(widget["source"]["name"], P.STORE_SOURCES)
        self.assertTrue(P.is_local(widget["source"]["name"]))
        self.assertFalse(P.is_local(CUSTOMERS["name"]))
        # A number shows one figure, the count, and never the merged rows themselves.
        self.assertEqual(P.apply_map(widget, {"landed": {"merged": {"count": 7, "items": [{"title": "x"}]}}})["value"], 7)


class SandboxCase(T.DatabaseCase):
    """A throwaway store for the sandbox company, with what a member and the broker would ask of it."""

    # Not T.DatabaseCase's skip without a database: setUpClass decides, so that
    # with SESSIONS_REQUIRE_DB=1 and no database the reopen tests themselves
    # error instead of being reported skipped.
    __unittest_skip__ = False

    @classmethod
    def setUpClass(cls):
        if not DSN:
            if REQUIRE_DB:
                raise RuntimeError("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the page reopen tests did not run")
            raise unittest.SkipTest("SESSIONS_TEST_DSN is not set")
        super().setUpClass()
        cls.next_pr = 9700

    def setUp(self):
        # The store's statistics cache (stats.CACHE_SECONDS), on a clock this test moves.
        self.clock = [0.0]
        self.reader.stats_cache = stats.Cache(clock=lambda: self.clock[0])

    def merge(self, count: int):
        """`count` synthetic pull requests merge, as the tick and the relay write them."""
        at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
        stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        events = []
        for _ in range(count):
            n = type(self).next_pr = type(self).next_pr + 1
            events.append(fleet_event(key=f"{n}/1", anchor=f"github:42#{n}", occurred_at=stamp))
            pr = fleet_event("pr.merged", key=f"pr/42/{n}/merged", anchor=f"github:42#{n}", occurred_at=stamp,
                             payload={"repo": "app", "pr": n, "title": f"Change {n}", "display": f"bromigos-org/app#{n}",
                                      "url": f"https://github.com/bromigos-org/app/pull/{n}"})
            pr["source"]["adapter"] = "gh-pr"
            events.append(pr)
        status, answer = self.post(events)
        self.assertEqual(status, 200, answer)
        self.assertTrue(all(r["status"] == "appended" for r in answer["receipts"]), answer)

    def person(self, method, path, body=None, scp=SEND):
        """A member of the company, signed in with their own token."""
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def broker(self, path, body):
        """The account broker's relay (broker/pagereads.py): what pages want read, and its registry."""
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        answer = self.writer.handle("POST", path, headers, "192.0.2.5", json.dumps(body).encode())
        return answer[0], answer[1]

    def broker_asked(self) -> list:
        status, wanted = self.broker("/v1/pages/wanted", {})
        self.assertEqual(status, 200, wanted)
        return [(d["source"], d["params"]) for d in wanted["due"]]

    def save(self, page: dict, n: int) -> str:
        status, saved = self.person("POST", "/v1/t/bromigos/pages", {**page, "key": f"{n:032x}"})
        self.assertEqual((status, saved.get("version")), (200, 1), saved)
        return saved["page_id"]

    def reopen(self, pid: str) -> dict:
        """Open the page as a member: its saved declaration, then its live figures, as every view draws them."""
        status, opened = self.person("GET", f"/v1/t/bromigos/pages/{pid}", scp=READ)
        self.assertEqual(status, 200, opened)
        self.assertEqual(opened["version"], 1, "reopening reads the page, it does not save a new version")
        status, live = self.person("GET", f"/v1/t/bromigos/pages/{pid}/live", scp=READ)
        self.assertEqual(status, 200, live)
        [widget] = live["widgets"]
        self.assertEqual((widget["id"], widget["reading"]["state"]), ("merged", "ok"), widget)
        return widget["reading"]["data"]


class ReopenFreshTest(SandboxCase):
    def test_reopening_the_saved_page_shows_the_new_aggregate(self):
        # The broker's registry lists an admin source over customers: it could be asked to read one.
        status, taken = self.broker("/v1/pages/readings", {"schema": 1, "registry": REGISTRY, "readings": []})
        self.assertEqual(status, 200, taken)

        self.merge(7)
        pid = self.save(fixture(), 801)
        self.assertEqual(self.reopen(pid)["value"], 7)
        self.assertEqual(self.broker_asked(), [], "the page asks the broker to read nothing")

        # The synthetic source changes: two more merge, so it counts 9.
        self.merge(2)
        # Reopened once the statistics' minute has passed: the new value.
        self.clock[0] += stats.CACHE_SECONDS + 1
        self.assertEqual(self.reopen(pid)["value"], 9)
        self.assertEqual(self.broker_asked(), [], "reopening asks the broker to read nothing")


class AdminSourceControlTest(SandboxCase):
    """In its own database, so its admin page is never open while the reopen test asks the broker."""

    def test_an_admin_source_would_be_asked_of_the_broker(self):
        # The control: an empty list above means something only if a page over the admin source would be on it.
        status, taken = self.broker("/v1/pages/readings", {"schema": 1, "registry": REGISTRY, "readings": []})
        self.assertEqual(status, 200, taken)
        page = fixture()
        page["name"] = "sandbox-customers-week"
        page["widgets"][0].update(source=CUSTOMERS, every=300, map={"value": "customers"})
        pid = self.save(page, 802)
        self.assertEqual(self.person("GET", f"/v1/t/bromigos/pages/{pid}/live", scp=READ)[0], 200)
        self.assertIn((CUSTOMERS["name"], CUSTOMERS["params"]), self.broker_asked())


if __name__ == "__main__":
    unittest.main()
