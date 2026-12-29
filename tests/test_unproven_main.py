"""The shift doctor's `unproven_main` (docs/shift-doctor.md; scripts/doctor.py
`unproven_main`): a commit on a default branch with no green required checks
is an urgent ticket (2026-12-17: the lab merge queue's lane landed three
commits with every check queued). Business-neutral: made-up fixtures only."""
import os
import unittest
from datetime import timedelta

from fake_github import NOW

import doctor as steps
from agentlib import doctor, schedules
from agentlib.github import GitHubError

SCHEDULES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schedules")
A, B, C, Q = "a" * 40, "b" * 40, "c" * 40, "d" * 40
OK = [{"name": "tests", "status": "completed", "conclusion": "success"}]


def commit(sha, title, minutes, tree="t" * 40):
    return {"sha": sha, "commit": {"message": title + "\n\nbody", "tree": {"sha": tree}, "committer": {"date": doctor.iso(NOW - timedelta(minutes=minutes))}}}


class Hub:
    def __init__(self, commits, checks=None, queue=None, trees=None, workflows=("ci.yml",)):
        self.commits, self.checks, self.queue, self.trees, self.workflows, self.calls = commits, checks or {}, queue or {}, trees or {}, list(workflows), []
        self.pulls = {}                    # number -> (its head, what it merged as)

    def get(self, path, **params):
        self.calls.append(path)
        if path.endswith("/commits"):
            return self.commits
        if path.endswith("/actions/runs"):
            return {"workflow_runs": [{"head_sha": s} for s in self.queue.get(params["branch"], [])]}
        if "/pulls/" in path:
            head, merged = self.pulls.get(int(path.rsplit("/", 1)[1]), ("", ""))
            return {"head": {"sha": head}, "merge_commit_sha": merged}
        if "/git/commits/" in path:
            return {"tree": {"sha": self.trees.get(path.rsplit("/", 1)[1])}}
        raise AssertionError(path)

    def workflow_paths(self, org, name, ref):
        return self.workflows

    def check_runs(self, org, name, sha):
        self.calls.append(sha)
        found = self.checks.get(sha, [])
        if isinstance(found, Exception):
            raise found
        return found


def look(hub, required=("app: tests",), proven=None):
    c = steps.Collector(hub, "acme", [{"name": "app", "default_branch": "main"}], NOW, control_repo="control", required_checks=required, proven_main=proven)
    return c, c.unproven_main()


def findings(entries):
    return doctor.check_unproven_main({"unproven_main": entries, "org": "acme", "control_repo": "control"})


