"""A compare GitHub keeps refusing for the newest release does not hide an
older published release that carries the merge (control#6373, ticket 4152,
as VECTOR narrowed it on 2026-12-26: "a persistent 404 comparing the newest
head does not prevent finding another successful publication containing the
target commit, while unverified commits remain pending and existing
publication criteria and wait metrics stay unchanged").

`GitHubAsk.released` reads the repository's releases, newest first, and
compares each published one's tag with the merge commit. Until now the first
compare GitHub refused raised Later out of the whole search: a newest tag
GitHub answers 404 for (a tag deleted or moved after its release was
published) stopped every tick before the release that carries the change was
looked at, and the change sat at `publish` for good.
"""

import os
import sys
import unittest
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import projects, shipping  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

MERGED = "2026-12-01T10:00:00Z"
SHA = "a" * 40
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)

REGISTRY = projects.parse("""\
projects:
  app:
    status: active
    about: "A desktop shipped by release."
    visibility: private
    healthy: [ci-green]
    release_by: coordinator
    release_flow: "A v* tag on main runs release.yml."
    shipped_by: release
""")


def release(tag, published="2026-12-02T00:00:00Z", draft=False):
    return {"id": 1, "tag_name": tag, "name": tag, "draft": draft, "prerelease": False, "created_at": published,
            "published_at": None if draft else published, "target_commitish": "main"}


class Gh:
    """The two reads `released` makes, as GitHub answers them.

    "List releases" (GET /repos/{owner}/{repo}/releases,
    docs.github.com/en/rest/releases/releases#list-releases, API version
    2022-11-28, read 2026-12-27): newest first; each release carries, among
    others, `id`, `tag_name`, `name`, `draft`, `prerelease`, `created_at`,
    `published_at` (null for a draft) and `target_commitish`.
    `GitHubClient.releases` asks for the first five (scripts/agentlib/github.py
    `releases`). This fake refuses a release GitHub would never send.

    "Compare two commits" (GET /repos/{owner}/{repo}/compare/{base}...{head},
    docs.github.com/en/rest/commits/commits#compare-two-commits, API version
    2022-11-28, read 2026-12-27): `status` is ahead, behind, identical or
    diverged; a ref GitHub does not know is answered 404 "Not Found", which
    the real client raises as GitHubError(404, "GET", path, "Not Found")
    (scripts/agentlib/github.py `request`); `GitHubClient.compare_status`
    returns the `status` (scripts/agentlib/github.py `compare_status`). Only
    `acme/app` and the tags in `history` are known; anything else is a 404,
    every time it is asked."""

    FIELDS = ("id", "tag_name", "name", "draft", "prerelease", "created_at", "published_at", "target_commitish")
    STATUSES = ("ahead", "behind", "identical", "diverged")

    def __init__(self, releases, history):
        for r in releases:
            missing = [f for f in self.FIELDS if f not in r]
            if missing:
                raise ValueError(f"a release GitHub would never send: no {', '.join(missing)}")
            if r["draft"] and r["published_at"] is not None:
                raise ValueError("GitHub sends published_at null for a draft")
        assert all(v in self.STATUSES for v in history.values())
        self.list, self.history, self.calls = releases, history, []

    def releases(self, org, repo):
        self.calls.append(("releases", repo))
        if (org, repo) != ("acme", "app"):
            raise GitHubError(404, "GET", f"repos/{org}/{repo}/releases", "Not Found")
        return list(self.list)[:5]

    def compare_status(self, org, repo, base, head):
        self.calls.append(("compare", base, head))
        path = f"repos/{org}/{repo}/compare/{base}...{head}"
        if (org, repo) != ("acme", "app") or base != SHA or head not in self.history:
            raise GitHubError(404, "GET", path, "Not Found")
        return self.history[head]

    def compared(self):
        return [c[2] for c in self.calls if c[0] == "compare"]


def ask(gh, budget=10):
    return shipping.GitHubAsk(gh, "acme", "app", {"merge_commit_sha": SHA}, "infra", NOW, shipping.Budget(budget), {})


