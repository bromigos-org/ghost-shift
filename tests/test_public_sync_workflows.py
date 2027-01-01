"""The public release sync never pushes a workflow file (scripts/public_sync.py,
docs/public-tree.md "Releasing it").

The App's token has no `workflows` permission (docs/security.md, "The App has
no `workflows` permission"), so GitHub refuses a push to the public
repository that creates, changes or removes anything under
`.github/workflows/`. That refusal failed every scheduled `Public release
sync` from 2026-12-15 (control#6636): the public tree differs from the public
repository in 23 workflow files.

The stand-in for the public repository is a local bare repository whose
pre-receive hook refuses what GitHub refuses, with GitHub's own words as
recorded in mergequeue/tests/test_push_refused.py and tests/test_rounds.py
(" ! [remote rejected] ... (refusing to allow a GitHub App to create or
update workflow `<path>` without `workflows` permission)"). It refuses a
removal too, which is stricter than GitHub may be: the sync must push no
workflow change of any kind. No network."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

import public_sync
from agentlib.github import GitHubError

CFG = {"public_repo": "template", "identity": ("Template", "template@users.noreply.github.com"), "catalog": None}

HOOK = """#!/bin/sh
# GitHub, for a token without the `workflows` permission: no pushed commit may
# touch .github/workflows/. A git command that fails refuses the push too.
zero=0000000000000000000000000000000000000000
while read old new ref; do
  [ "$new" = "$zero" ] && continue
  commits=$(git rev-list "$new" --not --branches --tags) || { echo "hook: rev-list failed" >&2; exit 1; }
  for commit in $commits; do
    paths=$(git diff-tree --no-commit-id --name-only -r --root "$commit" -- .github/workflows/) || { echo "hook: diff-tree failed" >&2; exit 1; }
    path=$(printf '%s\\n' "$paths" | sed -n 1p)
    if [ -n "$path" ]; then
      echo "refusing to allow a GitHub App to create or update workflow \\`$path\\` without \\`workflows\\` permission" >&2
      exit 1
    fi
  done
