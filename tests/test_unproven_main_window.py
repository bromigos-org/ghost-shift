"""The shift doctor's kept proofs (scripts/doctor.py `unproven_main`,
`proven_state`): a commit of a default branch proven green is kept in the
doctor's state with when it landed, for as long as `unproven_main` looks at it
(UNPROVEN_HOURS), and no longer, even while a repository can't be read
(control#6962). Until then one repository whose workflows could not be listed
on every run kept every earlier proof, a day's more each day, back towards the
1,000 that were 40% of the doctor's own page. Business-neutral: made-up
fixtures only, on the same stand-in hub as tests/test_unproven_main.py."""
import unittest
from datetime import timedelta

from fake_github import NOW
from test_unproven_main import OK, Hub, commit

import doctor as steps
from agentlib import doctor
from agentlib.github import GitHubError

REPOS = [{"name": "app", "default_branch": "main"}, {"name": "lib", "default_branch": "main"}]


def refuse(*_args, **_params):
    # What the hub's reads raise when GitHub answers 5xx (agentlib/github.py GitHubError), as tests/test_unproven_main.py has it.
    raise GitHubError(502, "GET", "", "Bad gateway")


def day_hub(now, shas, broken="workflow_paths"):
    """`app` lands `shas` in the 45 minutes to an hour before `now`, each green; every read of `lib` named by `broken` fails."""
    hub = Hub([], {sha: OK for sha in shas})
    hub.commits = [{**commit(sha, f"Change {n}", 0), "commit": {**commit(sha, f"Change {n}", 0)["commit"],
                                                               "committer": {"date": doctor.iso(now - timedelta(minutes=45 + n))}}}
                   for n, sha in enumerate(shas)]
    get, paths = hub.get, hub.workflow_paths

    def get_(path, **params):
        if broken == "get" and "/lib/" in path:
            return refuse()
        return get(path, **params)

    def paths_(org, name, ref):
        if broken == "workflow_paths" and name == "lib":
            return refuse()
        return paths(org, name, ref)

    hub.get, hub.workflow_paths = get_, paths_
    return hub


def written(c):
    """The proofs as the collector writes them into the doctor's state (`collect_all`: `data["proven_main"]`). Before
    control#6962 that was `{"shas": proven_main}` alone (scripts/doctor.py at ad1e318, line 4548), so on that code these tests
    carry its state exactly as it did and fail on the count, not on a name."""
    state = getattr(c, "proven_state", None)
    return state() if state else {"shas": list(c.proven_main)}


def run(now, hub, state):
    c = steps.Collector(hub, "acme", REPOS, now, control_repo="control", required_checks=("app: tests",), proven_main=state)
    found = c.unproven_main()
    return c, found


class KeptProofs(unittest.TestCase):
    def test_unread_repository_keeps_only_in_window_proofs_day_after_day(self):
        state, days = None, []
        for day in range(6):
            now = NOW + timedelta(days=day)
            shas = [f"{day:02x}{n:038x}" for n in range(1, 31)]
            c, found = run(now, day_hub(now, shas), state)
            self.assertEqual(found, [])
            state = written(c)
            days.append(len(c.proven_main))
        # Before control#6962: [30, 60, 90, 120, 150, 180], a day's more each day while `lib` could not be read.
        self.assertEqual(days, [30] * 6)
        self.assertEqual(set(c.proven_main), set(shas))
        self.assertEqual(set(state["landed"]), set(shas))

    def test_in_window_proof_survives_a_failed_read_and_is_not_read_again(self):
        old = "e" * 40                     # landed 20 hours ago, proven by an earlier run: still in the window
        stale = "f" * 40                   # landed 30 hours ago: out of it
        before = {"shas": [stale, old], "landed": {old: doctor.iso(NOW - timedelta(hours=20)), stale: doctor.iso(NOW - timedelta(hours=30))}}
        for broken in ("workflow_paths", "get"):
            with self.subTest(broken):
                hub = day_hub(NOW, ["a" * 40], broken)
                c, _found = run(NOW, hub, before)
                self.assertEqual(set(c.proven_main), {old, "a" * 40})
                self.assertEqual(written(c)["landed"][old], before["landed"][old])
                self.assertNotIn(old, hub.calls)

    def test_a_proof_kept_before_its_landing_was_written_is_kept_one_run_only(self):
        legacy = "e" * 40
        c, _found = run(NOW, day_hub(NOW, [], "get"), {"shas": [legacy]})      # `lib` unread: it may be its own
        self.assertEqual(c.proven_main, [legacy])
        later = NOW + timedelta(hours=1)
        c, _found = run(later, day_hub(later, [], "get"), written(c))
        self.assertEqual(c.proven_main, [])

    def test_a_full_legacy_cache_never_crowds_out_this_runs_proofs(self):
        legacy = [f"{n:040x}" for n in range(10_000, 11_000)]                # 1,000 undated, as the state held them until 2026-12-26
        fresh = [f"{n:040x}" for n in range(1, 31)]
        c, _found = run(NOW, day_hub(NOW, fresh), {"shas": legacy})
        self.assertEqual(len(c.proven_main), 1000)
        self.assertLessEqual(set(fresh), set(c.proven_main))
        later = NOW + timedelta(hours=1)
        again, _found = run(later, day_hub(later, []), written(c))
        self.assertEqual(set(again.proven_main), set(fresh))

    def test_a_landing_that_is_not_a_time_is_not_taken(self):
        sha = "e" * 40
        for landed in ({sha: "yesterday"}, {sha: 5}, ["x"], None):
            with self.subTest(landed=landed):
                c, _found = run(NOW, day_hub(NOW, [], "get"), {"shas": [sha], "landed": landed})
                self.assertEqual(c.proven_main, [sha])                           # undated: kept this run only
                later = NOW + timedelta(hours=1)
                c, _found = run(later, day_hub(later, [], "get"), written(c))
                self.assertEqual(c.proven_main, [])

    def test_rendered_body_stays_under_eighty_percent_of_what_github_takes(self):
        """1,000 runs two hours apart, five commits proven each, with another repository never read: the page carries one day's."""
        state = None
        for number in range(1000):
            now = NOW + timedelta(hours=2 * number)
            c, _found = run(now, day_hub(now, [f"{number:04x}{n:036x}" for n in range(1, 6)]), state)
            state = written(c)
        self.assertLessEqual(len(c.proven_main), 5 * doctor.UNPROVEN_HOURS // 2)
        body = doctor.render_issue({"schema": 1, "updated_at": doctor.iso(now), "findings": {}, "proven_main": state}, [], "act", "https://example.invalid/run", [])
        empty = doctor.render_issue({"schema": 1, "updated_at": doctor.iso(now), "findings": {}}, [], "act", "https://example.invalid/run", [])
        self.assertLess(len(body), doctor.DOC_WARN * doctor.DOC_BODY_CHARS)
        self.assertLess(len(body) - len(empty), 5000)       # 1,000 shas alone were 32,964 characters on 2026-12-26


if __name__ == "__main__":
    unittest.main()
