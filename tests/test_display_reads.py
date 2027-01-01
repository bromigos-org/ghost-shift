"""The display reads after the planner, made cheaper (scripts/plan.py,
agentlib/readonce.py, agentlib/feed.py `collect`, agentlib/shipments.py;
docs/how-it-works.md, "What Plan cost").

The planner is a gated path, so the first tests are the ones that matter:
the same inputs give the same plan, the status feed's part included, with
the display reads batched and remembered as without; and while the planner
decides, every read it makes still goes to GitHub, in the same order.
"""

import json
import os
import re
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, OWNER, FakeGitHub

import plan as plan_script
from agentlib import feed, github, plancost, planner, readonce, shipments
from agentlib.github import GitHub, GitHubError
from test_status import SCHEDULES, closed_pull, fleet


def graphql_comment(comment: dict) -> dict:
    """A REST comment as GitHub's GraphQL gives it: an app's login without
    `[bot]`, with its type."""
    login = (comment.get("user") or {}).get("login") or ""
    author = {"__typename": "Bot" if login.endswith("[bot]") else "User", "login": login.removesuffix("[bot]")} if login else None
    return {"databaseId": comment.get("id") or 1, "body": comment.get("body") or "", "createdAt": comment["created_at"],
            "updatedAt": comment.get("updated_at") or comment["created_at"], "url": None, "author": author}


def graphql_closed(issue: dict) -> dict:
    closer = issue.get("closer")
    node = None
    if closer and closer.get("kind") == "pull":
        node = {"__typename": "PullRequest", "number": closer["number"], "author": {"login": closer.get("author") or ""},
                "headRefName": closer.get("branch") or "", "repository": {"name": closer.get("repo")}}
    elif closer:
        node = {"__typename": "Commit", "oid": "f" * 40}
    return {"number": issue["number"], "title": issue.get("title"), "closedAt": issue.get("closed_at"), "stateReason": str(issue.get("reason")).upper(),
            "labels": {"nodes": [{"name": name} for name in issue.get("labels") or []]},
            "timelineItems": {"nodes": [{"actor": {"login": issue.get("by")} if issue.get("by") else None, "closer": node}]}}


class Speaking(GitHub):
    """The real client, its transport answering GraphQL from a FakeGitHub's
    fixtures as GitHub would: the batched reads' own code runs on them."""

    def __init__(self, fake: FakeGitHub, per_page: int = 100):
        super().__init__("no-token")
        self.fake, self.per_page, self.queries = fake, per_page, []

    def request(self, method, path, params=None, body=None):  # type: ignore[override]
        assert (method, path) == ("POST", "graphql")
        self.fake.calls += 1
        query, variables = body["query"], body["variables"]
        self.queries.append(query)
        data = {}
        for alias, number in re.findall(r"(r\d+):repository\(owner:\$owner,name:\$(n\d+)\)", query):
            name = variables[number]
            if "issues(states:CLOSED" in query:
                if f"closed_issues:{name}" in self.fake.fail:
                    data[alias] = None
                    continue
                found = [i for i in self.fake.closed_issue_map.get(name, []) if (i.get("closed_at") or "") >= variables["since"]]
                data[alias] = {"issues": {"nodes": [graphql_closed(i) for i in found]}}
                continue
            block = query.split(f"{alias}:repository(", 1)[1].split(":repository(", 1)[0]
            data[alias] = {}
            for item in re.findall(r"i(\d+):issueOrPullRequest", block):
                found = self.fake.comment_map.get((name, int(item)), [])
                nodes = [graphql_comment(c) for c in found[:self.per_page]]
                data[alias][f"i{item}"] = {"comments": {"totalCount": len(found), "pageInfo": {"hasNextPage": len(found) > self.per_page},
                                                        "nodes": nodes}}
        errors = [{"path": [alias], "message": "Could not resolve"} for alias, value in data.items() if value is None]
        return {"data": data, **({"errors": errors} if errors else {})}