class Proof(unittest.TestCase):
    def test_every_kind_of_not_green_is_unproven(self):
        for name, checks in {"never ran": [], "queued": [{"name": "tests", "status": "queued", "conclusion": None}],
                             "cancelled": [{"name": "tests", "status": "completed", "conclusion": "cancelled"}],
                             "skipped": [{"name": "tests", "status": "completed", "conclusion": "skipped"}],
                             "failed": [{"name": "tests", "status": "completed", "conclusion": "failure"}],
                             "only another check": [{"name": "lint", "status": "completed", "conclusion": "success"}]}.items():
            with self.subTest(name):
                _, (entry,) = look(Hub([commit(A, "Landed", 45)], {A: checks}))
                self.assertIn("required check `tests`", entry["why"])

    def test_its_own_green_checks_prove_it_once_and_it_is_not_read_again(self):
        c, found = look(Hub([commit(A, "Landed", 45)], {A: OK}))
        self.assertEqual((found, c.proven_main), ([], [A]))
        hub = Hub([commit(A, "Landed", 45)])
        self.assertEqual(look(hub, proven={"shas": [A]})[1], [])
        self.assertNotIn(A, hub.calls)

    def test_only_the_days_proven_commits_are_kept_and_none_of_them_is_asked_for_again(self):
        """2026-12-26: the last 1,000 were kept, 32,964 characters of the doctor's own page."""
        day = {f"{n:040x}": n for n in range(1, 31)}
        hub = Hub([commit(sha, f"Change {n}", 45 + n) for sha, n in day.items()] + [commit(B, "Two days ago", 60 * 47)], {sha: OK for sha in (*day, B)})
        c, found = look(hub, proven={"shas": [B] + [f"{n:040x}" for n in range(500, 1400)]})
        self.assertEqual((found, set(c.proven_main)), ([], set(day)))
        hub.calls.clear()
        again, _found = look(hub, proven={"shas": c.proven_main})
        self.assertEqual((again.proven_main, [call for call in hub.calls if call in day]), (c.proven_main, []))

    def test_a_repository_that_could_not_be_read_keeps_its_earlier_ones(self):
        def refuse(*_args, **_params):
            raise GitHubError(502, "GET", "", "Bad gateway")

        for name in ("get", "workflow_paths"):
            hub = Hub([commit(A, "Landed", 45)], {A: OK})
            setattr(hub, name, refuse)
            c, _found = look(hub, proven={"shas": [B]})
            self.assertEqual(c.proven_main, [B], name)

    def test_the_queues_green_test_of_the_same_tree_proves_a_squash_and_another_tree_does_not(self):
        hub = Hub([commit(A, "Change (#7)", 45)], {Q: OK}, {"merge-queue/main/pr-7": [Q]}, {Q: "t" * 40})
        self.assertEqual(look(hub)[1], [])
        hub.trees[Q] = "x" * 40
        self.assertEqual(len(look(hub)[1]), 1)

    def test_a_gates_squash_is_proven_by_the_head_it_merged_and_by_no_other(self):
        # 2026-12-17: ten of agents' newest commits were squashed by the gate on their own green heads.
        hub = Hub([commit(A, "Change (#7)", 45)], {Q: OK})
        hub.pulls[7] = (Q, A)
        self.assertEqual(look(hub)[1], [])
        hub.pulls[7] = (Q, B)
        self.assertEqual(len(look(hub)[1]), 1, "that pull request merged as another commit")
        hub.pulls[7] = (A, A)
        self.assertEqual(len(look(hub)[1]), 1, "a fast-forward is its own head: only its own checks count")

    def test_a_squash_of_the_same_batch_is_proven_by_the_one_behind_it_a_fast_forward_never(self):
        queue = {"merge-queue/main/pr-8": [Q]}
        hub = Hub([commit(B, "Second (#8)", 45), commit(A, "First (#7)", 45.5, tree="u" * 40)], {Q: OK}, queue, {Q: "t" * 40})
        self.assertEqual(look(hub)[1], [])
        hub.commits[1] = commit(A, "First (#7)", 60, tree="u" * 40)
        self.assertEqual([e["sha"] for e in look(hub)[1]], [A], "landed a quarter of an hour before: another batch")
        # The three of 2026-12-17: fast-forwarded, the last one's checks green an hour later prove only itself.
        hub = Hub([commit(C, "Third", 45), commit(B, "Second", 45), commit(A, "First", 45)], {C: OK})
        self.assertEqual([e["sha"] for e in look(hub)[1]], [B, A])

    def test_tip_first_entries_that_never_had_a_queue_branch_are_proven_by_their_groups_tip(self):
        """mergequeue docs/merge-queue.md, "The last commit first": only the last of a group had a merge-queue/main/pr-N
        branch; those ahead of it landed seconds before it, on its green test. No branch is no finding then, and no
        proof either when nothing proves the tip."""
        queue = {"merge-queue/main/pr-9": [Q]}
        landed = [commit(C, "Third (#9)", 45), commit(B, "Second (#8)", 45.1, tree="v" * 40), commit(A, "First (#7)", 45.2, tree="u" * 40)]
        self.assertEqual(look(Hub(list(landed), {Q: OK}, queue, {Q: "t" * 40}))[1], [])
        self.assertEqual([e["sha"] for e in look(Hub(list(landed), {}, queue, {Q: "t" * 40}))[1]], [C, B, A], "the tip's test was not green")

    def test_a_fast_forwarded_commit_dated_before_its_parent_landed_after_it(self):
        _, found = look(Hub([commit(A, "Old work, landed now", 30 * 60), commit(B, "Parent (#7)", 45)], {B: OK}))
        self.assertEqual([(e["sha"], e["minutes"]) for e in found], [(A, 45.0)])

    def test_with_no_named_check_some_success_and_no_failure(self):
        self.assertEqual(look(Hub([commit(A, "x", 45)], {A: OK}), required=())[1], [])
        self.assertEqual(len(look(Hub([commit(A, "x", 45)], {A: OK + [{"name": "b", "conclusion": "failure"}]}), required=())[1]), 1)
        self.assertEqual(look(Hub([commit(A, "x", 45)], workflows=()), required=())[1], [], "nothing checks that repository")

    def test_what_cannot_be_read_is_said_not_judged(self):
        c, found = look(Hub([commit(A, "x", 45)], {A: GitHubError(502, "GET", "checks", "bad gateway")}))
        self.assertEqual((found, c.proven_main), ([], []))
        self.assertIn("app@aaaaaaaaaaaa: checks: 502", c.problems)


class Finding(unittest.TestCase):
    def entry(self, sha=A, minutes=45.0, repo="app"):
        return {"repo": repo, "branch": "main", "sha": sha, "title": "Landed", "why": "its required check `tests` is queued", "minutes": minutes}

    def test_one_urgent_ticket_a_repository_naming_each_commit(self):
        (f,) = findings([self.entry(), self.entry(B)])
        self.assertEqual((f.severity, f.action, f.repo, f.lane), ("block", "ticket", "control", "coordinator"))
        self.assertEqual(f.ticket_title, "Urgent: 2 commit(s) on app's default branch have no green required checks")
        self.assertIn(A[:12], f.ticket_body)
        self.assertIn("is queued", f.ticket_body)

    def test_not_before_its_checks_had_time_nor_after_a_day(self):
        self.assertEqual(findings([self.entry(minutes=20.0), self.entry(B, minutes=25 * 60.0)]), [])

    def test_its_settings_hide_no_method_of_the_collector(self):
        """git merged this check's list and another check's method, both named
        `required_checks`, without a word: the hourly run would have crashed."""
        c = steps.Collector(Hub([]), "acme", [], NOW, control_repo="control", required_checks=("app: tests",))
        self.assertEqual([name for name in vars(c) if callable(getattr(type(c), name, None))], [])
        self.assertIsNone(c.required_checks(), "no lab repository: no list, and no crash")

    def test_the_doctor_runs_it(self):
        self.assertIn("unproven_main", [name for name, _ in doctor.CHECKS])

    @unittest.skipUnless(os.path.isfile(os.path.join(SCHEDULES, "shift-doctor.md")), "a copy of the engine without this business's schedules/")
    def test_the_schedule_names_the_checks(self):
        for line in schedules.load_one(SCHEDULES, "shift-doctor").required_checks:
            self.assertRegex(line, r"^[A-Za-z0-9._-]+: \S")


if __name__ == "__main__":
    unittest.main()
