"""What is over (docs/sessions.md, "What is over"): a session's detail, and the rows asked for by id, say whether its
work is over and how, so whoever follows a request stops at its end. On 22 December 2026 a chat bridge made 387,000 of
the store's 420,000 reads of a day asking after some 110 requests that had been taken back: nothing it read said so.

Like the other store tests: the first part needs only the store's dependencies, the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import tracker as K  # noqa: E402
import test_sessions as T  # noqa: E402
import test_tracker as TT  # noqa: E402
from agentlib import feed, sessions as writer  # noqa: E402
from test_sessions import DSN, DatabaseCase  # noqa: E402

WAITING = {"lane": "waiting", "phrase": "Queued"}


def how(snapshot, *tickets):
    found = K.over(snapshot, [(t, False) for t in tickets])
    return found and found["how"]


class EveryState(unittest.TestCase):
    def test_every_state_a_ticket_can_have_is_named(self):
        """A new one: say in tracker.py whether it is open or how it ends, or a request in it is dropped as `unknown`."""
        self.assertEqual(set(K.OVER_GROUPS), set(K.GROUPS))
        self.assertEqual(set(K.OVER_INTAKE), set(K.INTAKE))
        ends = {*K.OVER_GROUPS.values(), *K.OVER_INTAKE.values(), *K.OVER_PHRASES.values()} - {None}
        self.assertEqual(ends | {"live", "gone", "unknown"}, set(K.OVER_LINES), "each end has its line")

    def test_a_state_nobody_named_is_not_followed_for_ever(self):
        self.assertEqual(how(WAITING, {"group": "shelved"}), "unknown")
        self.assertEqual(how(WAITING, {"group": "backlog", "intake": "withdrawn"}), "unknown")

    def test_the_ticks_own_ends_are_the_ones_named(self):
        """The phrases are read from the code that writes them: a reworded or a new end fails here."""
        with open(writer.__file__, encoding="utf-8") as f:
            source = f.read()
        for reason in writer.CLOSED_REASONS:
            self.assertIn(f'"{reason}": ("Closed: ', source)
        written = set(re.findall(r'"(Closed: [a-z ]+|Off the ghosts)"', source))
        written |= {feed.person_finished_words(True), feed.person_finished_words(False)}
        self.assertEqual(written, set(K.OVER_PHRASES))
        for phrase in written:
            self.assertIsNotNone(how({"lane": "done", "phrase": phrase}), phrase)


class Over(unittest.TestCase):
    def test_a_ticket_taken_back_declined_or_merged_ends_it(self):
        self.assertIsNone(K.over(WAITING, []))
        self.assertIsNone(how(WAITING, {"group": "backlog", "intake": "pending"}))
        self.assertIsNone(how(WAITING, {"group": "started"}))
        self.assertEqual(K.over(WAITING, [({"group": "cancelled"}, False)]), {"how": "taken_back", "line": "Taken back"})
        self.assertEqual(how(WAITING, {"group": "cancelled", "intake": "declined"}), "declined")
        self.assertEqual(how(WAITING, {"group": "triage", "intake": "duplicate"}), "duplicate")
        self.assertEqual(how(WAITING, {"group": "completed"}), "finished")
        self.assertEqual(K.over(WAITING, [({"group": "backlog"}, True)])["how"], "gone")

    def test_a_merged_change_is_followed_until_it_is_live(self):
        self.assertIsNone(how({"lane": "done", "phrase": "Merged"}, {"group": "completed"}))
        self.assertIsNone(how({"lane": "done", "phrase": "Merged", "flow_step": "roll"}, {"group": "completed"}))
        self.assertEqual(how({"lane": "done", "phrase": "Merged", "flow_step": "live"}, {"group": "completed"}), "live")

    def test_what_only_looks_done_is_open(self):
        for phrase in ("Not merged · tests fail", "Fix round under way · round 2 of 3", None):
            self.assertIsNone(how({"lane": "done", "phrase": phrase}), phrase)
        self.assertIsNone(how({"lane": "working", "phrase": "Closed: done"}))

    def test_one_open_ticket_keeps_it_open_and_a_moved_copy_says_nothing(self):
        self.assertIsNone(how(WAITING, {"group": "cancelled"}, {"group": "started"}))
        moved = {"group": "cancelled", "intake": "declined", "labels": ["moved"]}
        self.assertIsNone(how(WAITING, moved))
        self.assertEqual(how(WAITING, moved, {"group": "completed"}), "finished")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN not set")
class OverRead(DatabaseCase):
    def test_the_detail_and_the_rows_by_id_say_it(self):
        def followed(n):
            events = [T.fleet_event(type_="ref.added", anchor=f"lead:{n:032x}", key=f"7{n}/1/item",
                                    payload={"provider": "plane", "native_kind": "ref", "native_id": f"ENDS-{n}", "display": f"ENDS-{n}", "confidence": "exact"})]
            status, answer = self.post(events)
            self.assertEqual(status, 200, answer)
            return answer["receipts"][0]["session_id"]
        one, two = followed(1), followed(2)

        def tickets(first):
            status, answer = self.post([TT.item("55555555-5555-4555-8555-555555555551", "ENDS-1", "One", first, project="ENDS"),
                                        TT.item("55555555-5555-4555-8555-555555555552", "ENDS-2", "Two", "backlog", project="ENDS")])
            self.assertEqual((status, {r["status"] for r in answer["receipts"]} <= {"appended", "unchanged"}), (200, True), answer)

        def read():
            status, listed = self.get(f"/v1/t/bromigos/sessions?ids={one},{two}")
            self.assertEqual(status, 200, listed)
            rows = {r["session_id"]: r["over"] for r in listed["sessions"]}
            self.assertEqual(rows, {i: self.get(f"/v1/t/bromigos/sessions/{i}")[1]["over"] for i in (one, two)}, "the same in both")
            return rows
        self.assertEqual(read(), {one: None, two: None}, "no ticket is known yet: open")
        tickets("unstarted")
        self.assertEqual(read(), {one: None, two: None})
        tickets("cancelled")
        self.assertEqual(read(), {one: {"how": "taken_back", "line": "Taken back"}, two: None})
        self.assertNotIn("over", self.get("/v1/t/bromigos/sessions?limit=5")[1]["sessions"][0], "the whole list costs what it did")

    def test_what_was_asked_of_the_lead_ends_with_the_ticket_it_became(self):
        """2026-12-23: an ask the tick filed straight in the tracker had no tie to its ticket until the ticket had a
        copy at GitHub. One taken back before that was followed for its whole seven days: 224 of them."""
        request, item = f"{0xa5:032x}", "55555555-5555-4555-8555-555555555553"

        def named(ref, request=request):
            return {"type": "ref.added", "session": {"anchor": f"lead:{request}", "kind": "fleet_task", "origin": "owner"}, "occurred_at": "2026-12-01T10:00:00Z",
                    "actor": {"kind": "lead", "id": "lead-bromigos"}, "source": {"adapter": "lead", "key": f"intake/ticket/{request}"}, "class": "index",
                    "payload": {"provider": "lead", "native_kind": "ticket", "native_id": ref, "confidence": "exact"}}
        status, answer = self.post([named("ENDS-3")], writer="writer_lead_bromigos")
        self.assertEqual((status, answer["receipts"][0]["status"]), (200, "appended"), answer)
        asked = answer["receipts"][0]["session_id"]

        def how():
            detail = self.get(f"/v1/t/bromigos/sessions/{asked}")[1]["over"]
            self.assertEqual(self.get(f"/v1/t/bromigos/sessions?ids={asked}")[1]["sessions"][0]["over"], detail)
            return detail and detail["how"]
        self.post([TT.item(item, "ENDS-3", "Three", "backlog", project="ENDS")])
        self.assertIsNone(how(), "its ticket waits")
        self.post([TT.item(item, "ENDS-3", "Three", "cancelled", project="ENDS")])
        self.assertEqual(how(), "taken_back")
        # The work's own session keeps the ticket's reference, and says how far the change came.
        status, answer = self.post([T.fleet_event(type_="ref.added", anchor=f"plane:{item}", key="73/1/item",
                                                  payload={"provider": "plane", "native_kind": "ref", "native_id": "ENDS-3", "display": "ENDS-3", "confidence": "exact"})])
        self.assertEqual(status, 200, answer)
        work = answer["receipts"][0]["session_id"]
        self.assertEqual(self.get("/v1/t/bromigos/resolve?ref=plane:ENDS-3")[1]["session_id"], work)
        self.post([TT.item(item, "ENDS-3", "Three", "completed", project="ENDS")])

        def comes_to(step, digest):
            status, answer = self.post([T.fleet_event(type_="state.changed", anchor=f"plane:{item}", source={"adapter": "feed", "key": f"state/{work}/{digest * 64}"},
                                                      payload={"lane": "done", "phrase": "Merged", "flow_step": step})])
            self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        comes_to("roll", "a")
        self.assertIsNone(how(), "merged, not live yet")
        comes_to("live", "b")
        self.assertEqual(how(), "live")


if __name__ == "__main__":
    unittest.main()
