"""Runs on Claude subscriptions two businesses share (holds.py `Spends`).
2026-12-15: Bromigos and NORTHWIND share four Claude accounts, and each planner
spent them blind to the other's starts; account 4 went from 24% to 88% of its
week in a day. Each broker records the Claude tokens it hands to runs by
subscription, serves them to its peers (GET /v1/spends on its holds port),
and tells its tick the other businesses' runs on its own accounts
(`/v1/lead/pending` `shared`), which the planner counts as in flight."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import holds  # noqa: E402
import test_holds  # noqa: E402
from test_holds import NOW, PEER_A  # noqa: E402


def setUpModule():
    test_holds.setUpModule()


class Shared(test_holds.Holds):
    def setUp(self):
        super().setUp()
        self.port_a = holds.HoldsPort(self.a.holds, log=lambda **f: None, clock=lambda: self.now, spends=self.a.spends)
        self.puller_b = holds.Puller(self.b.holds, (PEER_A,), self.b.hold_owners, log=lambda **f: None, clock=lambda: self.now,
                                     fetch=self.fetch_a, spends=self.b.spends, fetch_spends=self.spends_a)

    def spends_a(self, url):
        self.assertEqual(url, PEER_A)
        status, answer = self.port_a.handle("GET", "/v1/spends", {}, "192.0.2.34")
        self.assertEqual(status, 200)
        return json.dumps(answer).encode()

    def run_on(self, which, account, run):
        status, body = self.ticket(which, account, run=run)
        self.assertEqual(status, 200)
        status, answer = which.handle("POST", "/v1/redeem", {"authorization": f"Bearer {body['ticket']}"}, "")
        self.assertEqual(status, 200)
        return answer

    def test_the_other_business_sees_runs_on_the_shared_account_and_not_on_its_own(self):
        self.run_on(self.a, 1, "777001")      # a shared subscription
        self.now += 60
        self.run_on(self.a, 3, "777002")      # example's own subscription
        self.puller_b.pull_once()
        shared = self.pending(self.b).get("shared")
        self.assertEqual(shared, [{"account": 1, "at": holds.stamp(NOW)}])
        self.assertNotIn("shared", self.pending(self.a), "its own runs are its own planner's already")
        text = json.dumps(self.port_a.handle("GET", "/v1/spends", {}, "")[1])
        for token in (test_holds.POOL_ONE, test_holds.OWN_A):
            self.assertNotIn(token, text, "a key, never a token")

    def test_old_runs_are_forgotten_and_a_peer_without_spends_changes_nothing(self):
        self.run_on(self.a, 2, "777003")
        self.puller_b.pull_once()
        self.assertEqual([s["account"] for s in self.pending(self.b)["shared"]], [2])
        self.now += holds.SHARED_SECONDS + 1
        self.puller_b.pull_once()
        self.assertNotIn("shared", self.pending(self.b))
        # A peer from before spends answers 404: nothing is learned and nothing fails.
        self.puller_b.fetch_spends = lambda url: (_ for _ in ()).throw(OSError("status 404"))
        self.puller_b.pull_once()
        self.assertNotIn("shared", self.pending(self.b))


class Ready(Shared):
    """Research 1.4: how many tickets each company has waiting for a free
    place, so another company over its share leaves it the next start."""

    def tell(self, which, count, body=None):
        make = test_holds.tick_claims if which is self.a else test_holds.other_tick
        body = body if body is not None else json.dumps({"schema": 1, "ready": count}).encode()
        return which.handle("POST", "/v1/lead/ready", {"authorization": f"Bearer {self.fresh(make)}"}, "192.0.2.33", body)[0]

    def test_a_count_reaches_the_other_business_through_the_peer_and_never_a_name(self):
        self.assertEqual(self.tell(self.a, 7), 200)
        self.assertNotIn("others_ready", self.pending(self.b), "not pulled yet")
        self.puller_b.pull_once()
        self.assertEqual(self.pending(self.b)["others_ready"], [{"count": 7, "at": holds.stamp(NOW)}])
        self.assertNotIn("others_ready", self.pending(self.a), "its own count is its own")
        answer = self.port_a.handle("GET", "/v1/spends", {}, "")[1]
        self.assertEqual(answer["ready"], [{"count": 7, "at": holds.stamp(NOW)}])
        self.now += holds.READY_SECONDS + 1
        self.puller_b.pull_once()
        self.assertNotIn("others_ready", self.pending(self.b), "a count not said again lapses")

    def test_a_bad_count_is_refused(self):
        for body in (b'{"schema": 1, "ready": -1}', b'{"schema": 1, "ready": true}', b'{"schema": 1, "ready": 3, "who": "x"}', b"x"):
            self.assertEqual(self.tell(self.a, 0, body), 400, body)
        self.assertEqual(holds.parse_peer_ready(b'{"schema": 1, "spends": []}', NOW), [], "a peer from before it")


# The fixture only: test_holds' own tests run there, not again here.
for _name in [n for n in dir(test_holds.Holds) if n.startswith("test") and n not in Shared.__dict__]:
    setattr(Shared, _name, None)
for _name in [n for n in dir(Shared) if n.startswith("test") and n not in Ready.__dict__]:
    setattr(Ready, _name, None)


if __name__ == "__main__":
    unittest.main()
