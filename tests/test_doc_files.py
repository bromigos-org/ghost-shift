"""`doc_files` (agentlib/schedules.py): a docs job's snapshot lists each
repository's doc files and the files each closed pull request changed, so
its tickets can name exact paths. No network."""

import unittest

import fake_github as fx
from fake_github import NOW, FakeGitHub

import schedule
from agentlib import schedules
from agentlib.github import GitHubError


def job(extra=""):
    return schedules.parse("docs", "---\nname: Docs\nwhen: sat 07:00\ntools: [github-read]\nmay_file: 3\nfile_to: tracker\nshape: ticket\n"
                                   f"{extra}---\nCompare the merged changes with the docs of each product.\n")


class Key(unittest.TestCase):
    def test_off_by_default_and_a_flag(self):
        self.assertFalse(job().doc_files)
        self.assertTrue(job("doc_files: true\n").doc_files)
        with self.assertRaises(schedules.ScheduleError):
            job("doc_files: yes please\n")


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.trees = {"app": ["README.md", "docs/board.md", "docs/img/shot.png", "manual/src/commands.md", "src/main.rs",
                                 "node_modules/x/README.md", ".github/PULL_REQUEST_TEMPLATE.md", "site/page.mdx"]}
        self.gh.closed["app"] = [dict(fx.issue(12, ()), pull_request={}, closed_at=fx.ago(hours=3)), dict(fx.issue(13, ()), closed_at=fx.ago(hours=3))]
        self.gh.files[("app", 12)] = [{"filename": "src/main.rs"}, {"filename": "docs/board.md"}]
        self.repo = self.gh.repos[0]

    def test_doc_files_and_what_each_pull_request_changed(self):
        data = schedule.snapshot_repo(fx.cfg(), self.gh, self.repo, NOW, doc_files=True)
        self.assertEqual(data["doc_files"], ["README.md", "docs/board.md", "manual/src/commands.md", "site/page.mdx"])
        self.assertEqual(data["pull_request_files"], [{"number": 12, "files": ["src/main.rs", "docs/board.md"]}], "issues get no file list")

    def test_only_when_asked_and_a_failure_is_said(self):
        self.assertNotIn("doc_files", schedule.snapshot_repo(fx.cfg(), self.gh, self.repo, NOW))
        self.gh.tree_paths = lambda *a: (_ for _ in ()).throw(GitHubError(502, "GET", "tree", "bad gateway"))
        data = schedule.snapshot_repo(fx.cfg(), self.gh, self.repo, NOW, doc_files=True)
        self.assertEqual(data["doc_files"], [])
        self.assertIn("doc_files: 502", data["could_not_fetch"])


if __name__ == "__main__":
    unittest.main()
