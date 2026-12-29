"""The prepare job's clone from the company's lab git mirror
(agentlib/gitmirror.py; lab-infra docs/git-mirror.md; #2834): from the copy,
with no token, when the mirror says it is current; from GitHub as before
when it is not, is away, or a fetch from it fails; GitHub stays `origin`.
"""
import json
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github as fx  # noqa: E402
from test_act_and_work import GIT_ENV, NEW, WorkBase, commit, sh  # noqa: E402

import work  # noqa: E402
from agentlib import gitmirror  # noqa: E402

BASE = "http://git-mirror.git-mirror-acme.svc.cluster.local:8080"


class CloneFromTheMirror(WorkBase):
    def copy(self):
        """The lab's copy: GitHub's repository as it was, plus a branch only it has."""
        mirror = os.path.join(self.tmp.name, "mirror.git")
        shutil.copytree(self.bare, mirror)
        return mirror

    def test_a_push_starts_no_tidying_in_the_repository_the_copy_is_made_of(self):
        self.remote()
        commit(self.seed, "src/more.py")
        trace = os.path.join(self.tmp.name, "trace")
        sh(self.seed, "push", "-q", self.bare, "main", env=dict(GIT_ENV, GIT_TRACE=trace))
        with open(trace) as handle:
            said = handle.read()
        self.assertIn("receive-pack", said, "the trace holds what the receiving side ran")
        self.assertNotRegex(said, r"\b(maintenance run|gc --auto)")

    def clone_with(self, current, url):
        with mock.patch.object(work.gitmirror, "fresh", lambda base, org, repo: current), \
                mock.patch.object(work.gitmirror, "clone_url", lambda base, org, repo: url):
            return self.clone(mirror=BASE, checkout=False)

    def test_a_current_mirror_is_cloned_from_with_no_token_and_github_stays_origin(self):
        self.remote()
        mirror = self.copy()
        sh(self.seed, "checkout", "-q", "-b", "agent/issue-7")
        left = commit(self.seed, "src/half.py")
        sh(self.seed, "push", "-q", mirror, "agent/issue-7")
        github, self.url = self.url, "file:///nonexistent/github.git"  # GitHub away: only the copy can answer
        tokens = []
        real = work.git

        def recording(args, token="", **kw):
            if args and args[0] == "fetch":
                tokens.append(token)
            return real(args, token, **kw)

        with mock.patch.object(work, "git", recording):
            dest, base, earlier = self.clone_with((True, "current"), f"file://{mirror}")
        # The earlier attempt's work is the branch's tip; the run counts from where it left main.
        self.assertEqual((base, earlier), (self.remote_sha("main"), True))
        self.assertEqual(sh(dest, "rev-parse", "refs/heads/agent/issue-7"), left)
        self.assertEqual(tokens, ["", ""], "no fetch from the copy carries the token")
        self.assertEqual(sh(dest, "remote", "get-url", "origin"), self.url)
        self.assertIn("from the lab's git mirror", sys.stdout.getvalue())
        self.url = github

    def test_a_mirror_that_is_not_current_leaves_the_clone_to_github(self):
        self.remote()
        mirror = self.copy()
        newer = commit(self.seed, "src/new.py")
        sh(self.seed, "push", "-q", self.bare, "main")
        _dest, base, _ = self.clone_with((False, "timeout"), f"file://{mirror}")
        self.assertEqual(base, newer)
        self.assertIn("from GitHub; the lab's git mirror was not used (timeout)", sys.stdout.getvalue())

    def test_a_failed_fetch_from_the_mirror_falls_back_to_github(self):
        self.remote()
        _dest, base, earlier = self.clone_with((True, "current"), "file:///nonexistent/mirror.git")
        self.assertEqual((base, earlier), (self.remote_sha("main"), False))
        self.assertIn("its fetch failed", sys.stdout.getvalue())

    def test_no_mirror_is_githubs_clone_unchanged(self):
        self.remote()
        with mock.patch.object(work.gitmirror, "fresh", side_effect=AssertionError("not asked")):
            _dest, base, _ = self.clone()
        self.assertEqual(base, self.remote_sha("main"))


class FromBusinessYml(unittest.TestCase):
    def test_caches_git_mirror_is_read_strictly(self):
        from agentlib import config
        text = fx.BUSINESS + f"caches:\n  git_mirror: {BASE}\n"
        self.assertEqual(config.parse(text).git_mirror, BASE)
        self.assertEqual(config.parse(fx.BUSINESS).git_mirror, "", "left out: no mirror")
        with self.assertRaises(config.ConfigError):
            config.parse(text.replace(BASE, "https://github.com"))


class Addresses(unittest.TestCase):
    def test_only_a_companys_mirror_in_the_cluster(self):
        self.assertEqual(gitmirror.base_of(BASE + "/"), BASE)
        self.assertEqual(gitmirror.base_of("http://git-mirror.git-mirror-acme.svc:8080"), "http://git-mirror.git-mirror-acme.svc:8080")
        for bad in ("", None, "https://github.com", "http://git-mirror.git-mirror-acme.svc.cluster.local:8081", "http://evil/git-mirror.git-mirror-a.svc:8080",
                    "http://git-mirror.git-mirror-Acme.svc:8080"):
            self.assertIsNone(gitmirror.base_of(bad), bad)
        self.assertEqual(gitmirror.clone_url(BASE, "acme", "app"), BASE + "/acme/app.git")
        for org, repo in (("acme", "../x"), ("acme", "a/b"), ("", "app")):
            with self.assertRaises(ValueError):
                gitmirror.clone_url(BASE, org, repo)

    def test_the_wait_is_asked_on_the_wake_port_and_read_strictly(self):
        asked = []

        def post(answer):
            def send(url, body, timeout):
                asked.append((url, json.loads(body), timeout))
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return send

        self.assertEqual(gitmirror.fresh(BASE, "acme", "app", post((200, b'{"ok": true}'))), (True, "current"))
        self.assertEqual(asked[0], ("http://git-mirror.git-mirror-acme.svc.cluster.local:8081/v1/fetch", {"repo": "acme/app", "wait": True},
                                    gitmirror.WAIT_SECONDS))
        self.assertEqual(gitmirror.fresh(BASE, "acme", "app", post((502, b'{"ok": false}'))), (False, "failed"))
        self.assertEqual(gitmirror.fresh(BASE, "acme", "app", post((504, b"{}"))), (False, "timeout"))
        self.assertEqual(gitmirror.fresh(BASE, "acme", "app", post((200, b'{"ok": "yes"}'))), (False, "failed"))
        self.assertEqual(gitmirror.fresh(BASE, "acme", "app", post((200, b"nope"))), (False, "not_json"))
        self.assertEqual(gitmirror.fresh(BASE, "acme", "app", post(OSError("refused"))), (False, "away"))


if __name__ == "__main__":
    unittest.main()
