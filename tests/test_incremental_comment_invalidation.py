"""An issue's comments from the incremental Plan's memory only with comment-level invalidation (control#5465,
ticket 4173; agentlib/incremental.py `comments_unchanged`, `commands`, ALWAYS_GITHUB).

The issue's `updated_at` is not a whole version key for its comments: an edit or a deletion need not move it. So a
comments read comes from the tick before's answer only when GitHub's repository-wide comment list with `since` (the
stand-in's `repo_comments`, as GitHub's `GET /repos/{owner}/{repo}/issues/comments?since=&sort=updated`: comments
written or edited since, each with its `issue_url`, a deleted one gone) shows none of the issue's, this tick's issue
list gives the issue as many comments as the kept answer holds (a REST issue's `comments` count: the deletion signal),
and the kept answer holds nothing a command reader acts on. Who wrote what (issue_trust) and who edited the body
(issue_edits) always come from GitHub.

The stand-in (`SpecGitHub`) is held to GitHub's published contract for those two reads, recorded next to these tests
in fixtures/github_openapi_issue_comments.json (GitHub's official OpenAPI description, @octokit/openapi 24.0.0, read
2026-12-23; REST API version 2022-11-28): the repository comment list answers 200, 404 or 422, takes `since` as an
ISO 8601 `YYYY-MM-DDTHH:MM:SSZ` time and lists only comments "last updated after" it, and each comment carries every
required field (`id` an integer, `issue_url` a string among them); an issue in the issue list always carries an integer
`comments`. That the count drops when a comment is deleted is not in the schema: unverified here, and the same signal
agentlib/kept.py `_usable` already relies on. `StandIn` checks the stand-in against the recorded contract.

To check the record again: the fixture's `recorded_from` names the npm tarball, its sha512 integrity (as the registry
publishes it) and the file and keys each value was copied from; compared value by value on 2026-12-24."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import unittest
from datetime import datetime, timezone

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import incremental, plancost, planner, reviewcap
from agentlib.github import GitHubError

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "github_openapi_issue_comments.json"), encoding="utf-8") as _handle:
    SPEC = json.load(_handle)
_DATE_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")

STAMP = "2026-12-14T02:00:00Z"
# The tick before listed the repository SETTLE after the issue's updated_at; its since-list reads back LIST_MARGIN.
SETTLED = int(incremental.seconds(STAMP)) + incremental.SETTLE
BEFORE = "2026-12-14T01:00:00Z"          # long before the tick before's list
SINCE = "2026-12-14T02:20:00Z"           # after the tick before's list less LIST_MARGIN: the since-list shows it
PERSON = fx.OWNER


def quiet_clock(repo="app", number=7):
    for tick in range(incremental.RESYNC_TICKS):
        if not incremental.resync_due(repo, number, tick * incremental.TICK_SECONDS):
            return lambda: tick * incremental.TICK_SECONDS + 1
    raise AssertionError("every tick a resync")


def comment(cid, body, who=PERSON, at=BEFORE, edited=None):
    return {"id": cid, "body": body, "user": {"login": who}, "created_at": at, "updated_at": edited or at}


class SpecGitHub(FakeGitHub):
    """FakeGitHub's repository comment list held to GitHub's recorded contract (SPEC): a repository it does not know
    is 404, a `since` that is not `YYYY-MM-DDTHH:MM:SSZ` is 422 (both among the documented answers), only comments
    last updated strictly after `since` are listed, each with every required field, and a deleted one is simply gone
    (it is no longer in `comment_map`)."""

    def repo_comments(self, owner, name, since):
        self._maybe_fail(f"repo_comments:{name}")
        path = f"repos/{owner}/{name}/issues/comments"
        if name not in self.items:
            raise GitHubError(404, "GET", path, "Not Found")
        if not isinstance(since, str) or not _DATE_TIME.match(since):
            raise GitHubError(422, "GET", path, "Validation Failed")
        out = []
        for (repo, number), comments in self.comment_map.items():
            if repo != name:
                continue
            for c in comments:
                if str(c["updated_at"]) > since:
                    out.append(dict(c, node_id=f"IC_{c['id']}", url=f"https://api.github.com/{path}/{c['id']}",
                                    html_url=f"https://github.com/{owner}/{name}/issues/{number}#issuecomment-{c['id']}",
                                    issue_url=f"https://api.github.com/repos/{owner}/{name}/issues/{number}"))
        return sorted(out, key=lambda c: (str(c["updated_at"]), c["id"]))


def read_before(document, given=0) -> dict:
    """The tick before's digests, item counts and when GitHub gave each answer (`given`, on the tests' clocks, which
    start at 0: within incremental.AGE_MOST of every clock here), as the plan-kept file carries them."""
    old: dict = {}
    for item in document["answers"]:
        row = old.setdefault((item["repo"], item["number"]), {"updated_at": item["updated_at"], "reads": {}, "counts": {}, "given": {}})
        row["reads"][item["key"]], row["given"][item["key"]] = item["sha256"], given
        found = incremental.items_of(item["key"].partition("|")[0], item["answer"])
        if found is not None:
            row["counts"][item["key"]] = len(found)
    return old


class Base(unittest.TestCase):
    def setUp(self):
        self.gh = SpecGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        self.gh.comment_map[("app", 7)] = [comment(1, "Looks good to me."), comment(2, "Can we also cover the empty case?")]
        self.relist()
        self.asked = []
        self.changes_read = []
        original, repo_comments = self.gh.comments, self.gh.repo_comments
        self.gh.comments = lambda *a, **k: (self.asked.append(a), original(*a, **k))[1]
        self.gh.repo_comments = lambda *a, **k: (self.changes_read.append(a), repo_comments(*a, **k))[1]
        self.github = original

    def relist(self, count=None):
        """The issue list as GitHub gives it: its `updated_at` (unchanged) and its comment count."""
        item = self.gh.items["app"][0]
        item["updated_at"] = STAMP
        item["comments"] = len(self.gh.comment_map.get(("app", 7), [])) if count is None else count

    def kept(self, answer=None):
        answer = self.github(fx.ORG, "app", 7) if answer is None else answer
        return {"answers": [{"repo": "app", "number": 7, "key": "comments", "updated_at": STAMP, "sha256": incremental.digest(answer),
                             "answer": json.loads(json.dumps(answer))}]}

    def client(self, document, answer=True, skip=(), given=0, clock=None):
        objects = incremental.Objects()
        objects.keep_answers = True
        objects.lists_old = {"app": {"listed_at": SETTLED, "open": {}}}
        self.assertEqual(objects.load_answers(document), "")
        objects.old = read_before(document, given)
        client = incremental.Incremental(self.gh, objects, fx.ORG, shadow=True, answer=answer, skip=set(skip), clock=clock or quiet_clock())
        client.open_items(fx.ORG, "app")
        return client, objects


class Invalidation(Base):
    def test_unchanged_comments_come_from_memory(self):
        document = self.kept()
        client, objects = self.client(document)
        self.assertEqual(client.comments(fx.ORG, "app", 7), document["answers"][0]["answer"])
        self.assertEqual(self.asked, [], "nothing of the issue's comments changed: memory answers")
        self.assertEqual(objects.answered, {"comments": 1})
        since = datetime.fromtimestamp(SETTLED - incremental.LIST_MARGIN, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(self.changes_read, [(fx.ORG, "app", since)], "one read of the repository's changes since the tick before's list")
        client.comments(fx.ORG, "app", 7)
        self.assertEqual(len(self.changes_read), 1, "once a tick")

    def test_new_or_edited_comment_asks_github(self):
        for why, change in (
                ("a new comment", lambda m: m.append(comment(3, "One more thing.", at=SINCE))),
                ("an edited comment", lambda m: m.__setitem__(1, comment(2, "Never mind.", edited=SINCE))),
                ("a comment of a pull request's issue_url is the same issue", lambda m: m.__setitem__(0, comment(1, "Edited.", edited=SINCE)))):
            self.setUp()
            document = self.kept()
            change(self.gh.comment_map[("app", 7)])
            self.relist()
            client, objects = self.client(document)
            got = client.comments(fx.ORG, "app", 7)
            self.assertEqual(self.asked, [(fx.ORG, "app", 7)], why)
            self.assertEqual(got, self.github(fx.ORG, "app", 7), why)
            self.assertEqual(objects.answered, {}, why)

    def test_new_or_edited_comment_between_the_list_and_the_read_asks_github(self):
        """An edit made after this tick's list and before the read: the changes are read when a comments read first
        needs them, so they show it."""
        document = self.kept()
        client, objects = self.client(document)
        self.gh.comment_map[("app", 7)][1] = comment(2, "Changed my mind.", edited=SINCE)
        self.assertEqual(client.comments(fx.ORG, "app", 7)[1]["body"], "Changed my mind.")
        self.assertEqual(self.asked, [(fx.ORG, "app", 7)])

    def test_deleted_comment_asks_github(self):
        """A deletion is in no list of changes: this tick's issue list gives one comment fewer than the kept answer."""
        document = self.kept()
        del self.gh.comment_map[("app", 7)][0]
        self.relist()
        client, _objects = self.client(document)
        self.assertEqual([c["id"] for c in client.comments(fx.ORG, "app", 7)], [2])
        self.assertEqual(self.asked, [(fx.ORG, "app", 7)])

    def test_deleted_and_another_written_asks_github(self):
        """The count is the same again: the new comment is in the list of changes."""
        document = self.kept()
        del self.gh.comment_map[("app", 7)][0]
        self.gh.comment_map[("app", 7)].append(comment(3, "A new one.", at=SINCE))
        self.relist()
        client, _objects = self.client(document)
        self.assertEqual([c["id"] for c in client.comments(fx.ORG, "app", 7)], [2, 3])
        self.assertEqual(self.asked, [(fx.ORG, "app", 7)])

    def test_any_doubt_asks_github(self):
        for why, arrange in (
                ("no comment count in the list", lambda: self.gh.items["app"][0].pop("comments")),
                ("the changes could not be read", lambda: self.gh.fail.__setitem__("repo_comments:app", fx.GitHubError(502, "GET", "x", "bad"))),
                ("the changes may have left some out", lambda: self.gh.comment_map.__setitem__(
                    ("app", 8), [comment(100 + n, "x", at=SINCE) for n in range(incremental.COMMENT_CHANGES_MOST)])),
                ("a since read of the comments is not the whole list", None)):
            self.setUp()
            document = self.kept()
            if arrange is not None:
                arrange()
            client, _objects = self.client(document)
            if arrange is None:
                client.comments(fx.ORG, "app", 7, since=BEFORE)
            else:
                client.comments(fx.ORG, "app", 7)
            self.assertEqual(len(self.asked), 1, why)

    def test_the_control_repository_is_never_read_for_changes(self):
        objects = incremental.Objects()
        client = incremental.Incremental(self.gh, objects, fx.ORG, shadow=True, answer=True, whole={"APP"})
        self.assertIsNone(objects.comment_reader("app", STAMP))
        self.assertEqual(self.changes_read, [])
        self.assertIsNotNone(client)


