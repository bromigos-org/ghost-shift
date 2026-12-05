"""The highlights job's route (broker.py `progress`; docs/schedules.md, "The
highlights"): a scheduled job's grant reads the pieces that moved and sends
its words, passed to the store as the job (`Session-As: job`); a ghost at
work or the desk is refused, and a bad body never reaches the store.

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


class ProgressRoute(test_pages.DeskRoutes):
    # The desk's own page tests run once, in test_pages.
    locals().update({name: None for name in dir(test_pages.DeskRoutes) if name.startswith("test_")})

    def job_grant(self):
        return self.broker.ghost_sessions.grants.issue("example", "7100002", "1", ANCHOR, self.now + 3600, self.now, kind="schedule")

    def test_a_scheduled_job_reads_and_writes_as_the_job(self):
        grant = self.job_grant()
        self.assertEqual(self.call("POST", "/v1/session/progress", grant, {})[0], 200)
        url, headers, sent = self.pages_store.calls[-1]
        self.assertEqual((url.endswith("/v1/ghost/progress"), headers["Session-As"], sent), (True, "job", {}))
        words = {"pieces": [{"id": "project:app", "as_of": "2026-12-02T18:00:00Z", "highlights": [{"text": "Starts faster", "prs": [43]}]}]}
        self.assertEqual(self.call("POST", "/v1/session/progress", grant, words)[0], 200)
        self.assertEqual(self.pages_store.calls[-1][2], words)

    def test_others_and_bad_bodies_never_reach_the_store(self):
        calls = len(self.pages_store.calls)
        self.assertEqual(self.call("POST", "/v1/session/progress", self.grant_for(""), {})[0], 403, "a ghost at work")
        self.assertEqual(self.call("POST", "/v1/session/progress", self.grant_for("desk"), {})[0], 403, "the desk")
        self.assertEqual(self.call("POST", "/v1/session/progress", self.job_grant(), {"pieces": [], "by": "me"})[0], 400)
        self.assertEqual(len(self.pages_store.calls), calls)
        self.pages_store.status = 404
        self.assertEqual(self.call("POST", "/v1/session/progress", self.job_grant(), {})[1]["reason"], "progress_not_on_this_lab")


if __name__ == "__main__":
    unittest.main()
