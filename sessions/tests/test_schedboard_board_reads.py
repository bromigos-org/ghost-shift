"""The Lab board's Schedules reads on the service port.

The Lab board (bromigOS) reads the Schedules screen with its own service
reader, never a person's sign-in: the roster at `/v1/svc/schedules/board`,
the day line at `/v1/svc/schedules/runs` and one job's page at
`/v1/t/{t}/schedules/{id}` (docs/sessions.md, "The Schedules screen", the
last line of its tables). This holds the store to serving all three to that
reader, so the tracking table there can say no store route is missing, and
to refusing what the reader may not do (a person's change, another
company's job). Needs a Postgres (SESSIONS_TEST_DSN), like the other store
tests. The company and the job are made up."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
from test_sessions import DSN  # noqa: E402
from test_stats import StatsCase, catalog  # noqa: E402
from overview import iso  # noqa: E402

PT = "America/Los_Angeles"


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LabBoardReadsTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        reg = cls.now - timedelta(days=3)
        ran = cls.now - timedelta(days=1)
        events = [catalog("brief", "daily 06:35,14:35", PT, reg, title="Mission Control"),
                  catalog("brief", "daily 06:35,14:35", PT, ran + timedelta(minutes=3), title="Mission Control",
                          last={"at": iso(ran), "result": "filed", "words": "filed a digest", "tickets": 0})]
        status, answer = cls.post_class(events, "example-co")
        assert status == 200, answer
        status, answer = cls.post_class([catalog("night-job", "weekdays 07:05", PT, reg)], "night-block")
        assert status == 200, answer

    @classmethod
    def post_class(cls, events, tenant):
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": tenant}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        return status, answer

    def svc_post(self, path, body):
        answer = self.service.handle("POST", path, {"authorization": f"Bearer {self.tokens['reader_board']}",
                                                    "content-type": "application/json"}, "192.0.2.3", json.dumps(body).encode())
        return answer[0], answer[1]

    def test_the_roster(self):
        status, answer = self.svc("/v1/svc/schedules/board?tz=America/Los_Angeles")
        self.assertEqual(status, 200, answer)
        self.assertIn("brief", {j["id"] for j in answer["jobs"] if j["company"] == "example-co"})
        self.assertFalse(any(j["can_change"] for j in answer["jobs"]))

    def test_the_day_line(self):
        start = iso(self.now - timedelta(days=2))
        status, answer = self.svc(f"/v1/svc/schedules/runs?from={start}&to={iso(self.now)}&tz=America/Los_Angeles")
        self.assertEqual(status, 200, answer)
        lanes = {(lane["company"], lane["id"]) for lane in answer["lanes"]}
        self.assertIn(("example-co", "brief"), lanes)

    def test_a_jobs_page(self):
        status, answer = self.svc("/v1/t/example-co/schedules/brief?tz=America/Los_Angeles")
        self.assertEqual(status, 200, answer)
        job = answer["job"]
        self.assertEqual((job["company"], job["id"]), ("example-co", "brief"))
        self.assertIn("ran", {run["outcome"] for run in job["runs"]})
        self.assertFalse(job["can_change"])

    def test_what_the_reader_may_not_do(self):
        # Another company's job is simply absent, as on the people's port.
        self.assertEqual(self.svc("/v1/t/night-block/schedules/night-job")[0], 404)
        # A change is an owner's, signed in: the service port serves none.
        status, _ = self.svc_post("/v1/t/example-co/schedules/brief/pause", {"schema": 1, "key": "0" * 32, "paused": True,
                                                                           "device": {"id": "board", "surface": "board"}})
        self.assertIn(status, (403, 404, 405))


if __name__ == "__main__":
    unittest.main()