class CommandReaders(Base):
    """Every command reader re-reads fresh: a kept answer that holds a command or an engine record is never given
    from memory, so a command withdrawn since (edited away, deleted) is never acted on."""

    BODIES = ("agent-preflight: start", "agent-reviews-reset: the new reviewer was wrong", "AGENT-PREFLIGHT:  start",
              "<!-- merge-queue {\"op\": \"enqueue\", \"sha\": \"" + "a" * 40 + "\"} -->",
              "<!-- builder-queue by=vector sha=" + "a" * 40 + " -->",
              "<!-- agent-preflight epoch=1 path=size -->\nNot started: its last run was too large",
              "The run was too large: split the task (900 changed lines; the limit is 600).", "<!-- forge-main {} -->")

    def test_withdrawn_command_with_an_unchanged_list_timestamp_is_read_from_github(self):
        """The issue's updated_at unchanged, its comment count unchanged and the since-list silent (GitHub gave
        nothing of the withdrawal): memory holds the command, so GitHub is asked, and its answer has none."""
        for body in self.BODIES:
            self.setUp()
            self.gh.comment_map[("app", 7)].append(comment(3, body))
            document = self.kept()
            self.gh.comment_map[("app", 7)][2] = comment(3, "(withdrawn)")      # what GitHub has now, nothing saying so
            self.relist()
            client, objects = self.client(document)
            got = client.comments(fx.ORG, "app", 7)
            self.assertEqual(self.asked, [(fx.ORG, "app", 7)], body)
            self.assertEqual(got[2]["body"], "(withdrawn)", body)
            self.assertEqual(objects.answered, {}, body)

    def test_withdrawn_override_and_reset_are_not_acted_on(self):
        """As the planner's readers judge them: the pre-flight override and the review cap's reset, withdrawn between
        the list and the use, with the list's timestamp unchanged."""
        cfg = fx.cfg()
        self.gh.comment_map[("app", 7)] += [comment(3, "agent-preflight: start"), comment(4, "agent-reviews-reset: the reviewer misread it")]
        document = self.kept()
        client, _objects = self.client(document)
        # Withdrawn after this tick's list and its read of the changes, before the readers use the comments.
        del self.gh.comment_map[("app", 7)][2:]
        got = client.comments(fx.ORG, "app", 7)
        self.assertEqual(self.asked, [(fx.ORG, "app", 7)])
        plan = planner._Planner.__new__(planner._Planner)
        plan.cfg = cfg
        self.assertFalse(plan.preflight_overridden(got, None), "the withdrawn override does not hold")
        self.assertIsNone(reviewcap.reset(got, cfg.allowed_actors, cfg.bot_login), "the withdrawn reset does not count")
        # And what memory held would have been acted on: the reason the rule asks GitHub.
        held = document["answers"][0]["answer"]
        self.assertTrue(plan.preflight_overridden(held, None))
        self.assertIsNotNone(reviewcap.reset(held, cfg.allowed_actors, cfg.bot_login))

    def test_plain_words_are_not_commands(self):
        self.assertFalse(incremental.Objects.commands([comment(1, "The agent: did well"), comment(2, "control#12 is related")]))
        self.assertTrue(incremental.Objects.commands([comment(1, "x"), "not a comment"]), "out of shape counts as a command")
        self.assertTrue(incremental.Objects.commands(None))


