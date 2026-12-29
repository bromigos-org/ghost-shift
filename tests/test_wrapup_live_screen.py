"""The wrap-up's "Where each ask went" follows the session store's change
stream (control#6437, ticket 6424; src/wrap_up/wrapup_screen.py): an ask the
wrap-up proposed shows its ticket as soon as the store carries the call's
`call.item` event, with no timer reading anything again.

Nothing here stands in for the store's rules or its stream's bytes: each
event is made by the tick's own producer (agentlib/callevents.py
`item_events`), checked by the store's own `check_event` as the `relay`
writer the tick sends through, read back in the store's own event shape
(`Store._event`), and framed by the store's own `live_stream`. Only the
database under them is a list here, filtering as the store's `live_page`
does (sessions/sessions.py `live_page`: types and session, the cursor that
passes what the filter skipped); sessions/tests/test_live.py holds the
real one to that against Postgres.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# src/ is not an engine directory (scripts/engine.py ENGINE_DIRS): a copy of the engine for another
# business (tests/make_copy.py) carries tests/ and no src/ at all, as with ghost_bench/ and room/. Only a
# checkout without the whole src/ tree skips: one that has src/ but lost the screen fails on its import below.
if not os.path.isdir(os.path.join(ROOT, "src")):
    raise unittest.SkipTest("no src/ here (the suite as a copy)")
for _path in (os.path.join(ROOT, "sessions"), os.path.join(ROOT, "src", "wrap_up"), os.path.join(ROOT, "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import sessions as S  # noqa: E402
import test_owner_states as replay  # noqa: E402  (src/wrap_up: the replayed call and its canned wrap-up)
import wrapup_screen  # noqa: E402
from agentlib import callevents, sessionids, wrapup  # noqa: E402

SLUG = "bromigos"
DATE = replay.RECORD["date"]
PROPOSED = f"meeting/{DATE}/L0369"
TENANT = S.Tenant(slug=SLUG, id=sessionids.tenant_id(SLUG), members=(), retention={})
RELAY = S.Writer(name="broker", profile="relay", token_file="", tenants=(SLUG,))


class EventLog:
    """The store's event table for one company, as the stream reads it."""

    def __init__(self):
        self.rows: list = []

    def append(self, raw: dict) -> dict:
        event = S.check_event(raw, TENANT, RELAY)   # refuses what the store refuses (Invalid)
        seq = len(self.rows) + 1
        now = datetime(2026, 11, 30, 10, 0, seq, tzinfo=timezone.utc)
        row = (event.event_id, seq, seq, event.type, event.occurred_at, now, event.actor, None, event.parent_seq, event.adapter, event.key,
               event.source_url, event.cls, None, event.payload, event.evidence, event.session_id)
        stored = S.Store._event(row)
        self.rows.append(stored)
        return stored

    # -- what live_stream asks of the store --
    def live_head(self, tenant):
        return len(self.rows)

    def live_page(self, tenant, after, kinds=(), session_id=None, limit=S.LIVE_PAGE):
        head = len(self.rows)
        if head <= after:
            return [], after
        exact = [k for k in kinds if not k.endswith(".*")]
        prefixes = [k[:-1] for k in kinds if k.endswith(".*")]
        events = [e for e in self.rows[after:head]
                  if (not kinds or e["type"] in exact or any(e["type"].startswith(p) for p in prefixes))
                  and (not session_id or e["session_id"] == session_id)][:limit]
        return events, (events[-1]["tenant_seq"] if len(events) == limit else head)

    def hidden_sessions(self, tenant, role):
        return frozenset()

    live_meta = staticmethod(S.Store.live_meta)


def ticketed_events(ticket: str = "ABC-41") -> list:
    """The tick's `call.item` events once the tracker made this run's
    proposal (line 369's second ask) a ticket: the next digest carries it
    with that ticket."""
    built = wrapup.build(replay.ANSWER, replay.RECORD_TEXT, {"ABC-3", "ABC-40"})
    wrapup.reconcile(built, replay.HEARD, replay.RECORD_TEXT)
    entries = wrapup.tracker_entries(replay.RECORD, built, 2, company="Acme")
    carried = [dict(c, ticket=ticket) if c["identity"] == PROPOSED and c["proposed"] and not c["ticket"] else c
               for c in wrapup.carry(replay.RECORD, built, entries)]
    body = wrapup.block(wrapup.fingerprint(replay.RECORD), DATE, None, carried)
    return [e for e in callevents.item_events(SLUG, [(body, "2026-11-30T09:59:00Z", None)]) if e["type"] == "call.item"]