class Batched(FakeGitHub):
    """FakeGitHub with the two batched reads, answered by the real client's
    code (`Speaking`) from the same fixtures."""

    def speaking(self, per_page=100):
        self.client = Speaking(self, per_page)
        return self

    def closed_issues_many(self, owner, repos, since):
        return self.client.closed_issues_many(owner, repos, since)

    def comments_many(self, owner, wanted):
        return self.client.comments_many(owner, wanted)


def with_closed(gh):
    """`fleet()` and closed issues: one a person closed as not planned, one
    closed by the ghosts' own merge (left out of `closed`), one too old."""
    gh.closed_issue_map["app"] = [
        {"number": 30, "title": "Won't do", "labels": ["agent-ready"], "closed_at": fx.ago(hours=3), "reason": "not_planned", "by": OWNER, "closer": None},
        {"number": 31, "title": "Done by the ghost", "labels": ["agent-ready"], "closed_at": fx.ago(hours=2), "reason": "completed", "by": BOT,
         "closer": {"kind": "pull", "repo": "app", "number": 40, "author": BOT.removesuffix("[bot]"), "branch": "agent/issue-31"}},
        {"number": 32, "title": "Done by a commit", "labels": ["agent-filed"], "closed_at": fx.ago(hours=1), "reason": "completed", "by": OWNER,
         "closer": {"kind": "commit"}},
    ]
    gh.closed_issue_map["web"] = [{"number": 2, "title": "Old", "labels": ["agent-ready"], "closed_at": fx.ago(days=40), "reason": "completed",
                                   "by": OWNER, "closer": None}]
    if not gh.closed_pull_map.get("app"):
        return gh
    # The run record of app#3, whose pull request #20 was merged six hours
    # ago, and a comment from before that pull request was opened.
    gh.closed_pull_map["app"][0]["created_at"] = fx.ago(hours=8)
    gh.comment_map[("app", 3)] = [
        fx.comment("An old word from before the pull request.", at=fx.ago(days=2), id=7),
        fx.comment("Agent run (new work) for #3: started x, took 4m 0s (limit 90 min), turns 12 (limit 150), account 1, result: pull request #20. "
                   "[Run](https://github.com/acme/control/actions/runs/401)", at=fx.ago(hours=7), id=8),
    ]
    return gh


def batched_fleet(per_page=100):
    gh = with_closed(fleet())
    batched = Batched()
    batched.__dict__.update(gh.__dict__)
    return batched.speaking(per_page)


def plan_text(gh, remembered=False) -> str:
    reads = readonce.Remembered(gh) if remembered else gh

    def facts(made):
        if remembered:
            reads.replay = True
        return feed.collect(made)
    made = planner.build_plan(fx.cfg(), reads, NOW, 2, SCHEDULES, facts=facts)
    return json.dumps(made, sort_keys=True)


