"""The ghosts' work in the channels and the cards' edges through the broker
(docs/sessions.md, "Work in the channels", "Card edges"):
`POST /v1/sessions/work-posts` and `POST /v1/sessions/edges` take the tick's
identity only and relay to the store's `/v1/work-posts` and `/v1/edges` with
the relay's writer token and the business the identity names; a ghost adds a
dependency on its own card, and reads its card's edges, through its grant
(`/v1/session/edge`, `/v1/session/edges`), which a scheduled job's run never
does.

Run: python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import claims, sign, tick_claims  # noqa: E402
from test_session_grant import ANCHOR, APPEND, GHOST_TOKEN, RELAY_TOKEN, SessionCase  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Relayed(SessionCase):
    POST = {"key": "w-1", "by": {"kind": "ghost", "ghost": "fandroid"}, "kind": "started", "thread": "app#7", "text": "Starting on app#7."}
    EDGE = {"anchor": "github:42#7", "kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8"}, "source": "issue"}

    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            data = json.loads(body)
            items = data.get("posts") or data.get("edges") or []
            return 200, json.dumps({"schema": 1, "results": [{"key": i.get("key"), "result": "posted"} for i in items]}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def relay(self, route, body, token=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", route, {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", raw)

    def test_work_posts_and_edges_go_on_with_the_relays_token(self):
        for route, store_route, body in (("/v1/sessions/work-posts", "/v1/work-posts", {"schema": 1, "posts": [self.POST]}),
                                         ("/v1/sessions/edges", "/v1/edges", {"schema": 1, "complete": ["github:42#7"], "edges": [self.EDGE]})):
            status, raw = self.relay(route, body)
            self.assertEqual(status, 200, raw)
            call = self.calls[-1]
            self.assertTrue(call["url"].endswith(store_route))
            self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
            self.assertEqual(json.loads(call["body"]), body, "the batch goes on as the tick sent it")

    def test_only_the_ticks_identity_an_object_and_the_size(self):
        self.assertEqual(self.relay("/v1/sessions/work-posts", {"schema": 1, "posts": [self.POST]}, token=sign(claims()))[0], 403)
        for bad in (b"[1]", {"posts": [self.POST]}, {"schema": 1, "posts": "x"}):
            self.assertEqual(self.relay("/v1/sessions/work-posts", bad)[0], 400, bad)
        self.assertEqual(self.relay("/v1/sessions/edges", {"schema": 1, "edges": "x"})[0], 400)
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/work-posts"), broker.MAX_WORK_POSTS_BYTES)
        self.assertEqual(self.relay("/v1/sessions/work-posts", b"{" + b" " * broker.MAX_WORK_POSTS_BYTES + b"}")[0], 413)
        self.assertEqual(self.calls, [], "nothing reached the store")
        self.assertIn("/v1/sessions/work-posts", broker.SESSIONS_ROUTES)
        self.assertIn("/v1/sessions/edges", broker.SESSIONS_ROUTES)

    def test_the_store_takes_what_the_broker_relays(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions"))
        import channelwork

        self.assertEqual(broker.MAX_WORK_POSTS_BYTES, channelwork.MAX_POSTS_BYTES)
        self.assertEqual(broker.MAX_EDGES_BYTES, channelwork.MAX_EDGES_BYTES)


class EdgeStore:
    def __init__(self):
        self.calls, self.edges = [], []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((url, dict(headers), json.loads(body)))
        assert headers["Authorization"] == f"Bearer {GHOST_TOKEN}" and headers["Session-Anchor"] == ANCHOR
        if url.endswith("/v1/ghost/edges"):
            return 200, json.dumps({"schema": 1, "edges": self.edges}).encode()
        return 200, b'{"schema": 1, "status": "added"}'


class GhostEdges(SessionCase):
    def setUp(self):
        super().setUp()
        self.store = EdgeStore()
        self.broker.ghost_sessions.send = self.store

    def grant_for(self, kind):
        return self.broker.ghost_sessions.grants.issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, kind=kind,
                                                        purpose="schedule" if kind == "schedule" else "author")

    def test_a_ghost_adds_a_dependency_and_reads_its_cards_edges(self):
        edge = {"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8"}, "why": "It needs the new parser API."}
        status, answer = self.call("POST", "/v1/session/edge", self.grant_for("fleet_task"), edge)
        self.assertEqual((status, answer["status"]), (200, "added"), answer)
        url, headers, sent = self.store.calls[-1]
        self.assertTrue(url.endswith("/v1/ghost/edge"))
        self.assertEqual((headers["Session-As"], sent), ("ghost", edge))
        status, answer = self.call("POST", "/v1/session/edges", self.grant_for("fleet_task"), {})
        self.assertEqual((status, answer["edges"]), (200, []))
        self.assertTrue(self.store.calls[-1][0].endswith("/v1/ghost/edges"))

    def test_edges_are_numbers_and_ids_and_mark_nobody(self):
        """A run asks for them before it starts: words of the company's there would mark it as one that read private words."""
        words = {"title": "The deal with Acme", "short_id": "ticket 1", "session_id": "ses_1"}
        page = {"kind": "page", "ref": "pg_0123456789abcdefghjkmnpqrs"}
        self.store.edges = [
            {"kind": "waits_on", "to": {"kind": "ticket", "ref": "App#8", **words}, "why": "Acme asked.", "by": "ghost", "source": "ghost", "since": "2026-12-23T10:00:00Z", "inverse": False},
            {"kind": "blocks", "to": {"kind": "ticket", "ref": "books#8", **words}, "why": "Acme asked.", "inverse": True},
            {"kind": "discussed_in", "to": {**page, **words}}, {"kind": "origin", "to": {"kind": "call", "ref": "the Acme call", **words}},
            {"kind": "The Acme deal", "to": page}, {"kind": "origin", "to": "Acme"}, "Acme", {"kind": "origin", "to": {"kind": "page", "ref": "Acme notes"}}]
        lowered = []
        self.broker.ghost_sessions.lower_web = lambda *run: lowered.append(run) or True
        grant = self.broker.ghost_sessions.grants.issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, purpose="author", repository="example-org/app")
        status, answer = self.call("POST", "/v1/session/edges", grant, {})
        self.assertEqual((status, lowered), (200, []))
        self.assertEqual(answer["edges"], [
            {"kind": "waits_on", "to": {"kind": "ticket", "ref": "App#8", "title": "The deal with Acme"}, "inverse": False, "since": "2026-12-23T10:00:00Z"},
            {"kind": "blocks", "to": {"kind": "ticket", "ref": "books#8"}, "inverse": True},
            {"kind": "discussed_in", "to": page, "inverse": False}, {"kind": "origin", "to": {"kind": "call", "ref": None}, "inverse": False},
            {"kind": "origin", "to": {"kind": "page", "ref": None}, "inverse": False}], "a title only of its own repository's ticket")

    def test_the_store_hears_which_ticket_the_run_was_started_for(self):
        """From the run's own ticket, never from the run: the store finds the run's ghost by it (docs/sessions.md, "The run's ghost")."""
        issue = self.broker.ghost_sessions.grants.issue
        grant = issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, purpose="author", repository="example-org/app", issue=7)
        for route, body in (("/v1/session/edges", {}), ("/v1/session/edges", {"schema": 1}),
                            ("/v1/session/post", {"key": "note-1", "target": {"kind": "company"}, "text": "Done.", "ticket": "app#9"})):
            self.call("POST", route, grant, body)
            self.assertEqual(self.store.calls[-1][1]["Session-Ticket"], "app#7", route)
        self.call("POST", "/v1/session/edges", self.grant_for("fleet_task"), {})
        self.assertNotIn("Session-Ticket", self.store.calls[-1][1], "a grant that names no ticket says none")

    def test_not_known_yet_reaches_the_run_as_the_store_said_it(self):
        self.broker.ghost_sessions.send = lambda *_: (409, b'{"error": {"code": "ghost_not_known_yet", "message": "not known yet"}}')
        self.assertEqual(self.call("POST", "/v1/session/edges", self.grant_for("fleet_task"), {}),
                         (409, {"error": {"code": "ghost_not_known_yet", "message": "not known yet"}}))

    def test_a_scheduled_jobs_run_has_no_card(self):
        before = len(self.store.calls)
        self.assertEqual(self.call("POST", "/v1/session/edge", self.grant_for("schedule"), {"kind": "waits_on"})[0], 403)
        self.assertEqual(len(self.store.calls), before)


if __name__ == "__main__":
    unittest.main()