def proposed_event() -> dict:
    """The tick's event for the proposed ask, now ticketed."""
    return next(e for e in ticketed_events() if e["payload"]["identity"] == PROPOSED and e["payload"]["ref"] == "ABC-41")


class LiveScreenCase(unittest.TestCase):
    def setUp(self):
        self._heartbeat = S.HEARTBEAT_SECONDS
        S.HEARTBEAT_SECONDS = 0.05          # a keep-alive in milliseconds, so a stream with nothing never holds a test
        self.addCleanup(setattr, S, "HEARTBEAT_SECONDS", self._heartbeat)
        self.built = wrapup.build(replay.ANSWER, replay.RECORD_TEXT, {"ABC-3", "ABC-40"})
        wrapup.reconcile(self.built, replay.HEARD, replay.RECORD_TEXT)
        self.entries = wrapup.tracker_entries(replay.RECORD, self.built, 2, company="Acme")
        self.redraws = []
        self.screen = wrapup_screen.WrapUpScreen(SLUG, replay.RECORD, self.built, self.entries,
                                                 on_change=lambda s: self.redraws.append(s.draw()))
        self.log = EventLog()
        self.notifier = S.Notifier(connect=lambda: None)

    def stream(self, cursor=None, resumed=False):
        source = S._LiveSource(TENANT, cursor, True)
        return S.live_stream(self.log, self.notifier, lambda: 0.0, [source], ("call.item",), self.screen.session_id, float("inf"), True,
                             lambda: None, resumed=resumed)

    def row(self, n):
        return self.screen.rows[n]


class ScreenUpdatesOnEvent(LiveScreenCase):
    def test_a_proposed_ask_shows_its_ticket_when_the_store_streams_its_event(self):
        self.assertEqual((self.row(1)["state"], self.row(1)["proposed"]), ("unplaced", PROPOSED))
        self.assertIn(f"; {PROPOSED}]", self.screen.draw())
        stream = self.stream()
        while self.screen.cursor is None:
            self.screen.feed(next(stream.chunks))            # `retry`, then `ready` with the head
        events = ticketed_events()
        self.assertEqual(sum(e["payload"]["identity"] == PROPOSED for e in events), 2)   # line 369's two asks
        for raw in events:
            self.log.append(raw)
        self.notifier.wake(f"{TENANT.id}:{self.screen.session_id}")
        for _ in range(50):
            if self.screen.cursor == len(self.log.rows):
                break
            self.screen.feed(next(stream.chunks))
        stream.close()
        self.assertEqual(self.row(1), {"line": 369, "title": "Add the offer to trial reminder emails", "type": "action", "state": "ticket",
                                       "ticket": "ABC-41", "identity": PROPOSED})
        # Its line's other ask keeps its own ticket; the other proposal (line 401) is still waiting.
        self.assertEqual((self.row(0)["state"], self.row(0)["ticket"]), ("ticket", "ABC-3"))
        self.assertEqual((self.row(3)["state"], self.row(3)["proposed"]), ("unplaced", f"meeting/{DATE}/L0401"))
        self.assertIn("[ticket: ABC-41]", self.screen.draw())
        self.assertNotIn(f"; {PROPOSED}]", self.screen.draw())
        self.assertEqual(self.redraws[-1], self.screen.draw())
        self.assertEqual(self.screen.cursor, len(self.log.rows))

    def test_the_subscription_asks_for_this_calls_items_only(self):
        self.assertEqual(self.screen.session_id, sessionids.session_id(TENANT.id, f"call:{DATE}"))
        self.assertTrue(self.screen.path().startswith(f"/v1/t/{SLUG}/changes/stream?types=call.item&session=ses_"))
        self.assertNotIn("Last-Event-ID", self.screen.headers())
        self.assertEqual(S._live_kinds("call.item"), ("call.item",))   # a filter the store takes

    def test_another_calls_item_changes_nothing(self):
        other = [dict(e, session=dict(e["session"], anchor="call:2026-11-30")) for e in ticketed_events()]
        for raw in ticketed_events():
            stored = self.log.append(raw)
            self.assertEqual(self.screen.apply(dict(stored, tenant="example-co")), 0)   # another company's
        self.assertEqual(self.screen.apply({"tenant": SLUG, "type": "call.item", "session_id": "ses_other",
                                            "payload": dict(other[0]["payload"])}), 0)
        self.assertEqual(self.row(1)["state"], "unplaced")

    def test_the_store_refuses_an_item_the_screen_would_be_told(self):
        raw = proposed_event()
        with self.assertRaises(S.Invalid):
            self.log.append(dict(raw, payload=dict(raw["payload"], state="filed")))   # not a state the store knows
        self.assertEqual(self.log.rows, [])