class Authorship(Base):
    """Who wrote a comment can change with nothing of the issue moving (an account deleted or renamed): the readers
    that trust a command by its author read GitHub's answer, and no other answer outlives incremental.AGE_MOST."""

    def test_a_command_whose_author_changed_is_read_from_github_and_judged_by_its_new_author(self):
        cfg = fx.cfg()
        self.assertIn(PERSON, cfg.allowed_actors)
        self.gh.comment_map[("app", 7)].append(comment(3, "agent-reviews-reset: the reviewer misread it"))
        document = self.kept()
        # Same id, text and timestamps; only the author differs (GitHub gives a deleted account's comments to "ghost").
        self.gh.comment_map[("app", 7)][2] = dict(comment(3, "agent-reviews-reset: the reviewer misread it"), user={"login": "ghost"})
        self.relist()
        client, objects = self.client(document)
        got = client.comments(fx.ORG, "app", 7)
        self.assertEqual(self.asked, [(fx.ORG, "app", 7)])
        self.assertEqual(got[2]["user"]["login"], "ghost")
        self.assertEqual(objects.answered, {})
        self.assertIsNone(reviewcap.reset(got, cfg.allowed_actors, cfg.bot_login), "a reset by an unknown author does not count")
        self.assertIsNotNone(reviewcap.reset(document["answers"][0]["answer"], cfg.allowed_actors, cfg.bot_login),
                             "what memory held would have counted: the reason the rule asks GitHub")

    def test_a_comment_reposted_by_another_author_asks_github(self):
        """Deleted and written again in the same words by someone else: the count is the same, the new one is a change."""
        document = self.kept()
        del self.gh.comment_map[("app", 7)][0]
        self.gh.comment_map[("app", 7)].append(comment(3, "Looks good to me.", who="someone-else", at=SINCE))
        self.relist()
        client, _objects = self.client(document)
        got = client.comments(fx.ORG, "app", 7)
        self.assertEqual(self.asked, [(fx.ORG, "app", 7)])
        self.assertEqual([c["user"]["login"] for c in got], [PERSON, "someone-else"])

    def test_a_silent_author_change_lasts_no_longer_than_age_most(self):
        """A plain remark whose author changed with no timestamp moving is in no list GitHub gives; memory answers it
        only while GitHub gave the kept answer at most AGE_MOST ago, then GitHub is asked and its author is read."""
        document = self.kept()
        self.gh.comment_map[("app", 7)][0] = dict(comment(1, "Looks good to me."), user={"login": "renamed"})
        self.relist()
        clock = quiet_clock()
        now = clock()
        for given, asked in ((now - incremental.AGE_MOST, []), (now - incremental.AGE_MOST - 1, [(fx.ORG, "app", 7)])):
            self.asked.clear()
            client, _objects = self.client(document, given=given, clock=clock)
            got = client.comments(fx.ORG, "app", 7)
            self.assertEqual(self.asked, asked, given)
            self.assertEqual(got[0]["user"]["login"], PERSON if not asked else "renamed", given)


