"""The session store's side of the session store's run (docs/sessions.md,
"The session store's run"): the tick's session step, out of the tick, keeps
its cursor here (the newest tick marker `wakes/tick/<run id>` the store
holds, asked through `/v1/held`), and relies on the store keeping each key
once. Needs a Postgres (SESSIONS_TEST_DSN).

  * A run that died after sending half a tick, and the next run sending all
    of it again: the first half `duplicate`, the rest `appended`, each key
    once in the log.
  * Two runs that overlap, sending the same events in any interleaving: each
    key once.
  * A tick's feed state older than the state a session shows (an overlap,
    one run late) is not shown as now.
  * The tick markers, and only they, are asked about with the adapter `wakes`."""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_feedback as F  # noqa: E402
from test_sessions import DSN, fleet_event  # noqa: E402

from agentlib import wakes  # noqa: E402  (the tick's own marker, as session_tick.py makes it)


class KeysBeingFetched(unittest.TestCase):
    """A store that had just started answered two people-port reads
    `unavailable` (signing_keys_unavailable) in the very second it fetched the
    sign-in keys (2 December 2026, after lab #416): the second request
    found the first one's fetch under way and the keys not there yet. It now
    waits for that fetch."""

    def test_a_request_waits_for_the_fetch_another_one_started(self):
        started, go = threading.Event(), threading.Event()

        def fetch():
            started.set()
            go.wait(5)
            return {"k1": "the key"}

        jwks = S.Jwks(fetch, 3600, 86400, 30)
        found = {}
        with mock.patch.object(S, "parse_jwks", side_effect=lambda document: document):
            first = threading.Thread(target=lambda: found.setdefault("first", jwks.key("k1")))
            first.start()
            self.assertTrue(started.wait(5))

            def second():
                try:
                    found["second"] = jwks.key("k1")
                except S.Unavailable:
                    found["second"] = "unavailable"

            other = threading.Thread(target=second)
            other.start()
            other.join(0.2)
            self.assertTrue(other.is_alive(), "it waits for the fetch under way")
            go.set()
            first.join(5)
            other.join(5)
        self.assertEqual(found, {"first": "the key", "second": "the key"})

    def test_a_failed_fetch_still_says_unavailable(self):
        def fetch():
            raise OSError("down")

        jwks = S.Jwks(fetch, 3600, 86400, 30)
        with self.assertRaises(S.Unavailable):
            jwks.key("k1")
        with self.assertRaises(S.Unavailable):
            jwks.key("k1")          # within `refetch`: no second fetch, and no hang


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class SessionRunTest(F.T.DatabaseCase):
    def ask(self, body, token="writer_broker", tenant="bromigos"):
        headers = {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": tenant}
        return self.writer.handle("POST", "/v1/held", headers, "x", json.dumps(body).encode())[:2]

    def tick(self, n: int) -> list:
        """One tick's events: ledger lines of three sessions, then its marker last."""
        lines = [fleet_event(key=f"8/{9000 + 10 * n + i}", anchor=f"github:42#{700 + i}") for i in range(3)]
        return lines + wakes.tick_events("bromigos", 46_000_000 + n, f"2026-11-28T10:{n:02d}:00Z", "heartbeat")

    def statuses(self, events) -> list:
        status, answer = self.post(events)
        self.assertEqual(status, 200, answer)
        return [r["status"] for r in answer["receipts"]]

    def keys_in_log(self, events) -> list:
        """The log's keys of these events, once per row that holds one."""
        wanted = sorted({e["source"]["adapter"] + " " + e["source"]["key"] for e in events})
        with self.store.pool.connection() as conn:
            return [r[0] for r in conn.execute("SELECT source_adapter || ' ' || source_key FROM event WHERE source_adapter || ' ' || source_key = ANY(%s)",
                                               (wanted,)).fetchall()]

    def test_a_run_that_died_halfway_and_the_next_one(self):
        events = self.tick(1)
        self.assertEqual(self.statuses(events[:2]), ["appended", "appended"])            # then the run died: no marker
        self.assertEqual(self.ask({"adapter": "wakes", "keys": ["wakes/tick/46000001"]})[1]["held"], [], "no cursor past a half-sent tick")
        self.assertEqual(self.statuses(events), ["duplicate", "duplicate", "appended", "appended"])
        self.assertEqual(self.ask({"adapter": "wakes", "keys": ["wakes/tick/46000001", "wakes/tick/46000002"]})[1]["held"], ["wakes/tick/46000001"])
        keys = self.keys_in_log(events)
        self.assertEqual(len(keys), len(set(keys)), "each key once")
        self.assertEqual(len(keys), 4)

    def test_two_runs_that_overlap(self):
        one, two = self.tick(4), self.tick(5)
        # Run A and run B, interleaved batch by batch, each sending both ticks.
        for batch in (one[:2], one, two[:1], one[2:], two, two):
            self.statuses(batch)
        keys = self.keys_in_log(one + two)
        self.assertEqual(len(keys), len(set(keys)), "each key once, whatever the interleaving")
        self.assertEqual(len(keys), 8)
        self.assertEqual(sorted(k for k in keys if k.startswith("wakes ")), ["wakes wakes/tick/46000004", "wakes wakes/tick/46000005"])
        self.assertEqual(self.statuses(one + two), ["duplicate"] * 8)

    def test_an_older_feed_state_is_not_shown_as_now(self):
        anchor = "github:42#800"
        session_id = S.ids.session_id(S.ids.tenant_id("bromigos"), anchor)

        def state(lane, at, letter):
            return fleet_event(type_="state.changed", anchor=anchor, payload={"lane": lane, "phrase": lane.title(), "attempt": 1},
                               source={"adapter": "feed", "key": f"state/{session_id}/{letter * 64}"}, occurred_at=at)

        self.assertEqual(self.statuses([state("working", "2026-11-28T10:00:00Z", "a")]), ["appended"])
        self.assertEqual(self.statuses([state("waiting", "2026-11-28T10:20:00Z", "b")]), ["appended"])
        # The tick of 10:10, sent late by a run that overlapped another.
        status, answer = self.post([state("review", "2026-11-28T10:10:00Z", "c")])
        self.assertEqual((answer["receipts"][0]["status"], answer["receipts"][0].get("stale")), ("unchanged", True))
        found = self.store.session(self.config.tenants["bromigos"], session_id)
        self.assertEqual(found["snapshot"]["lane"], "waiting")
        # A newer one still moves it.
        self.assertEqual(self.statuses([state("done", "2026-11-28T10:30:00Z", "d")]), ["appended"])
        self.assertEqual(self.store.session(self.config.tenants["bromigos"], session_id)["snapshot"]["lane"], "done")

    def test_the_markers_are_asked_about_by_their_own_adapter(self):
        self.statuses(self.tick(3))
        self.assertEqual(self.ask({"adapter": "wakes", "keys": ["wakes/tick/46000003"]})[1]["held"], ["wakes/tick/46000003"])
        self.assertEqual(self.ask({"adapter": "gh-ledger", "keys": ["wakes/tick/46000003"]})[1]["held"], [], "another adapter's keys are not these")
        self.assertEqual(self.ask({"adapter": "wakes", "keys": []}, token="writer_lead_bromigos")[0], 403, "the relay only")


if __name__ == "__main__":
    unittest.main()