class StreamContract(LiveScreenCase):
    def test_an_event_at_or_below_the_cursor_is_not_applied_again(self):
        self.screen.feed(b"retry: 5000\n\nid: 5\nevent: ready\ndata: {\"schema\": 1, \"cursor\": \"5\"}\n\n")
        stored = self.log.append(proposed_event())
        import json as _json
        old = b"id: 4\nevent: call.item\ndata: " + _json.dumps({"tenant": SLUG, **stored}).encode() + b"\n\n"
        self.assertEqual(self.screen.feed(old), 0)
        self.assertEqual(self.row(1)["state"], "unplaced")
        new = old.replace(b"id: 4\n", b"id: 6\n")
        self.assertEqual(self.screen.feed(new[:17]) + self.screen.feed(new[17:]), 1)   # cut anywhere
        self.assertEqual(self.row(1)["ticket"], "ABC-41")
        self.assertEqual(self.screen.feed(new), 0)
        self.assertEqual(self.screen.cursor, 6)

    def test_a_dropped_stream_resumes_from_its_cursor_and_gets_what_it_missed(self):
        seen, waits = [], []

        def open_stream(path, headers):
            seen.append((path, dict(headers)))
            cursor = int(headers["Last-Event-ID"]) if "Last-Event-ID" in headers else None
            stream = self.stream(cursor, resumed=cursor is not None)
            try:
                while True:
                    chunk = next(stream.chunks)
                    yield chunk
                    if len(seen) == 1 and b"event: ready" in chunk:
                        for raw in ticketed_events():         # written while the screen is away
                            self.log.append(raw)
                        return                                # the connection drops
            finally:
                stream.close()

        self.screen.follow(open_stream, stop=lambda: self.row(1)["state"] == "ticket" or len(seen) > 3, wait=waits.append)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1][1]["Last-Event-ID"], "0")
        self.assertIn("after=0", seen[1][0])
        self.assertEqual(waits, [5.0])                        # the store's `retry: 5000`
        self.assertEqual(self.row(1)["ticket"], "ABC-41")

    def test_a_reset_reads_the_snapshot_again(self):
        payload = self.log.append(proposed_event())["payload"]
        self.screen.said = lambda: [payload]
        self.screen.feed(b"id: 900\nevent: reset\ndata: {\"schema\": 1, \"cursor\": \"900\", \"companies\": [\"bromigos\"]}\n\n")
        self.assertEqual((self.row(1)["state"], self.row(1)["ticket"]), ("ticket", "ABC-41"))
        self.assertEqual(self.screen.cursor, 900)
        self.screen.said = None
        self.screen.feed(b"id: 901\nevent: reset\ndata: {}\n\n")
        self.assertEqual(self.row(1)["state"], "unplaced")   # only the wrap-up's own rows, without the store's

    def test_a_not_filed_state_says_so(self):
        raw = proposed_event()
        stored = self.log.append(dict(raw, payload=dict(raw["payload"], state="never", ref=None),
                                      source=dict(raw["source"], key=raw["source"]["key"][:-64] + "0" * 64)))
        self.assertEqual(self.screen.apply(dict(stored, tenant=SLUG)), 1)
        self.assertEqual(self.row(1)["state"], "unplaced")
        self.assertIn("the tracker did not file it (never)", self.row(1)["reason"])

    def test_the_end_of_the_stream_stops_following(self):
        calls = []

        def open_stream(path, headers):
            calls.append(path)
            yield b"retry: 5000\n\nid: 0\nevent: ready\ndata: {}\n\nevent: end\ndata: {\"schema\": 1, \"reason\": \"no_company\"}\n\n"

        self.screen.follow(open_stream, wait=lambda s: self.fail("waited after the end"))
        self.assertEqual((calls, self.screen.ended), ([calls[0]], "no_company"))

    def test_nothing_reads_on_a_timer(self):
        with open(wrapup_screen.__file__, encoding="utf-8") as handle:
            source = handle.read()
        for clock in ("import time", "sleep(", "threading.Timer", "setInterval", "setTimeout"):
            self.assertNotIn(clock, source)
        # Its one wait is the store's `retry:` before a resume, after a drop (follow), never a loop that reads again.
        self.assertEqual(source.count("self._closed.wait"), 1)

    def test_by_default_a_resume_waits_the_stores_retry(self):
        opened = []

        def open_stream(path, headers):
            opened.append(time.monotonic())
            # Any `retry:` the store sends (the real one sends 5000, test_a_dropped_stream_...); a short one here.
            yield b"retry: 150\n\nid: 0\nevent: ready\ndata: {}\n\n"

        self.screen.follow(open_stream, stop=lambda: len(opened) >= 2)   # no `wait` given: the screen's own
        self.assertEqual(len(opened), 2)
        self.assertGreaterEqual(opened[1] - opened[0], 0.15)

    def test_close_cuts_the_wait_short(self):
        def open_stream(path, headers):
            yield b"retry: 60000\n\nid: 0\nevent: ready\ndata: {}\n\n"

        threading.Timer(0.1, self.screen.close).start()
        began = time.monotonic()
        self.screen.follow(open_stream)
        self.assertLess(time.monotonic() - began, 10)

    def test_a_failed_connection_is_resumed(self):
        tries = []

        def open_stream(path, headers):
            tries.append(path)
            if len(tries) == 1:
                raise ConnectionRefusedError("the store is away")
            yield b"id: 0\nevent: ready\ndata: {}\n\n"
            raise ConnectionResetError("dropped")

        self.screen.follow(open_stream, stop=lambda: len(tries) >= 3, wait=lambda s: None)
        self.assertEqual(len(tries), 3)

    def test_an_error_in_the_screens_own_work_is_not_swallowed(self):
        def broken_redraw(_screen):
            raise OSError("the redraw failed")

        self.screen.on_change = broken_redraw
        stored = self.log.append(proposed_event())

        def open_stream(path, headers):
            yield b"id: 0\nevent: ready\ndata: {}\n\n"

        with self.assertRaisesRegex(OSError, "the redraw failed"):
            self.screen.follow(open_stream, wait=lambda s: self.fail("resumed over the screen's own error"))
        self.screen.on_change = lambda s: None
        self.screen.said = lambda: (_ for _ in ()).throw(PermissionError("the snapshot could not be read"))
        self.assertIsNotNone(stored)
        with self.assertRaises(PermissionError):
            self.screen.feed(b"id: 9\nevent: reset\ndata: {}\n\n")

    def test_an_event_written_before_the_subscription_is_not_lost(self):
        # The screen read the store before the event was written (no `said` yet), then subscribes: the
        # stream starts at the head, past that event, so only the store's snapshot has it.
        self.assertEqual(self.row(1)["state"], "unplaced")
        stored = self.log.append(proposed_event())
        self.screen.said = lambda: [e["payload"] for e in self.log.rows]
        stream = self.stream()
        while self.screen.cursor is None:
            self.screen.feed(next(stream.chunks))
        stream.close()
        self.assertEqual(self.screen.cursor, stored["tenant_seq"])
        self.assertEqual((self.row(1)["state"], self.row(1)["ticket"]), ("ticket", "ABC-41"))
        self.assertEqual(self.redraws[-1], self.screen.draw())

    def test_one_proposal_moves_through_successive_states(self):
        raw = proposed_event()
        key = raw["source"]["key"]
        steps = [("never", None, "unplaced"), ("ticketed", "ABC-41", "ticket"), ("withdrawn", None, "unplaced"), ("started", "ABC-42", "ticket")]
        for n, (state, ref, shown) in enumerate(steps):
            stored = self.log.append(dict(raw, payload=dict(raw["payload"], state=state, ref=ref),
                                          source=dict(raw["source"], key=key[:-64] + f"{n:064d}")))
            self.assertEqual(self.screen.apply(dict(stored, tenant=SLUG)), 1, state)
            self.assertEqual(self.row(1)["state"], shown, state)
            self.assertEqual(self.row(1)["identity"], PROPOSED)
        self.assertEqual(self.row(1)["ticket"], "ABC-42")
        self.assertEqual(self.row(0)["ticket"], "ABC-3")   # the line's other ask is not the proposal's


if __name__ == "__main__":
    unittest.main()
