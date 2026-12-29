"""One scheduled run by its GitHub run id: `GET /v1/t/{t}/schedules/{id}/runs/{github_run}`
(docs/sessions.md, "One run by its GitHub run id"). Every attempt the store
saw of the run, at any age, the earlier ones superseded; and a run's Dossier
only when the job's actual page resolves and the reader may open that page by
its own audience, never by the job's.

Needs a Postgres (SESSIONS_TEST_DSN), like the other store tests. The
companies, jobs and pages are made up. The run's links have the shape the
engine sends (scripts/agentlib/feed.py `run_link`: `<server>/<org>/<repo>/actions/runs/<id>`)."""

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
import overview as O  # noqa: E402
from agentlib import sessionids  # noqa: E402
from test_pages import SEND  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER, fleet_event  # noqa: E402
from test_stats import StatsCase, catalog  # noqa: E402

PT = "America/Los_Angeles"
RUNS = "https://github.com/example-org/control/actions/runs/"
OWNERS_ANCHOR = "github:42#7"
FILED = [{"kind": "ticket", "title": "Fix the parser", "url": "https://github.com/example-org/app/issues/3"},
         {"kind": "digest", "title": "Research: the digest", "url": "https://github.com/example-org/control/issues/9"},
         {"kind": "page", "title": "Dossier"}]
# What a record from before the title fix carries (tests/test_schedule_dossier_titles.py): the page's own title in
# what the run filed and in the job's `page_title`. The answer must never repeat it, whoever reads.
SECRET = "Private plans"
FILED_TITLED = FILED[:2] + [{"kind": "page", "title": SECRET}]


