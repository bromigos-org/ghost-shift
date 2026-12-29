"""A Build Page asked for by a typed line in a signed-in call refreshes when
reopened (control#3450, ticket 1323, narrowed by VECTOR; docs/pages.md,
docs/desk.md).

The chain, through the store's own routes, as the live view, the desk and
the account broker call them:

1. A founder, signed in, types a request in the call's chat. The live view
   sends it as a note to the call's session with their own token
   (deskview/deskview.py `chat`: `POST /v1/t/{tenant}/sessions/{id}/messages`).
2. VECTOR's desk reads it through its session grant, as the broker passes
   its inbox on (desk/deskd.py `/v1/session/inbox` -> `/v1/ghost/inbox`).
3. VECTOR saves the page in that call (desk/deskd.py `dash` -> the broker's
   `/v1/session/page` -> `/v1/ghost/page`, `by: vector`) with three
   aggregate-only widgets: internal metrics (`store.stats`), the tracker
   (`store.tracker`) and one admin tool (`admin.comment_counts`, read by the
   broker and posted as a reading).
4. An internal aggregate changes: another pull request merges.
5. The page is reopened, by its id and through its live answer, once the
   store's one-minute statistics cache has passed, and shows the new count.

The live Meet call and the desk's model are not in this test: a real
signed-in sandbox meeting is the follow-up ticket VECTOR split off.

The declaration test runs anywhere; the database test needs a Postgres
(SESSIONS_TEST_DSN), as CI's sessions workflow gives it. With
SESSIONS_REQUIRE_DB=1 and no database, this file fails instead of skipping.

    python3 -m unittest discover -s sessions/tests -p test_page_meeting_refresh.py -v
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
from test_calls import tracker_item  # noqa: E402
from test_sessions import DSN, KEYS, OWNER, REQUIRE_DB, fleet_event  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send")
READ = ("openid", "lab:read")

CALL_DATE = "2026-12-16"
# The call's session: its anchor is the desk's call issue (docs/desk.md, "Prepare").
CALL_ANCHOR = "github:42#9601"
DESK_RUN = "7360001.1"
TYPED = "VECTOR, make a page for this call: merged pull requests this week, open tracker items, and comments this week"

ADMIN = {"name": "admin.comment_counts", "params": {"days": 7}}

# The broker's registry, as `pagereads.registry` sends it (broker/pagereads.py;
# broker/tests/test_pages.py `test_a_query_marked_for_pages`): names and keys,
# never a value. The counts are for members and describe no group smaller
# than `min_group`; nothing here is marked `people`.
REGISTRY = [{"name": "admin.comment_counts", "about": "Comments in the window", "params": {"days": [7, 30]},
             "keys": ["comments", "previous", "days"], "every": 300, "audience": "members", "min_group": 0}]

WIDGETS = [
    {"id": "merged", "kind": "number", "title": "Merged this week", "hint": "Pull requests merged in the last 7 days",
     "source": {"name": "store.stats", "params": {"days": 7}}, "map": {"select": "landed.merged", "value": "count"}},
    {"id": "tracker", "kind": "number", "title": "Open tracker items", "hint": "The tracker's open items",
     "source": {"name": "store.tracker", "params": {"open": True}}, "map": {"value": "count"}},
    {"id": "comments", "kind": "number", "title": "Comments this week", "hint": "Comments in the last 7 days, all customers together",
     "source": ADMIN, "every": 300, "map": {"value": "comments", "previous": "previous"}, "options": {"format": "count"}},
]


def page_save(**more) -> dict:
    """VECTOR's save as the desk's `dash` sends it (desk/deskd.py `dash`), with
    the `by` the broker adds from the grant (broker/broker.py)."""
    body = {"key": "dash-call-numbers-1", "name": "call-numbers", "title": "This week's numbers", "widgets": WIDGETS, "call": CALL_DATE,
            "state": "final", "why": "Asked for in the call's chat", "by": "vector"}
    body.update(more)
    return body


def same(text: str) -> str:
    return text


class DeclarationTest(unittest.TestCase):
    """The page as VECTOR declares it: three aggregate-only number widgets."""

    def test_three_aggregate_only_widgets(self):
        # As the store checks the desk's save on its writers' port (`writer=True`: the broker's `by` and the call's date).
        save = P.check_save(page_save(), same, writer=True)
        widgets = save["declaration"]["widgets"]
        self.assertEqual([(w["id"], w["kind"], w["source"]["name"]) for w in widgets],
                         [("merged", "number", "store.stats"), ("tracker", "number", "store.tracker"), ("comments", "number", "admin.comment_counts")])
        # The store's own sources are aggregates for members; the admin source is listed for members and never `people`.
        for w in widgets[:2]:
            self.assertIn(w["source"]["name"], P.STORE_SOURCES)
        self.assertEqual(P.source_audience("admin.comment_counts", REGISTRY), "members")
        self.assertFalse(any(entry.get("people") for entry in REGISTRY))
        # A number shows one figure; a list of rows (what could name someone) is no number.
        self.assertEqual(P.apply_map(widgets[0], {"landed": {"merged": {"count": 2, "items": [{"title": "x"}]}}})["value"], 2)
        with self.assertRaises(P.Missing):
            P.apply_map(widgets[0], {"landed": {"merged": [{"title": "x"}]}})


@unittest.skipUnless(REQUIRE_DB and not DSN, "only when a database is required")
class MeetingRefreshNeedsADatabaseTest(unittest.TestCase):
    """The call-to-refresh test must run where a database is required, never be skipped."""

    def test_the_database_tests_ran(self):
        self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the call page's refresh test did not run")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class MeetingRefreshTest(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        cls.now = datetime.now(timezone.utc).replace(microsecond=0)
        call = fleet_event(key="9601/1", anchor=CALL_ANCHOR)
        call["session"].update(title=f"Call {CALL_DATE}: VECTOR's desk", display="example-org/control#9601",
                               url="https://github.com/example-org/control/issues/9601")
        status, answer = cls.post(cls, [call, tracker_item("77777777-7777-4777-8777-777777777771", "ACME-71", [])])
        assert status == 200, answer
        cls.call_session = answer["receipts"][0]["session_id"]
        # One pull request merged before the call.
        status, answer = cls.post(cls, cls.merged(cls, 9611, cls.now - timedelta(hours=2)))
        assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer

    def setUp(self):
        # The store's statistics cache (stats.CACHE_SECONDS), on a clock this test moves.
        self.clock = [0.0]
        self.reader.stats_cache = stats.Cache(clock=lambda: self.clock[0])

    def merged(self, n: int, at: datetime) -> list:
        """A ghost's work and its merged pull request, as the tick and the relay write them."""
        stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        opened = fleet_event(key=f"{n}/1", anchor=f"github:42#{n}", occurred_at=stamp)
        pr = fleet_event("pr.merged", key=f"pr/42/{n}/merged", anchor=f"github:42#{n}", occurred_at=stamp,
                         payload={"repo": "app", "pr": n, "title": f"Change {n}", "display": f"bromigos-org/app#{n}",
                                  "url": f"https://github.com/bromigos-org/app/pull/{n}"})
        pr["source"]["adapter"] = "gh-pr"
        return [opened, pr]

    def person(self, method, path, body=None, scp=SEND):
        """A signed-in founder, with their own token (the live view's `call_as`)."""
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def desk(self, method, path, body=None):
        """VECTOR's desk through its session grant, as the broker passes it to
        the store's writers' port (broker/broker.py, `session-as: vector`)."""
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos",
                   "session-anchor": CALL_ANCHOR, "session-run": DESK_RUN, "session-as": "vector"}
        answer = self.writer.handle(method, path, headers, "192.0.2.5", json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def broker(self, path, body):
        """The account broker's relay (broker/pagereads.py): the registry and its readings."""
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        answer = self.writer.handle("POST", path, headers, "192.0.2.5", json.dumps(body).encode())
        return answer[0], answer[1]

    def reopen(self, pid) -> dict:
        """Reopen the page as a person: its saved declaration, then its live figures."""
        status, opened = self.person("GET", f"/v1/t/bromigos/pages/{pid}", scp=READ)
        self.assertEqual(status, 200, opened)
        self.assertEqual([w["source"]["name"] for w in opened["declaration"]["widgets"]], ["store.stats", "store.tracker", "admin.comment_counts"])
        status, live = self.person("GET", f"/v1/t/bromigos/pages/{pid}/live", scp=READ)
        self.assertEqual(status, 200, live)
        return {w["id"]: w["reading"] for w in live["widgets"]}

    def test_a_typed_request_in_a_signed_in_call_makes_a_page_that_refreshes(self):
        # 1. Typed in the call's chat by a signed-in founder.
        status, sent = self.person("POST", f"/v1/t/bromigos/sessions/{self.call_session}/messages",
                                   {"schema": 1, "key": os.urandom(16).hex(), "kind": "note", "text": TYPED, "reply_to": None, "refs": [],
                                    "from_session": None, "expires_in": 3600})
        self.assertEqual(status, 200, sent)
        # Without a sign-in, nothing is taken.
        refused = self.reader.handle("POST", f"/v1/t/bromigos/sessions/{self.call_session}/messages", {}, "192.0.2.4",
                                     json.dumps({"schema": 1, "key": os.urandom(16).hex(), "kind": "note", "text": TYPED}).encode())
        self.assertEqual(refused[0], 401)

        # 2. The desk reads it through its grant: the founder's words, from a person, by their account.
        status, inbox = self.desk("GET", "/v1/ghost/inbox?after=0&wait=0")
        self.assertEqual(status, 200, inbox)
        [note] = [n for n in inbox["notes"] if n["message_id"] == sent["message_id"]]
        self.assertEqual((note["text"], note["from"]["kind"], note["from"]["sub"]), (TYPED, "person", OWNER))
        self.assertEqual(self.desk("POST", f"/v1/ghost/notes/{note['message_id']}/delivered")[1]["state"], "delivered")
        self.assertEqual(self.desk("POST", f"/v1/ghost/notes/{note['message_id']}/read")[1]["state"], "read")

        # 3. VECTOR saves the page in the call.
        status, made = self.desk("POST", "/v1/ghost/page", page_save())
        self.assertEqual((status, made.get("status"), made.get("version")), (200, "saved", 1), made)
        pid = made["page_id"]
        self.assertEqual(pid, P.page_id(self.bromigos.id, f"page:call:{CALL_DATE}/call-numbers"), "a page made in a call has the call as its home")
        status, saved = self.desk("POST", "/v1/ghost/page/live", {"page": pid})
        self.assertEqual(status, 200, saved)
        self.assertEqual((saved["page"]["made_by"]["kind"], saved["page"]["state"]), ("vector", "final"))
        # The call knows its page.
        status, called = self.person("GET", f"/v1/t/bromigos/calls/{CALL_DATE}", scp=READ)
        self.assertEqual(status, 200, called)
        self.assertIn(pid, [p["page_id"] for p in called["pages"]])

        # The broker lists the admin source and posts its reading.
        status, taken = self.broker("/v1/pages/readings", {"schema": 1, "registry": REGISTRY, "readings": [
            {"source": ADMIN["name"], "params": ADMIN["params"], "state": "ok", "data": {"comments": 41, "previous": 35, "days": 7},
             "as_of": (self.now - timedelta(seconds=3)).strftime("%Y-%m-%dT%H:%M:%SZ"), "ms": 120}]})
        self.assertEqual((status, taken["results"][0]["result"]), (200, "changed"), taken)

        before = self.reopen(pid)
        self.assertEqual({k: (r["state"], r["data"]["value"]) for k, r in before.items()},
                         {"merged": ("ok", 1), "tracker": ("ok", 1), "comments": ("ok", 41)}, before)

        # 4. An internal aggregate changes: another pull request merges.
        status, answer = self.post(self.merged(9612, datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=5)))
        self.assertEqual(status, 200, answer)
        self.assertTrue(all(r["status"] == "appended" for r in answer["receipts"]), answer)

        # 5. Reopened once the statistics' minute has passed: the new count.
        self.clock[0] += stats.CACHE_SECONDS + 1
        after = self.reopen(pid)
        self.assertEqual(after["merged"]["state"], "ok", after)
        self.assertEqual(after["merged"]["data"]["value"], 2, after)
        # The rest stand as they were: the tracker did not change, nor did the broker read again.
        self.assertEqual((after["tracker"]["data"]["value"], after["comments"]["data"]["value"]), (1, 41), after)
        # Still the version VECTOR saved: the figures refreshed, the page did not.
        status, again = self.person("GET", f"/v1/t/bromigos/pages/{pid}", scp=READ)
        self.assertEqual((status, again["version"]), (200, 1), again)


if __name__ == "__main__":
    unittest.main()
