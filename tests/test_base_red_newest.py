"""A red default branch holds a first start only on what a change could fail
(planner `base_red_hold`, `default_branch_red`; control#5769).

On 2026-12-22 ghost's main waited as red although the newest macOS run on its
commit passed: an older run of the same check, in another check suite (a push
run and a scheduled run of one workflow on one commit), was still listed. And
two bromigOS tickets waited only because a publishing job no pull request runs
(Chart) failed on a scheduled run.

The shapes below follow GitHub's REST API (docs.github.com/en/rest, API
version 2022-11-28, read 2026-12-23): "List check runs for a Git reference"
gives each run its `id`, `name`, `head_sha`, `status`, `conclusion`,
`started_at`, `completed_at`, `app.slug` and `check_suite.id`, and with
`filter=latest` (what agentlib/github.py `check_runs` asks) keeps only the
newest run of a name *within a check suite*, so two suites of one commit both
stay listed; "List workflow runs for a repository" (`head_sha=`) gives each
run its `path`, `event` and `check_suite_id`; "Get repository content" gives a
workflow file's text. The fake answers only what was set, as GitHub answers
404 or nothing for the rest.
"""

import unittest

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import planner, preflight

TREE = ["src/parser.py", "tests/test_parser.py"]
SHA = "c" * 40

CI_YML = "name: CI\non:\n  push:\n    branches: [main]\n  pull_request:\n  schedule:\n    - cron: '0 * * * *'\njobs:\n  tests:\n    runs-on: ubuntu-latest\n"
CHART_YML = "name: Chart\non:\n  push:\n    branches: [main]\n  schedule:\n    - cron: '0 3 * * *'\njobs:\n  chart:\n    runs-on: ubuntu-latest\n"


def check(name, conclusion, id, suite, started, status="completed"):
    return {"id": id, "name": name, "head_sha": SHA, "status": status, "conclusion": conclusion if status == "completed" else None,
            "started_at": started, "completed_at": started if status == "completed" else None,
            "app": {"slug": "github-actions"}, "check_suite": {"id": suite}, "output": {}}


def wf_run(id, path, suite, event, conclusion):
    return {"id": id, "name": path.rsplit("/", 1)[-1], "path": path, "check_suite_id": suite, "event": event, "head_sha": SHA,
            "head_branch": "main", "status": "completed", "conclusion": conclusion, "pull_requests": []}


