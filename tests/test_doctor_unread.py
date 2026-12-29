"""A read of GitHub that failed closes no ticket (scripts/doctor.py `Collector.attempt`,
`FEEDS`; agentlib/doctor.py `checks_that_ran`; docs/shift-doctor.md, "Tickets close when
fixed"). A rate limit in the middle of a run made a list empty, and an empty list read as
"nothing wrong". Business-neutral: made-up fixtures only."""
import ast
import inspect
import re
import unittest
from datetime import timedelta

from fake_github import NOW

import doctor as steps
from agentlib import doctor
from agentlib.github import GitHubError

LIMIT = GitHubError(403, "GET", "x", "API rate limit exceeded")
REAL = {name for name, _ in doctor.CHECKS}


class Hub:
    """Every read ends in `error`; without one there is nothing to find."""

    def __init__(self, error=None):
        self.error = error

    def _ask(self, what):
        if self.error is None:
            return []
        raise self.error

    def get(self, path, **_params):
        return self._ask(path)

    def paginate(self, path, *_a, **_k):
        return self._ask(path)

    def open_pulls(self, _org, name):
        return self._ask(name)

    def workflow_paths(self, _org, name, _ref):
        return self._ask(name)

    def job_log_tail(self, _org, _name, _job, _most):
        return self._ask("log")


def collector(hub):
    return steps.Collector(hub, "acme", [{"name": "app", "default_branch": "main"}], NOW, control_repo="control")


def closes(check, github, runs=3):
    """The tickets that close when `check`'s finding is gone from `runs` runs that each read `github`."""
    key = f"{check}:app"
    state = {"schema": 1, "findings": {key: {"fingerprint": "f", "ticket": "acme/app#1", "action": "ticket", "repo": "app", "title": "It is broken",
                                             "check": check, "first_seen": "2026-11-20T00:00:00Z"}}}
    for hour in range(runs):
        now = NOW + timedelta(hours=hour)
        after, _changes = doctor.update_state(state, [], now)
        doctor.track_clearing(state, after, [], doctor.checks_that_ran(github, None, []), now)
        state = after
    return [due["ticket"] for due in doctor.due_to_close(state)]


class NoTicketCloses(unittest.TestCase):
    def unread(self, one):
        return {"unread_checks": sorted(getattr(one, "unread_checks", set()))}

    def test_a_list_github_did_not_give_closes_no_ticket(self):
        for error in (LIMIT, GitHubError(502, "GET", "x", "Bad gateway"), GitHubError(404, "GET", "x", "Not Found"), TimeoutError("timed out"), ValueError("no JSON")):
            with self.subTest(str(error)):
                one = collector(Hub(error))
                self.assertEqual(one.open_pulls("app"), [])
                self.assertEqual(closes("stalled_pulls", self.unread(one)), [])
        one = collector(Hub())
        self.assertEqual(one.open_pulls("app"), [])
        self.assertEqual(closes("stalled_pulls", self.unread(one)), ["acme/app#1"], "read, and there is none: it closes as before")

    def test_only_the_checks_the_read_feeds_wait(self):
        one = collector(Hub(LIMIT))
        one.open_pulls("app")
        self.assertEqual(closes("ci_gap", self.unread(one)), ["acme/app#1"])
        self.assertEqual(one.unread_checks, set(steps.FEEDS["open_pulls"]))

    def test_the_reads_that_catch_their_own_error_say_so_too(self):
        one = collector(Hub(LIMIT))
        one.workflow_files()
        self.assertEqual(closes("ci_gap", self.unread(one)), [])
        one = collector(Hub())
        one.gh.get = lambda path, **_k: [{"sha": "a" * 40, "commit": {"message": "Landed", "tree": {"sha": "t"}, "committer": {"date": doctor.iso(NOW - timedelta(minutes=45))}}}]
        one.gh.workflow_paths = lambda *_a: ["ci.yml"]
        one.gh.check_runs = lambda *_a: (_ for _ in ()).throw(LIMIT)
        self.assertEqual(one.unproven_main(), [])
        self.assertEqual(one.unread_checks, {"unproven_main"})
        self.assertEqual(closes("unproven_main", self.unread(one)), [])

    def test_a_log_github_does_not_have_is_an_answer(self):
        """The one read that fails in most runs (30 reports of 2026-12-20 to 22): counted as failed, no ticket would ever close."""
        for status, waits in ((404, False), (410, False), (403, True), (500, True)):
            with self.subTest(status):
                one = collector(Hub(GitHubError(status, "GET", "x", "")))
                one._runs = {"app": [{"id": 7, "status": "completed", "conclusion": "failure", "event": next(iter(steps.FLAKE_EVENTS)), "workflow_id": 1}]}
                one.run_jobs = lambda *_a, **_k: [{"id": 9, "name": "tests", "conclusion": "failure", "steps": []}]
                one.window_runs = lambda name: one._runs[name]
                self.assertEqual(one.failed_runs()[0]["jobs"][0]["log_tail"], "")
                self.assertEqual(bool(getattr(one, "unread_checks", set())), waits)
                self.assertTrue(one.problems, "said in the report either way")

    def test_every_snapshot_hands_the_checks_on(self):
        source = inspect.getsource(steps.Collector)
        self.assertEqual(source.count('data["could_not_fetch"] = '), source.count('data["unread_checks"] = '))


class Feeds(unittest.TestCase):
    def test_every_collecting_method_says_which_checks_it_feeds(self):
        """A new one that reads must be put in FEEDS with its checks, or in FEEDS_ALL: which of the two is a decision, never an accident."""
        reads, tree = set(), ast.parse(inspect.getsource(steps.Collector)).body[0]
        for method in tree.body:
            if not isinstance(method, ast.FunctionDef) or method.name in ("attempt", "from_left"):
                continue
            for call in ast.walk(method):
                if isinstance(call, ast.Call) and ast.unparse(call.func) in ("self.attempt", "self.from_left"):
                    fetch = ast.unparse(call.args[1])
                    reads.add(fetch.removeprefix("self.") if re.fullmatch(r"self\.\w+", fetch) else method.name)
        self.assertGreater(len(reads), 50)
        self.assertEqual(sorted(reads - set(steps.FEEDS) - steps.FEEDS_ALL), [], "say in FEEDS which checks it feeds, or put it in FEEDS_ALL")
        self.assertEqual(sorted(set(steps.FEEDS) & steps.FEEDS_ALL), [])
        self.assertEqual(sorted((set(steps.FEEDS) | steps.FEEDS_ALL) - reads), [], "no longer reads anything")

    def test_every_reader_named_in_the_table_is_there_and_feeds_real_checks(self):
        for method, fed in steps.FEEDS.items():
            self.assertTrue(callable(getattr(steps.Collector, method, None)), method)
            self.assertLessEqual(set(fed), REAL, method)
        one = collector(Hub())
        one.unproven("Collector.somebody_new.<locals>.<lambda>")
        self.assertEqual(one.unread_checks, REAL)


if __name__ == "__main__":
    unittest.main()