class PermissionReads(Base):
    def test_permission_reads_always_come_from_github(self):
        """issue_trust and issue_edits: GitHub's, even with no kind skipped and memory whose digests agree; and never
        kept in the lab."""
        stale = {"stale": True}
        asked = []
        for kind in incremental.ALWAYS_GITHUB:
            original = getattr(type(self.gh), kind)
            setattr(self.gh, kind, (lambda k, o: lambda *a, **kw: (asked.append(k), o(self.gh, *a, **kw))[1])(kind, original))
        document = {"answers": [{"repo": "app", "number": 7, "key": kind, "updated_at": STAMP, "sha256": incremental.digest(stale), "answer": stale}
                                for kind in incremental.ALWAYS_GITHUB]}
        cfg = dataclasses.replace(fx.cfg(), org=fx.ORG, control_repo="ledgers", plan_incremental="on", plan_incremental_skip=())
        objects = incremental.Objects()
        objects.keep_answers = True
        objects.lists_old = {"app": {"listed_at": SETTLED, "open": {}}}
        self.assertEqual(objects.load_answers(document), "")
        objects.old = read_before(document)
        client = incremental.for_config(self.gh, objects, cfg, "on")
        client._clock = quiet_clock()
        client.open_items(fx.ORG, "app")
        self.assertEqual(client.issue_trust(fx.ORG, "app", 7), FakeGitHub.issue_trust(self.gh, fx.ORG, "app", 7))
        self.assertEqual(client.issue_edits(fx.ORG, "app", 7), [])
        self.assertEqual(asked, list(incremental.ALWAYS_GITHUB))
        self.assertEqual(objects.answered, {})
        self.assertEqual([key for (_r, _n, key) in objects.answers_new], [], "not kept in the lab")
        for kind in incremental.ALWAYS_GITHUB:
            self.assertIsNone(objects.from_memory(kind, "app", 7, (), {}, quiet_clock()()), kind)