class SamePlan(unittest.TestCase):
    def test_the_same_inputs_give_the_same_plan_and_the_same_status(self):
        rest = with_closed(fleet())
        before = plan_text(rest)
        for per_page in (100, 1):   # 1: no item's comments fit, every one is read on its own
            batched = batched_fleet(per_page)
            after = plan_text(batched, remembered=True)
            self.assertEqual(after, before, per_page)
        status = json.loads(before)["status"]
        # The fixtures reach every batched read.
        self.assertEqual([(c["repo"], c["issue"], c["reason"]) for c in status["closed"]], [("app", 30, "not_planned"), ("app", 32, "completed")])
        self.assertTrue(any(item.get("why") for item in status["items"]))
        self.assertEqual(status["merged"][0]["run"], {"account": 1, "minutes": 4.0, "turns": 12})

    @unittest.skipIf(os.environ.get("AGENTS_BATCHED_READS") == "1", "counts the REST reads themselves; the batched run changes them")
    def test_fewer_calls(self):
        rest = with_closed(fleet())
        plan_text(rest)
        batched = batched_fleet()
        plan_text(batched, remembered=True)
        self.assertLess(batched.calls, rest.calls)

    @unittest.skipIf(os.environ.get("AGENTS_BATCHED_READS") == "1", "counts the REST reads themselves; the batched run changes them")
    def test_the_planner_reads_the_same_with_the_memory_as_without(self):
        """While the planner decides nothing is replayed but the once-reads:
        the same reads, in the same order, reach GitHub, less the repeats of
        a once-read (readonce.ONCE_READS)."""
        def reads_of(remembered):
            gh = with_closed(fleet())
            seen = []
            for name in readonce.READS + ("issue_events", "pulls_for_branch", "check_runs", "statuses", "workflow_run"):
                if hasattr(gh, name):
                    original = getattr(gh, name)
                    setattr(gh, name, lambda *a, _n=name, _o=original, **k: (seen.append((_n, a, tuple(sorted(k.items())))), _o(*a, **k))[1])
            wrapped = readonce.Remembered(gh) if remembered else gh
            planner.build_plan(fx.cfg(), wrapped, NOW, 2, SCHEDULES)
            return seen
        once, first = set(), []
        for read in reads_of(False):
            if read[0] in readonce.ONCE_READS:
                if read in once:
                    continue
                once.add(read)
            first.append(read)
        self.assertEqual(reads_of(True), first)
        self.assertLess(len(first), len(reads_of(False)), "the fixture asks some once-read twice")

    def test_who_wrote_an_issue_is_read_once_a_plan_and_a_failure_is_not_kept(self):
        """2026-12-12: 94 issue_trust queries a Plan, the same tickets asked by
        several checks. Read once, while deciding too; an error asks again."""
        asked = []

        class GH:
            fail = True

            def issue_trust(self, owner, repo, number):
                asked.append(number)
                if self.fail:
                    self.fail = False
                    raise GitHubError(502, "POST", "graphql", "bad gateway")
                return {"author": "alice", "editors": [], "comments": []}

        wrapped = readonce.Remembered(GH())
        with self.assertRaises(GitHubError):
            wrapped.issue_trust("acme", "app", 7)
        first = wrapped.issue_trust("acme", "app", 7)
        first["editors"].append("mallory")
        self.assertEqual(wrapped.issue_trust("acme", "app", 7), {"author": "alice", "editors": [], "comments": []}, "a copy each time")
        wrapped.issue_trust("acme", "app", 8)
        self.assertEqual(asked, [7, 7, 8])
        self.assertIn("issue_trust", readonce.ONCE_READS)

    def test_the_state_issue_list_is_read_once_a_plan(self):
        """2026-12-13: 66 of a Plan's 600 calls were the control repository's
        state issue list, read again by each ledger and check."""
        from agentlib import runtime

        class GH(github.GitHub):
            def __init__(self):
                super().__init__("no-token")
                self.listed = 0

            def issues(self, owner, repo, labels=None, state="open", since=None):
                self.listed += 1
                return [{"number": 3, "title": "Runs 2026-12", "state": "open", "comments": 1, "labels": [{"name": labels}],
                         "user": {"login": github.ACTIONS_BOT}}]
        gh = GH()
        reads = readonce.Remembered(gh)
        for _ in range(5):
            self.assertEqual([i["number"] for i in runtime.state_issues(reads, fx.cfg())], [3])
        self.assertEqual(gh.listed, 1)
        self.assertIn("state_list", readonce.ONCE_READS)
        # Outside a Plan (Act, a work run), each call lists again.
        for _ in range(2):
            runtime.state_issues(gh, fx.cfg())
        self.assertEqual(gh.listed, 3)

    def test_a_display_read_the_planner_made_comes_from_memory(self):
        gh = FakeGitHub()
        reads = readonce.Remembered(gh)
        first = reads.closed_pulls("acme", "app")
        again = reads.closed_pulls("acme", "app")      # the planner asking twice: a once-read, asked once
        self.assertEqual((first, again, gh.calls), ([], [], 1))
        reads.replay = True
        reads.closed_pulls("acme", "app")
        reads.closed_pulls("acme", "lib")             # never read before: asked
        self.assertEqual((gh.calls, reads.replayed), (2, 2))
        # A copy: whatever the reader changes is not the next one's answer.
        gh.closed_pull_map["web"] = [{"number": 1}]
        reads.replay = False
        reads.closed_pulls("acme", "web")[0]["number"] = 99
        reads.replay = True
        self.assertEqual(reads.closed_pulls("acme", "web"), [{"number": 1}])
        # Anything else passes through.
        self.assertIs(reads.log, gh.log)
        self.assertEqual(reads.calls, gh.calls)


