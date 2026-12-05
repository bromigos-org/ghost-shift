"""A run's quiet watch (docs/shift-doctor.md, "Silent waits"): the run's
engine printed nothing for a while although its process runs; the watch
says so on `POST /v1/session/quiet` with the run's session grant, every
minute while it lasts, and the broker lists the business's quiet runs in
its observe answer for the shift doctor (`quiet_runs`).

Run: python3 -m unittest discover -s broker/tests -v
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import SessionCase  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class QuietRuns(SessionCase):
    def quiet(self, grant, body):
        return self.call("POST", "/v1/session/quiet", grant, body)

    def listed(self):
        return self.broker.ghost_sessions.grants.quiet("example", self.now)

    def test_a_quiet_run_is_listed_with_its_step_while_its_reports_are_fresh(self):
        grant = self.grant()
        status, answer = self.quiet(grant, {"quiet_seconds": 16 * 60, "step": "Bash: npm test -- --watch", "phase": "author"})
        self.assertEqual((status, answer), (200, {"status": "kept"}))
        [item] = self.listed()
        self.assertEqual((item["quiet_minutes"], item["step"], item["phase"]), (16, "Bash: npm test -- --watch", "author"))
        self.assertRegex(item["run"], r"^[0-9]+\.[0-9]+$")
        # The log has the minutes, never the step.
        logged = [f for f in self.lines if f.get("route") == "quiet"]
        self.assertTrue(logged)
        self.assertNotIn("npm test", repr(logged))
        # Reports stop (the run ended): gone once its last report is stale.
        self.now += broker.QUIET_FRESH_SECONDS + 1
        self.assertEqual(self.listed(), [])

    def test_output_again_or_a_short_quiet_is_not_listed(self):
        grant = self.grant()
        self.quiet(grant, {"quiet_seconds": 20 * 60, "step": "Bash: pytest"})
        self.assertEqual(len(self.listed()), 1)
        self.assertEqual(self.quiet(grant, {"quiet_seconds": 0})[0], 200)
        self.assertEqual(self.listed(), [])
        self.quiet(grant, {"quiet_seconds": 5 * 60, "step": "Bash: pytest"})
        self.assertEqual(self.listed(), [], "under the limit")

    def test_only_its_own_business_and_only_what_the_route_takes(self):
        grant = self.grant()
        self.quiet(grant, {"quiet_seconds": 30 * 60, "step": "x"})
        self.assertEqual(self.broker.ghost_sessions.grants.quiet("other", self.now), [])
        for body in ({}, {"quiet_seconds": -1}, {"quiet_seconds": "900"}, {"quiet_seconds": True}, {"quiet_seconds": 900, "run": "1.1"},
                     {"quiet_seconds": 900, "step": 3}, ["x"]):
            self.assertEqual(self.quiet(grant, body)[0], 400, body)
        self.assertEqual(self.quiet(None, {"quiet_seconds": 900})[0], 403)
        # Control characters never reach the list; the step is cut.
        self.quiet(grant, {"quiet_seconds": 30 * 60, "step": "a\nb" + "x" * 400})
        [item] = self.listed()
        self.assertEqual(item["step"][:3], "a b")
        self.assertEqual(len(item["step"]), broker.QUIET_STEP_CHARS)


if __name__ == "__main__":
    unittest.main()
