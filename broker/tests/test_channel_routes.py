"""Messages in a channel through a session grant (docs/sessions.md,
"Messages in a channel"): a post into a line's channel or General, sent on
to the store with who it is (a scheduled job's run is `job`, any other run
a `ghost`), and the named ghost's answer to a founder's message, which a
job's run never sends."""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import broker  # noqa: E402,F401
from test_session_grant import ANCHOR, GHOST_TOKEN, SessionCase  # noqa: E402

DIRECTION = "dir_" + "a" * 26


class ChannelStore:
    """The store's writers' port for posts and answers, as the ghost writer."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((url, dict(headers), json.loads(body)))
        assert headers["Authorization"] == f"Bearer {GHOST_TOKEN}" and headers["Session-Anchor"] == ANCHOR
        if url.endswith("/v1/ghost/post"):
            return 200, b'{"schema": 1, "status": "posted", "post_id": "pst_00000000000000000000000000"}'
        return 200, b'{"schema": 1, "status": "answered"}'


class ChannelRoutes(SessionCase):
    def setUp(self):
        super().setUp()
        self.channel_store = ChannelStore()
        self.broker.ghost_sessions.send = self.channel_store

    def grant_for(self, kind):
        return self.broker.ghost_sessions.grants.issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, kind=kind,
                                                        purpose="schedule" if kind == "schedule" else "author")

    def test_a_jobs_post_goes_on_as_a_job_and_a_ghosts_as_a_ghost(self):
        post = {"key": "brief-2026-12-02", "target": {"kind": "company"}, "text": "No call today.",
                "attachments": [{"kind": "page", "page": "pg_" + "a" * 26}]}
        status, answer = self.call("POST", "/v1/session/post", self.grant_for("schedule"), post)
        self.assertEqual((status, answer["status"]), (200, "posted"), answer)
        url, headers, sent = self.channel_store.calls[-1]
        self.assertTrue(url.endswith("/v1/ghost/post"))
        self.assertEqual(headers["Session-As"], "job")
        self.assertEqual(sent, post, "the words go on as the run wrote them")
        self.call("POST", "/v1/session/post", self.grant_for("fleet_task"), post)
        self.assertEqual(self.channel_store.calls[-1][1]["Session-As"], "ghost")

    def test_the_named_ghost_answers_and_a_job_does_not(self):
        answer = {"key": "a1", "text": "Done: filed it.", "did": {"kind": "ticket", "ref": "ACME-12"}}
        status, said = self.call("POST", f"/v1/session/directions/{DIRECTION}/answer", self.grant_for("fleet_task"), answer)
        self.assertEqual((status, said["status"]), (200, "answered"), said)
        self.assertTrue(self.channel_store.calls[-1][0].endswith(f"/v1/ghost/directions/{DIRECTION}/answer"))
        before = len(self.channel_store.calls)
        self.assertEqual(self.call("POST", f"/v1/session/directions/{DIRECTION}/answer", self.grant_for("schedule"), answer)[0], 403)
        self.assertEqual(len(self.channel_store.calls), before, "a job's answer never reaches the store")

    def test_a_reaction_goes_on_with_who_it_is(self):
        reaction = {"item": {"kind": "message", "id": DIRECTION}, "emoji": "1f440", "on": True}
        self.assertEqual(self.call("POST", "/v1/session/reaction", self.grant_for("schedule"), reaction)[0], 200)
        url, headers, sent = self.channel_store.calls[-1]
        self.assertTrue(url.endswith("/v1/ghost/reaction"))
        self.assertEqual((headers["Session-As"], sent), ("job", reaction))

    def test_no_grant_and_bad_bodies(self):
        self.assertEqual(self.call("POST", "/v1/session/post", None, {"key": "a"})[0], 403)
        self.assertEqual(self.call("POST", "/v1/session/post", self.grant_for("fleet_task"), b"[1, 2]")[0], 400)
        self.assertEqual(self.call("POST", "/v1/session/directions/dir_bad/answer", self.grant_for("fleet_task"), {"key": "a"})[0], 404)


if __name__ == "__main__":
    unittest.main()