done
exit 0
"""


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def put(root, path, text):
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as handle:
        handle.write(text)


class Hub:
    """What sync asks of GitHub's REST API (agentlib/github.py's names), for the
    one repository `acme/template` whose git side is the bare repository
    `remote`. It refuses as GitHub does:

    - "Create a pull request", POST /repos/{owner}/{repo}/pulls
      (https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request,
      API version 2026-03-10, read 2026-12-26): `title`, `head` and `base`
      required; `base` "should be an existing branch"; 422 "Validation
      failed". A head branch that does not exist, a head with no commit the
      base lacks (the same branch included: GitHub's "No commits between
      main and main"), and a second open pull request for the same head
      ("A pull request already exists for owner:branch") are refused with
      422 too.
    - Any other repository: 404, as GitHub answers a token scoped to one.
    """

    def __init__(self, remote, pulls=()):
        self.remote, self.pulls, self.made = remote, list(pulls), []

    def _repo(self, method, org, repo, path):
        if (org, repo) != ("acme", "template"):
            raise GitHubError(404, method, path, "Not Found")

    def _branch(self, name):
        return subprocess.run(["git", "--git-dir", self.remote, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"],
                              capture_output=True).returncode == 0

    def _ahead(self, base, head):
        """Does `head` hold a commit `base` lacks? GitHub opens no pull request otherwise."""
        said = subprocess.run(["git", "--git-dir", self.remote, "rev-list", "--count", f"refs/heads/{base}..refs/heads/{head}"],
                              capture_output=True, text=True, check=True)
        return int(said.stdout.strip()) > 0

    def pulls_for_branch(self, org, repo, branch, state="all"):
        self._repo("GET", org, repo, f"repos/{org}/{repo}/pulls")
        if state not in ("open", "closed", "all"):
            raise GitHubError(422, "GET", f"repos/{org}/{repo}/pulls", "Validation Failed")
        return [p for p in self.pulls if p.get("head") == branch and (state == "all" or p.get("state") == state)]

    def get(self, path):
        org, _, repo = path.removeprefix("repos/").partition("/")
        self._repo("GET", org, repo, path)
        return {"default_branch": "main"}

    def create_pull(self, org, repo, title, body, head, base):
        path = f"repos/{org}/{repo}/pulls"
        self._repo("POST", org, repo, path)
        if not title or not head or not base or not self._branch(base) or not self._branch(head):
            raise GitHubError(422, "POST", path, "Validation Failed")
        if not self._ahead(base, head):
            raise GitHubError(422, "POST", path, f"No commits between {base} and {head}")
        if any(p.get("head") == head and p.get("state") == "open" for p in self.pulls):
            raise GitHubError(422, "POST", path, f"A pull request already exists for {org}:{head}.")
        number = 7 + len(self.made)
        self.pulls.append({"head": head, "state": "open", "number": number})
        self.made.append({"repo": repo, "title": title, "body": body, "head": head, "base": base})
        return {"number": number}


class WorkflowsStayAPersonsToLand(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote = os.path.join(self.tmp.name, "public.git")
        seed = os.path.join(self.tmp.name, "seed")
        git(self.tmp.name, "init", "--quiet", "--bare", "--initial-branch=main", self.remote)
        git(self.tmp.name, "init", "--quiet", "--initial-branch=main", seed)
        put(seed, "README.md", "old\n")
        put(seed, ".github/workflows/ci.yml", "name: ci (public)\n")
        put(seed, ".github/workflows/gone.yml", "name: gone\n")
        git(seed, "add", "--all")
        git(seed, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "start")
        git(seed, "push", "--quiet", self.remote, "main")
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as handle:
            handle.write(HOOK)
        os.chmod(hook, os.stat(hook).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def sync(self, files, removed=(), hub=None):
        """sync against the stand-in, the public build writing `files` and
        removing `removed`."""

        def build(public, check):
            if check:
                return 3
            for path, text in files.items():
                put(public, path, text)
            for path in removed:
                os.remove(os.path.join(public, path))
            return 0
        hub = hub or Hub(self.remote)
        with mock.patch.object(public_sync, "build", build):
            said = public_sync.sync(hub, "acme", CFG, "t0ken", tempfile.mkdtemp(dir=self.tmp.name), remote=self.remote)
        return said, hub

    def show(self, ref, path):
        return subprocess.run(["git", "--git-dir", self.remote, "show", f"{ref}:{path}"], capture_output=True, text=True)

    def test_the_stand_in_refuses_a_workflow_change_as_github_does(self):
        clone = os.path.join(self.tmp.name, "clone")
        git(self.tmp.name, "clone", "--quiet", self.remote, clone)
        put(clone, ".github/workflows/ci.yml", "name: ci (engine)\n")
        git(clone, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-am", "x")
        pushed = subprocess.run(["git", "push", "origin", "HEAD:engine-sync"], cwd=clone, capture_output=True, text=True)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn("refusing to allow a GitHub App to create or update workflow `.github/workflows/ci.yml`", pushed.stderr)

    def test_the_api_stand_in_refuses_what_github_refuses(self):
        hub = Hub(self.remote)
        with self.assertRaises(GitHubError) as other:
            hub.create_pull("acme", "elsewhere", "t", "b", "main", "main")
        self.assertEqual(other.exception.status, 404)
        for head, base in (("no-such-branch", "main"), ("main", "no-such-branch"), ("", "main")):
            with self.subTest(head=head, base=base), self.assertRaises(GitHubError) as bad:
                hub.create_pull("acme", "template", "t", "b", head, base)
            self.assertEqual(bad.exception.status, 422)
        with self.assertRaises(GitHubError) as same:
            hub.create_pull("acme", "template", "t", "b", "main", "main")
        self.assertIn("No commits between", same.exception.message)
        clone = os.path.join(self.tmp.name, "ahead")
        git(self.tmp.name, "clone", "--quiet", self.remote, clone)
        put(clone, "README.md", "ahead\n")
        git(clone, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-am", "ahead")
        git(clone, "push", "--quiet", "origin", "HEAD:feature")
        git(clone, "push", "--quiet", "origin", "origin/main:refs/heads/level")
        with self.assertRaises(GitHubError) as level:
            hub.create_pull("acme", "template", "t", "b", "level", "main")
        self.assertIn("No commits between", level.exception.message)
        self.assertEqual(hub.create_pull("acme", "template", "t", "b", "feature", "main"), {"number": 7})
        with self.assertRaises(GitHubError) as twice:
            hub.create_pull("acme", "template", "t", "b", "feature", "main")
        self.assertIn("already exists", twice.exception.message)

    def test_the_hook_refuses_when_it_cannot_read_the_push(self):
        clone = os.path.join(self.tmp.name, "clone")
        git(self.tmp.name, "clone", "--quiet", self.remote, clone)
        put(clone, "README.md", "x\n")
        git(clone, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-am", "x")
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        with open(hook, encoding="utf-8") as handle:
            text = handle.read()
        with open(hook, "w", encoding="utf-8") as handle:
            handle.write(text.replace("git rev-list", "git rev-list --no-such-option"))
        pushed = subprocess.run(["git", "push", "origin", "HEAD:other"], cwd=clone, capture_output=True, text=True)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn("hook: rev-list failed", pushed.stderr)

    def test_everything_but_the_workflows_is_pushed_and_the_held_ones_are_named(self):
        said, hub = self.sync({"README.md": "new\n", ".github/workflows/ci.yml": "name: ci (engine)\n",
                               ".github/workflows/new.yml": "name: new\n"}, removed=[".github/workflows/gone.yml"])
        self.assertEqual(self.show(public_sync.SYNC_BRANCH, "README.md").stdout, "new\n")
        self.assertEqual(self.show(public_sync.SYNC_BRANCH, ".github/workflows/ci.yml").stdout, "name: ci (public)\n")
        self.assertEqual(self.show(public_sync.SYNC_BRANCH, ".github/workflows/gone.yml").stdout, "name: gone\n")
        self.assertNotEqual(self.show(public_sync.SYNC_BRANCH, ".github/workflows/new.yml").returncode, 0)
        self.assertIn("opened template#7 (1 path(s))", said)
        for path in (".github/workflows/ci.yml", ".github/workflows/gone.yml", ".github/workflows/new.yml"):
            self.assertIn(path, said)
            self.assertIn(path, hub.made[0]["body"])

    def test_an_open_pull_request_is_updated_and_still_names_them(self):
        said, hub = self.sync({"README.md": "new\n", ".github/workflows/ci.yml": "name: ci (engine)\n"},
                              hub=Hub(self.remote, pulls=[{"head": public_sync.SYNC_BRANCH, "state": "open"}]))
        self.assertIn("updated the open sync pull request", said)
        self.assertIn(".github/workflows/ci.yml", said)
        self.assertEqual(hub.made, [])
        self.assertEqual(self.show(public_sync.SYNC_BRANCH, "README.md").stdout, "new\n")

    def test_when_only_workflows_differ_nothing_is_pushed_and_they_are_named(self):
        said, hub = self.sync({".github/workflows/ci.yml": "name: ci (engine)\n"})
        self.assertIn(".github/workflows/ci.yml", said)
        self.assertEqual(hub.made, [])
        self.assertEqual(git(self.tmp.name, "--git-dir", self.remote, "branch", "--list", public_sync.SYNC_BRANCH), "")

    def test_main_reports_held_workflows_as_a_warning_and_succeeds(self):
        with mock.patch.object(public_sync, "settings", return_value=CFG), \
                mock.patch.object(public_sync, "sync", return_value=public_sync.held_note([".github/workflows/ci.yml"])), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "t0ken", "RUNNER_TEMP": self.tmp.name}), \
                mock.patch("builtins.print") as printed:
            self.assertEqual(public_sync.main(["sync"]), 0)
        self.assertTrue(any(str(call.args[0]).startswith("::warning::") for call in printed.call_args_list))


if __name__ == "__main__":
    unittest.main()
