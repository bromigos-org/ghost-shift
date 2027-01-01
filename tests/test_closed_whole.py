"""What was closed in the window is read whole and counted whole. Until
2026-12-24 `closed_items` was the newest 300, issues and pull requests
together: in a repository that closes 280 a day, one of the 14 days its
readers count, with no word of it."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github as fx  # noqa: E402
import schedule  # noqa: E402
from agentlib import asks, citations, github, localmodel, sincecall, snapshotfiles, week  # noqa: E402

NOW = datetime(2026, 12, 24, 16, 0, tzinfo=timezone.utc)
SINCE = "2026-12-10T16:00:00Z"
KEY = f"closed_in_last_{schedule.SNAPSHOT_DAYS}_days"


def at(minutes: int) -> str:
    return (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def node(number, minutes, pull=False, **more):
    out = {"number": number, "title": f"Item {number}", "url": f"https://github.com/acme/app/issues/{number}", "body": f"Body {number}", "createdAt": at(minutes + 60),
           "updatedAt": at(minutes), "closedAt": at(minutes), "authorAssociation": "MEMBER", "author": {"__typename": "Bot", "login": "acme-agent"},
           "labels": {"nodes": [{"name": "bug"}]}, "assignees": {"nodes": []}, "comments": {"totalCount": 2}}
    return {**out, **({"isDraft": False, "mergedAt": at(minutes), "headRefName": f"agent/issue-{number}"} if pull else {"stateReason": "NOT_PLANNED"}), **more}


class Pages:
    """GitHub's answers to `closed_items`: 100 a page of what is given, newest first."""

    def __init__(self, issues, pulls):
        self.of, self.asked = {"issues": issues, "pullRequests": pulls}, []

    def __call__(self, name, body):
        kind = "issues" if "issues(" in body["query"] else "pullRequests"
        start = int(body["variables"]["after"] or 0)
        rows = [dict(n) for n in self.of[kind][start:start + 100]]
        for row in rows:
            for field in ("body", "author", "authorAssociation", "assignees", "comments"):
                if f" {field}" not in body["query"]:
                    del row[field]
        self.asked.append((name, kind, start, " body" in body["query"], body["variables"].get("since")))
        return {"data": {"repository": {kind: {"nodes": rows, "pageInfo": {"hasNextPage": start + 100 < len(self.of[kind]), "endCursor": str(start + 100)}}}}}


class TheClient(unittest.TestCase):
    def client(self, answer):
        client = github.GitHub("t")
        client._graphql = answer
        return client

    def test_every_one_is_read(self):
        pages = Pages([node(n, n) for n in range(1, 402)], [node(1000 + n, n, pull=True) for n in range(1, 302)])
        found = self.client(pages).closed_items("acme", "app", SINCE)
        self.assertEqual(sorted(i["number"] for i in found), [*range(1, 402), *range(1001, 1302)])
        self.assertEqual([i["updated_at"] for i in found], sorted((i["updated_at"] for i in found), reverse=True))

    def test_each_is_shaped_as_rest_has_it(self):
        issue, pull = self.client(Pages([node(1, 2)], [node(2, 3, pull=True)])).closed_items("acme", "app", SINCE)
        self.assertEqual((issue["user"], issue["state"], issue["state_reason"], issue["labels"], issue["comments"], issue["author_association"], issue["body"]),
                         ({"login": "acme-agent[bot]"}, "closed", "not_planned", [{"name": "bug"}], 2, "MEMBER", None))
        self.assertNotIn("pull_request", issue)
        self.assertEqual((pull["pull_request"]["merged_at"], pull["draft"], pull["head"]["ref"], pull["body"]), (at(3), False, "agent/issue-2", "Body 2"))
        gone = self.client(Pages([node(1, 2, author=None)], [])).closed_items("acme", "app", SINCE)
        self.assertIsNone(gone[0]["user"])

    def test_the_reading_stops_at_the_first_pull_request_before_the_window(self):
        old = 15 * 24 * 60
        pages = Pages([], [node(n, n, pull=True) for n in range(1, 51)] + [node(1000 + n, old + n, pull=True) for n in range(500)])
        self.assertEqual(len(self.client(pages).closed_items("acme", "app", SINCE)), 50)
        self.assertEqual([a[1:3] for a in pages.asked], [("issues", 0), ("pullRequests", 0)])
        self.assertEqual(pages.asked[0][4], SINCE)

    def test_issues_alone_with_the_newest_bodies(self):
        pages = Pages([node(n, n) for n in range(1, 251)], [node(999, 1, pull=True)])
        found = self.client(pages).closed_items("acme", "app", SINCE, pulls=False, issue_bodies=100)
        self.assertEqual([a[1:4] for a in pages.asked], [("issues", 0, True), ("issues", 100, False), ("issues", 200, False)])
        self.assertEqual([i["number"] for i in found if i["body"]], list(range(1, 101)))
        self.assertEqual(len(found), 250)
        self.assertNotIn("user", found[0])

    def test_a_list_that_cannot_be_read_whole_is_an_error_never_a_shorter_one(self):
        pages = Pages([node(n, n) for n in range(1, 251)], [])

        def broken(name, body):
            return pages(name, body) if not body["variables"]["after"] else {"errors": [{"message": "timeout"}], "data": None}
        for answer in (broken, lambda _n, _b: {"data": {"repository": None}}):
            with self.assertRaises(github.GitHubError):
                self.client(answer).closed_items("acme", "app", SINCE)
        with mock.patch.object(github, "CLOSED_PAGES", 2), self.assertRaises(github.GitHubError):
            self.client(pages).closed_items("acme", "app", SINCE)


