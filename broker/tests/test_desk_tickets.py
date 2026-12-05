"""VECTOR's desk's tickets while the call is on (desktickets.py; docs/desk.md):
a desk's grant hands one over and the business's bell rings; the tick takes
the waiting ones by its identity token and reports what became of each; the
desk reads its own back. Any other grant, a fourth ticket, another ticket
under a used key, or a report of another shape is refused."""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import desktickets  # noqa: E402
import test_broker  # noqa: E402
from test_broker import sign, tick_claims  # noqa: E402
from test_session_grant import ANCHOR, SessionCase  # noqa: E402

TICKET = {"title": "Check the DMs every day", "why": "Nobody saw the DMs stop.", "acceptance": "A daily check runs.", "kind": "chore",
          "repo": "app", "size": 40, "evidence": ["https://example.org/call"]}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Queue(unittest.TestCase):
    def test_added_once_three_a_run_and_answered(self):
        q = desktickets.DeskTickets()
        self.assertEqual(q.add("example", "55", "1", ANCHOR, "1", TICKET, 100)[0], "queued")
        self.assertEqual(q.add("example", "55", "1", ANCHOR, "1", TICKET, 101)[0], "duplicate")
        self.assertEqual(q.add("example", "55", "1", ANCHOR, "1", dict(TICKET, title="Other"), 102)[0], "conflict")
        self.assertEqual(q.add("example", "55", "1", "lead:" + "e" * 32, "2", TICKET, 103)[0], "not_a_call", "only a call page's session")
        [waiting] = q.pending("example", 104)["tickets"]
        self.assertEqual((waiting["key"], waiting["anchor"], waiting["ticket"]["title"]), ("55.1/1", ANCHOR, "Check the DMs every day"))
        self.assertNotIn("made", waiting)
        self.assertEqual(q.record("example", [{"key": "55.1/1", "outcome": "recorded", "rule": None, "ref": None, "url": None,
                                               "made": "ghost/9/call/1"}], 105), 1)
        self.assertEqual(q.pending("example", 106)["tickets"][0]["made"], "ghost/9/call/1", "listed again, answered from its line")
        q.record("example", [{"key": "55.1/1", "outcome": "started", "rule": "start", "ref": "app#77", "url": None, "made": None}], 107)
        self.assertEqual(q.pending("example", 108)["tickets"], [])
        self.assertEqual(q.of_run("example", "55", "1"), [{"key": "1", "title": "Check the DMs every day", "state": "started", "rule": "start",
                                                           "ref": "app#77", "url": None}])
        self.assertEqual(q.of_run("other", "55", "1"), [], "a business sees its own")
        self.assertEqual(q.pending("example", 108 + desktickets.KEEP_SECONDS)["tickets"], [])

    def test_shapes(self):
        self.assertEqual(desktickets.parse_ticket(json.dumps({"key": "2", "ticket": TICKET}).encode()), ("2", TICKET))
        for bad in ({"key": "4", "ticket": TICKET}, {"key": 1, "ticket": TICKET}, {"key": "1", "ticket": "x"}, {"key": "1"},
                    {"key": "1", "ticket": {"title": "x" * 9000}}):
            self.assertIsNone(desktickets.parse_ticket(json.dumps(bad).encode()), bad)
        ok = {"results": [{"key": "55.1/1", "outcome": "recorded", "made": "ghost/9/call/1"}, {"key": "55.1/2", "outcome": "never", "rule": "shape"}]}
        self.assertEqual(len(desktickets.parse_results(json.dumps(ok).encode())), 2)
        for bad in ({"results": [{"key": "55.1/1", "outcome": "recorded"}]}, {"results": [{"key": "55.1/1", "outcome": "started", "made": "ghost/9/call/1"}]},
                    {"results": [{"key": "x", "outcome": "never"}]}, {"results": [{"key": "55.1/1", "outcome": "done"}]},
                    {"results": [{"key": "55.1/1", "outcome": "never", "url": "javascript:x"}]}):
            self.assertIsNone(desktickets.parse_results(json.dumps(bad).encode()), bad)


class Routes(SessionCase):
    def setUp(self):
        super().setUp()
        self.port.tickets, self.port.wakes = self.broker.desk_tickets, self.broker.wakes

    def grant_for(self, purpose):
        return self.broker.ghost_sessions.grants.issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, purpose=purpose)

    def test_a_desk_hands_one_over_the_bell_rings_and_it_reads_it_back(self):
        grant = self.grant_for("desk")
        status, answer = self.call("POST", "/v1/session/ticket", grant, {"key": "1", "ticket": TICKET})
        self.assertEqual((status, answer), (200, {"status": "queued", "key": "1"}))
        self.assertTrue(self.broker.wakes.take("example"), "the tick comes now")
        self.assertNotIn("Check the DMs", json.dumps(self.lines), "a ticket is never logged")
        status, mine = self.call("GET", "/v1/session/tickets", grant)
        self.assertEqual(mine["tickets"][0]["state"], "waiting")
        self.assertEqual(self.call("POST", "/v1/session/ticket", grant, {"key": "1", "ticket": dict(TICKET, title="Other")})[0], 409)
        self.assertEqual(self.call("POST", "/v1/session/ticket", grant, {"key": "4", "ticket": TICKET})[0], 400)

    def test_only_a_desks_grant(self):
        grant = self.grant_for("")
        self.assertEqual(self.call("POST", "/v1/session/ticket", grant, {"key": "1", "ticket": TICKET})[0], 404)
        self.assertEqual(self.call("POST", "/v1/session/ticket", None, {"key": "1", "ticket": TICKET})[0], 403)

    def test_the_tick_takes_them_and_reports(self):
        grant = self.grant_for("desk")
        self.call("POST", "/v1/session/ticket", grant, {"key": "1", "ticket": TICKET})
        self.broker.wakes.take("example")
        status, waiting = self.broker.handle("POST", "/v1/desk/tickets", {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.11", b"{}")
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual([t["key"] for t in waiting["tickets"]], ["7100001.1/1"])
        body = json.dumps({"results": [{"key": "7100001.1/1", "outcome": "recorded", "made": "ghost/9/call/1"}]}).encode()
        status, answer = self.broker.handle("POST", "/v1/desk/results", {"authorization": f"Bearer {sign(tick_claims(jti='t2'))}"}, "192.0.2.11", body)
        self.assertEqual((status, answer["results"]), (200, 1))
        self.assertEqual(self.call("GET", "/v1/session/tickets", grant)[1]["tickets"][0]["state"], "recorded")
        bad = self.broker.handle("POST", "/v1/desk/results", {"authorization": f"Bearer {sign(tick_claims(jti='t3'))}"}, "192.0.2.11", b'{"results": [1]}')
        self.assertEqual(bad[0], 400)
        self.assertEqual(self.broker.handle("POST", "/v1/desk/tickets", {}, "192.0.2.11", b"{}")[0], 403)

    def test_the_grant_keeps_its_purpose_across_a_restart(self):
        self.grant_for("desk")
        snapshot = self.broker.ghost_sessions.grants.snapshot(self.now)
        fresh = broker.SessionGrants()
        fresh.restore(json.loads(json.dumps(snapshot)), self.now)
        self.assertEqual({g.purpose for g in fresh._grants.values()}, {"desk"})


if __name__ == "__main__":
    unittest.main()
