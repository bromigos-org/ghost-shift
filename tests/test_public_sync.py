"""Keeping the public template released (scripts/public_sync.py,
docs/public-tree.md "Releasing it"): the sync branch and its pull request
in the public repository, and the newest release offered to the release
catalog once. No network: a local repository stands in for the public one."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

import public_sync

COMMIT = "a" * 40
ENTRY = {"version": "0.1.1", "repository": "acme/template",
         "archive_url": "https://github.com/acme/template/releases/download/v0.1.1/template-0.1.1.tar.gz",
         "archive_sha256": "b" * 64, "source_commit": COMMIT,
         "images": {"broker": "ghcr.io/acme/template/broker@sha256:" + "c" * 64, "sessions": "ghcr.io/acme/template/sessions@sha256:" + "d" * 64}}
OLD = dict(ENTRY, version="0.1.0", archive_url=ENTRY["archive_url"].replace("0.1.1", "0.1.0"))
CATALOG = json.dumps({"schema": "acme.channel/v1", "releases": [OLD]}, indent=2) + "\n"
CHANNEL = {"schema": "acme.channel/v1", "releases": [ENTRY]}
CFG = {"public_repo": "template", "identity": ("Template", "template@users.noreply.github.com"),
       "catalog": {"repo": "os", "branch": "main", "path": "share/channel.json"}}


def write_settings(root, data):
    os.makedirs(os.path.join(root, "data"), exist_ok=True)
    with open(os.path.join(root, public_sync.SETTINGS), "w", encoding="utf-8") as handle:
        json.dump(data, handle)


class Settings(unittest.TestCase):
    def test_no_file_publishes_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(public_sync.settings(root))

    def test_the_business_names_its_repositories_and_identity(self):
        with tempfile.TemporaryDirectory() as root:
            write_settings(root, {"public_repo": "template", "identity": {"name": "Template", "email": "template@users.noreply.github.com"},
                                  "catalog": CFG["catalog"]})
            self.assertEqual(public_sync.settings(root), CFG)

    def test_what_is_refused(self):
        good = {"public_repo": "template", "identity": {"name": "Template", "email": "template@users.noreply.github.com"}}
        for bad in ({**good, "public_repo": "a/b"}, {**good, "identity": {"name": "Someone", "email": "someone@example.com"}},
                    {**good, "catalog": {"repo": "os", "branch": "main", "path": "../x.json"}}, {**good, "catalog": ["os"]}):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as root:
                write_settings(root, bad)
                with self.assertRaises(public_sync.SyncError):
                    public_sync.settings(root)


class Merge(unittest.TestCase):
    def test_a_new_release_is_added_once(self):
        merged, version = public_sync.merge_catalog(CATALOG, CHANNEL)
        self.assertEqual(version, "0.1.1")
        self.assertEqual(json.loads(merged)["releases"], [OLD, ENTRY])
        self.assertTrue(merged.endswith("}\n") and '\n  "releases": [' in merged, "the catalog's own layout")
        self.assertEqual(public_sync.merge_catalog(merged, CHANNEL), (None, "0.1.1"))

    def test_a_release_the_catalog_could_not_take_is_refused(self):
        for bad in (dict(ENTRY, archive_url="http://example.com/x.tar.gz"), dict(ENTRY, images={"broker": ENTRY["images"]["broker"]}),
                    dict(ENTRY, version="v1"), dict(ENTRY, source_commit="abc"), {**ENTRY, "extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(public_sync.SyncError):
                public_sync.merge_catalog(CATALOG, {"schema": "acme.channel/v1", "releases": [bad]})
        with self.assertRaises(public_sync.SyncError):
            public_sync.merge_catalog(CATALOG, {"schema": "other/v1", "releases": [ENTRY]})
        with self.assertRaises(public_sync.SyncError):
            public_sync.merge_catalog(CATALOG, {"schema": "acme.channel/v1", "releases": [ENTRY, OLD]})


class FakeHub:
    def __init__(self, releases=(), catalog=CATALOG, pulls=()):
        self._releases, self.text, self.pulls, self.log = list(releases), catalog, list(pulls), []

    def releases(self, owner, repo):
        return self._releases

    def file_text(self, owner, repo, path, ref):
        return (self.text, "blob1") if (repo, path, ref) == ("os", "share/channel.json", "main") and self.text is not None else (None, None)

    def pulls_for_branch(self, owner, repo, branch, state="all"):
        return [p for p in self.pulls if p["head"] == branch and (state == "all" or p["state"] == state)]

    def branch_sha(self, owner, repo, branch):
        return "e" * 40 if branch == "main" else None

    def create_branch(self, owner, repo, branch, sha):
        self.log.append(("create_branch", repo, branch, sha))

    def put_file(self, owner, repo, path, branch, text, message, sha=None):
        self.log.append(("put_file", repo, path, branch, json.loads(text)["releases"][-1]["version"], sha))

    def get(self, path):
        return {"default_branch": "main"}

    def create_pull(self, owner, repo, title, body, head, base):
        self.log.append(("create_pull", repo, head, base))
        return {"number": 7}


RELEASE = {"tag_name": "v0.1.1", "html_url": "https://github.com/acme/template/releases/tag/v0.1.1", "draft": False, "prerelease": False,
           "assets": [{"name": "channel.json", "browser_download_url": "https://github.com/acme/template/releases/download/v0.1.1/channel.json"}]}


class Catalog(unittest.TestCase):
    def test_the_newest_release_is_offered_by_one_pull_request(self):
        gh = FakeHub([RELEASE])
        said = public_sync.catalog(gh, "acme", CFG, fetch=lambda url: CHANNEL)
        self.assertEqual(said, "opened os#7 for 0.1.1")
        self.assertEqual(gh.log, [("create_branch", "os", "template-0.1.1", "e" * 40), ("put_file", "os", "share/channel.json", "template-0.1.1", "0.1.1", "blob1"),
                                  ("create_pull", "os", "template-0.1.1", "main")])

    def test_nothing_when_it_is_listed_already_or_offered_or_there_is_none(self):
        listed = json.dumps({"schema": "acme.channel/v1", "releases": [OLD, ENTRY]})
        for gh, words in ((FakeHub([RELEASE], catalog=listed), "already lists 0.1.1"),
                          (FakeHub([RELEASE], pulls=[{"head": "template-0.1.1", "state": "closed"}]), "already has a pull request"),
                          (FakeHub([]), "has no release yet"), (FakeHub([dict(RELEASE, draft=True)]), "has no release yet")):
            with self.subTest(words=words):
                self.assertIn(words, public_sync.catalog(gh, "acme", CFG, fetch=lambda url: CHANNEL))
                self.assertEqual(gh.log, [])
        self.assertIn("no catalog", public_sync.catalog(FakeHub([RELEASE]), "acme", dict(CFG, catalog=None)))

    def test_a_release_without_its_channel_is_an_error(self):
        with self.assertRaises(public_sync.SyncError):
            public_sync.catalog(FakeHub([dict(RELEASE, assets=[])]), "acme", CFG, fetch=lambda url: CHANNEL)


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Sync(unittest.TestCase):
    """The public repository: a local bare repository with one commit on main."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote = os.path.join(self.tmp.name, "public.git")
        seed = os.path.join(self.tmp.name, "seed")
        git(self.tmp.name, "init", "--quiet", "--bare", "--initial-branch=main", self.remote)
        git(self.tmp.name, "init", "--quiet", "--initial-branch=main", seed)
        with open(os.path.join(seed, "README.md"), "w", encoding="utf-8") as handle:
            handle.write("old\n")
        git(seed, "add", "README.md")
        git(seed, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "start")
        git(seed, "push", "--quiet", self.remote, "main")

    def run_sync(self, statuses, gh=None):
        calls = []

        def build(public, check):
            calls.append(check)
            status = statuses.pop(0)
            if not check and status == 0:
                with open(os.path.join(public, "README.md"), "w", encoding="utf-8") as handle:
                    handle.write("new\n")
            return status
        gh = gh or FakeHub()
        work = tempfile.mkdtemp(dir=self.tmp.name)
        with mock.patch.object(public_sync, "build", build):
            said = public_sync.sync(gh, "acme", CFG, "t0ken", work, remote=self.remote)
        return said, calls, gh

    def test_a_tree_that_differs_goes_to_the_sync_branch_with_one_pull_request(self):
        said, calls, gh = self.run_sync([3, 0])
        self.assertEqual(calls, [True, False])
        self.assertEqual(said, "opened template#7 (1 path(s))")
        self.assertEqual(gh.log, [("create_pull", "template", public_sync.SYNC_BRANCH, "main")])
        self.assertEqual(git(self.tmp.name, "--git-dir", self.remote, "log", "-1", "--format=%an <%ae> %s", public_sync.SYNC_BRANCH),
                         "Template <template@users.noreply.github.com> Engine sync")
        self.assertEqual(git(self.tmp.name, "--git-dir", self.remote, "show", f"{public_sync.SYNC_BRANCH}:README.md"), "new")
        self.assertEqual(git(self.tmp.name, "--git-dir", self.remote, "show", "main:README.md"), "old", "main is the merge gate's")

    def test_an_open_sync_pull_request_is_updated_by_the_push(self):
        said, _, gh = self.run_sync([3, 0], FakeHub(pulls=[{"head": public_sync.SYNC_BRANCH, "state": "open"}]))
        self.assertIn("updated the open sync pull request", said)
        self.assertEqual(gh.log, [])

    def test_in_sync_or_a_finding_pushes_nothing(self):
        said, calls, gh = self.run_sync([0])
        self.assertIn("nothing to sync", said)
        self.assertEqual((calls, gh.log), ([True], []))
        for status in (1, 4):
            with self.subTest(status=status), self.assertRaises(public_sync.SyncError):
                self.run_sync([status])
        self.assertEqual(git(self.tmp.name, "--git-dir", self.remote, "branch", "--list", public_sync.SYNC_BRANCH), "")

    def test_the_token_is_a_header_never_an_argument(self):
        env = public_sync.git_env("t0ken")
        self.assertEqual((env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]), ("credential.helper", ""), "no other helper is asked, or told")
        self.assertEqual(env["GIT_CONFIG_KEY_1"], "credential.https://github.com.helper")
        self.assertEqual([key for key, value in env.items() if "t0ken" in value], ["AGENT_GIT_TOKEN"])


if __name__ == "__main__":
    unittest.main()
