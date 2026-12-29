"""A builder-review pull request VECTOR queued and pinned to a head
(control#6475, ticket 6460; agentlib/builderprs.py `vector_pin`; docs/how-it-works.md,
"Builders' pull requests").

VECTOR sends a builder's pull request in with `queue_pr` and may name the head
it read. The builder host (bromigOS lib/bromigos_builders.py `_queue_at`),
which works as the builders' account (business.yml `builders.logins`), then
writes who asked and that head on the first line of one comment:

    <!-- builder-queue by=vector sha=<the head's 40 hex> -->

The tick plans that pull request's review and its queued merge while its head is
the pinned one, and merges nothing once the head moved past the pin: VECTOR pins
the new head, or nothing lands. A record from anyone else, or one edited since
it was written, pins nothing.

The comments here are shaped as GitHub's REST list of an issue's comments
gives them (GET /repos/{owner}/{repo}/issues/{n}/comments: `user.login`,
`body`, `created_at`, `updated_at`; docs.github.com/en/rest/issues/comments,
API version 2022-11-28, read 2026-12-25): `updated_at` equals `created_at`
until the comment is edited.
"""

import json
import pathlib
import unittest
from unittest import mock

import fake_github as fx
from fake_github import SHA, SHA2, FakeGitHub

from agentlib import builderprs, github
from test_builder_prs import BUILDER, actions, cfg, plan, queued, waits


# The record VECTOR writes, fixed here and not taken from builderprs: a change
# of the format on one side only fails these tests.
WIRE = "<!-- builder-queue by={by} sha={sha} -->"

# GitHub's required fields of an issue comment, as recorded from its OpenAPI
# description (tests/fixtures/github_openapi_issue_comments.json, read 2026-12-23).
_SCHEMA = json.loads((pathlib.Path(__file__).parent / "fixtures" / "github_openapi_issue_comments.json").read_text())
REQUIRED = _SCHEMA["list_repository_comments"]["comment_required"]


def pin(sha=SHA, by="vector", user=BUILDER, at=None, edited=None, id=7, body=None):
    """A comment as GitHub's REST list gives it, every required field set."""
    at = at or fx.ago(minutes=20)
    url = f"https://api.github.com/repos/{fx.ORG}/app/issues"
    return {"id": id, "node_id": f"IC_{id}", "url": f"{url}/comments/{id}", "html_url": f"https://github.com/{fx.ORG}/app/pull/12#issuecomment-{id}",
            "issue_url": f"{url}/12", "user": {"login": user, "type": "User"}, "body": WIRE.format(by=by, sha=sha) if body is None else body,
            "created_at": at, "updated_at": edited or at, "author_association": "MEMBER"}


class Record(unittest.TestCase):
    def test_the_stand_in_comment_has_every_field_github_requires(self):
        comment = pin()
        self.assertEqual([f for f in REQUIRED if f not in comment], [])
        self.assertIsInstance(comment["id"], int)

    def test_the_record_is_written_and_read_in_the_fixed_format(self):
        self.assertEqual(builderprs.pin_record("vector", SHA), WIRE.format(by="vector", sha=SHA))
        found = builderprs.vector_pin(cfg().builders, [pin()])
        self.assertEqual((found["by"], found["sha"]), ("vector", SHA))

    def test_words_around_or_another_shape_pin_nothing(self):
        settings = cfg().builders
        pinned = WIRE.format(by="vector", sha=SHA)
        self.assertEqual(builderprs.vector_pin(settings, [pin(body=f"{pinned}\nSent in by VECTOR, for this commit.")])["sha"], SHA, "words for people follow it")
        for body in (f"see {pinned}", f"Quoted:\n{pinned}", f"{pinned} and more", f"<!-- builder-queue sha={SHA} by=vector -->",
                     f"<!-- builder-queue by=VECTOR sha={SHA} -->", f"<!-- builder-queue by=vector sha={SHA.upper()} -->",
                     f"<!-- builder-queue by=vector sha={SHA}0 -->", ""):
            self.assertIsNone(builderprs.vector_pin(settings, [pin(body=body)]), body)

    def test_only_a_builders_unedited_record_counts_and_the_newest_wins(self):
        settings = cfg().builders
        self.assertIsNone(builderprs.vector_pin(settings, [pin(user="mallory")]), "anyone may write the words")
        self.assertIsNone(builderprs.vector_pin(settings, [pin(edited=fx.ago(minutes=1))]), "an edited record says nothing")
        self.assertIsNone(builderprs.vector_pin(settings, [{**pin(), "body": "<!-- builder-queue by=vector sha=abc -->"}]), "a short sha is no pin")
        newer = pin(sha=SHA2, by="lead", at=fx.ago(minutes=2), id=8)
        self.assertEqual(builderprs.vector_pin(settings, [pin(), newer])["sha"], SHA, "the lead names no head: words that say so take no pin away")
        self.assertEqual(builderprs.vector_pin(settings, [pin(), pin(sha=SHA2, edited=fx.ago(minutes=1), at=fx.ago(minutes=2), id=8)])["sha"], SHA)
        self.assertEqual(builderprs.vector_pin(settings, [pin(sha=SHA2, id=8), pin(id=7)])["sha"], SHA2, "of one second: the later comment")
        self.assertIsNone(builderprs.vector_pin(settings, [{k: v for k, v in pin().items() if k != "updated_at"}]), "whether it was edited isn't known")
        for by in ("owner", "ghost-owner"):
            self.assertEqual(builderprs.vector_pin(settings, [pin(), pin(sha=SHA2, by=by, at=fx.ago(minutes=1), id=9)])["by"], by, "whoever asks through VECTOR's tools")
        self.assertEqual(builderprs.vector_pin(settings, [newer, pin(sha=SHA2, at=fx.ago(minutes=1), id=9)])["sha"], SHA2)
        with self.assertRaises(ValueError):
            builderprs.pin_record("vector", "abc")
        for by in ("someone", "lead", "doctor"):
            with self.assertRaises(ValueError):
                builderprs.pin_record(by, SHA)


