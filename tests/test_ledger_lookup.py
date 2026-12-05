"""A state issue is made once even while GitHub's REST issue list lags
(agentlib/runtime.py `state_issues`, `titled_issue`, `ledger_comments`).

On 2026-12-02 the REST list left out every issue of the last half hour, so
each sandbox tick made its Runs, Plan cost and Waits issues again, and its
scheduled runs could not find their start lines. Now: an issue this run
made is remembered; when the REST list lacks a title it is asked for, the
GraphQL list is read once; duplicates made before the fix are read
together and the newer ones closed with a pointer."""

from __future__ import annotations

import unittest

import fake_github as fx
from fake_github import FakeGitHub

from agentlib import runtime
from agentlib.github import ACTIONS_BOT


class LaggingList(FakeGitHub):
    """The REST list leaves out the issues in `lagging`; GraphQL has them all."""

    def __init__(self):
        super().__init__()
        self.lagging = set()
        self.graphql_reads = 0

    def issues(self, owner, name, labels=None, state="open", since=None):
        return [i for i in super().issues(owner, name, labels, state, since) if i["number"] not in self.lagging]

    def create_issue(self, owner, name, title, body, labels, assignees=None, milestone=None):
        made = super().create_issue(owner, name, title, body, labels, assignees, milestone)
        self.lagging.add(made["number"])
        return made

    def labelled_issues_graphql(self, owner, name, label):
        self.graphql_reads += 1
        return [{"number": i["number"], "title": i["title"], "state": i["state"], "user": dict(i["user"]), "labels": [{"name": label}]}
                for i in self.control_issues if label in {l["name"] for l in i["labels"]}]

    def close_issue(self, owner, name, number, reason="completed"):
        for issue in self.control_issues:
            if issue["number"] == number:
                issue["state"] = "closed"
        return super().close_issue(owner, name, number, reason)


def made(gh):
    return [e for e in gh.log if e[0] == "create_issue"]


class OneLedger(unittest.TestCase):
    def setUp(self):
        self.cfg = fx.cfg()

    def test_a_run_never_makes_its_ledger_twice(self):
        gh = LaggingList()
        first = runtime.titled_issue(gh, self.cfg, "Runs 2026-12", "body")
        again = runtime.titled_issue(gh, self.cfg, "Runs 2026-12", "body")
        self.assertEqual(first["number"], again["number"])
        self.assertEqual(len(made(gh)), 1)

    def test_the_next_run_finds_it_through_graphql_while_the_list_lags(self):
        gh = LaggingList()
        number = runtime.titled_issue(gh, self.cfg, "Runs 2026-12", "body")["number"]
        nxt = LaggingList()                          # a new run: nothing remembered
        nxt.control_issues = gh.control_issues
        nxt.lagging = set(gh.lagging)
        nxt.log = []
        self.assertEqual(runtime.titled_issue(nxt, self.cfg, "Runs 2026-12", "body")["number"], number)
        self.assertEqual(made(nxt), [], "not made again")
        self.assertEqual(nxt.graphql_reads, 1)

    def test_the_list_that_has_it_needs_no_graphql(self):
        gh = LaggingList()
        gh.state_issue("Runs", 40)
        title = gh.control_issues[-1]["title"]
        self.assertEqual(runtime.titled_issue(gh, self.cfg, title, "body")["number"], 40)
        self.assertEqual(gh.graphql_reads, 0)

    def test_the_readers_read_a_lagging_ledger(self):
        gh = LaggingList()
        issue = runtime.state_issue(gh, self.cfg, "Runs", "body")
        self.assertIn(issue["number"], gh.lagging)
        seen = []
        original = gh.comments
        gh.comments = lambda owner, name, number, since=None: seen.append(number) or original(owner, name, number, since)
        runtime.ledger_comments(gh, self.cfg, "Runs")
        self.assertIn(issue["number"], seen)

    def test_someone_elses_issue_never_counts(self):
        gh = LaggingList()
        gh.control_issues.append({"number": 41, "title": "Runs 2026-12", "state": "open", "labels": [{"name": "agent-state"}],
                                  "user": {"login": "mallory"}, "body": "", "created_at": fx.markers.iso(fx.NOW)})
        gh.lagging.add(41)
        self.assertNotEqual(runtime.titled_issue(gh, self.cfg, "Runs 2026-12", "body")["number"], 41)


class ThePlannerSeesALaggingLedger(unittest.TestCase):
    def test_its_ledgers_come_through_state_issues(self):
        import inspect
        from agentlib import planner
        source = inspect.getsource(planner._Planner.load_ledgers)
        self.assertIn("runtime.state_issues(self.gh, self.cfg", source)
        self.assertNotIn("self.gh.issues(self.org, self.control, labels=self.cfg.label(\"state\")", source)

    def test_a_start_in_a_ledger_the_list_lags_on_is_counted(self):
        from agentlib import markers, planner
        gh = LaggingList()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        gh.run_ledger(fx.started("app", 7))
        gh.lagging = {i["number"] for i in gh.control_issues}
        plan = planner.build_plan(fx.cfg(), gh, fx.NOW, 2)
        starts = [a for a in plan["actions"] if a["type"] == "work"]
        self.assertTrue(all(a["attempt"] == 2 for a in starts), "the first start is counted: this is the second attempt")


class Duplicates(unittest.TestCase):
    def test_the_oldest_is_the_ledger_and_the_newer_are_closed_with_a_pointer(self):
        gh = LaggingList()
        for number in (23, 26, 29):
            gh.control_issues.append({"number": number, "title": "Runs 2026-12", "state": "open", "labels": [{"name": "agent-state"}],
                                      "user": {"login": ACTIONS_BOT}, "body": "", "created_at": fx.markers.iso(fx.NOW)})
        keep = runtime.titled_issue(gh, fx.cfg(), "Runs 2026-12", "body")
        self.assertEqual(keep["number"], 23)
        closed = [e[2] for e in gh.log if e[0] == "close_issue"]
        self.assertEqual(closed, [26, 29])
        pointers = [e for e in gh.log if e[0] == "comment" and e[2] in (26, 29)]
        self.assertTrue(all("A duplicate of #23" in e[3] for e in pointers) and len(pointers) == 2)
        runtime.titled_issue(gh, fx.cfg(), "Runs 2026-12", "body")
        self.assertEqual([e[2] for e in gh.log if e[0] == "close_issue"], [26, 29], "closed once")

    def test_the_readers_read_every_duplicates_lines(self):
        gh = LaggingList()
        for number in (23, 26):
            gh.control_issues.append({"number": number, "title": runtime.ledger_title("Runs", runtime.now()), "state": "open",
                                      "labels": [{"name": "agent-state"}], "user": {"login": ACTIONS_BOT}, "body": "", "created_at": fx.markers.iso(fx.NOW)})
        seen = []
        gh.comments = lambda owner, name, number, since=None: seen.append(number) or []
        runtime.ledger_comments(gh, fx.cfg(), "Runs")
        self.assertEqual(sorted(seen), [23, 26])


if __name__ == "__main__":
    unittest.main()
