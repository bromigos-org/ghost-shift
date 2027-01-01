"""Kept work carried on: the prepare job's `reach_prior` (control#6687) deepens
the clone's default branch until what the kept commits build on is in it, and
the tests job's checkout is that clone, so its guards find the change's base
where main and the line meet, from main's own history alone. From 2026-12-26
06:01 UTC ten tests send-backs on ten tickets were kept lines of 24 December,
more than the clone's 200 commits behind today's tip: the checkout held no
commit both share, and each ended "The change's base can't be read here, so
these stand as the change's", though the red was on the base too."""

from __future__ import annotations

import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
import guards_check
import work
from agentlib import handoff


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(src, name):
    (src / name).write_text(f"{name}\n")
    git("add", ".", cwd=src)
    git("commit", "-qm", name, cwd=src)
    return git("rev-parse", "HEAD", cwd=src)


class KeptLinesGetTheirBase(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"RUNNER_TEMP": self.folder}))
        self.enterContext(mock.patch.object(work, "DEEPEN_COMMITS", 20))
        self.src = pathlib.Path(self.folder, "src")
        self.src.mkdir()
        git("init", "-q", "-b", "main", cwd=self.src)
        self.old = [commit(self.src, f"m{n}.txt") for n in range(3)][-1]

    def line(self, start, name="agent/x"):
        git("checkout", "-q", "-b", name, start, cwd=self.src)
        head = commit(self.src, f"{name.replace('/', '-')}.py")
        git("checkout", "-q", "main", cwd=self.src)
        return head

    def checkout_and_bundle(self, start, name="agent/x"):
        """The prepare job's clone (today's main at depth 3, no files) and the kept commits' bundle, as the tests job gets them."""
        checkout = pathlib.Path(self.folder, "agent-area", "repo")
        checkout.mkdir(parents=True)
        git("init", "-q", cwd=checkout)
        git("fetch", "-q", "--depth", "3", f"file://{self.src}", "+main:refs/remotes/origin/main", cwd=checkout)
        git("reset", "-q", "--soft", "refs/remotes/origin/main", cwd=checkout)
        staged = pathlib.Path(self.folder, "staged")
        staged.mkdir()
        bundle = staged / "branch.bundle"
        git("bundle", "create", str(bundle), f"{start}..{name}", cwd=self.src)
        pathlib.Path(self.folder, "out").mkdir()
        handoff.pack(str(staged), str(pathlib.Path(self.folder, "out", "agent-out.tar")))
        return checkout, bundle

    def put_back(self, checkout, start, name="agent/x"):
        if subprocess.run(["git", "cat-file", "-e", f"{start}^{{commit}}"], cwd=checkout, capture_output=True).returncode != 0:
            git("fetch", "-q", "--depth", "1", f"file://{self.src}", start, cwd=checkout)   # the line's start, as itself
        return work.restore_verified(str(checkout), name, git("rev-parse", name, cwd=self.src))

    def test_after_reach_prior_the_guards_find_where_the_line_left_main(self):
        head = self.line(self.old)
        [commit(self.src, f"later{n}.txt") for n in range(12)]
        checkout, bundle = self.checkout_and_bundle(self.old)
        self.assertTrue(work.reach_prior(str(checkout), str(bundle), self.old, "main", f"file://{self.src}", ""))
        self.assertEqual(self.put_back(checkout, self.old)[0], "")
        self.assertEqual(git("rev-parse", "HEAD", cwd=checkout), head)
        self.assertEqual(guards_check.base_of(checkout), self.old)

    def test_without_it_the_base_cannot_be_read_as_on_the_day(self):
        self.line(self.old)
        [commit(self.src, f"later{n}.txt") for n in range(12)]
        checkout, _bundle = self.checkout_and_bundle(self.old)
        self.put_back(checkout, self.old)
        self.assertIsNone(guards_check.base_of(checkout))

    def test_a_line_from_another_branch_is_never_placed(self):
        """A line built on a commit main never had: reach_prior can't place it (#6687 then starts afresh with the findings),
        and no base is made up from that other branch's commit, red already or not."""
        side = self.line(self.old, "side")
        self.line(side)
        [commit(self.src, f"later{n}.txt") for n in range(12)]
        checkout, bundle = self.checkout_and_bundle(side)
        self.assertFalse(work.reach_prior(str(checkout), str(bundle), self.old, "main", f"file://{self.src}", ""))
        self.put_back(checkout, side)
        self.assertIsNone(guards_check.base_of(checkout))

    def test_reached_already_fetches_nothing(self):
        self.line(self.old)
        checkout, bundle = self.checkout_and_bundle(self.old)
        with mock.patch.object(work, "git", wraps=work.git) as calls:
            self.assertTrue(work.reach_prior(str(checkout), str(bundle), self.old, "main", f"file://{self.src}", ""))
        self.assertFalse([c for c in calls.call_args_list if c.args[0][:1] == ["fetch"]])

    def red(self, checkout, base_red: bool):
        """guards_check's verdict on the change: a guard red there, and red or green on the base."""
        said = "FAIL: test_it (test_guard.T.test_it)\n"

        def run(root, modules, limit):
            on_base = pathlib.Path(root) != checkout
            return (1, said) if (not on_base or base_red) else (0, "OK\n")
        with mock.patch.object(guards_check, "guards", lambda root: ["test_guard"]), mock.patch.object(guards_check, "left_out", lambda: {}), \
                mock.patch.object(guards_check, "run", run), mock.patch("builtins.print"):
            return guards_check.main(root=checkout)

    def test_a_red_on_the_base_too_is_not_the_changes_and_one_only_on_the_change_is(self):
        self.line(self.old)
        [commit(self.src, f"later{n}.txt") for n in range(12)]
        checkout, bundle = self.checkout_and_bundle(self.old)
        self.put_back(checkout, self.old)
        self.assertEqual(self.red(checkout, base_red=True), 1, "as on the day: no base to read, the red stands as the change's")
        work.reach_prior(str(checkout), str(bundle), self.old, "main", f"file://{self.src}", "")
        self.assertEqual(self.red(checkout, base_red=True), 0, "red on the base too: not the change's, CI decides")
        self.assertEqual(self.red(checkout, base_red=False), 1, "red on the change and green on its base: the change's")


if __name__ == "__main__":
    unittest.main()
