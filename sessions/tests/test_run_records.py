"""The control repository's completed runs and their jobs, kept once
(docs/sessions.md, "Runs kept once"; migration 077): the relay writer keeps
each completed run once and never rewrites it, refuses one that is off (alone,
saying why), and reads them back by id or by time, with the jobs.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402


def run(run_id=4601, **more):
    return {"id": run_id, "name": "Tick", "display_title": "tick", "path": ".github/workflows/tick.yml", "head_branch": "main", "event": "schedule",
            "status": "completed", "conclusion": "success", "created_at": "2025-07-01T10:00:00Z", "updated_at": "2025-07-01T10:05:00Z", "run_attempt": 1,
            **more}


JOBS = [{"id": 1, "name": "Prepare", "status": "completed", "conclusion": "success", "labels": ["acme-lab"], "runner_name": "lab-1",
         "created_at": "2025-07-01T10:00:02Z", "started_at": "2025-07-01T10:00:10Z", "completed_at": "2025-07-01T10:01:00Z"}]


class Checks(unittest.TestCase):
    def test_a_completed_run_and_what_is_refused(self):
        self.assertEqual(S.check_run_record(run())["path"], ".github/workflows/tick.yml")
        for bad in (run(status="in_progress"), run(id=0), run(path="../x y"), run(display_title="token=abcdefghijklmnopqrst"), run(created_at="today"),
                    {k: v for k, v in run().items() if k != "path"}, {k: v for k, v in run().items() if k != "run_attempt"}):
            with self.subTest(bad=bad):
                self.assertIsNone(S.check_run_record(bad))

    def test_a_batch_refuses_a_bad_run_alone(self):
        batch = S.check_runs_keep({"schema": 1, "repo": "control", "runs": [run(), run(4602, status="queued")],
                                   "jobs": [{"run_id": 4601, "run_attempt": 1, "jobs": JOBS}]})
        self.assertEqual([r.get("error") for r in batch["runs"]], [None, "bad_run"])
        self.assertEqual(batch["jobs"][0]["jobs"][0]["labels"], ["acme-lab"])
        # When each job was made: the doctor's lanes' waits run from it.
        self.assertEqual(batch["jobs"][0]["jobs"][0]["created_at"], "2025-07-01T10:00:02Z")
        self.assertIsNone(S.check_run_jobs([dict(JOBS[0], created_at="soon")]))
        for bad in ({"schema": 1, "repo": "a/b", "runs": [run()]}, {"schema": 1, "repo": "control"}, {"schema": 2, "repo": "control", "runs": [run()]}):
            self.assertIsNone(S.check_runs_keep(bad), bad)

    def test_a_read(self):
        self.assertEqual(S.check_runs_read({"schema": 1, "repo": "control", "ids": [3, 1, 3]})["ids"], [1, 3])
        self.assertIsNotNone(S.check_runs_read({"schema": 1, "repo": "control", "since": "2025-07-01T00:00:00Z", "jobs": True})["since"])
        for bad in ({"schema": 1, "repo": "control", "ids": [0]}, {"schema": 1, "repo": "control", "since": "x"}, {"schema": 1, "repo": "control", "limit": 0}):
            self.assertIsNone(S.check_runs_read(bad), bad)

    def test_the_routes_and_the_migration(self):
        for route in ("/v1/runs/keep", "/v1/runs/read"):
            self.assertEqual(S.WRITER_ROUTES[route], "POST")
            self.assertIn(route, S.WRITER_BODY_LIMITS)
        with open(os.path.join(S.MIGRATIONS, "077_run_records.sql"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("GRANT SELECT, INSERT ON run_record TO sessions_app;", text)
        self.assertNotIn("UPDATE ON run_", text)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class RunsTest(T.DatabaseCase):
    def post(self, path, body, token="writer_broker"):
        return self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": "bromigos"}, "192.0.2.1",
                                  json.dumps({"schema": 1, "repo": "control", **body}).encode())[:2]

    def test_kept_once_and_read_back_by_id_and_by_time(self):
        status, answer = self.post("/v1/runs/keep", {"runs": [run(), run(4602, created_at="2025-07-02T10:00:00Z")],
                                                     "jobs": [{"run_id": 4602, "run_attempt": 1, "jobs": JOBS}]})
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["result"] for r in answer["results"]], ["kept", "kept", "kept"])
        again = self.post("/v1/runs/keep", {"runs": [run(conclusion="failure")]})[1]
        self.assertEqual(again["results"][0]["result"], "held", "a kept run is never rewritten")
        read = self.post("/v1/runs/read", {"ids": [4601]})[1]
        self.assertEqual([(r["id"], r["conclusion"]) for r in read["runs"]], [(4601, "success")])
        self.assertEqual((read["oldest"], read["newest"]), ("2025-07-01T10:00:00Z", "2025-07-02T10:00:00Z"))
        since = self.post("/v1/runs/read", {"since": "2025-07-02T00:00:00Z", "jobs": True})[1]
        self.assertEqual([r["id"] for r in since["runs"]], [4602])
        self.assertEqual((since["jobs"]["4602"]["run_attempt"], since["jobs"]["4602"]["jobs"][0]["name"]), (1, "Prepare"))

    def test_a_re_run_is_kept_again_and_read_as_the_newest_attempt(self):
        first = run(4801, conclusion="failure")
        self.assertEqual(self.post("/v1/runs/keep", {"runs": [first]})[1]["results"][0]["result"], "kept")
        second = run(4801, conclusion="success", run_attempt=2, updated_at="2025-07-01T12:00:00Z")
        self.assertEqual(self.post("/v1/runs/keep", {"runs": [second], "jobs": [{"run_id": 4801, "run_attempt": 2, "jobs": JOBS}]})[1]["results"][0]["result"],
                         "kept", "a new attempt is a new row")
        self.assertEqual(self.post("/v1/runs/keep", {"runs": [first]})[1]["results"][0]["result"], "held", "the first attempt again changes nothing")
        read = self.post("/v1/runs/read", {"ids": [4801], "jobs": True})[1]
        self.assertEqual([(r["run_attempt"], r["conclusion"]) for r in read["runs"]], [(2, "success")])
        self.assertEqual(read["jobs"]["4801"]["run_attempt"], 2)

    def test_only_the_relay(self):
        self.assertEqual(self.post("/v1/runs/keep", {"runs": [run(4700)]}, token="writer_lead_bromigos")[0], 403)

    def test_a_page_stays_under_its_bytes_by_seq_and_by_ids(self):
        """control#2870: a read whose runs and jobs are over STORE_PAGE_BYTES is
        cut, with `more`; by seq the next page starts after it, and a read by
        ids says which of its runs it left (`rest`) for the next read."""
        ids = list(range(4901, 4907))       # their own repository: the other tests read the span of `control`
        runs = [run(i, created_at="2025-08-01T10:00:00Z", display_title="x" * 280) for i in ids]
        jobs = [{"run_id": i, "run_attempt": 1, "jobs": JOBS * 3} for i in ids]
        answer = self.post("/v1/runs/keep", {"repo": "paged", "runs": runs, "jobs": jobs})[1]
        self.assertEqual({r["result"] for r in answer["results"]}, {"kept"}, answer)
        one = len(json.dumps(self.post("/v1/runs/read", {"repo": "paged", "ids": [ids[0]], "jobs": True})[1]["runs"][0]))
        saved = S.STORE_PAGE_BYTES
        S.STORE_PAGE_BYTES = 2 * one + one // 2           # two runs a page
        try:
            seen, after = [], 0
            for _ in range(6):
                page = self.post("/v1/runs/read", {"repo": "paged", "since": "2025-08-01T00:00:00Z", "after": after, "jobs": True})[1]
                self.assertLessEqual(len(page["runs"]), 2)
                seen += [r["id"] for r in page["runs"]]
                after = page["next"]
                if not page["more"]:
                    break
            self.assertEqual(seen, ids, "every run once, page by page")
            asked, found = ids, []
            for _ in range(6):
                page = self.post("/v1/runs/read", {"repo": "paged", "ids": asked, "jobs": True})[1]
                found += [r["id"] for r in page["runs"]]
                asked = page.get("rest") or []
                if not asked:
                    self.assertFalse(page["more"])
                    break
                self.assertTrue(page["more"])
            self.assertEqual(sorted(found), ids, "the runs a read by ids left are read next")
        finally:
            S.STORE_PAGE_BYTES = saved


if __name__ == "__main__":
    unittest.main()