class Shadow(Base):
    def test_the_shadow_counts_the_rule_on_the_cost_line(self):
        document = self.kept()
        client, objects = self.client(document, answer=False)
        client.comments(fx.ORG, "app", 7)
        self.assertEqual(objects.comment_rule, {"same": 1})
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")
        self.assertIn("incr_comments=1/0/0", plancost.ledger_line(cost))
        self.assertIn("Comments by comment (control#5465): 1 read(s) the rule would have answered from memory as GitHub did, 0 differently.",
                      " ".join(plancost.summary_lines(cost)))

    def test_the_shadow_names_a_difference_and_counts_what_it_asks(self):
        # A change GitHub showed in no list (a body changed, its updated_at not): the rule would have been wrong.
        document = self.kept()
        self.gh.comment_map[("app", 7)][0] = dict(self.gh.comment_map[("app", 7)][0], body="Changed without a trace.")
        client, objects = self.client(document, answer=False)
        client.comments(fx.ORG, "app", 7)
        self.assertEqual((objects.comment_rule, objects.comment_rule_differing), ({"differ": 1}, ["app#7"]))
        self.assertIn("Comments by comment: 0 read(s) the rule would have answered from memory as GitHub did, 1 differently (app#7).",
                      objects.words("shadow"))
        # A command in the answer: asked of GitHub, counted apart.
        self.setUp()
        self.gh.comment_map[("app", 7)].append(comment(3, "agent-preflight: start"))
        self.relist()
        client, objects = self.client(self.kept(), answer=False)
        client.comments(fx.ORG, "app", 7)
        self.assertEqual(objects.comment_rule, {"command": 1})
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")
        self.assertIn("incr_comments=0/0/1", plancost.ledger_line(cost))