class BatchedReads(unittest.TestCase):
    """agentlib/github.py `closed_issues_many` and `comments_many` on GitHub's
    answers."""

    def test_an_apps_login_reads_as_rest_says_it(self):
        self.assertEqual(github.rest_login({"__typename": "Bot", "login": "acme-agent"}), "acme-agent[bot]")
        self.assertEqual(github.rest_login({"__typename": "Bot", "login": "acme-agent[bot]"}), "acme-agent[bot]")
        self.assertEqual(github.rest_login({"__typename": "User", "login": "alice"}), "alice")
        self.assertEqual(github.rest_login(None), "")

    def test_comments_that_do_not_all_fit_are_left_to_the_caller(self):
        gh = Batched().speaking(per_page=2)
        gh.comment_map[("app", 1)] = [fx.comment("one", at=fx.ago(hours=2)), fx.comment("two", user=OWNER, at=fx.ago(hours=1))]
        gh.comment_map[("app", 2)] = [fx.comment(str(n)) for n in range(3)]
        found = gh.comments_many("acme", [("app", 1), ("app", 2), ("web", 5)])
        self.assertEqual(sorted(found), [("app", 1), ("web", 5)])
        self.assertEqual([(c["user"]["login"], c["body"]) for c in found[("app", 1)]], [(BOT, "one"), (OWNER, "two")])
        self.assertEqual(found[("web", 5)], [])
        self.assertEqual(len(gh.client.queries), 1)

    def test_a_refused_query_leaves_everything_to_the_caller(self):
        client = GitHub("no-token")
        with mock.patch.object(client, "request", side_effect=GitHubError(502, "POST", "graphql", "bad gateway")):
            self.assertEqual(client.comments_many("acme", [("app", 1)]), {})
            self.assertEqual(client.closed_issues_many("acme", ["app"], fx.ago(days=30)), {})
        with mock.patch.object(client, "request", return_value={"data": None, "errors": [{"message": "Something went wrong"}]}):
            self.assertEqual(client.comments_many("acme", [("app", 1)]), {})
            self.assertEqual(client.closed_issues_many("acme", ["app"], fx.ago(days=30)), {})

    def test_closed_issues_many_is_closed_issues_for_each(self):
        gh = with_closed(Batched()).speaking()
        gh.add_repo("app")
        gh.fail["closed_issues:gone"] = GitHubError(0, "POST", "graphql", "x")
        names = ["app", "web", "gone"] + [f"r{n}" for n in range(12)]
        found = gh.closed_issues_many("acme", names, fx.ago(days=30))
        self.assertEqual(len(gh.client.queries), 5)            # three to a query
        self.assertNotIn("gone", found, "refused there: the caller asks it by itself")
        self.assertEqual(found["web"], [])
        single = Speaking(gh)
        with mock.patch.object(single, "request", lambda method, path, params=None, body=None: {
                "data": {"repository": {"issues": {"nodes": [graphql_closed(i) for i in gh.closed_issue_map["app"]]}}}}):
            self.assertEqual(found["app"], single.closed_issues("acme", "app", fx.ago(days=30)))
        self.assertEqual(found["app"][1]["closer"]["author"], "acme-agent")   # as GitHub's GraphQL says it, as before

    def test_repositories_that_are_too_much_together_are_asked_one_by_one(self):
        """2026-12-23: RESOURCE_LIMITS_EXCEEDED for each of ten repositories asked together, while each
        by itself was answered, so their closed tickets were read on no tick."""
        rest, batched = with_closed(fleet()), batched_fleet()
        plain, batches = batched.client._graphql, []

        def together(name, body):
            if name != "closed_issues_many":
                return plain(name, body)
            batches.append(name)
            aliases = [key for key in body["variables"] if key not in ("owner", "since")]
            return {"data": {f"r{n[1:]}": None for n in aliases},
                    "errors": [{"type": "RESOURCE_LIMITS_EXCEEDED", "path": [f"r{n[1:]}", "issues", "nodes", 0]} for n in aliases]}
        with mock.patch.object(batched.client, "_graphql", together):
            said = plan_text(batched, remembered=True)
        self.assertTrue(batches)
        self.assertEqual(said, plan_text(rest))
        self.assertNotIn("closed issues could not be read", said)

    def test_a_failed_repository_warns_as_before(self):
        rest, batched = with_closed(fleet()), batched_fleet()
        for gh in (rest, batched):
            gh.fail["closed_issues:web"] = GitHubError(0, "POST", "graphql", "the closed issues could not be read")
        self.assertEqual(plan_text(batched, remembered=True), plan_text(rest))
        self.assertIn("web: its closed issues could not be read (0)", plan_text(rest))


