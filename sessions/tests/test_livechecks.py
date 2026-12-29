"""Live checks (docs/sessions.md, "Live checks"): the account broker's checks
watcher reads which open pull requests of the company's work to follow
(`GET /v1/checks/wanted`), sends their GitHub Actions runs and jobs while they
run (`POST /v1/checks/live`), and the store serves them, joined to the work,
on the people's port (`GET /v1/checks`) and the service readers' port
(`GET /v1/svc/checks`). In memory only.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, OWNER, OUTSIDER, fleet_event  # noqa: E402

SHA = "3f2a9c1" + "0" * 33


def job(name="Tests", status="in_progress", conclusion=None, done=3, total=7, **more):
    return {"name": name, "status": status, "conclusion": conclusion, "started_at": "2026-12-10T10:01:00Z", "completed_at": None,
            "steps_done": done, "steps_total": total, "runner": "bromigos-ci-1", **more}


def run(run_id=9001, status="in_progress", updated="2026-12-10T10:02:00Z", jobs=None, **more):
    return {"id": run_id, "name": "CI", "display_title": "Strip debug symbols", "workflow": ".github/workflows/ci.yml", "status": status, "conclusion": None, "attempt": 1,
            "event": "pull_request", "created_at": "2026-12-10T10:00:00Z", "started_at": "2026-12-10T10:00:30Z", "updated_at": updated,
            "url": f"https://github.com/bromigos-org/app/actions/runs/{run_id}", "jobs": [job()] if jobs is None else jobs, **more}


def body(prs=None):
    return {"schema": 1, "read_at": "2026-12-10T10:03:00Z",
            "prs": prs if prs is not None else [{"repo": "bromigos-org/app", "number": 474, "head_sha": SHA, "runs": [run()]}]}


class Checks(unittest.TestCase):
    def test_a_job_and_a_run(self):
        self.assertEqual(S.check_live_job(job())["steps_done"], 3)
        for bad in (job(status="Running!"), job(done=8), job(name="token=abcdefghijklmnopqrstuvwxyz0123"), job(started_at="soon"),
                    dict(job(), extra=1), job(runner="x" * 101)):
            with self.subTest(bad=bad):
                self.assertIsNone(S.check_live_job(bad))
        self.assertEqual(S.check_live_run(run())["jobs"][0]["name"], "Tests")
        for bad in (run(id=0), run(url="https://example.com/x"), run(url="https://github.com/../x"), run(workflow="a b"), run(created_at=None),
                    run(jobs=[job()] * (S.LIVE_MAX_JOBS + 1)), run(attempt=0), dict(run(), token="x")):
            with self.subTest(bad=bad):
                self.assertIsNone(S.check_live_run(bad))

    def test_the_envelope_and_a_bad_run_alone(self):
        batch = S.check_live_checks(body([{"repo": "bromigos-org/app", "number": 474, "head_sha": SHA, "runs": [run(), run(9002, url="ftp://x")]}]))
        self.assertEqual((len(batch["prs"][0]["runs"]), batch["refused"]), (1, 1))
        # A run on no pull request: a push to the default branch, a schedule, a deploy.
        other = dict(run(9100, event="push", branch="main"), repo="bromigos-org/app", head_sha=SHA)
        batch = S.check_live_checks(dict(body(), other=[other, dict(other, id=9101, branch=None), dict(other, id=9102, repo="app")]))
        self.assertEqual(([o["id"] for o in batch["other"]], batch["other"][0]["branch"], batch["refused"]), ([9100], "main", 2))
        self.assertIsNone(S.check_live_checks(dict(body(), other=[other] * (S.LIVE_MAX_OTHER + 1))))
        for bad in (dict(body(), schema=2), dict(body(), read_at="now"), dict(body(), extra=1),
                    body([{"repo": "app", "number": 474, "head_sha": SHA, "runs": []}]),
                    body([{"repo": "bromigos-org/app", "number": 474, "head_sha": "abc", "runs": []}]),
                    body([{"repo": "bromigos-org/app", "number": 1, "head_sha": SHA, "runs": []}] * 2),
                    body([{"repo": f"bromigos-org/app{n}", "number": 1, "head_sha": SHA, "runs": []} for n in range(S.LIVE_MAX_PRS + 1)])):
            with self.subTest(bad=bad):
                self.assertIsNone(S.check_live_checks(bad))

    def test_a_repository_on_the_lab_forge(self):
        """Its runs link to the forge's own address, which the body names; a repository that could not be read is named, with why."""
        forge = "https://forge.example.com"
        there = run(9201, url=f"{forge}/bromigos-org/app/actions/runs/6")
        batch = S.check_live_checks(dict(body([{"repo": "bromigos-org/app", "number": 1, "head_sha": SHA, "runs": [there]}]), forge=forge,
                                         unread=[{"repo": "bromigos-org/site", "why": "forge_away"}]))
        self.assertEqual((batch["refused"], batch["forge"], batch["unread"]), (0, forge, [{"repo": "bromigos-org/site", "why": "forge_away"}]))
        # A forge link the body does not name, another host, or a way out of it: refused, alone.
        for bad, named in ((there, None), (run(9202, url="https://forge.example.com.evil/x"), forge), (run(9203, url=f"{forge}/../x"), forge),
                           (run(9204, url=f"{forge}x/a"), forge)):
            with self.subTest(url=bad["url"], named=named):
                batch = S.check_live_checks(dict(body([{"repo": "bromigos-org/app", "number": 1, "head_sha": SHA, "runs": [bad]}]),
                                                 **({"forge": named} if named else {})))
                self.assertEqual(batch["refused"], 1)
        # A GitHub run and a forge run of one number: each its own.
        github_one = dict(run(6, event="push", branch="main"), repo="bromigos-org/app", head_sha=SHA)
        forge_one = dict(github_one, url=f"{forge}/bromigos-org/site/actions/runs/6", repo="bromigos-org/site")
        batch = S.check_live_checks(dict(body(), forge=forge, other=[github_one, forge_one, dict(forge_one)]))
        self.assertEqual(([o["repo"] for o in batch["other"]], batch["refused"]), (["bromigos-org/app", "bromigos-org/site"], 1))
        for bad in (dict(body(), forge="http://forge.example.com"), dict(body(), forge="https://a/b"), dict(body(), unread=[{"repo": "x", "why": "a"}]),
                    dict(body(), unread=[{"repo": "bromigos-org/app", "why": "Not Read!"}]), dict(body(), unread=[{"repo": "bromigos-org/app"}]),
                    dict(body(), unread=[{"repo": "bromigos-org/app", "why": "a"}] * (S.LIVE_MAX_UNREAD + 1))):
            with self.subTest(bad=bad):
                self.assertIsNone(S.check_live_checks(bad))

    def test_a_pull_request_from_its_payload(self):
        self.assertEqual(S._live_pr_of({"display": "bromigos-org/app#12"}), ("bromigos-org/app", 12))
        self.assertEqual(S._live_pr_of({"display": "app#12", "url": "https://github.com/bromigos-org/app/pull/13"}), ("bromigos-org/app", 13))
        self.assertIsNone(S._live_pr_of({"display": "app#12", "url": "https://github.com/bromigos-org/app/issues/13"}))
        self.assertEqual(S._live_pr_of({"url": "https://forge.example.com/bromigos-org/app/pulls/1"}), ("bromigos-org/app", 1), "the lab forge's")
        self.assertIsNone(S._live_pr_of({"url": "https://forge.example.com/bromigos-org/app/issues/1"}))

    def test_the_routes(self):
        self.assertEqual((S.WRITER_ROUTES["/v1/checks/wanted"], S.WRITER_ROUTES["/v1/checks/live"]), ("GET", "POST"))
        self.assertEqual(S.WRITER_BODY_LIMITS["/v1/checks/live"], S.MAX_LIVE_CHECKS_BYTES)
        self.assertIn(["checks"], S.OVERVIEW_ROUTES)
        self.assertEqual(S.OVERVIEW_QUERY["checks"], {"companies"})
        # The largest set the store takes fits its own limit, every text at its longest as the broker writes it.
        jobs = [job(name="\U0001F600" * 200, runner="\U0001F600" * 100)] * S.LIVE_MAX_JOBS
        prs = [{"repo": f"bromigos-org/{'a' * 90}{n:02d}", "number": 10 ** 9, "head_sha": SHA,
                "runs": [run(name="\U0001F600" * 120, display_title="\U0001F600" * 300, jobs=jobs if n == 0 and i < S.LIVE_MAX_ALL_JOBS // S.LIVE_MAX_JOBS else [], url="https://github.com/" + "a" * 300)
                         for i in range(S.LIVE_MAX_RUNS)]} for n in range(S.LIVE_MAX_PRS)]
        other = [dict(run(9100 + n, name="\U0001F600" * 120, display_title="\U0001F600" * 300, branch="b" * 200, jobs=[], url="https://github.com/" + "a" * 300),
                      repo=f"bromigos-org/{'a' * 100}", head_sha=SHA) for n in range(S.LIVE_MAX_OTHER)]
        unread = [{"repo": f"{'o' * 39}/{'a' * 97}{n:03d}", "why": "w" * 40} for n in range(S.LIVE_MAX_UNREAD)]
        biggest = dict(body(prs), other=other, forge="https://" + "f" * 200 + ":65535", unread=unread)
        self.assertEqual(S.check_live_checks(biggest)["refused"], 0)
        wire = json.dumps(biggest, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        self.assertLess(len(wire), S.MAX_LIVE_CHECKS_BYTES)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LiveChecksTest(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = datetime.now(timezone.utc)
        at = lambda minutes: (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        events = []
        for issue, pr, minutes in ((8200, 474, 30), (8201, 475, 20), (8202, 476, 10)):
            anchor = f"github:42#{issue}"
            events.append(fleet_event(type_="ghost.assigned", key=f"{issue}/2", anchor=anchor, occurred_at=at(minutes + 1),
                                      payload={"repo": "app", "issue": issue, "id": "builder", "roster": "public", "assigned_by": "rotation",
                                               "identity_version": "a" * 40}))
            events.append(fleet_event(type_="pr.opened", key=f"pr/42/{pr}/opened", anchor=anchor, occurred_at=at(minutes),
                                      source={"adapter": "gh-pr", "key": f"pr/42/{pr}/opened"},
                                      payload={"repo": "app", "issue": issue, "pr": pr, "title": f"Change {pr}", "display": f"bromigos-org/app#{pr}",
                                               "url": f"https://github.com/bromigos-org/app/pull/{pr}"}))
        # 476 merged since: not wanted any more.
        events.append(fleet_event(type_="pr.merged", key="pr/42/476/merged", anchor="github:42#8202", occurred_at=at(5),
                                  source={"adapter": "gh-pr", "key": "pr/42/476/merged"},
                                  payload={"repo": "app", "issue": 8202, "pr": 476, "display": "bromigos-org/app#476"}))
        status, answer = cls.post(cls, events)
        assert status == 200 and all(r.get("status") == "appended" for r in answer["receipts"]), answer

    def writer_call(self, method, path, data=None, token="writer_broker", tenant="bromigos"):
        raw = json.dumps(data).encode() if data is not None else b""
        return self.writer.handle(method, path, {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": tenant}, "192.0.2.1", raw)[:2]

    def test_1_wanted_newest_first_without_the_merged(self):
        status, answer = self.writer_call("GET", "/v1/checks/wanted")
        self.assertEqual(status, 200, answer)
        self.assertEqual([(p["repo"], p["number"]) for p in answer["prs"]], [("bromigos-org/app", 475), ("bromigos-org/app", 474)])
        self.assertTrue(all(p["session_id"].startswith("ses_") for p in answer["prs"]))
        self.assertEqual(self.writer_call("GET", "/v1/checks/wanted", token="writer_lead_bromigos")[0], 403, "the relay only")

    def test_2_kept_and_served_joined_and_sorted(self):
        prs = [{"repo": "bromigos-org/app", "number": 474, "head_sha": SHA,
                "runs": [run(9001, status="completed", updated="2026-12-10T10:09:00Z", conclusion="success",
                             jobs=[job(status="completed", conclusion="success", done=7)]), run(9002)]},
               {"repo": "bromigos-org/app", "number": 476, "head_sha": SHA, "runs": [run(9003, status="completed", updated="2026-12-10T10:05:00Z")]}]
        other = [dict(run(9004, event="push", branch="main", status="queued", updated="2026-12-10T10:01:00Z"), repo="bromigos-org/site", head_sha=SHA)]
        status, answer = self.writer_call("POST", "/v1/checks/live", dict(body(prs), other=other))
        self.assertEqual((status, answer), (200, {"schema": 1, "kept": 4, "refused": 0}))
        self.assertEqual(self.writer_call("POST", "/v1/checks/live", {"schema": 1})[0], 400)
        status, read = self.get("/v1/checks", token=KEYS.token(sub=OWNER))
        self.assertEqual(status, 200, read)
        self.assertEqual(read["state"], "ok")
        self.assertEqual([(r["run_id"], r["status"]) for r in read["runs"]],
                         [(9002, "in_progress"), (9004, "queued"), (9001, "completed"), (9003, "completed")], "running and queued first, then newest")
        first = read["runs"][0]
        self.assertEqual((first["pr"], first["head_sha"], first["title"], first["ghost"], first["jobs_done"], first["jobs_total"]),
                         (474, SHA[:7], "Fix the parser on empty input", {"id": "builder"}, 0, 1))
        self.assertEqual(first["open"], f"/c/bromigos/s/{first['session_id']}")
        self.assertRegex(first["short_id"], r"GS-[0-9]+")
        self.assertEqual(read["runs"][2]["jobs_done"], 1)
        merged, push = read["runs"][3], read["runs"][1]
        self.assertEqual((merged["pr"], merged["session_id"], merged["title"], merged["open"]), (476, None, None, None),
                         "a pull request no open work holds: served, with no session")
        self.assertEqual((push["pr"], push["pr_url"], push["branch"], push["repo"], push["short_id"]), (None, None, "main", "bromigos-org/site", None))
        self.assertEqual(push["display_title"], "Strip debug symbols", "the run's own title, for a run of no session")
        self.assertFalse(read["by_company"][0]["stale"])
        # The service readers' port: the same answer, no person.
        svc = self.service.handle("GET", "/v1/svc/checks", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")
        self.assertEqual(svc[0], 200)
        self.assertEqual([r["run_id"] for r in svc[1]["runs"]], [9002, 9004, 9001, 9003])
        # Not a company of theirs: nothing of it.
        outsider = self.get("/v1/checks", token=KEYS.token(sub=OUTSIDER))[1]
        self.assertEqual((outsider["runs"], outsider["state"]), ([], "unavailable"))

    def test_2b_a_repository_on_the_lab_forge(self):
        forge = "https://forge.example.com"
        prs = [{"repo": "bromigos-org/app", "number": 474, "head_sha": SHA, "runs": [run(9301, url=f"{forge}/bromigos-org/app/actions/runs/3")]}]
        status, answer = self.writer_call("POST", "/v1/checks/live", dict(body(prs), forge=forge, unread=[{"repo": "bromigos-org/site", "why": "forge_away"}]))
        self.assertEqual((status, answer["refused"]), (200, 0))
        read = self.get("/v1/checks", token=KEYS.token(sub=OWNER))[1]
        (row,) = read["runs"]
        self.assertEqual((row["url"], row["pr_url"]), (f"{forge}/bromigos-org/app/actions/runs/3", f"{forge}/bromigos-org/app/pulls/474"))
        self.assertEqual(read["by_company"][0]["unread"], [{"repo": "bromigos-org/site", "why": "forge_away"}], "said, not shown as no runs")

    def test_3_stale_then_dropped(self):
        self.writer_call("POST", "/v1/checks/live", body())
        received, read_at, prs, other, forge, unread = self.store.live_checks.get("bromigos")
        self.store.live_checks.sets["bromigos"] = (received - timedelta(minutes=15), read_at, prs, other, forge, unread)
        read = self.get("/v1/checks", token=KEYS.token(sub=OWNER))[1]
        self.assertTrue(read["by_company"][0]["stale"])
        self.assertEqual(len(read["runs"]), 1)
        self.store.live_checks.sets["bromigos"] = (received - timedelta(minutes=31), read_at, prs, other, forge, unread)
        read = self.get("/v1/checks", token=KEYS.token(sub=OWNER))[1]
        self.assertEqual((read["runs"], read["by_company"][0]["stale"]), ([], True))


if __name__ == "__main__":
    unittest.main()
