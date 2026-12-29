"""Memory of calls through the broker (broker.py `call_memory`; docs/
meetings.md, "Memory of calls"): VECTOR's desk reads as `vector`, a ghost at
work as `ghost`, the broker says which from the grant; a scheduled job and a
bad body never reach the store.

    python3 -m unittest discover -s broker/tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_broker  # noqa: E402
import test_pages  # noqa: E402
from test_pages import ANCHOR  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class CallMemoryRoute(test_pages.DeskRoutes):
    # The desk's own page tests run once, in test_pages.
    locals().update({name: None for name in dir(test_pages.DeskRoutes) if name.startswith("test_")})

    def test_the_desk_and_a_ghost_read_as_themselves(self):
        self.assertEqual(self.call("POST", "/v1/session/calls", self.grant_for("desk"), {})[0], 200)
        url, headers, sent = self.pages_store.calls[-1]
        self.assertEqual((url.endswith("/v1/ghost/calls"), headers["Session-As"], headers["Session-Anchor"], sent), (True, "vector", ANCHOR, {}))
        self.assertEqual(self.call("POST", "/v1/session/calls", self.grant_for(""), {"date": "2026-11-29"})[0], 200)
        url, headers, sent = self.pages_store.calls[-1]
        self.assertEqual((headers["Session-As"], sent), ("ghost", {"date": "2026-11-29"}))

    def test_a_job_and_bad_bodies_never_reach_the_store(self):
        calls = len(self.pages_store.calls)
        job = self.broker.ghost_sessions.grants.issue("example", "7100002", "1", ANCHOR, self.now + 3600, self.now, kind="schedule")
        self.assertEqual(self.call("POST", "/v1/session/calls", job, {})[0], 403, "a scheduled job")
        self.assertEqual(self.call("POST", "/v1/session/calls", self.grant_for(""), {"date": "2026-11-29", "as": "vector"})[0], 400,
                         "who reads is the broker's to say")
        self.assertEqual(len(self.pages_store.calls), calls)


if __name__ == "__main__":
    unittest.main()