class BaseRed(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.trees = {"app": TREE}
        self.gh.branches[("app", "main")] = SHA
        self.gh.contents[("app", SHA, ".github/workflows/ci.yml")] = CI_YML
        self.gh.contents[("app", SHA, ".github/workflows/chart.yml")] = CHART_YML
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        self.gh.items["app"][-1].update(title="Fix the parser", body="Fix the empty-line case in src/parser.py.")

    def plan(self):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2)

    def started(self, p):
        return [a["issue"] for a in p["actions"] if a["type"] == "work"]

    def held(self, p):
        return [w for w in p["waiting"] if w.get("number") == 7 and w.get("kind") == preflight.BASE_KIND]

    def test_a_cancelled_run_then_a_later_pass_of_the_same_check_starts(self):
        self.gh.checks[("app", "main")] = [check("macos", "cancelled", 10, 100, "2026-12-22T17:41:00Z"),
                                           check("macos", "success", 20, 200, "2026-12-22T18:09:00Z")]
        p = self.plan()
        self.assertEqual(self.started(p), [7])
        self.assertEqual(self.held(p), [])

    def test_a_failed_run_then_a_later_pass_of_the_same_check_starts(self):
        # A push run failed, the scheduled run of the same check on the same commit passed later.
        self.gh.checks[("app", "main")] = [check("macos", "success", 20, 200, "2026-12-22T18:09:00Z"),
                                           check("macos", "failure", 10, 100, "2026-12-22T17:41:00Z")]
        self.gh.sha_runs[("app", SHA)] = [wf_run(1, ".github/workflows/ci.yml", 100, "push", "failure"),
                                          wf_run(2, ".github/workflows/ci.yml", 200, "schedule", "success")]
        p = self.plan()
        self.assertEqual(self.started(p), [7])
        self.assertEqual(self.held(p), [])

    def test_only_a_check_no_pull_request_runs_is_red_starts(self):
        self.gh.checks[("app", "main")] = [check("tests", "success", 20, 200, "2026-12-22T18:00:00Z"),
                                           check("chart", "failure", 30, 300, "2026-12-22T03:00:00Z")]
        self.gh.sha_runs[("app", SHA)] = [wf_run(2, ".github/workflows/ci.yml", 200, "push", "success"),
                                          wf_run(3, ".github/workflows/chart.yml", 300, "schedule", "failure")]
        p = self.plan()
        self.assertEqual(self.started(p), [7])
        self.assertEqual(self.held(p), [])

    def test_a_check_pull_requests_run_red_on_its_newest_run_still_holds(self):
        self.gh.checks[("app", "main")] = [check("tests", "success", 10, 100, "2026-12-22T17:00:00Z"),
                                           check("tests", "failure", 20, 200, "2026-12-22T18:00:00Z"),
                                           check("chart", "failure", 30, 300, "2026-12-22T03:00:00Z")]
        self.gh.sha_runs[("app", SHA)] = [wf_run(1, ".github/workflows/ci.yml", 100, "push", "success"),
                                          wf_run(2, ".github/workflows/ci.yml", 200, "schedule", "failure"),
                                          wf_run(3, ".github/workflows/chart.yml", 300, "schedule", "failure")]
        p = self.plan()
        self.assertEqual(self.started(p), [])
        (wait,) = self.held(p)
        self.assertIn("tests", wait["why"])
        self.assertNotIn("chart", wait["why"], "the publishing job is not what holds it")

    def test_a_red_check_whose_workflow_cannot_be_read_still_holds(self):
        # No workflow run names its suite: nothing says no pull request runs it, so it counts.
        self.gh.checks[("app", "main")] = [check("chart", "failure", 30, 300, "2026-12-22T03:00:00Z")]
        p = self.plan()
        self.assertEqual(self.started(p), [])
        self.assertEqual(len(self.held(p)), 1)

    def test_a_workflow_file_that_is_not_there_still_holds(self):
        self.gh.checks[("app", "main")] = [check("chart", "failure", 30, 300, "2026-12-22T03:00:00Z")]
        self.gh.sha_runs[("app", SHA)] = [wf_run(3, ".github/workflows/gone.yml", 300, "schedule", "failure")]
        self.assertEqual(self.started(self.plan()), [])

    def test_a_pull_requests_head_is_judged_as_before(self):
        # head_state itself is unchanged: every check run of a pull request's head counts.
        runs = [check("tests", "success", 20, 200, "2026-12-22T18:00:00Z"), check("tests", "failure", 10, 100, "2026-12-22T17:00:00Z")]
        self.assertEqual(planner.head_state(runs, [])[0], "failure")


class Newest(unittest.TestCase):
    def test_newest_run_of_each_name_is_kept(self):
        runs = [check("a", "failure", 1, 1, "2026-12-22T01:00:00Z"), check("a", "success", 2, 2, "2026-12-22T02:00:00Z"),
                check("b", "failure", 3, 3, "2026-12-22T01:00:00Z")]
        self.assertEqual(sorted(r["id"] for r in planner.newest_checks(runs)), [2, 3])

    def test_a_run_not_started_yet_is_newest(self):
        queued = check("a", None, 5, 5, None, status="queued")
        runs = [check("a", "success", 2, 2, "2026-12-22T02:00:00Z"), queued]
        self.assertEqual(planner.newest_checks(runs), [queued])


if __name__ == "__main__":
    unittest.main()
