"""A fix run that merges the default branch in is sized by its own lines
(work.py `check_bundle`), never by what main brought in (ticket 4633: a
595-line pull request measured 30,855 changed lines from its starting head
after merging main, and the 1,000-line gate refused it)."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github as fx  # noqa: E402
import work  # noqa: E402
import test_act_and_work as taw  # noqa: E402
from test_act_and_work import FIX, REAL_PATH, WorkBase, agent, commit, sh  # noqa: E402


def lines(count: int, tag: str) -> str:
    return "".join(f"{tag} = {n}\n" for n in range(count))


class FixRunMergeSize(WorkBase):
    def setUp(self):
        super().setUp()
        self.remote()
        self.counter = 0
        # The pull request as the first run left it: 500 lines on agent/issue-7.
        sh(self.seed, "checkout", "-q", "-b", "agent/issue-7")
        self.pr_head = commit(self.seed, "src/feature.py", lines(500, "a"))
        sh(self.seed, "push", "-q", self.bare, "agent/issue-7")
        sh(self.seed, "checkout", "-q", "main")

    def main_moves(self, count=1500):
        """Main brings in more lines than the whole gate, in a file the pull request never touches."""
        commit(self.seed, "src/elsewhere.py", lines(count, "m"))
        sh(self.seed, "push", "-q", self.bare, "main")
        return self.remote_sha("main")

    def check(self, dest, base):
        self.counter += 1
        path = os.path.join(self.tmp.name, f"fix{self.counter}.bundle")
        sh(dest, "bundle", "create", path, f"{base}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            return work.check_bundle(fx.cfg(), FIX, self.url, "", path, base, "main", os.path.join(self.tmp.name, f"pub{self.counter}"), "123")

    def test_a_fix_run_that_merged_main_counts_its_own_lines_not_mains(self):
        tip = self.main_moves()
        dest, base, _ = self.clone(FIX, pr_head=self.pr_head)
        self.assertEqual(base, self.pr_head, "a fix run starts from its pull request's head")
        sh(dest, "fetch", "-q", "origin", "main", env=taw.BASE_ENV)
        sh(dest, "merge", "-q", "--no-edit", "FETCH_HEAD", env=dict(taw.BASE_ENV, GIT_AUTHOR_NAME="acme-agent[bot]",
                                                                   GIT_AUTHOR_EMAIL=taw.BOT_EMAIL, GIT_COMMITTER_NAME="acme-agent[bot]",
                                                                   GIT_COMMITTER_EMAIL=taw.BOT_EMAIL))
        head = agent(dest, "src/feature.py", lines(95, "b"))
        check = self.check(dest, base)
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual(check["head"], head)
        self.assertEqual(check["fork"], tip, "the pull request now leaves main at its tip")
        self.assertEqual(check["lines"], 595, "the pull request's own lines, as the reviewer sees them; main's 1,500 are not its")
        self.assertLessEqual(check["lines"], fx.cfg().limit("max_changed_lines"))
        self.assertNotIn("src/elsewhere.py", check["paths"])
        self.assertEqual(sorted(path for path, _n in check["per_file"]), ["src/feature.py"])

    def test_a_failed_check_of_whether_main_was_merged_stops_the_count(self):
        """`git merge-base --is-ancestor` answers 1 for "not an ancestor" and another code (128) when git itself failed
        (git-merge-base(1), "--is-ancestor": "exit with status 0 if true, or with status 1 if not. Errors are signaled by
        a non-zero status that is not 1."). Only a 1 says main was merged in; an error is no proof of it and must not
        let the count move off the round's own lines unverified."""
        tip = self.main_moves()
        dest, base, _ = self.clone(FIX, pr_head=self.pr_head)
        sh(dest, "fetch", "-q", "origin", "main", env=taw.BASE_ENV)
        sh(dest, "merge", "-q", "--no-edit", "FETCH_HEAD", env=dict(taw.BASE_ENV, GIT_AUTHOR_NAME="acme-agent[bot]",
                                                                   GIT_AUTHOR_EMAIL=taw.BOT_EMAIL, GIT_COMMITTER_NAME="acme-agent[bot]",
                                                                   GIT_COMMITTER_EMAIL=taw.BOT_EMAIL))
        agent(dest, "src/feature.py", lines(95, "b"))
        real_git = work.git

        def failing(args, *rest, **kw):
            # The one question whether main's tip (`fork`) is in the round's start fails as git does on a broken object store.
            at = args.index("--is-ancestor") if "--is-ancestor" in args else -1
            if at >= 0 and args[at + 1] == tip and args[at + 2] == base:
                return work.subprocess.CompletedProcess(args, 128, "", "fatal: bad object\n")
            return real_git(args, *rest, **kw)

        with mock.patch.object(work, "git", failing):
            check = self.check(dest, base)
        self.assertFalse(check["ok"])
        self.assertEqual(check["reason"], "the change could not be listed")

    def test_a_fix_run_that_did_not_merge_main_still_counts_only_its_round(self):
        self.main_moves()
        dest, base, _ = self.clone(FIX, pr_head=self.pr_head)
        agent(dest, "src/feature.py", lines(95, "b"))
        check = self.check(dest, base)
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual(check["lines"], 95, "as before: this round's lines from the head it started on")
        self.assertEqual(check["paths"], ["src/feature.py"])


if __name__ == "__main__":
    unittest.main()