class PlanPinned(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.c = cfg()

    def pull(self, sha=SHA):
        pull = self.gh.add_pull("app", 12, 0, labels=("builder-review",), user=BUILDER, ref="builder/feature")
        pull["labels"] = [{"name": "builder-review"}]
        pull["title"], pull["body"] = "Make the thing", "What it does."
        pull["head"]["sha"] = sha
        self.gh.checks[("app", sha)] = [fx.check()]
        return pull

    def verdict(self, sha=SHA):
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 0, sha, "approve", "low", base=fx.TIP, run=fx.review_run("app", 12, sha))])

    def test_pinned_to_its_head_it_is_reviewed_then_queued_to_merge(self):
        self.pull()
        self.gh.comment_map[("app", 12)] = [pin()]
        with queued():
            p = plan(self.gh, self.c)
        self.assertEqual([(a["pr"], a["sha"]) for a in actions(p, "review")], [(12, SHA)])
        self.assertEqual(actions(p, "builder_merge"), [])
        self.verdict()
        with queued():
            (merge,) = actions(plan(self.gh, self.c), "builder_merge")
        self.assertEqual((merge["repo"], merge["pr"], merge["sha"], merge["queue"]), ("app", 12, SHA, True))
        self.assertIn("VECTOR", merge["why"])

    def test_a_head_that_moved_since_the_pin_is_not_merged(self):
        self.pull(sha=SHA2)
        self.gh.comment_map[("app", 12)] = [pin(sha=SHA)]
        self.verdict(sha=SHA2)          # even approved and green at the new head
        with queued():
            p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "builder_merge"), [])
        (wait,) = waits(p, "app", 12)
        self.assertEqual(wait["kind"], "vector-pin")
        self.assertIn(SHA[:12], wait["why"])
        self.assertIn(SHA2[:12], wait["why"])
        # VECTOR pins the new head: it merges.
        self.gh.comment_map[("app", 12)].append(pin(sha=SHA2, at=fx.ago(minutes=1), id=8))
        with queued():
            (merge,) = actions(plan(self.gh, self.c), "builder_merge")
        self.assertEqual((merge["sha"], merge["queue"]), (SHA2, True))

    def test_a_pin_that_cannot_be_read_merges_nothing(self):
        self.pull()
        self.verdict()
        original = self.gh.comments

        def broken(owner, name, number, since=None):
            if (name, number) == ("app", 12):
                raise github.GitHubError(502, "GET", f"repos/{owner}/{name}/issues/{number}/comments", "bad gateway")
            return original(owner, name, number, since)
        self.gh.comments = broken
        with queued():
            p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "builder_merge"), [])
        self.assertIn("could not be read", waits(p, "app", 12)[0]["why"])

    def test_without_a_pin_a_builders_pull_request_merges_as_before(self):
        self.pull()
        self.verdict()
        with queued():
            (merge,) = actions(plan(self.gh, self.c), "builder_merge")
        self.assertEqual((merge["sha"], merge["queue"]), (SHA, True))
        self.assertNotIn("VECTOR", merge["why"])

    def test_a_pin_replaces_no_rule(self):
        """Pinned at its very head, it still waits for the checks, the reviewer and a person where one merges."""
        pull = self.pull()
        self.gh.comment_map[("app", 12)] = [pin()]
        self.verdict()
        for state, kind in ((fx.check(status="in_progress", conclusion=None), "checks"), (fx.check(conclusion="failure"), "builder")):
            self.gh.checks[("app", SHA)] = [state]
            with queued():
                p = plan(self.gh, self.c)
            self.assertEqual((actions(p, "builder_merge"), waits(p, "app", 12)[0]["kind"]), ([], kind))
        self.gh.checks[("app", SHA)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 0, SHA, "request_changes", "high", base=fx.TIP, run=fx.review_run("app", 12, SHA))])
        with queued():
            p = plan(self.gh, self.c)
        self.assertEqual((actions(p, "builder_merge"), waits(p, "app", 12)[0]["kind"]), ([], "builder"))
        self.verdict()
        with mock.patch.object(builderprs.controlpaths, "merge_refused", return_value="a file a person merges"), queued():
            p = plan(self.gh, self.c)
        self.assertEqual((actions(p, "builder_merge"), waits(p, "app", 12)[0]["kind"]), ([], "person-merge"))
        pull["head"]["sha"] = SHA2      # a new head with green checks and no verdict: reviewed first, as always
        self.gh.checks[("app", SHA2)] = [fx.check()]
        with queued():
            p = plan(self.gh, self.c)
        self.assertEqual(([a["sha"] for a in actions(p, "review")], actions(p, "builder_merge")), ([SHA2], []))


if __name__ == "__main__":
    unittest.main()