class TheSnapshot(unittest.TestCase):
    def setUp(self):
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        rows = [{"number": n, "title": f"Item {n}", "body": "", "user": {"login": "nick"}, "author_association": "MEMBER", "labels": [], "assignees": [],
                 "comments": 0, "created_at": at(n + 60), "updated_at": at(n), "closed_at": at(n), "html_url": f"https://github.com/acme/app/issues/{n}",
                 **({"pull_request": {"merged_at": at(n)}, "draft": False, "head": {"ref": f"agent/issue-{n}"}} if n % 2 else {})} for n in range(1, 702)]
        self.gh.closed["app"] = rows
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cfg = fx.cfg()

    def write(self):
        repo = next(r for r in self.gh.org_repos("acme") if r["name"] == "app")
        schedule.write_snapshot(self.cfg, self.gh, [repo], NOW, self.dir.name, control=False)
        with open(os.path.join(self.dir.name, "app.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def test_the_model_reads_the_newest_and_the_true_counts_and_code_reads_every_one(self):
        shown = self.write()
        self.assertEqual([i["number"] for i in shown[KEY]], list(range(1, schedule.MAX_ITEMS + 1)))
        self.assertEqual(shown["closed_counts"], {"issues": 350, "pull_requests": 351, "merged": 351})
        self.assertEqual(len(snapshotfiles.load(self.dir.name, "app")[KEY]), 701)
        with open(os.path.join(self.dir.name, "index.md"), encoding="utf-8") as handle:
            self.assertIn("`<repo>.closed.json`", handle.read())
        found = asks.github_items(self.dir.name)
        self.assertEqual(len(found), 701)
        self.assertEqual({i["repo"] for i in found}, {"app"})
        self.assertIn("acme/app#701", citations.collect_sources(self.dir.name, "acme", "control"))

    def test_a_lab_models_prompt_does_not_carry_the_long_list(self):
        self.write()
        block, cut = localmodel.files_block(self.dir.name)
        self.assertIn("## File: app.json", block)
        self.assertNotIn("## File: app.closed.json", block)
        self.assertEqual(cut, [])
        block, paged = localmodel.pack(self.dir.name, 10**7)
        self.assertEqual(list(paged), ["app.closed.json"], "one that can read files may still ask for it")

    def test_a_short_list_is_one_file(self):
        self.gh.closed["app"] = self.gh.closed["app"][:300]
        self.assertEqual(len(self.write()[KEY]), 300)
        self.assertEqual(sorted(os.listdir(self.dir.name)), ["app.json", "index.md"])

    def test_the_weeks_numbers_count_every_merge_and_every_ghosts(self):
        self.write()
        data = {"app": snapshotfiles.load(self.dir.name, "app")}
        every = {("app", n) for n in range(1, 702, 2)}
        found = week.compute(data, NOW, 7, "acme-agent[bot]", KEY, every)
        self.assertEqual((found["totals"]["merged"], found["totals"]["merged_by_ghosts"], found["totals"]["closed_issues"]), (351, 351, 350))
        self.assertEqual(len(found["repos"][0]["merged"]), week.MAX_KEPT)

    def test_the_ghosts_merges_are_known_past_the_newest_hundred(self):
        start = [{"kind": "start", "repo": "app", "issue": n} for n in range(1, 702)]
        with mock.patch.object(schedule.runtime, "ledger_comments", return_value=[]), mock.patch.object(schedule.markers, "run_entries", return_value=start):
            found = schedule.ghost_prs_of(self.cfg, self.gh, [{"name": "app"}], NOW)
        self.assertEqual(len(found), 351)

    def test_one_run_reads_a_repositorys_list_once(self):
        with mock.patch.object(self.gh, "closed_items", side_effect=self.gh.closed_items) as read:
            for since in (SINCE, SINCE, at(300)):
                found = schedule.closed_since(self.gh, "acme", "app", since)
        self.assertEqual((read.call_count, len(found)), (1, 300))


class SinceTheCall(unittest.TestCase):
    def test_more_merges_than_are_listed_are_counted(self):
        rows = [{"number": n, "title": f"ABC-1: change {n}", "merged_at": at(n), "url": f"https://github.com/acme/app/pull/{n}"} for n in range(1, 151)]
        found = sincecall.collect({"app": {"closed_in_last_14_days": rows}}, None, None, NOW)
        self.assertEqual((found["merged_count"], len(found["merged"])), (150, sincecall.MAX_MERGED))
        self.assertIn(f"150 pull request(s) merged, {found['since_why']}; the newest {sincecall.MAX_MERGED}, in 1 feature(s).", sincecall._features_text(found))


if __name__ == "__main__":
    unittest.main()
