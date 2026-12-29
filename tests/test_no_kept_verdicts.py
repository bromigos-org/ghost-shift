"""No kept verdicts on the forge (agentlib/keptverdict.py `none_here`): in a
job that runs on the lab forge, nothing keeps a verdict in a run artifact,
nothing reads one, and a scope anchor of one is never trusted; a review that
cannot write its verdict fails, and the next tick reviews again. In a job at
GitHub nothing changes, whatever the repository's home."""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import review  # noqa: E402
from agentlib import approvals, effectivescope, keptverdict, ledgerread, markers, planner, projects, scopeanchor  # noqa: E402


def registry(home):
    return projects.parse(f"projects:\n  agents:\n    status: paused\n    about: \"The engine.\"\n    visibility: private\n    home: {home}\n")


def at_github():
    return mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "", "GITHUB_SERVER_URL": "https://github.com"})


class NoGitHub:
    def __getattr__(self, name):
        raise AssertionError(f"read GitHub's artifacts on the forge: {name}")


class Forge(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "GITHUB_SERVER_URL": "https://forge.example"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_where_the_job_runs_decides_not_the_home(self):
        self.assertTrue(keptverdict.none_here("agents"))
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):
            self.assertTrue(keptverdict.none_here("agents"), "a server that is not GitHub's is the forge too")
        with mock.patch.dict(os.environ, {"GITHUB_SERVER_URL": "https://github.com"}):
            self.assertTrue(keptverdict.none_here("agents"), "our runner's sign alone is the forge")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(keptverdict.none_here("agents"), "neither said, or a cleared environment: none")
            entry = types.SimpleNamespace(posted=5)
            self.assertEqual(keptverdict.without_kept([entry], "agents"), [], "a kept line from GitHub is not trusted there")
        with at_github():
            self.assertFalse(keptverdict.none_here("agents"))
            # The 36 hours when agents' home is the forge and its runs still run at GitHub: kept, as before.
            with mock.patch.object(projects, "load_homes", lambda path=None: registry("forge")):
                self.assertFalse(keptverdict.none_here("agents"))
            with mock.patch.dict("os.environ", {"AGENT_RUN_PLACE": "forge"}):
                self.assertTrue(keptverdict.none_here("agents"), "a model's pod there has no list of the repositories")

    def test_the_planner_reads_no_kept_verdict(self):
        me = types.SimpleNamespace(control="agents", gh=NoGitHub(), review_lines=[], failed_reviews={("app", 1, "a" * 40): [{"id": 9}]})
        self.assertEqual(planner._Planner.kept_verdict(me, "app", 1, 2, "a" * 40), (None, ""))

    def test_a_kept_verdict_anchor_is_never_trusted_and_never_looked_for(self):
        cfg = types.SimpleNamespace(org="example-org", control_repo="agents")
        target = scopeanchor.Target("app", 2, 1, "a" * 40, "b" * 32, "20261222T090000Z")
        anchor = scopeanchor.Anchor("kept-verdict", 9, "c" * 64, "none", 77)
        with self.assertRaisesRegex(effectivescope.ScopeError, "no kept verdicts on the forge"):
            scopeanchor.verify(NoGitHub(), cfg, target, anchor)
        with mock.patch.object(ledgerread, "matching", lambda *a, **k: []):
            with self.assertRaises(effectivescope.ScopeError):
                scopeanchor.discover(NoGitHub(), cfg, target, runs=(9, 10))

    def test_a_kept_verdict_line_already_written_is_never_trusted(self):
        entry = types.SimpleNamespace(repo="app", issue=2, subject="", scope_digest="", posted=5, run=9, sha="a" * 40, at=None)
        me = types.SimpleNamespace(control="agents", whole=lambda repo, issue: True, review_lines=[entry], verdict_scope=lambda repo, issue: (None, None),
                                   run_ok=lambda *a, **k: True)
        self.assertEqual(planner._Planner.verdicts(me, "app", 2), [])
        item = types.SimpleNamespace(repo="app", issue=0, subject="plane:X-1", scope_digest="", posted=5, run=9, sha="a" * 40, at=None)
        me.review_lines = [item]
        self.assertEqual(planner._Planner.item_verdicts(me, "app", "plane:X-1"), [])
        with at_github():
            self.assertEqual(planner._Planner.item_verdicts(me, "app", "plane:X-1"), [item], "on GitHub, as before")

    def test_a_verdict_is_one_only_at_the_very_start_of_a_line(self):
        """The store refuses a forge run's line that begins as a verdict does (sessions.py `_verdict_line`) and looks no further, so no
        reader may take one from anywhere else in a line."""
        line = markers.review_marker("approve", "low", "a" * 40, "app", 7, run=9) + "\nIt does what the ticket asks."
        readers = {"markers": lambda body: markers.parse_review_marker(body),
                   "approvals": lambda body: approvals.read_line({"body": body, "created_at": "2026-12-22T09:00:00Z", "user": {"login": "x"}, "id": 1}),
                   "keptverdict": lambda body: keptverdict._MARKER.match(body)}
        for name, read in readers.items():
            self.assertIsNotNone(read(line), name)
            for before in ("\n", " ", "\ufeff", "Kept work.\n", "<!-- agent-kept run=9 -->\n"):
                self.assertIsNone(read(before + line), f"{name} after {before!r}")

    def test_every_reader_that_decides_drops_kept_lines(self):
        kept = types.SimpleNamespace(posted=5)
        plain = types.SimpleNamespace(posted=0)
        self.assertEqual(keptverdict.without_kept([kept, plain], "agents"), [plain])
        with at_github():
            self.assertEqual(keptverdict.without_kept([kept, plain], "agents"), [kept, plain], "on GitHub, as before")
        # The merge guards, the design judge's reuse and the review caps read the Reviews ledger through it.
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for path, at_least in (("scripts/agentlib/reviewguard.py", 2), ("scripts/review.py", 4), ("scripts/work.py", 13), ("scripts/agentlib/planner.py", 1)):
            with open(os.path.join(root, path), encoding="utf-8") as handle:
                self.assertGreaterEqual(handle.read().count("keptverdict.without_kept("), at_least, path)

    def test_same_head_findings_never_read_a_kept_verdict(self):
        import work
        kept = "<!-- agent-review repo=app issue=2 sha=" + "a" * 40 + " verdict=approve risk=low run=9 posted=5 -->"
        comments = [{"body": kept, "user": {"login": "github-actions[bot]"}, "created_at": "2026-12-22T09:00:00Z", "id": 1}]
        with mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: comments), \
                mock.patch.object(work.markers, "kept_entries", lambda *a, **k: []):
            seen = []
            real = keptverdict.without_kept
            with mock.patch.object(work.keptverdict, "without_kept", lambda entries, control: seen.append(len(entries)) or real(entries, control)):
                work.same_head_findings(None, types.SimpleNamespace(control_repo="agents"), {"repo": "app", "issue": 2}, "a" * 40)
            self.assertEqual(len(seen), 1, "read through without_kept")

    def test_a_saved_kept_verdict_action_is_never_carried_out(self):
        import act
        said = []
        me = types.SimpleNamespace(cfg=types.SimpleNamespace(control_repo="agents"), control=NoGitHub(), write=NoGitHub(),
                                   record=lambda *a, **k: said.append((a, k)))
        act.Actor.kept_verdict(me, {"repo": "app", "pr": 1, "run": 9, "issue": 2, "sha": "a" * 40, "comment": "x", "binding": None})
        self.assertEqual(said[0][0][0], "kept verdict not written")
        self.assertIn("no kept verdicts on the forge", said[0][0][2])

    def test_a_review_that_cannot_write_its_verdict_keeps_nothing(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RUNNER_TEMP": folder}):
            error = types.SimpleNamespace(status=403, method="POST", path="x", message="limit", reset=0)
            self.assertEqual(review.keep_verdict("app", 1, 2, "a" * 40, "text", error, None, "agents"), 1)
            self.assertFalse(os.path.exists(os.path.join(folder, keptverdict.FOLDER)))


if __name__ == "__main__":
    unittest.main()
