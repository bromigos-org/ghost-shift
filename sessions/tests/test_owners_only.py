"""Owners only (docs/schedules.md, "Owners only"): a job whose
record says `audience: owners` is the company's owners' alone. Its session,
its runs and its digests reach no member, viewer or service reader: not in
the session list, the session and its events, the change log, the Command
Center, the calendar, the crew, the Schedules board, the day line, the job's
page or the stats. Its digest's text is kept by the relay's writer for an
owners-only job only.

Needs a Postgres (SESSIONS_TEST_DSN). The companies and jobs are made up."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import overview as O  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER  # noqa: E402
from test_stats import StatsCase, catalog  # noqa: E402

PT = "America/Los_Angeles"
# The owners' figure, as the digest writes it and as it is looked for. Seven digits, so that no part of a second in an
# answer's times can be mistaken for it: until 2026-12-17 it was "812", which the time `04:50:28.839812Z` has in it.
SECRET_LINE = "Spend yesterday: $8,127,364.50, margin 41%."
FIGURE = "8127364"


def shows_the_figure(text: str) -> bool:
    """Whether the owners' figure is anywhere in it, with or without its commas."""
    return FIGURE in text.replace(",", "")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OwnersOnlyTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        reg, ran = now - timedelta(days=3), now - timedelta(hours=2)
        last = {"at": O.iso(ran), "result": "filed", "words": "a new digest", "digest_url": "https://github.example/control/issues/7"}
        events = [catalog("cost-guard", "daily 07:05", PT, reg, title="Cost Guard", audience="owners"),
                  catalog("cost-guard", "daily 07:05", PT, ran + timedelta(minutes=1), title="Cost Guard", audience="owners", last=last),
                  catalog("morning", "daily 07:35", PT, reg, title="Morning Brief"),
                  catalog("morning", "daily 07:35", PT, ran + timedelta(minutes=2), title="Morning Brief", last=last)]
        status, answer = cls.post(cls, events, tenant="example-co")
        assert status == 200 and all(r["status"] in ("appended", "unchanged") for r in answer["receipts"]), answer
        cls.tenant = cls.config.tenants["example-co"]
        cls.session = ids.session_id(cls.tenant.id, "schedule:cost-guard")
        cls.plain = ids.session_id(cls.tenant.id, "schedule:morning")

    def write(self, body, writer="writer_broker"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.writer.handle("POST", "/v1/schedule/digest", {"authorization": f"Bearer {self.tokens[writer]}", "session-tenant": "example-co"},
                                  "192.0.2.1", raw)[:2]

    def digest(self, job="cost-guard", run=101, **more):
        return {"schema": 1, "schedule": job, "run_id": run, "run_attempt": 1, "title": "Cost Guard: today", "body": SECRET_LINE,
                "digest_url": "https://github.example/control/issues/7", **more}

    def test_the_digest_is_kept_for_an_owners_only_job_only(self):
        self.assertEqual(self.write(self.digest(run=201)), (200, {"schema": 1, "status": "written"}))
        self.assertEqual(self.write(self.digest(run=201))[1]["status"], "kept", "each run's once")
        status, answer = self.write(self.digest(job="morning", run=202))
        self.assertEqual((status, answer["error"]["code"]), (409, "not_owners_only"), "never text beside a job members see")
        self.assertEqual(self.write(self.digest(job="no-such-job", run=203))[0], 404)
        for bad in (self.digest(title="a\nb"), self.digest(body=""), self.digest(run_id=0), self.digest(extra=1), self.digest(digest_url="javascript:x")):
            self.assertEqual(self.write(bad)[0], 400, str(bad)[:80])
        self.assertEqual(self.write(self.digest(run=204), writer="writer_broker_ghosts")[0], 403, "the relay's writer only")

    def test_an_owner_sees_the_job_and_its_digests(self):
        self.write(self.digest(run=301))
        status, answer = self.get("/v1/t/example-co/schedules/cost-guard")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["job"]["audience"], "owners")
        self.assertEqual(answer["job"]["digests"][0]["body"], SECRET_LINE)
        self.assertTrue(shows_the_figure(json.dumps(answer)), "the search the members' answers are held to does find it")
        board = self.get("/v1/schedules/board")[1]
        self.assertIn("cost-guard", {j["id"] for j in board["jobs"]})
        self.assertIn(self.session, {s["session_id"] for s in self.get("/v1/t/example-co/sessions")[1]["sessions"]})
        self.assertEqual(self.get(f"/v1/t/example-co/sessions/{self.session}/events")[0], 200)

    def test_a_member_a_viewer_and_the_service_reader_see_none_of_it(self):
        self.write(self.digest(run=401))
        now = self.now
        span = f"from={O.iso(now - timedelta(days=2))}&to={O.iso(now + timedelta(days=1))}"
        for who in (MEMBER, VIEWER):
            token = KEYS.token(sub=who)
            for path in (f"/v1/t/example-co/schedules/cost-guard", f"/v1/t/example-co/sessions/{self.session}",
                         f"/v1/t/example-co/sessions/{self.session}/events", f"/v1/t/example-co/sessions/{self.session}/transcript"):
                self.assertEqual(self.get(path, token=token)[0], 404, (who, path))
            seen = []
            for path in ("/v1/t/example-co/sessions", "/v1/t/example-co/sessions?kind=schedule", "/v1/t/example-co/changes", "/v1/command",
                         f"/v1/calendar?{span}", "/v1/crew", "/v1/schedules/board", f"/v1/schedules/runs?{span}", "/v1/stats", "/v1/schedules"):
                status, answer = self.get(path, token=token)
                self.assertEqual(status, 200, (who, path, answer))
                seen.append(json.dumps(answer))
            text = "\n".join(seen)
            for needle in ("cost-guard", "Cost Guard", self.session, "Spend yesterday"):
                self.assertNotIn(needle, text, (who, needle))
            self.assertFalse(shows_the_figure(text), who)
            # The members' job is there as before.
            self.assertIn("morning", text, who)
            # Nothing written to it either.
            sender = KEYS.token(sub=who, scp=("openid", "lab:read", "ghosts:send"))
            answer = self.reader.handle("POST", f"/v1/t/example-co/sessions/{self.session}/messages", {"authorization": f"Bearer {sender}"}, "192.0.2.2",
                                        json.dumps({"schema": 1, "text": "hello"}).encode())
            self.assertEqual(answer[0], 404, who)
        for path in ("/v1/svc/schedules/board", f"/v1/t/example-co/schedules/cost-guard", f"/v1/t/example-co/sessions/{self.session}"):
            status, answer = self.svc(path)
            self.assertNotIn("cost-guard", json.dumps(answer) if status == 200 else "", path)
            self.assertFalse(shows_the_figure(json.dumps(answer)), path)

    def test_back_to_members_shows_it_again_and_its_digests_stay_with_owners(self):
        tenant = self.config.tenants["night-block"]
        reg = self.now - timedelta(days=1)
        self.post([catalog("pricing", "daily 09:05", PT, reg, title="Pricing", audience="owners")], tenant="night-block")
        session = ids.session_id(tenant.id, "schedule:pricing")
        from test_sessions import OUTSIDER  # a member of Night Block
        self.assertEqual(self.get(f"/v1/t/night-block/sessions/{session}", token=KEYS.token(sub=OUTSIDER))[0], 404)
        self.post([catalog("pricing", "daily 09:05", PT, reg + timedelta(hours=1), title="Pricing")], tenant="night-block")
        self.assertEqual(self.get(f"/v1/t/night-block/sessions/{session}", token=KEYS.token(sub=OUTSIDER))[0], 200)
        self.assertNotIn("digests", self.get("/v1/t/night-block/schedules/pricing", token=KEYS.token(sub=OWNER))[1]["job"])

    def test_a_members_job_kept_only_so_long_shows_its_digests_to_members_until_they_go(self):
        """A job with `keep_days` keeps its digests for its own
        audience until `keep_until`; the purge removes those past it, and
        only those, through the owner's function."""
        reg = self.now - timedelta(days=1)
        self.post([catalog("caption-watch", "daily 09:05", PT, reg, title="Caption Watch", keep_days=30)], tenant="example-co")
        self.assertEqual(self.write(self.digest(job="caption-watch", run=501))[1]["status"], "written")
        self.assertEqual(self.write(self.digest(job="morning", run=502))[0], 409, "a plain job's digest is its issue")
        member = self.get("/v1/t/example-co/schedules/caption-watch", token=KEYS.token(sub=MEMBER))[1]["job"]
        self.assertEqual((member["keep_days"], member["digests"][0]["body"]), (30, SECRET_LINE))
        self.assertIsNotNone(member["digests"][0]["kept_until"])
        self.assertNotIn("digests", self.get("/v1/t/example-co/schedules/caption-watch", token=KEYS.token(sub=VIEWER))[1]["job"])
        # Its time passes: the purge removes it, and nothing else.
        self.write(self.digest(run=503))
        maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: self.logs.append(f), clock=lambda: self.now + timedelta(days=31))
        self.assertGreaterEqual(maker.purge(self.tenant), 1)
        self.assertEqual(maker.purge(self.tenant), 0, "at most once an hour")
        self.assertEqual(self.get("/v1/t/example-co/schedules/caption-watch", token=KEYS.token(sub=MEMBER))[1]["job"].get("digests"), [])
        owners = self.get("/v1/t/example-co/schedules/cost-guard")[1]["job"]["digests"]
        self.assertTrue(any(d["run_id"] == 503 for d in owners), "an owners-only job's digests stay: they have no keep_until")
        self.assertNotIn(SECRET_LINE, json.dumps([l for l in self.logs if l.get("event") == "schedule_digests"]))

    def test_the_catalog_refuses_another_audience(self):
        status, answer = self.post([catalog("odd", "daily 08:05", PT, self.now, audience="everyone")], tenant="example-co")
        self.assertEqual(answer["receipts"][0]["status"], "refused")


if __name__ == "__main__":
    unittest.main()
