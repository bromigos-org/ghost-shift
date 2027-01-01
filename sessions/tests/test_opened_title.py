"""A task card shows its ticket's title from the moment it opens
(docs/sessions.md, "The ticket a ghost was given").

A ghost's run sends its ticket (`ticket.given`, with the ticket's title)
through its own grant before any model starts. When that reaches the store
before the session tick has told it of the task, it is the event that opens
the session: the session then opens with the ticket's title, so the card
never reads "A ghost's task, GS-n". On 1 Dec 2026 two NORTHWIND tasks that were
starting showed exactly that.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from test_requests import RequestCase, tenant_of  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import fleet_event  # noqa: E402

TITLE = "Give the launch video the house track"


def feed_session(anchor):
    return ids.session_id(ids.tenant_id("bromigos"), anchor)


def given(anchor, run=901, title=TITLE, text="Make the launch video use the house track."):
    payload = {"run_id": run, "text": text, **({"title": title} if title is not None else {})}
    return {"type": "ticket.given", "session": {"anchor": anchor, "kind": "fleet_task"},
            "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)),
            "actor": {"kind": "ghost", "id": f"run-{run}.1"}, "source": {"adapter": "ghost", "key": f"run/{run}.1/ticket"},
            "class": "work", "payload": payload}


class OpenedTitle(RequestCase):
    def appended(self, events, anchor):
        status, answer = self.ghost_post(events, anchor=anchor)
        receipt = answer["receipts"][0]
        self.assertEqual((status, receipt["status"]), (200, "appended"), answer)
        return receipt["session_id"]

    def listed(self, session_id):
        return next(r for r in self.store.sessions(tenant_of(self.config))["sessions"] if r["session_id"] == session_id)

    def test_the_runs_ticket_opens_the_session_with_its_title(self):
        session = self.appended([given("github:42#6140", run=6140)], "github:42#6140")
        (opened,) = self.events_of(session, "session.opened")
        self.assertEqual(opened["payload"]["title"], TITLE, "the event that opens the session carries the ticket's title")
        row = self.listed(session)
        self.assertEqual(row["title"], TITLE, "the card shows the title, not \"A ghost's task, GS-n\"")
        self.assertEqual(self.get(f"/v1/t/bromigos/sessions/{session}")[1]["work"]["title"], TITLE)

    def test_a_long_or_multi_line_title_opens_as_one_line_of_at_most_120(self):
        long = "Word " * 60 + "\nsecond line"
        session = self.appended([given("github:42#6141", run=6141, title=long)], "github:42#6141")
        title = self.events_of(session, "session.opened")[0]["payload"]["title"]
        self.assertLessEqual(len(title), 120)
        self.assertNotIn("\n", title)
        self.assertTrue(title.startswith("Word Word"), title)

    def test_no_title_given_stays_untitled_as_before(self):
        session = self.appended([given("github:42#6142", run=6142, title=None)], "github:42#6142")
        self.assertEqual(self.events_of(session, "session.opened")[0]["payload"].get("title"), None)
        self.assertRegex(self.listed(session)["title"], r"^A ghost's task, GS-[0-9]+$")

    def test_an_untitled_session_takes_the_title_from_its_runs_ticket(self):
        anchor = "github:42#6143"
        index = fleet_event(type_="state.changed", anchor=anchor, payload={"lane": "working", "phrase": "Writing"},
                            source={"adapter": "feed", "key": f"state/{feed_session(anchor)}/" + "e" * 64})
        index["session"]["title"] = ""
        session = self.post([index])[1]["receipts"][0]["session_id"]
        self.assertRegex(self.listed(session)["title"], r"^A ghost's task, GS-[0-9]+$", "opened untitled")
        self.appended([given(anchor, run=6143)], anchor)
        self.assertEqual(self.listed(session)["title"], TITLE)

    def test_a_title_the_tick_gave_is_never_overwritten_by_the_runs_ticket(self):
        anchor = "github:42#6144"
        first = fleet_event(type_="state.changed", anchor=anchor, payload={"lane": "working", "phrase": "Writing"},
                            source={"adapter": "feed", "key": f"state/{feed_session(anchor)}/" + "f" * 64})
        session = self.post([first])[1]["receipts"][0]["session_id"]
        self.appended([given(anchor, run=6144, title="Something the run was given")], anchor)
        self.assertEqual(self.listed(session)["title"], "Fix the parser on empty input", "the tick's title stands")


if __name__ == "__main__":
    unittest.main()
