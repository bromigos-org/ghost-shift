"""A list the shift doctor cut short (scripts/doctor.py `Collector.beyond`, agentlib/doctor.py
`beyond_cut`; docs/shift-doctor.md, "Tickets close when fixed"): what is read first, and that
only a finding about something beyond the cut stays open. Business-neutral: made-up fixtures only."""
import unittest
from datetime import timedelta
from unittest import mock

from fake_github import NOW

import doctor as steps
from agentlib import doctor
from agentlib import github as github_mod
from agentlib.github import GitHub, GitHubError


def at(minutes):
    return doctor.iso(NOW - timedelta(minutes=minutes))


def run(ident, minutes, conclusion="failure", status="completed", **more):
    return {"id": ident, "status": status, "conclusion": conclusion, "event": "push", "workflow_id": ident, "head_branch": "main", "created_at": at(minutes),
            "head_repository": {"full_name": "acme/app"}, **more}


def collector(runs, jobs=None):
    """A collector over these run lists ({repository: [run]}); `asked`: the runs whose jobs GitHub was asked for."""
    one = steps.Collector(mock.Mock(), "acme", [{"name": name, "private": True} for name in runs], NOW, control_repo="control")
    one.window_runs = lambda name: runs[name]
    one.status_runs = lambda name, status: []
    one.asked = []

    def run_jobs(name, item, *_a, **_k):
        one.asked.append((name, item["id"]))
        one._job_lists[(name, item["id"])] = []
        return jobs or []
    one.run_jobs = run_jobs
    one.gh.job_log_tail.return_value = ""
    return one


def closes(key, check, github, hours=3):
    """Does the ticket of the finding `key`, gone from now on, close in this many hourly runs that each read `github`?"""
    state = {"schema": 1, "findings": {key: {"fingerprint": "f", "ticket": "acme/app#1", "action": "ticket", "repo": "app", "title": "It is broken", "check": check}}}
    for hour in range(hours):
        now = NOW + timedelta(hours=hour)
        after, _changes = doctor.update_state(state, [], now)
        doctor.track_clearing(state, after, [], {check}, now, github)
        state = after
    return bool(doctor.due_to_close(state))


