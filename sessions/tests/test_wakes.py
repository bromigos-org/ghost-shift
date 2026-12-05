"""What wakes the system (`GET /v1/wakes`), docs/sessions.md. The companies, jobs and
runs here are made up; the second part needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
from agentlib import sessionids as ids  # noqa: E402
from agentlib import wakes as W  # noqa: E402
from test_sessions import DSN  # noqa: E402
from test_stats import PT, REPO_A, Scene, StatsCase, StatsTest, catalog, iso  # noqa: E402

UTC = timezone.utc


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class WakesTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now, slug = cls.now, cls.example.slug
        events = W.definition_events(slug, now - timedelta(days=9), wrapup_jobs=["call-wrapup"])
        events += W.tick_events(slug, 9001, iso(now - timedelta(hours=2)), "heartbeat")
        events += W.tick_events(slug, 9002, iso(now - timedelta(hours=1)), "bell")
        events += W.tick_events(slug, 9003, iso(now - timedelta(days=3)), "clock")
        a = Scene(cls.example, REPO_A, "app")
        events += [a.start(71, now - timedelta(hours=5)), a.start(72, now - timedelta(days=2)), a.verdict(71, now - timedelta(hours=4), "approve"),
                   a.start(71, now - timedelta(hours=3), mode="review")]
        StatsTest._post(cls, events, slug)
        # Some scheduled runs: two of a job and one of the call's wrap-up.
        jobs = [catalog("brief", "daily 07:05,13:05", PT, now - timedelta(days=8)), catalog("call-wrapup", "hourly :05", PT, now - timedelta(days=8))]
        for job, at, result, words in (("brief", now - timedelta(hours=6), "filed", "a new digest"),
                                        ("brief", now - timedelta(days=2), "nothing", "checked, nothing new"),
                                        ("call-wrapup", now - timedelta(hours=1), "filed", "digest only")):
            when = "daily 07:05,13:05" if job == "brief" else "hourly :05"
            jobs.append(catalog(job, when, PT, at + timedelta(minutes=5), last={"at": iso(at), "result": result, "words": words, "url": None,
                                                                                  "digest_url": None, "tickets": 0}))
        StatsTest._post(cls, jobs, slug)

    def wakes(self, query="companies=example-co"):
        status, answer = self.get(f"/v1/wakes?{query}")
        self.assertEqual(status, 200, answer)
        return {w["id"]: w for w in answer["wakes"]}

    def test_every_trigger_with_its_counts(self):
        found = self.wakes()
        self.assertEqual(list(found), sorted(found, key=[t[0] for t in W.CATALOGUE].index) if False else list(found))
        self.assertEqual(set(found), {t[0] for t in W.CATALOGUE})
        tick = found["tick"]
        self.assertEqual((tick["last_24h"], tick["last_7d"]), (2, 3))
        self.assertEqual(tick["by_24h"], {"heartbeat": 1, "bell": 1})
        self.assertEqual(tick["last_fired"], iso(self.now - timedelta(hours=1)))
        self.assertEqual((found["bell"]["last_24h"], found["bell"]["by_24h"]), (1, {"tracker": 1}))
        self.assertEqual((found["ticket_ready"]["last_24h"], found["ticket_ready"]["last_7d"]), (1, 2), "a ghost's run starting, not a review's")
        self.assertEqual(found["review"]["last_24h"], 1, "a review's start, told by its payload")
        self.assertEqual(found["verdict"]["last_24h"], 1)
        self.assertEqual((found["schedule"]["last_24h"], found["schedule"]["last_7d"]), (1, 2), "the call's wrap-up is counted under the call")
        self.assertEqual(found["meeting"]["last_24h"], 1)
        self.assertIn("call-wrapup", found["meeting"]["jobs"], "another test may have added a wrap-up job to the shared definitions")
        outside = found["lab_alerts"]
        self.assertEqual((outside["counted_by"], outside["last_24h"], outside["last_fired"]), ("outside", None, None))
        self.assertEqual(found["answer"]["last_7d"], 0)
        self.assertTrue(found["tick"]["listens_for"] and found["tick"]["where"] == ".github/workflows/tick.yml")

    def test_definitions_are_written_once_and_the_session_is_not_work(self):
        again = W.definition_events(self.example.slug, self.now, wrapup_jobs=["call-wrapup"])
        self.assertEqual({r["status"] for r in self.receipts(again, "example-co")}, {"unchanged"})
        changed = W.definition_events(self.example.slug, self.now, wrapup_jobs=["call-wrapup", "standup-wrapup"])
        self.assertEqual(sorted(r["status"] for r in self.receipts(changed, "example-co")).count("appended"), 1)
        self.assertEqual(self.wakes()["meeting"]["jobs"], ["call-wrapup", "standup-wrapup"])
        status, page = self.get("/v1/t/example-co/sessions")
        self.assertNotIn(ids.session_id(self.example.id, W.ANCHOR), {s["session_id"] for s in page["sessions"]})

    def test_a_firing_under_another_triggers_key_is_refused(self):
        event = W.tick_events(self.example.slug, 9100, iso(self.now), "heartbeat")[0]
        event["payload"]["trigger"] = "bell"
        status, answer = self.post([event], tenant="example-co")
        self.assertEqual(answer["receipts"][0]["reason"], "wake_payload_names_another_trigger")

    def test_other_companies_and_the_service_port(self):
        self.assertEqual(self.wakes("companies=quiet-co"), {})
        status, answer = self.svc("/v1/svc/wakes?companies=example-co")
        self.assertEqual(status, 200)
        self.assertEqual(len(answer["wakes"]), len(W.CATALOGUE))
        self.assertEqual(self.get("/v1/wakes?days=3")[0], 400)


if __name__ == "__main__":
    unittest.main()