def stage(gh, budget=10):
    return shipping.stage(REGISTRY.get("app"), "infra", ["core/a.c"], MERGED, "", ask(gh, budget))


class RefusedNewest(unittest.TestCase):
    def test_a_refused_newest_release_does_not_hide_an_older_one_that_carries_it(self):
        # v1.3.0's tag is unknown to GitHub (404 on every tick); v1.2.0, published after the merge, carries it.
        page = [release("v1.3.0", "2026-12-02T06:00:00Z"), release("v1.2.0", "2026-12-02T00:00:00Z")]
        for _tick in range(3):
            gh = Gh(page, {"v1.2.0": "ahead"})
            self.assertTrue(ask(gh).released(MERGED))
            self.assertEqual(gh.compared(), ["v1.3.0", "v1.2.0"])
        found = stage(Gh(page, {"v1.2.0": "ahead"}))
        self.assertEqual(found.step, "live")
        self.assertIn("a published release", found.why)

    def test_a_refused_compare_with_no_carrying_release_stays_pending(self):
        # Nothing proves the publish: the refusal is a read to make again (Later), never "not released".
        page = [release("v1.3.0", "2026-12-02T06:00:00Z"), release("v1.2.0", "2026-12-02T00:00:00Z")]
        gh = Gh(page, {"v1.2.0": "behind"})
        with self.assertRaises(shipping.Later):
            ask(gh).released(MERGED)
        self.assertEqual(gh.compared(), ["v1.3.0", "v1.2.0"])
        with self.assertRaises(shipping.Later):
            ask(Gh(page[:1], {})).released(MERGED)
        with self.assertRaises(shipping.Later):              # the stage does not move on: no "live", no stage on a guess
            stage(Gh(page, {"v1.2.0": "behind"}))

    def test_reads_running_out_mid_search_stay_later(self):
        # One read for the list, one for the refused compare: the tick's reads are spent before v1.2.0.
        page = [release("v1.3.0", "2026-12-02T06:00:00Z"), release("v1.2.0", "2026-12-02T00:00:00Z")]
        gh = Gh(page, {"v1.2.0": "ahead"})
        with self.assertRaises(shipping.Later):
            ask(gh, budget=2).released(MERGED)
        self.assertEqual(gh.compared(), ["v1.3.0"])


class CriteriaUnchanged(unittest.TestCase):
    def test_what_counts_as_released_is_as_before(self):
        carrying = {"v1.2.0": "ahead", "v1.1.0": "identical", "v1.0.0": "ahead"}
        self.assertTrue(ask(Gh([release("v1.2.0")], carrying)).released(MERGED))
        self.assertTrue(ask(Gh([release("v1.1.0")], carrying)).released(MERGED))       # identical counts
        for status in ("behind", "diverged"):
            self.assertFalse(ask(Gh([release("v1.2.0")], {"v1.2.0": status})).released(MERGED), status)
        # A draft, or a release published before the merge, is never compared and never counts.
        gh = Gh([release("v1.2.0", draft=True), release("v1.0.0", "2026-11-30T00:00:00Z")], carrying)
        self.assertFalse(ask(gh).released(MERGED))
        self.assertEqual(gh.compared(), [])
        # No release at all: not released, and the change waits at the publish.
        found = stage(Gh([], {}))
        self.assertEqual(found.step, "publish")

    def test_an_unknown_merge_commit_or_repository_is_later(self):
        gh = Gh([release("v1.2.0")], {"v1.2.0": "ahead"})
        unknown = shipping.GitHubAsk(gh, "acme", "app", {"merge_commit_sha": None}, "infra", NOW, shipping.Budget(10), {})
        with self.assertRaises(shipping.Later):
            unknown.released(MERGED)
        other = shipping.GitHubAsk(gh, "acme", "elsewhere", {"merge_commit_sha": SHA}, "infra", NOW, shipping.Budget(10), {})
        with self.assertRaises(shipping.Later):
            other.released(MERGED)


if __name__ == "__main__":
    unittest.main()
