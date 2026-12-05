"""The Schedules screen's roster on every shape of job the two companies'
real catalogs held on 2026-12-01 (docs/sessions.md, "The Schedules
screen"): when the roster met them it answered 500 for everyone. Synthetic
values in the same shapes: two companies, jobs once, twice, three and four
times a day, on one, two or three days a week, on weekdays, every hour; a
digest and a doctor; on the lab's model and on Claude; filing to GitHub and
to the tracker; never run, running, filed with and without its tickets,
digest, duration, who started it and which model wrote it; a rota job's
projects; and two jobs whose next run is the same minute.

And the rule that came of it: one odd job never fails the whole roster. It
is shown with what is known and "not known" for the rest."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import overview as O  # noqa: E402
import schedboard as B  # noqa: E402
from test_sessions import DSN  # noqa: E402
from test_stats import StatsCase, catalog  # noqa: E402

PT = "America/Los_Angeles"


def iso(moment):
    return O.iso(moment)


def last(at, **more):
    """A last run in one of the real shapes."""
    out = {"at": iso(at), "result": "filed", "words": "a new digest", "url": "https://github.example/run/1", "digest_url": "https://github.example/issue/2",
           "tickets": 0, "duration_s": 420}
    out.update(more)
    return {k: v for k, v in out.items() if v is not ...}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class RealShapesTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        reg = now - timedelta(days=10)
        ran = now - timedelta(hours=5)
        shapes = [
            # (company, id, when, more)
            ("example-co", "brief-once", "daily 07:05", {"model_tier": "subscription", "file_to": "github", "ghost_role": "analyst",
                                                          "last": last(ran, tickets=None, digest_url=None)}),
            ("example-co", "brief-twice", "daily 07:35,13:35", {"model_tier": "local", "model": "hive", "file_to": "tracker", "may_file": 6,
                                                               "last": last(ran, started_by="by_hand", wrote="local")}),
            ("example-co", "doctor-four", "daily 06:35,10:35,14:35,18:35", {"kind": "doctor", "auto_start": True, "may_file": 3,
                                                                           "last": last(ran, wrote="claude")}),
            ("example-co", "keeper-three", "daily 05:45,11:45,17:45", {"tools": ["github-read", "tracker-read"], "visibility": "private",
                                                                      "projects": [{"project": "app", "status": "active", "overall": "healthy"}],
                                                                      "last": last(ran, words="filed a digest and 2 tickets", tickets=2)}),
            ("example-co", "watch-two-days", "mon,thu 06:35", {"tools": ["web"], "last": None}),
            ("example-co", "watch-three-days", "mon,wed,fri 08:20", {"tools": ["web"], "visibility": "public",
                                                                     "last": last(ran, result="running", words="running", duration_s=..., tickets=None)}),
            ("example-co", "one-day", "tue 09:10", {"last": last(ran, words="checked, nothing new", result="nothing")}),
            ("example-co", "shift", "hourly :20", {"kind": "doctor", "tools": ["github-read", "lab-read"], "last": last(ran, started_by="clock")}),
            ("example-co", "weekdays-once", "weekdays 08:10", {"last": None}),
            ("example-co", "weekdays-twice", "weekdays 09:05,15:05", {"last": last(ran, duration_s=..., tickets=None)}),
            # The other company: the same minutes as the first (the next run
            # of two jobs is the same time), never run, and the lab's model.
            ("night-block", "brief-once", "daily 07:05", {"model_tier": "local", "model": "hive", "last": None}),
            ("night-block", "brief-twice", "daily 07:35,13:35", {"file_to": "tracker", "may_file": 8, "last": last(ran)}),
            ("night-block", "watch-two-days", "mon,thu 06:35", {"last": None}),
        ]
        for company in ("example-co", "night-block"):
            events = []
            for where, job, when, more in shapes:
                if where != company:
                    continue
                more = dict(more)
                run = more.pop("last")
                events.append(catalog(job, when, PT, reg, **more))
                if run is not None:
                    events.append(catalog(job, when, PT, ran + timedelta(minutes=1), last=run, **more))
            status, answer = cls.post_class(events, company)
            assert status == 200 and all(r["status"] in ("appended", "unchanged") for r in answer["receipts"]), answer
        cls.shapes = shapes

    @classmethod
    def post_class(cls, events, tenant):
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": tenant}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        return status, answer

    def test_the_roster_answers_for_every_real_shape(self):
        status, answer = self.get(f"/v1/schedules/board?tz={PT}")
        self.assertEqual(status, 200, answer)
        got = {(j["company"], j["id"]) for j in answer["jobs"]}
        self.assertEqual(got, {(c, j) for c, j, _w, _m in self.shapes})
        for job in answer["jobs"]:
            self.assertIsNone(job.get("not_known"), job["id"])
            self.assertTrue(job["when"]["words"], job["id"])
        # Two jobs whose next run is the same minute, in two companies.
        firsts = [j["next"][0] for j in answer["jobs"] if j["id"] == "brief-once"]
        self.assertEqual(len(firsts), 2)
        self.assertEqual(firsts[0], firsts[1])
        self.assertEqual([n["at"] for n in answer["summary"]["next"]], sorted(n["at"] for n in answer["summary"]["next"]))

    def test_the_day_line_and_a_jobs_page_too(self):
        start = self.now - timedelta(days=1)
        status, answer = self.get(f"/v1/schedules/runs?from={iso(start)}&to={iso(start + timedelta(days=2))}&tz={PT}")
        self.assertEqual(status, 200, answer)
        for _company, job, _when, _more in self.shapes:
            status, page = self.get(f"/v1/t/{_company}/schedules/{job}?tz={PT}")
            self.assertEqual(status, 200, (job, page))

    def test_one_odd_job_never_fails_the_roster(self):
        real = B._row
        logs = []

        def odd(company, row, *args, **kwargs):
            if row[0] == "one-day":
                raise TypeError("a shape the roster does not know")
            return real(company, row, *args, **kwargs)

        with mock.patch.object(B, "_row", side_effect=odd), mock.patch.object(S, "log_line", side_effect=lambda **f: logs.append(f)):
            status, answer = self.get(f"/v1/schedules/board?tz={PT}&companies=example-co")
            status_page, page = self.get(f"/v1/t/example-co/schedules/one-day?tz={PT}")
        self.assertEqual(status, 200, answer)
        (odd_job,) = [j for j in answer["jobs"] if j["id"] == "one-day"]
        self.assertEqual(odd_job["not_known"], "The store could not read all of this job: only what is known is shown.")
        self.assertEqual((odd_job["when"]["file"], odd_job["when"]["words"]), ("tue 09:10", "Every Tuesday at 9:10 AM"))
        self.assertEqual((odd_job["state"], odd_job["strip"], odd_job["health"]["line"]), ("not_known", [], "Not known"))
        self.assertEqual(answer["jobs"][0]["id"], "one-day", "what the store cannot read needs a look first")
        self.assertEqual(len(answer["jobs"]), sum(1 for c, *_ in self.shapes if c == "example-co"))
        self.assertEqual((status_page, page["job"]["state"]), (200, "not_known"))
        (line, *_more) = [f for f in logs if f.get("event") == "schedule_row_unread"]
        self.assertEqual((line["reason"], line["company"]), ("TypeError", "example-co"))
        self.assertTrue(line["where"].startswith("test_schedboard_shapes.py:") and " in odd" in line["where"], line)
        self.assertNotIn("a shape the roster", json.dumps(logs), "never the exception's text")

    def test_the_error_line_says_where(self):
        try:
            B.board(None, [(self.example, "owner")], self.now, PT)
        except Exception as error:  # noqa: BLE001
            where = B.where_of(error)
        self.assertRegex(where, r"^schedboard\.py:[0-9]+ in board$")
        self.assertEqual(S.route_of("/v1/schedules/board?tz=America/Los_Angeles"), "/v1/schedules/board")
        self.assertEqual(S.route_of("/v1/t/example-co/schedules/ci-doctor/edit"), "/v1/t/{t}/schedules/{ref}/edit")
        self.assertEqual(S.route_of("/v1/t/example-co/sessions/ses_" + "a" * 26 + "/events?after=3"), "/v1/t/{t}/sessions/{id}/events")
        self.assertEqual(S.route_of("/v1/t/example-co/schedule-changes/cho_" + "b" * 26), "/v1/t/{t}/schedule-changes/{id}")

if __name__ == "__main__":
    unittest.main()