class StandIn(Base):
    """The stand-in against GitHub's recorded contract (SPEC), and the rule on GitHub's documented refusals."""

    def test_the_record_names_where_it_can_be_read_again(self):
        where = SPEC["recorded_from"]
        self.assertRegex(where["tarball"], r"\Ahttps://registry\.npmjs\.org/@octokit/openapi/-/openapi-24\.0\.0\.tgz\Z")
        self.assertRegex(where["integrity"], r"\Asha512-[A-Za-z0-9+/]{86}==\Z")
        self.assertEqual(where["file"], "package/generated/api.github.com.deref.json")

    def test_the_comment_list_answers_as_github_documents_it(self):
        listed = SPEC["list_repository_comments"]
        self.assertEqual(listed["since"]["schema"], {"type": "string", "format": "date-time"})
        self.assertIn("last updated after", listed["since"]["description"])
        self.gh.comment_map[("app", 7)].append(comment(3, "Edited.", edited=SINCE))
        self.gh.comment_map[("app", 7)].append(comment(4, "Exactly at since.", at=STAMP))
        found = self.gh.repo_comments(fx.ORG, "app", STAMP)
        self.assertEqual([c["id"] for c in found], [3], "only those updated strictly after `since`")
        for c in found:
            self.assertEqual(set(listed["comment_required"]) - set(c), set(), "every required field")
            self.assertIsInstance(c["id"], int)
            self.assertIsInstance(c["issue_url"], str)
            self.assertRegex(c["issue_url"], r"/issues/7\Z")
        del self.gh.comment_map[("app", 7)][2]
        self.assertEqual(self.gh.repo_comments(fx.ORG, "app", STAMP), [], "a deleted comment is in no list")

    def test_the_comment_list_refuses_what_github_refuses(self):
        self.assertEqual(SPEC["list_repository_comments"]["responses"], ["200", "404", "422"])
        for since, repo, status in (("yesterday", "app", 422), ("2026-12-14 02:00", "app", 422), (STAMP, "nowhere", 404)):
            with self.assertRaises(GitHubError) as caught:
                self.gh.repo_comments(fx.ORG, repo, since)
            self.assertEqual(caught.exception.status, status, (since, repo))

    def test_the_issue_list_always_carries_an_integer_count(self):
        self.assertEqual(SPEC["list_repository_issues"], {"path": "/repos/{owner}/{repo}/issues", "issue_requires_comments": True,
                                                          "comments_schema": {"type": "integer"}})
        for item in self.gh.open_items(fx.ORG, "app"):
            self.assertIsInstance(item["comments"], int)

    def test_a_refused_list_of_changes_asks_github(self):
        """GitHub's 404 or 422 on the list of changes: nothing of that repository's comments from memory."""
        for status in (404, 422):
            self.setUp()
            document = self.kept()
            self.gh.fail["repo_comments:app"] = GitHubError(status, "GET", "repos/x/app/issues/comments", "refused")
            client, objects = self.client(document)
            client.comments(fx.ORG, "app", 7)
            self.assertEqual(self.asked, [(fx.ORG, "app", 7)], status)
            self.assertIsNone(objects.comment_changes["app"], status)


class ThroughThePlanner(unittest.TestCase):
    def test_same_plan_with_comments_from_memory(self):
        """The planner (`handle_issue` and the rest) through the wrapper with comments let out of the skip list: the
        plan is the one GitHub's answers give, and comments reads come from memory."""
        def plan_of(document_from=None):
            gh = SpecGitHub()
            gh.add_repo("app")
            for number in (1, 2, 3):
                gh.add_issue("app", number, labels=("agent-ready", "agent-stuck") if number == 3 else ("agent-ready",))
                gh.comment_map[("app", number)] = [comment(10 * number, "A plain remark.")]
            for item in gh.items["app"]:
                item["updated_at"] = STAMP
                item["comments"] = len(gh.comment_map[("app", item["number"])])
            objects = incremental.Objects()
            objects.keep_answers = True
            objects.lists_old = {"app": {"listed_at": SETTLED, "open": {}}}
            if document_from is not None:
                objects.load_answers(document_from)
                objects.old = read_before(document_from)
            client = incremental.Incremental(gh, objects, fx.ORG, shadow=True, answer=document_from is not None, clock=lambda: 1)
            out = json.dumps(planner.build_plan(fx.cfg(), client, NOW, 2, ()), sort_keys=True)
            return out, objects
        first, objects = plan_of()
        self.assertTrue(any(key == "comments" for (_r, _n, key) in objects.answers_new), "the planner read comments")
        again, objects = plan_of(json.loads(json.dumps(objects.dump_answers())))
        self.assertEqual(again, first)
        self.assertGreater(objects.answered.get("comments", 0), 0, "comments came from memory")


if __name__ == "__main__":
    unittest.main()
