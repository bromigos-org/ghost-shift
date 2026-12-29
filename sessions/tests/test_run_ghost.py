"""Which ghost a run is, known from its first call (docs/sessions.md, "The run's ghost"): a session the tick has not told of its
ghost yet gets the one on the engine's own start line for the ticket the broker's grant names. Never a run's word, never
another ticket's, and until it is known the answer says so and asks to come back. The database tests need a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import markers, sessionids as ids  # noqa: E402
from test_sessions import DSN, fleet_event  # noqa: E402

EDGE = {"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#1"}, "why": "It needs the new parser API."}
POST = {"key": "note-1", "target": {"kind": "company"}, "text": "The parser is fixed."}
ROUTES = (("/v1/ghost/edges", {}), ("/v1/ghost/edge", EDGE), ("/v1/ghost/post", POST),
          ("/v1/ghost/reaction", {"item": {"kind": "message", "id": "dir_" + "c" * 26}, "emoji": "2705", "on": True}),
          (f"/v1/ghost/directions/dir_{'c' * 26}/answer", {"key": "a-1", "text": "Done."}))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class RunGhost(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tenant = cls.config.tenants["bromigos"]
        for tenant in ("bromigos", "example-co"):
            status, answer = cls.relay(cls, "/v1/ledger/source", {"schema": 1, "ledger": "runs", "source": "dual", "writer": {"workflow": "tick.yml", "run": 9}}, tenant)
            assert status == 200, answer

    def relay(self, path, body, tenant="bromigos"):
        return self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": tenant}, "192.0.2.1", json.dumps(body).encode())[:2]

    def session(self, n):
        """A ticket's card as the tick opens it, with no ghost said."""
        event = fleet_event(type_="ticket.filed", key=f"{n}/1", anchor=f"github:42#{n}", payload={"repo": "app", "issue": n},
                            session={"anchor": f"github:42#{n}", "kind": "fleet_task", "title": f"Ticket {n}", "display": f"bromigos-org/app#{n}",
                                     "url": f"https://github.com/bromigos-org/app/issues/{n}"})
        self.assertEqual(self.post([event])[1]["receipts"][0]["status"], "appended")

    def start(self, n, ghost="builder", by="role", workflow="tick.yml", key="1", tenant="bromigos", kind="start", run=9):
        """A line of the Runs ledger, made by the engine's own code, written here first."""
        now = datetime.now(timezone.utc)
        line = markers.run_marker(kind, "app", n, markers.epoch_of(now), mode="new" if kind == "start" else "", run=run, ghost={"id": ghost, "assigned_by": by}) + f"\napp#{n}"
        body = {"schema": 1, "ledger": "runs", "writer": {"workflow": workflow, "run": run}, "lines": [
            {"key": "st-" + f"{n:x}{key}".rjust(32, "0"), "month": now.strftime("%Y-%m"), "body": line, "author": S.DIRECT_AUTHOR, "at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}]}
        if workflow != "tick.yml":
            spans = self.relay("/v1/ledger/source", {"schema": 1, "ledger": "runs", "source": "dual", "writer": {"workflow": "tick.yml", "run": 9}}, tenant)[1]["sources"]
            body["interval"] = {"source": "dual", "from": spans[-1]["from"]}
        answer = self.relay("/v1/ledger/lines", body, tenant)[1]
        self.assertEqual([r["result"] for r in answer["results"]], ["kept"], answer)

    def call(self, n, path="/v1/ghost/edges", body=None, ticket="", run="77.1"):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": f"github:42#{n}",
                   "session-as": "ghost", **({"session-run": run} if run else {}), **({} if ticket is None else {"session-ticket": ticket or f"app#{n}"})}
        return self.writer.handle("POST", path, headers, "192.0.2.5", json.dumps(body or {}).encode())[:2]

    def worn(self, n):
        return self.store.session(self.tenant, ids.session_id(self.tenant.id, f"github:42#{n}"))["ghost"]

    def test_the_first_call_puts_the_ghost_of_the_start_line_on_the_session(self):
        self.session(101)
        self.start(101, "designer")
        self.assertEqual(self.call(101), (200, {"schema": 1, "edges": []}))
        self.assertEqual({k: self.worn(101)[k] for k in ("id", "assigned_by")}, {"id": "designer", "assigned_by": "role"})
        self.assertEqual(self.call(101, "/v1/ghost/edge", EDGE)[1]["status"], "added")
        self.assertEqual(self.call(101, "/v1/ghost/post", POST)[0], 200)
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            events = conn.execute("SELECT seq, actor->>'id', payload->>'id' FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'ghost.assigned'",
                                  (self.tenant.id, ids.session_id(self.tenant.id, "github:42#101"))).fetchall()
        self.assertEqual([e[1:] for e in events], [("store", "designer")], "said once, by the store")
        # The tick's own word for the same start comes later: the first stands, and nothing is written twice.
        late = fleet_event(type_="ghost.assigned", key="101/2/ghost/1", anchor="github:42#101",
                           payload={"repo": "app", "issue": 101, "id": "designer", "roster": "public", "assigned_by": "role", "identity_version": "a" * 40})
        self.assertEqual(self.post([late])[1]["receipts"][0]["status"], "kept")

    def test_a_ghost_the_session_has_stands(self):
        self.session(102)
        self.post([fleet_event(type_="ghost.assigned", key="102/2/ghost/1", anchor="github:42#102",
                               payload={"repo": "app", "issue": 102, "id": "builder", "roster": "public", "assigned_by": "rotation", "identity_version": "a" * 40})])
        self.start(102, "designer")
        self.assertEqual(self.call(102)[0], 200)
        self.assertEqual(self.worn(102)["id"], "builder")

    def test_not_known_yet_is_said_and_is_no_refusal(self):
        self.session(103)
        for path, body in ROUTES:
            for ticket in (None, "app#103"):        # a broker from before the header, and one that sends it
                status, answer = self.call(103, path, body, ticket=ticket)
                self.assertEqual((status, answer["error"]["code"]), (409, "ghost_not_known_yet"), path)
                self.assertIn("ask again later", answer["error"]["message"])
        self.assertIsNone(self.worn(103), "a run nobody named a ghost for does nothing as one")

    def test_only_the_engines_own_start_line_of_this_ticket_names_it(self):
        self.session(104)
        self.start(105, "designer")                                       # another ticket's
        self.start(104, "designer", workflow="work.yml", key="2", run=5101)   # a run's own line
        self.start(104, "designer", tenant="example-co", key="3")         # another company's
        self.start(104, "designer", kind="handover", key="4")             # no start
        self.start(104, "nobody", key="5")                                # none of the cast
        self.assertEqual(self.call(104)[0], 409)
        self.assertEqual(self.call(104, ticket="app#0")[0], 400)
        self.assertEqual(self.call(104, ticket="app#104 ")[0], 400)
        self.assertIsNone(self.worn(104))
        self.start(104, "builder", key="6")
        self.assertEqual((self.call(104)[0], self.worn(104)["id"]), (200, "builder"))

    def test_the_newest_start_is_the_runs(self):
        self.session(106)
        self.start(106, "builder", key="1")
        self.start(106, "designer", by="handoff", key="2")
        self.assertEqual((self.call(106)[0], self.worn(106)["id"]), (200, "designer"))

    def test_a_start_the_tick_told_of_before_the_card_is_enough(self):
        self.start(107, "builder")
        self.assertEqual(self.call(107), (200, {"schema": 1, "edges": []}), "no card yet: no edges, and no refusal")
        self.session(107)
        self.assertEqual((self.call(107)[0], self.worn(107)["id"]), (200, "builder"))

    def test_a_store_that_is_busy_asks_to_be_asked_again(self):
        self.session(109)
        self.start(109, "builder")
        with self.store.pool.connection() as held, held.transaction():
            S.as_tenant(held, self.tenant.id)
            held.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (self.tenant.id,))
            with mock.patch.object(S, "as_tenant", side_effect=self.hurried(S.as_tenant)):
                status, answer = self.call(109, run=None)
        self.assertEqual((status, answer["error"]["code"]), (503, "unavailable"))
        self.assertEqual((self.call(109)[0], self.worn(109)["id"]), (200, "builder"))

    @staticmethod
    def hurried(as_tenant):
        def go(conn, *rest):
            as_tenant(conn, *rest)
            conn.execute("SET LOCAL statement_timeout = 200")
        return go

    def test_a_start_heard_of_late_opens_no_closed_session_again(self):
        self.session(108)
        merged = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
        at = lambda minutes: (merged + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        closed = lambda: self.store.session(self.tenant, ids.session_id(self.tenant.id, "github:42#108"))["closed_at"]  # noqa: E731
        self.post([fleet_event(type_="pr.merged", anchor="github:42#108", payload={"repo": "app", "pr": 10}, occurred_at=at(0),
                               source={"adapter": "gh-pr", "key": "pr/42/10/merged"})])
        self.assertIsNotNone(closed())
        started = lambda key, minutes: self.post([fleet_event(key=key, anchor="github:42#108", occurred_at=at(minutes),  # noqa: E731
                                                              payload={"repo": "app", "issue": 108, "mode": "new", "run_id": 555})])[1]["receipts"][0]["status"]
        self.assertEqual(started("108/7", -90), "appended", "it is kept")
        self.assertIsNotNone(closed(), "and the work stays closed")
        self.assertEqual(started("108/8", 30), "appended")
        self.assertIsNone(closed(), "work that goes on after the end opens it")

    def test_starts_heard_of_days_late_stand_in_their_place_and_tell_nobody(self):
        """The starts of a day and more that never reached the store (2026-12-24) come all at once: the card shows each attempt at its
        own time, before the ones after it, and no person gets a notice, a push or a message outside for them."""
        merged = datetime.now(timezone.utc) - timedelta(hours=2)
        at = lambda minutes: (merged + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        anchor, session_id = "github:42#110", ids.session_id(self.tenant.id, "github:42#110")
        session = {"anchor": anchor, "kind": "fleet_task", "title": "Ticket 110", "origin": "lead"}      # asked for: its end is told
        maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: None)

        def told():
            maker.process(self.tenant)
            maker.outbox(self.tenant)
            with self.store.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, self.tenant.id)
                return tuple(conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id = %s", (self.tenant.id,)).fetchone()[0]
                             for table in ("notice", "notify_out", "direction"))

        first = told()
        done = [fleet_event(type_="attempt.finished", anchor=anchor, session=session, occurred_at=at(-10), payload={"repo": "app", "issue": 110, "run_id": 602},
                            attempt={"native": "ghrun:602"}, key="110/9"),
                fleet_event(type_="pr.merged", anchor=anchor, session=session, payload={"repo": "app", "pr": 11}, occurred_at=at(0),
                            source={"adapter": "gh-pr", "key": "pr/42/11/merged"})]
        self.assertEqual([r["status"] for r in self.post(done)[1]["receipts"]], ["appended"] * 2)
        before = told()
        self.assertGreater(before[0], first[0], "the end itself is told, so what follows would be seen")
        late = [fleet_event(key=f"1/{10 ** 15 + n}", anchor=anchor, session=session, occurred_at=at(minutes), attempt={"native": f"ghrun:{run}", "mode": mode},
                            payload={"repo": "app", "issue": 110, "mode": mode, "number": n, "run_id": run, "workflow": "work", "kind": "start"})
                for n, (run, minutes, mode) in enumerate(((601, -1500, "new"), (602, -90, "fix")), 1)]
        late.append(fleet_event(type_="ghost.assigned", key=f"1/{10 ** 15 + 1}/ghost/1", anchor=anchor, session=session, occurred_at=at(-1500), payload={
            "repo": "app", "issue": 110, "id": "builder", "roster": "public", "assigned_by": "role", "identity_version": "a" * 40}))
        self.assertEqual([r["status"] for r in self.post(late)[1]["receipts"]], ["appended"] * 3)
        self.assertEqual(told(), before, "no notice, nothing outside, no post")
        card = self.store.session(self.tenant, session_id)
        self.assertEqual([(a["native"], a["started_at"], a["ended_at"]) for a in card["attempts"]],
                         [("ghrun:601", at(-1500), None), ("ghrun:602", at(-90), at(-10))])
        self.assertIsNone(card["attempts"][0]["previous_attempt_id"], "nothing came before the first")
        self.assertEqual((card["closed_at"], card["ghost"]["id"]), (at(0), "builder"))

    def test_the_first_word_of_a_run_may_be_its_ghost(self):
        """`ghost.assigned` names a run and no time of it. When it is the first the store hears of that run, the run stands where the
        event does: after what began before it. (2026-12-26: a name nothing defined refused the whole batch, and the tick with it.)"""
        anchor, session_id = "github:42#111", ids.session_id(self.tenant.id, "github:42#111")
        now = datetime.now(timezone.utc)
        at = lambda minutes: (now + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        run = lambda n, minutes: fleet_event(key=f"111/{n}", anchor=anchor, occurred_at=at(minutes), attempt={"native": f"ghrun:{n}", "mode": "new"},  # noqa: E731
                                             payload={"repo": "app", "issue": 111, "mode": "new", "run_id": n})
        first = fleet_event(type_="ghost.assigned", key="111/702/ghost/1", anchor=anchor, occurred_at=at(-60), attempt={"native": "ghrun:702"}, payload={
            "repo": "app", "issue": 111, "id": "builder", "roster": "public", "assigned_by": "role", "identity_version": "a" * 40})
        status, answer = self.post([run(701, -90), run(703, -30), first])[:2]
        self.assertEqual((status, [r["status"] for r in answer.get("receipts", [])]), (200, ["appended"] * 3), answer)
        attempts = {a["native"]: a for a in self.store.session(self.tenant, session_id)["attempts"]}
        self.assertEqual((attempts["ghrun:702"]["started_at"], attempts["ghrun:702"]["previous_attempt_id"]),
                         (None, ids.attempt_id(self.tenant.id, session_id, "ghrun:701")))
        self.assertEqual(self.post([run(702, -60)])[1]["receipts"][0]["status"], "appended")
        attempts = {a["native"]: a for a in self.store.session(self.tenant, session_id)["attempts"]}
        self.assertEqual(attempts["ghrun:702"]["started_at"], at(-60), "its start, heard of after")


if __name__ == "__main__":
    unittest.main()