class Shipped(unittest.TestCase):
    def test_once_an_hour_and_every_tick_of_a_backfill(self):
        cfg = fx.cfg()
        self.assertTrue(plan_script.shipped_due(cfg, NOW.replace(minute=0)))
        self.assertTrue(plan_script.shipped_due(cfg, NOW.replace(minute=9, second=59)))
        self.assertFalse(plan_script.shipped_due(cfg, NOW.replace(minute=10)))
        self.assertFalse(plan_script.shipped_due(cfg, NOW.replace(minute=50)))
        with mock.patch.dict("os.environ", {"SESSIONS_BACKFILL": "true"}):
            self.assertTrue(plan_script.shipped_due(cfg, NOW.replace(minute=50)))
        # Every hour has a tick in its first `tick_minutes`, ticks being that far apart.
        starts = [NOW + timedelta(minutes=7 + 10 * n) for n in range(18)]
        self.assertEqual(len({t.hour for t in starts if plan_script.shipped_due(cfg, t)}), len({t.hour for t in starts}))

    def test_a_listed_repository_costs_no_read_and_the_same_answer(self):
        class Project:
            def __init__(self, name):
                self.name, self.shipped_by, self.shipped_where, self.deploy_workflow = name, "release", "", None

        class Registry:
            projects = [Project("app"), Project("lib")]
        gh = FakeGitHub()
        for n, name in enumerate(("app", "lib")):
            gh.add_repo(name)
            gh.repos[-1]["id"] = 100 + n
        releases = [{"tag_name": "v1", "published_at": fx.ago(days=2), "html_url": "https://x/v1"},
                    {"tag_name": "v2", "published_at": fx.ago(hours=3), "html_url": "https://x/v2"}]
        answers = {"repos/acme/app/releases": releases, "repos/acme/lib/releases": [],
                   "repos/acme/app/compare/v1...v2": {"commits": [{"sha": "1" * 40}], "total_commits": 1}}

        def get(path, **params):
            gh.calls += 1
            if path.startswith("repos/acme/app/pulls"):
                return [{"number": 9, "merged_at": fx.ago(hours=4), "merge_commit_sha": "1" * 40, "updated_at": fx.ago(hours=4)}]
            return answers[path]
        gh.get = get
        asked = []
        original = gh.repo
        gh.repo = lambda owner, name: (asked.append(name), original(owner, name))[1]
        before = shipments.collect(gh, "acme", Registry(), NOW, [])
        self.assertEqual(asked, ["app", "lib"])
        asked.clear()
        after = shipments.collect(gh, "acme", Registry(), NOW, [], repos={r["name"]: r for r in gh.repos})
        self.assertEqual(after, before)
        self.assertEqual(asked, [])                              # no repository read
        self.assertEqual(after[-1]["prs"], [9])


class PlanStep(unittest.TestCase):
    def test_the_step_reads_shipped_only_when_due_and_replays_after_the_planner(self):
        from test_plan_cost import PlanStep as Step
        step = Step()
        for due in (True, False):
            code, said, cost = step.run_plan(due=due)
            self.assertEqual(code, 0)
            self.assertEqual("shipped" in cost["phases"], due)
            self.assertIn("facts", cost["phases"])
            line = plancost.ledger_line(cost)
            self.assertTrue(line.startswith("<!-- agent-plan-cost run=77 "))


if __name__ == "__main__":
    unittest.main()