def iso(moment):
    return O.iso(moment)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class RunOutputsTest(StatsCase):
    saved = 0

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        cls.reg = reg = now - timedelta(days=80)
        events = []
        cls.first, cls.again = now - timedelta(hours=5), now - timedelta(hours=4)
        cls.old = now - timedelta(days=60)
        # `research`: a run that failed, then was re-run (the same GitHub run, a new start), and an old run.
        events.append(catalog("research", "daily 07:00", PT, reg, page=True))
        events.append(catalog("research", "daily 07:00", PT, cls.old + timedelta(minutes=2), page=True,
                              last={"at": iso(cls.old), "result": "filed", "words": "a new digest", "url": RUNS + "8001"}))
        events.append(catalog("research", "daily 07:00", PT, cls.first + timedelta(minutes=2), page=True,
                              last={"at": iso(cls.first), "result": "failed", "words": "failed", "url": RUNS + "9001", "failed_step": "model"}))
        events.append(catalog("research", "daily 07:00", PT, cls.again + timedelta(minutes=2), page=True,
                              last={"at": iso(cls.again), "result": "filed", "words": "filed a digest and 1 ticket", "tickets": 1,
                                    "url": RUNS + "9001", "filed": FILED}))
        # Members jobs whose page is for members, for owners, deleted, or never reached the store.
        for job, run in (("members-page", 9101), ("owners-page", 9102), ("deleted-page", 9103), ("no-page", 9104)):
            events.append(catalog(job, "daily 08:00", PT, reg, page=True, page_title=SECRET))
            events.append(catalog(job, "daily 08:00", PT, cls.again + timedelta(minutes=3), page=True, page_title=SECRET,
                                  last={"at": iso(cls.again), "result": "filed", "words": "a new digest", "url": RUNS + str(run),
                                        "filed": FILED_TITLED}))
        # An owners-only job with its page session.
        events.append(catalog("owners-job", "daily 09:00", PT, reg, page=True, audience="owners", page_session=OWNERS_ANCHOR))
        events.append(catalog("owners-job", "daily 09:00", PT, cls.again + timedelta(minutes=4), page=True, audience="owners",
                              page_session=OWNERS_ANCHOR,
                              last={"at": iso(cls.again), "result": "filed", "words": "a new digest", "url": RUNS + "9201", "filed": FILED}))
        # `rerun`: one GitHub run started three times (two failures, then a digest).
        cls.rerun = [now - timedelta(hours=9), now - timedelta(hours=8), now - timedelta(hours=7)]
        for n, (at, result) in enumerate(zip(cls.rerun, ("failed", "failed", "filed"))):
            events.append(catalog("rerun", "daily 10:00", PT, at + timedelta(minutes=2), page=True,
                                  last={"at": iso(at), "result": result, "words": f"attempt {n + 1}", "url": RUNS + "9301",
                                        **({"failed_step": "model"} if result == "failed" else {"tickets": 1})}))
        status, answer = cls.writer.handle("POST", "/v1/append", {"authorization": f"Bearer {cls.tokens['writer_broker']}",
                                                                   "session-tenant": "example-co"}, "192.0.2.1",
                                           json.dumps({"schema": 1, "events": events}).encode())[:2]
        assert status == 200, answer
        refused = [r for r in answer["receipts"] if r["status"] not in ("appended", "unchanged")]
        assert not refused, refused
        # Each page as a run's save leaves it: through the run's own grant (the broker's `Session-Anchor` and
        # `Session-Run`), so the store homes it in the run's session and records the run on its version itself.
        cls.pages = {"members-page": cls.save("members-page", "github:42#5101", "9101.1"),
                     "owners-page": cls.save("owners-page", "github:42#5102", "9102.1", audience="owners"),
                     "deleted-page": cls.save("deleted-page", "github:42#5103", "9103.1"),
                     "owners-job": cls.save("owners-job", OWNERS_ANCHOR, "9201.2", audience="owners")}
        # Decoys: a page of each job's name that another run wrote in another session, after the job's own, for members.
        cls.decoys = {job: cls.save(job, f"github:42#{5200 + n}", f"{9900 + n}.1")
                      for n, job in enumerate(("members-page", "owners-page", "deleted-page", "no-page", "owners-job"))}
        status, answer = cls.reader.handle("POST", f"/v1/t/example-co/pages/{cls.pages['deleted-page']}/delete",
                                           {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=SEND)}"}, "192.0.2.4", json.dumps({"schema": 1}).encode())[:2]
        assert status == 200, answer

    @classmethod
    def save(cls, name, anchor, run, audience="members"):
        """A job's page saved by one run, through the writers' port as the broker sends it (sessions.py `_pages`)."""
        status, answer = cls.writer.handle("POST", "/v1/append", {"authorization": f"Bearer {cls.tokens['writer_broker']}",
                                                                   "session-tenant": "example-co"}, "192.0.2.1",
                                           json.dumps({"schema": 1, "events": [fleet_event(key=f"{anchor.rpartition('#')[2]}/{run.partition('.')[0]}", anchor=anchor)]}).encode())[:2]
        assert status == 200 and answer["receipts"][0]["status"] == "appended", answer
        if audience == "owners" and anchor != OWNERS_ANCHOR:
            # A members job's issue session that was the owners' when its run saved (a job made members later).
            with cls.store.pool.connection() as conn, conn.transaction():
                marked = conn.execute("UPDATE session SET audience = 'owners' WHERE tenant_id = %s AND id = %s",
                                      (cls.example.id, sessionids.session_id(cls.example.id, anchor))).rowcount
            assert marked == 1, anchor
        cls.saved += 1
        body = {"schema": 1, "key": f"{cls.saved:032x}", "name": name, "title": SECRET, "by": "ghost", "audience": audience,
                "because": "a test page", "widgets": [{"id": "note", "kind": "note", "title": "This week", "options": {"text": "Plans held."}}]}
        status, answer = cls.writer.handle("POST", "/v1/ghost/page", {"authorization": f"Bearer {cls.tokens['writer_broker_ghosts']}",
                                                                       "session-tenant": "example-co", "session-anchor": anchor, "session-run": run,
                                                                       "session-as": "ghost"}, "192.0.2.5", json.dumps(body).encode())[:2]
        assert status == 200, (name, anchor, answer)
        return answer["page_id"]

    def run_of(self, job, run, token=None):
        return self.get(f"/v1/t/example-co/schedules/{job}/runs/{run}", token=token)

    def dossiers(self, answer):
        return [item for a in answer["attempts"] for item in (a["filed"] or []) if item.get("kind") == "page"]

    # ------------------------------------------------------------ by run id

    def test_every_attempt_of_a_run_by_its_id(self):
        status, answer = self.run_of("research", 9001)
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["job"], answer["github_run"], answer["company"]), ("research", 9001, "example-co"))
        first, again = answer["attempts"]
        self.assertEqual([first["attempt"], again["attempt"]], [1, 2])
        self.assertEqual((first["at"], first["outcome"], first["failed_step"]), (iso(self.first), "failed", "model"))
        self.assertTrue(first["superseded"])
        self.assertEqual(first["superseded_by"], iso(self.again))
        self.assertEqual((again["outcome"], again["superseded"], again["superseded_by"]), ("found", False, None))
        self.assertEqual(answer["latest"], again)
        self.assertEqual(again["url"], RUNS + "9001")
        self.assertEqual(again["filed"][:2], FILED[:2])
        self.assertIsNone(first["filed"])
        self.assertNotIn(SECRET, json.dumps(answer))

    def test_a_run_older_than_the_schedules_screen(self):
        status, answer = self.run_of("research", 8001)
        self.assertEqual(status, 200, answer)
        (only,) = answer["attempts"]
        self.assertEqual((only["at"], only["superseded"]), (iso(self.old), False))
        # The job's own page lists 30 days at most: this run is not on it, but is served by its id.
        status, page = self.get("/v1/t/example-co/schedules/research")
        self.assertEqual(status, 200, page)
        self.assertNotIn(iso(self.old), [r["at"] for r in page["job"]["runs"]])

    def test_the_store_keeps_the_run_id_with_each_record(self):
        conn = self.connect()
        try:
            rows = conn.execute("SELECT at, github_run FROM schedule_run WHERE tenant_id = %s AND schedule_id = 'research' ORDER BY at",
                                (self.example.id,)).fetchall()
        finally:
            conn.close()
        self.assertEqual([r[1] for r in rows], [8001, 9001, 9001])

    def test_unknown_malformed_and_unseen(self):
        self.assertEqual(self.run_of("research", 1234)[0], 404)
        self.assertEqual(self.run_of("research", 9101)[0], 404, "another job's run")
        self.assertEqual(self.run_of("no-such-job", 9001)[0], 404)
        for bad in ("abc", "0123", "-1", "1" * 19):
            self.assertEqual(self.run_of("research", bad)[0], 400, bad)
        self.assertEqual(self.run_of("Bad_Id", 9001)[0], 400)
        self.assertEqual(self.get(f"/v1/t/example-co/schedules/research/runs/9001?tz={PT}")[0], 400)
        # An owners-only job's run is not there for a member or a viewer.
        for sub in (MEMBER, VIEWER):
            self.assertEqual(self.run_of("owners-job", 9201, token=KEYS.token(sub=sub))[0], 404, sub)

    # ------------------------------------------------------------ its Dossier

    def test_dossier_shown_when_its_page_resolves_and_the_reader_may_open_it(self):
        for sub in (OWNER, MEMBER):
            status, answer = self.run_of("members-page", 9101, token=KEYS.token(sub=sub))
            self.assertEqual(status, 200, answer)
            self.assertEqual(self.dossiers(answer), [{"kind": "page", "title": "Dossier", "page_id": self.pages["members-page"]}], sub)
            self.assertNotIn(SECRET, json.dumps(answer))
        # A viewer reads the job but opens no page (pages.may_read): no Dossier for them.
        status, answer = self.run_of("members-page", 9101, token=KEYS.token(sub=VIEWER))
        self.assertEqual(status, 200, answer)
        self.assertNotIn(SECRET, json.dumps(answer))
        self.assertEqual(self.dossiers(answer), [])
        self.assertEqual([i["kind"] for i in answer["latest"]["filed"]], ["ticket", "digest"])

    def test_dossier_title_is_held_by_the_store_but_never_served(self):
        # The store holds the page's own title where an older record put it, so its absence below is the code's doing.
        conn = self.connect()
        try:
            held = conn.execute("SELECT r.detail, s.definition FROM schedule_run r JOIN schedule s ON s.tenant_id = r.tenant_id "
                                "AND s.id = r.schedule_id WHERE r.tenant_id = %s AND r.schedule_id = 'members-page'", (self.example.id,)).fetchone()
        finally:
            conn.close()
        self.assertIn(SECRET, json.dumps(held[0]["filed"]))
        self.assertEqual(held[1]["page_title"], SECRET)
        for sub in (OWNER, MEMBER, VIEWER):
            for job, run in (("members-page", 9101), ("owners-page", 9102), ("deleted-page", 9103), ("no-page", 9104)):
                status, answer = self.run_of(job, run, token=KEYS.token(sub=sub))
                self.assertEqual(status, 200, answer)
                self.assertNotIn(SECRET, json.dumps(answer), (sub, job))

    def test_dossier_of_a_members_job_whose_page_is_the_owners(self):
        # No fallback to the job's audience: the job is the members', its page is not.
        status, answer = self.run_of("owners-page", 9102, token=KEYS.token(sub=MEMBER))
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.dossiers(answer), [])
        self.assertNotIn(self.pages["owners-page"], json.dumps(answer))
        status, answer = self.run_of("owners-page", 9102, token=KEYS.token(sub=OWNER))
        self.assertEqual(self.dossiers(answer), [{"kind": "page", "title": "Dossier", "page_id": self.pages["owners-page"]}])

    def test_dossier_dropped_when_its_page_is_deleted_or_missing(self):
        for job, run in (("deleted-page", 9103), ("no-page", 9104)):
            status, answer = self.run_of(job, run, token=KEYS.token(sub=OWNER))
            self.assertEqual(status, 200, answer)
            self.assertEqual(self.dossiers(answer), [], job)
            self.assertEqual([i["kind"] for i in answer["latest"]["filed"]], ["ticket", "digest"], job)

    def test_dossier_of_an_owners_job_is_its_page_sessions_page_only(self):
        status, answer = self.run_of("owners-job", 9201, token=KEYS.token(sub=OWNER))
        self.assertEqual(status, 200, answer)
        # The page its run wrote in its page session, never the newer one of the same name elsewhere.
        self.assertEqual(self.dossiers(answer), [{"kind": "page", "title": "Dossier", "page_id": self.pages["owners-job"]}])
        self.assertNotIn(self.decoys["owners-job"], json.dumps(answer))

    def test_a_members_jobs_same_name_decoy_is_never_its_dossier(self):
        # Another run's page of the job's name, newer, for members, in another session: never the run's Dossier,
        # whether the run's own page is there (it wins), for owners, deleted, or never made.
        status, answer = self.run_of("members-page", 9101, token=KEYS.token(sub=MEMBER))
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.dossiers(answer), [{"kind": "page", "title": "Dossier", "page_id": self.pages["members-page"]}])
        for job, run in (("owners-page", 9102), ("deleted-page", 9103), ("no-page", 9104)):
            for sub in (OWNER, MEMBER):
                status, answer = self.run_of(job, run, token=KEYS.token(sub=sub))
                self.assertEqual(status, 200, answer)
                self.assertNotIn(self.decoys[job], json.dumps(answer), (job, sub))
                if job != "owners-page" or sub != OWNER:
                    self.assertEqual(self.dossiers(answer), [], (job, sub))
        # Each decoy is live and the member may open it: only the run's own record keeps it out.
        for job in ("members-page", "owners-page", "deleted-page", "no-page"):
            self.assertEqual(self.get(f"/v1/t/example-co/pages/{self.decoys[job]}/live", token=KEYS.token(sub=MEMBER))[0], 200, job)

    def test_three_attempts_are_all_superseded_by_the_latest(self):
        status, answer = self.run_of("rerun", 9301)
        self.assertEqual(status, 200, answer)
        attempts = answer["attempts"]
        self.assertEqual([a["attempt"] for a in attempts], [1, 2, 3])
        self.assertEqual([a["at"] for a in attempts], [iso(at) for at in self.rerun])
        latest = iso(self.rerun[-1])
        self.assertEqual([(a["superseded"], a["superseded_by"]) for a in attempts], [(True, latest), (True, latest), (False, None)])
        self.assertEqual(answer["latest"], attempts[-1])
        self.assertEqual([a["outcome"] for a in attempts], ["failed", "failed", "found"])


if __name__ == "__main__":
    unittest.main()