class WhatIsReadFirst(unittest.TestCase):
    def test_a_repository_with_hundreds_of_failed_runs_hides_no_other(self):
        one = collector({"busy": [run(1000 + n, n) for n in range(243)], "quiet": [run(5, 900)]}, [{"id": 9, "name": "tests", "conclusion": "failure"}])
        found = one.failed_runs()
        self.assertIn(("quiet", 5), [(f["repo"], f["run_id"]) for f in found])
        self.assertEqual(len(one.asked), steps.MAX_FAILED_RUNS)
        self.assertEqual([f["run_id"] for f in found if f["repo"] == "busy"][:5], [1000, 1001, 1002, 1003, 1004], "the newest first")
        self.assertTrue(any(p.startswith("failed runs: 60 of 244 were read, newest first (184 failed and 0 cancelled") for p in one.problems), one.problems)
        self.assertIn("flakes:busy:1200", one.beyond["keys"])
        self.assertNotIn("flakes:quiet:5", one.beyond["keys"])

    def test_cancelled_runs_take_only_the_places_kept_for_them(self):
        many = [run(1000 + n, n, "cancelled") for n in range(179)]
        failed = [run(1, 700), *[run(2000 + n, 800 + n) for n in range(steps.MAX_FAILED_RUNS)]]
        one = collector({"busy": many + failed})
        one.failed_runs()
        looked = [ident for _name, ident in one.asked]
        self.assertEqual((sum(i < 2000 and i != 1 for i in looked), 1 in looked, len(looked)), (steps.KEPT_FOR_CANCELLED, True, steps.MAX_FAILED_RUNS))
        one = collector({"busy": many + failed[:1]})
        one.failed_runs()
        self.assertEqual(len(one.asked), steps.MAX_FAILED_RUNS, "with one failed run the rest of the places are theirs")
        one = collector({"busy": many[:5] + failed[:1]})
        one.failed_runs()
        self.assertEqual((len(one.asked), one.problems, one.beyond), (6, [], {}), "all read: nothing is said and nothing is held")

    def test_a_cancelled_run_that_a_newer_one_followed_is_not_read(self):
        one = collector({"busy": [run(2, 1, "success", workflow_id=7), run(1, 5, "cancelled", workflow_id=7)]})
        one.failed_runs()
        self.assertEqual(one.asked, [])

    def test_the_oldest_runs_that_wait_are_read_however_many_are_newer(self):
        waiting = [run(1000 + n, 100 + n, None, "queued") for n in range(300)]
        one = collector({"busy": [run(n, n / 10, "success") for n in range(400)] + waiting})
        _jobs, counted = one.jobs()
        asked = [ident for _name, ident in one.asked]
        self.assertEqual((len(asked), counted["read"], counted["runs"]), (steps.MAX_JOB_LISTS, steps.MAX_JOB_LISTS, 700))
        self.assertIn(1299, asked, "the one that waits longest")
        self.assertEqual(sum(i < 1000 for i in asked), steps.MAX_JOB_LISTS // 2, "and the newest of all")
        self.assertEqual(one.beyond["jobs"], {"unfinished_since": at(100 + 199)})

    def test_the_stores_runs_are_free_and_githubs_are_limited(self):
        one = collector({"control": [run(n, n, "success", path=steps.ARCH_WORKFLOWS[0],
                                         display_title=f"work {'App' if n < 150 else 'old'}#1 new a1") for n in range(190)]})
        one.lane_settings = mock.Mock(amd64="x64", lane="lab", any=set(), unread=False)
        one.kept_jobs = lambda _repo, item, *_a: [] if item["id"] < 120 else None
        _settings, out = one.arch()
        self.assertEqual((len(out), len(one.asked)), (120 + steps.MAX_ARCH_READS, steps.MAX_ARCH_READS))
        self.assertEqual(set(one.beyond["keys"]), {"arch:old"})
        self.assertIn(f"arch: {120 + steps.MAX_ARCH_READS} of the 190", one.problems[0])

    def test_a_run_list_as_long_as_github_gives_says_so(self):
        one = steps.Collector(mock.Mock(), "acme", [{"name": "app"}], NOW)
        one.gh.paginate.return_value = [run(5000 + n, n) for n in range(steps.MAX_RUN_PAGES * 100)]
        one.window_runs("app")
        self.assertEqual(one.beyond["runs"], {"app": 5000})
        self.assertTrue(one.problems[0].startswith("app: the newest 1000 runs"), one.problems)


class TheLabsFiles(unittest.TestCase):
    def test_the_charts_values_come_from_one_query_and_a_failed_one_holds_every_ticket(self):
        values = {f"helm/{chart}/values.yaml": "image:\n  repository: ghcr.io/acme/app\n  tag: " + "a" * 40 + "\n" for chart in ("one", "two")}
        gh = mock.Mock()
        gh.get.return_value = {"tree": [{"path": path} for path in values]}
        gh.files_many.return_value = values
        one = steps.Collector(gh, "acme", [{"name": "lab"}], NOW, lab_repo="lab")
        one.source = mock.Mock(return_value=None)
        one.pins()
        gh.files_many.assert_called_once_with("acme", "lab", "master", sorted(values))
        self.assertEqual(gh.get.call_count, 1, "the tree, and no file on its own")
        gh.files_many.side_effect = GitHubError(502, "POST", "graphql", "Bad gateway")
        self.assertEqual(one.pins(), [])
        self.assertEqual(one.unread_checks, {name for name, _ in doctor.CHECKS})


class WhatStaysOpen(unittest.TestCase):
    def test_only_what_was_not_read(self):
        github = {"beyond": {"keys": ["flakes:app:7"]}}
        self.assertFalse(closes("flakes:app:7", "flakes", github))
        self.assertTrue(closes("flakes:app:8", "flakes", github), "the same check's other tickets close as before")
        self.assertTrue(closes("flakes:app:7", "flakes", {}))

    def test_runs_older_than_the_list_wait_for_a_day_at_most(self):
        github = {"window_hours": 24, "beyond": {"runs": {"app": 100}}, "published": [{"repo": "app", "path": "ship.yml"}]}
        for key, check, waits in (("flakes:app:99", "flakes", True), ("flakes:app:100", "flakes", False), ("preempted:app:3", "preempted", True),
                                  ("flakes:lib:99", "flakes", False), ("unpublished:app:image.yml", "unpublished", True),
                                  ("unpublished:app:ship.yml", "unpublished", False), ("workflows:lib:ci.yml", "workflows", False)):
            with self.subTest(key):
                self.assertEqual(closes(key, check, github), not waits)
                self.assertTrue(closes(key, check, github, hours=28), "after a day the run would have left the list anyway")

    def test_a_lane_closes_once_enough_of_its_jobs_were_read(self):
        jobs = [{"labels": ["lab-x64"]}] * doctor.LANE_MIN_JOBS
        for since, stuck, lanes, over in ((None, True, True, True), (at(5), False, True, False), (at(60), False, True, False)):
            github = {"jobs": jobs, "beyond": {"jobs": {"unfinished_since": since}}}
            with self.subTest(since):
                self.assertEqual((closes("stuck:lab-x64", "stuck", github), closes("lanes:lab-x64", "lanes", github), closes("passed_over:lab-x64", "passed_over", github)),
                                 (stuck, lanes, over))
        few = {"jobs": jobs[1:], "beyond": {"jobs": {"unfinished_since": None}}}
        self.assertFalse(closes("lanes:lab-x64", "lanes", few))
        self.assertTrue(closes("lanes:lab-x64", "lanes", {"jobs": jobs[1:]}), "nothing was cut")


class TheQueries(unittest.TestCase):
    def client(self, *answers):
        gh = GitHub("token")
        gh.sent = []
        left = list(answers)
        gh._graphql = lambda name, body: gh.sent.append((name, body)) or left.pop(0)
        return gh

    def page(self, nodes, after=None):
        return {"data": {"repository": {"pullRequests": {"nodes": [{"number": n, "mergeable": m} for n, m in nodes],
                                                         "pageInfo": {"hasNextPage": bool(after), "endCursor": after}}}}}

    def test_every_page_of_the_open_pull_requests(self):
        gh = self.client(self.page([(1, "UNKNOWN")], "c1"), self.page([(2, "CONFLICTING")]))
        self.assertEqual(gh.pull_conflicts("acme", "app"), {1: "UNKNOWN", 2: "CONFLICTING"})
        self.assertEqual([body["variables"]["after"] for _name, body in gh.sent], [None, "c1"])

    def test_many_files_in_one_query(self):
        paths = [f"helm/c{n}/values.yaml" for n in range(github_mod.FILES_BATCH + 1)]
        gh = self.client({"data": {"repository": {**{f"f{n}": {"text": f"n: {n}", "isTruncated": False} for n in range(github_mod.FILES_BATCH)}, "f1": None}}},
                         {"data": {"repository": {"f0": {"text": "", "isTruncated": False}}}})
        found = gh.files_many("acme", "lab", "main", paths)
        self.assertEqual((len(gh.sent), found[paths[2]], found[paths[-1]], paths[1] in found), (2, "n: 2", "", False))
        self.assertEqual(gh.sent[0][1]["variables"]["f2"], "main:helm/c2/values.yaml")
        for bad in ({"data": {"repository": {"f0": {"text": "a", "isTruncated": True}}}}, {"errors": [{}], "data": {"repository": {"f0": None}}}, None):
            with self.subTest(str(bad)), self.assertRaises(GitHubError):
                self.client(bad).files_many("acme", "lab", "main", paths[:1])

    def test_half_an_answer_is_a_failed_read(self):
        for bad in ({"errors": [{"message": "timeout"}], "data": {"repository": None}}, {"data": {"repository": None}}, None, self.page([(1, "MERGEABLE")], "c1")):
            with self.subTest(str(bad)[:40]), self.assertRaises(GitHubError):
                self.client(bad, {"data": None}).pull_conflicts("acme", "app")
        with self.assertRaises(GitHubError):
            self.client({"data": None}).behind_many("acme", "app", [("main", "a" * 40)])

    def test_how_far_behind_goes_as_variables_in_batches_and_what_is_missing_is_left_out(self):
        pairs = [("main", f"{n:040x}") for n in range(github_mod.BEHIND_BATCH + 1)]
        first = {"data": {"repository": {f"c{n}": {"compare": {"behindBy": n}} for n in range(github_mod.BEHIND_BATCH)}}}
        first["data"]["repository"]["c3"] = {"compare": None}
        gh = self.client(first, {"data": {"repository": {"c0": None}}})
        found = gh.behind_many("acme", "app", pairs + pairs[:2])
        self.assertEqual((len(gh.sent), len(found), found[pairs[4]]), (2, github_mod.BEHIND_BATCH - 1, 4))
        self.assertNotIn(pairs[3], found)
        self.assertEqual(gh.sent[0][1]["variables"]["b0"], "refs/heads/main")
        self.assertNotIn(pairs[0][1], gh.sent[0][1]["query"], "nothing of a pull request is written into a query")


if __name__ == "__main__":
    unittest.main()
