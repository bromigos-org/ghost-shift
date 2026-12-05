"""The jobs channel through the broker (docs/sessions.md, "The jobs
channel"): `POST /v1/sessions/job-posts` takes the tick's identity only and
relays the posts to the store's `/v1/job-posts` with the relay's writer token
and the business the identity names, as the tick's events go.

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
from test_session_grant import APPEND, RELAY_TOKEN, SessionCase  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class JobPosts(SessionCase):
    POST = {"key": "site-keeper-20261202-1740", "schedule": "site-keeper", "text": "Site keeper: nothing new", "page": False, "links": []}

    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            posts = json.loads(body)["posts"]
            return 200, json.dumps({"schema": 1, "results": [{"key": p["key"], "result": "posted"} for p in posts]}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def job_posts(self, body, token=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", "/v1/sessions/job-posts", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", raw)

    def test_relayed_with_the_relays_token_for_the_ticks_business(self):
        status, raw = self.job_posts({"schema": 1, "posts": [self.POST]})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["results"][0]["result"], "posted")
        (call,) = self.calls
        self.assertTrue(call["url"].endswith("/v1/job-posts"))
        self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
        self.assertEqual(json.loads(call["body"])["posts"], [self.POST])

    def test_only_the_ticks_identity_and_an_object_with_posts(self):
        self.assertEqual(self.job_posts({"schema": 1, "posts": [self.POST]}, token=sign(claims()))[0], 403)
        for bad in (b"[1]", {"posts": [self.POST]}, {"schema": 1, "posts": "x"}):
            self.assertEqual(self.job_posts(bad)[0], 400, bad)
        self.assertEqual(self.calls, [], "nothing reached the store")


if __name__ == "__main__":
    unittest.main()
