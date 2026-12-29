"""The older lines of quiet tickets, left out of the ledgers' file (docs/sessions.md, "What the file leaves out").

What these tests hold:

  * A fetch leaves out a ticket's lines only when it has none for a while, names it, and gives every other line; a run has its own
    ticket's whatever their age; an older store gives everything (`Fetch`).
  * Plan has every line of an open ticket or pull request before it decides anything, and reads any other's once when a decision asks.
    What can't be read is never taken for a ticket with no line (`Plan`).
  * The steps after Plan have what it read, and a strict reader never takes a copy's word for a ticket it leaves out (`After`).

No network: GitHub, the broker and the store are fakes. The store's half: sessions/tests/test_ledger_left.py."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import fake_github as fx  # noqa: E402
import ledger_sources  # noqa: E402
import ledgers_fetch  # noqa: E402
import plan as plan_step  # noqa: E402
from agentlib import ledgerread, ledgerstore, markers, planner, runtime  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
from test_ledger_since import NOW, Since as Fetching  # noqa: E402

START = "<!-- agent-run kind=start repo={} issue={} epoch=" + fx.EPOCH + " mode=new run={} family={} -->\nx"
OLD = NOW - timedelta(days=20)


def review(run: int, issue: int) -> str:
    return markers.review_marker("approve", "low", f"{run}" * 20, "app", issue, run=run) + "\nfine"


def contract(pull: int, run: int, issue: int) -> str:
    return markers.contract_marker("original", "app", issue, "a" * 32, run, pull) + "\nDone when."


class Case(unittest.TestCase):
    setUp, fetch = Fetching.setUp, Fetching.fetch

    def begin(self):
        """Runs: #7 worked on 40 days ago and never since, #8 then and now. Reviews: #7's pull request 70 and #9's 90, 20 days ago."""
        self.store.lines, self.store.seq = {}, 0
        keep, self.now = self.store.keep, NOW
        old = NOW - timedelta(days=22)
        for n, (issue, at, family) in enumerate(((7, old, "gpt"), (8, old, "gpt"), (8, NOW, "claude")), 1):
            keep("runs", f"gh-{n}", at, body=START.format("app", issue, n, family), mirror_issue=1)
        for n, (pull, issue, at) in enumerate(((70, 7, OLD), (80, 8, OLD), (80, 8, NOW), (90, 9, OLD)), 11):
            keep("reviews", f"gh-{n}", at, body=contract(pull, n, issue) if pull != 80 or n == 12 else review(n, issue), mirror_issue=2)
        keep("reviews", "gh-15", OLD, body="<!-- agent-ghost-tickets repo=app issue=9 run=15 -->\nx", mirror_issue=2)
        keep("reviews", "gh-16", OLD, body="<!-- agent-decisions repo=app issue=0 pr=70 run=16 -->\nx", mirror_issue=2)
        keep("reviews", "gh-17", NOW, body="<!-- agent-decisions repo=app issue=8 pr=80 run=17 -->\nx", mirror_issue=2)

    def ids(self, part):
        return sorted(line["comment_id"] for line in part["lines"])

    def file(self, only="runs,reviews", **env):
        with mock.patch.dict(os.environ, {}):
            real = ledgers_fetch.own_tickets
            with mock.patch.object(ledgers_fetch, "own_tickets", side_effect=lambda parts: self.named(real, parts, env)):
                return self.fetch(self.first, "ledgers", only=only)[0]

    @staticmethod
    def named(real, parts, env):
        with mock.patch.object(ledgers_fetch.runtime, "env", side_effect=lambda name, default="": env.get(name, default)):
            return real(parts)


QUIET = mock.patch.dict(ledgerstore.QUIET_DAYS, {"runs": 21, "reviews": 14})


@QUIET
class Fetch(Case):
    def test_a_quiet_ticket_is_left_out_and_named_and_nothing_else_is(self):
        self.begin()
        parts = self.file()
        self.assertEqual((self.ids(parts["runs"]), parts["runs"]["left"]), ([2, 3], {"app#7": []}), "#8's old line stays: it is worked on")
        self.assertEqual((self.ids(parts["reviews"]), parts["reviews"]["left"]), ([12, 13, 15, 16, 17], {"app#7": [70], "app#9": [90]}),
                         "what a ghost asked to be filed stays, and a line that names no ticket")
        self.assertEqual([ask.get("left") for ask in self.store.asked if ask["ledger"] == "runs"][0], True, "which are left out is asked before the lines")

    def test_an_older_store_gives_every_line(self):
        self.begin()
        self.store.older = True
        parts = self.file()
        self.assertEqual((self.ids(parts["runs"]), self.ids(parts["reviews"])), ([1, 2, 3], [11, 12, 13, 14, 15, 16, 17]))
        self.assertTrue(all("left" not in part for part in parts.values()))

    def test_a_run_has_its_own_ticket_whole(self):
        self.begin()
        for env, runs, reviews in (({"IN_REPO": "app", "IN_ISSUE": "7", "IN_PR": ""}, {}, {"app#9": [90]}), ({"IN_REPO": "App", "IN_ISSUE": "", "IN_PR": "90"}, {"app#7": []}, {"app#7": [70]}),
                                   ({"IN_REPO": "app", "IN_ISSUE": "", "IN_PR": "80"}, {"app#7": []}, {"app#7": [70], "app#9": [90]}), ({"IN_REPO": "app", "IN_ISSUE": "", "IN_PR": "99"}, {}, {}),
                                   ({"IN_REPO": "other", "IN_ISSUE": "7", "IN_PR": "90"}, {"app#7": []}, {"app#7": [70], "app#9": [90]})):
            parts = self.file(**env)
            self.assertEqual((parts["runs"]["left"], parts["reviews"]["left"]), (runs, reviews), env)
            self.assertEqual((1 in self.ids(parts["runs"]), 11 in self.ids(parts["reviews"]), 14 in self.ids(parts["reviews"])), (not runs, "app#7" not in reviews, "app#9" not in reviews))

    def test_its_own_ticket_not_read_leaves_the_ledger_out(self):
        self.begin()
        with mock.patch.object(ledgers_fetch, "bring", side_effect=ledgers_fetch.NotDone("away")):
            parts = self.file(only="runs,reviews", IN_REPO="app", IN_ISSUE="9", IN_PR="")
        self.assertEqual(set(parts), {"runs"}, "not a ledger in which it has no line")
        self.assertIn("this run's own ticket is not in reviews as fetched", self.said)

    def test_a_later_fetch_of_the_run_names_what_the_first_left_out(self):
        self.begin()
        parts, sha = self.fetch(self.first, "ledgers", only="runs,reviews")
        self.store.keep("reviews", "gh-18", NOW, body=review(18, 7), mirror_issue=2)
        after, _sha = self.fetch(os.path.join(self.temp, "second.json"), "ledgers_publish", NOW, self.first, sha, only="runs,reviews")
        self.assertIn("app#7", after["reviews"]["left"], "one new line of it is not all of them")
        self.assertEqual(after["runs"]["left"], parts["runs"]["left"])

    def test_the_windows_are_those_the_readers_need(self):
        from agentlib import labroute, quicktrial
        with mock.patch.dict(ledgerstore.QUIET_DAYS, {"runs": 31, "reviews": 14}):
            self.assertGreater(ledgerstore.QUIET_DAYS["runs"], max(labroute.DAYS, quicktrial.BASELINE_DAYS))
        self.assertGreaterEqual(ledgerstore.QUIET_DAYS["reviews"], max(planner.TICKET_WINDOW_DAYS, planner.GHOST_REQUEST_DAYS, planner.READY_PATCH_DAYS))
        self.assertGreater(ledgerstore.LONG_QUIET, planner.LEDGER_WINDOW_DAYS)
        with open(os.path.join(ROOT, ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            self.assertIn(f'ledgers.json" --quiet {ledgerstore.LONG_QUIET}\n', handle.read())


@QUIET
class Plan(Case):
    def planner(self, open_items=(), more=True):
        self.begin()
        self.file()
        parts = ledgerread.load_file(self.first)
        gh = fx.FakeGitHub()
        self.lists = []
        gh.open_items = lambda org, repo: self.lists.append(repo) or [dict(fx.issue(n), **({"pull_request": {}} if n >= 70 else {})) for n in open_items]
        p = planner._Planner(fx.cfg(), gh, NOW, 2, [])
        p.included, p.ledgers_store = [{"name": "app"}], parts
        p.scope_reads.store_parts = parts
        self.asked = []

        def bring(stores, tickets):
            self.asked.append(set(tickets))
            if not more:
                raise ledgers_fetch.NotDone("the store is away")
            with mock.patch.object(ledgers_fetch.brokerclient, "identity_token", return_value="a.b.c"), mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=self.store.answer):
                self.added = ledgers_fetch.bring("http://broker:8080", stores, tickets, NOW)
        p.ledgers_more = bring
        p._ledger_comments = lambda title: ledgerread.read(p.ledgers_store.get(title.lower()), [], lambda *_: [], NOW, 5, ledger=title.lower())[0] or []
        return p

    def take(self, p):
        p.keep_run_lines(p._ledger_comments("Runs"))
        p.keep_review_lines(p._ledger_comments("Reviews"))
        return p

    def test_an_open_ticket_s_lines_are_all_there_however_old(self):
        for number in (7, 70):
            p = self.planner([number, 8])
            p.open_left()
            self.assertEqual((self.asked, set(p.left_out())), ([{"app#7"}], {"app#9"}), "by its own number or its pull request's; a closed one's are left")
            self.assertEqual((self.ids(p.ledgers_store["runs"]), self.ids(p.ledgers_store["reviews"])), ([1, 2, 3], [11, 12, 13, 15, 16, 17]))
            self.take(p)
            p.open_issues = {"app": {7: dict(fx.issue(7), created_at=markers.iso(NOW - timedelta(days=22, hours=1)))}}
            self.assertEqual(p.writers("app", 7), {"gpt"}, "its age alone makes nobody unknown")
            self.assertEqual([c["issue"] for c in markers.contracts(p.review_comments, ledgerread.ACTIONS_BOT)].count(7), 1)

    def test_nothing_is_asked_when_no_open_ticket_was_left_out(self):
        p = self.planner([8])
        p.open_left()
        self.assertEqual((self.asked, self.lists), ([], ["app"]))
        p.ledgers_store = {"runs": {"lines": []}}
        p._left = None
        p.open_left()
        self.assertEqual(self.lists, ["app"], "nor a list read, with nothing left out")

    def test_when_they_can_t_be_read_the_ledger_is_as_if_never_fetched(self):
        p = self.planner([9], more=False)
        p.open_left()
        self.assertEqual(set(p.ledgers_store), {"runs"}, "Reviews lacks #9: read from GitHub, or nothing is decided")
        self.assertIn("could not be read from the store", p.warnings[-1])

    def test_a_decision_on_a_ticket_left_out_reads_it_once(self):
        p = self.take(self.planner([8]))
        p.open_left()
        p.open_issues = {"app": {7: dict(fx.issue(7), created_at=markers.iso(NOW - timedelta(days=22, hours=1)))}}
        self.assertEqual([p.writers("app", 7), p.writers("app", 7)], [{"gpt"}, {"gpt"}])
        self.assertEqual(self.asked, [{"app#7"}])
        self.assertTrue(p.run_began("app", 7))
        first = self.take(self.planner([8]))
        self.assertTrue(first.run_began("app", 7), "by its start, which was left out")
        self.assertEqual(first.verdicts("app", 7, scoped=False), [])
        away = self.take(self.planner([8], more=False))
        away.open_issues = p.open_issues
        self.assertEqual([away.writers("app", 7), away.writers("app", 7)], [{"unknown"}, {"unknown"}])
        self.assertEqual((self.asked, away.run_began("app", 7)), ([{"app#7"}], True), "asked once; a run may have begun, so nothing is closed under it")
        with mock.patch.object(planner, "LEFT_READS", 0):
            self.assertFalse(self.take(self.planner([8])).whole("app", 7))
            self.assertEqual(self.asked, [])

    def test_a_list_that_can_t_be_read_is_asked_again_and_said_later(self):
        p = self.planner([7])
        p.gh.open_items = mock.Mock(side_effect=GitHubError(502, "GET", "issues", "away"))
        p.open_left()
        self.assertEqual((self.asked, p._open_read, p.warnings), ([], {}, []))
        self.take(p)
        p.gh.open_items = mock.Mock(return_value=[fx.issue(7)])
        self.assertEqual([item["number"] for item in p.open_list("app")], [7])
        self.assertEqual((self.asked, self.ids(p.ledgers_store["runs"]), len(p.run_lines)), ([{"app#7"}], [1, 2, 3], 3), "its lines are had then")
        away = self.take(self.planner([7], more=False))
        away.gh.open_items = mock.Mock(return_value=[fx.issue(7)])
        with self.assertRaises(GitHubError):
            away.open_list("app")

    def test_lines_that_were_brought_and_not_taken_are_not_here(self):
        p = self.take(self.planner([8]))
        p._ledger_comments = mock.Mock(side_effect=GitHubError(502, "GET", "comments", "away"))
        self.assertEqual([p.whole("app", 7), p.whole("app", 7)], [False, False])
        self.assertTrue(p.run_began("app", 7))


@QUIET
class After(Case):
    def test_act_reads_what_plan_had_read(self):
        self.begin()
        self.file()
        parts = ledgerread.load_file(self.first)
        with mock.patch.object(ledgers_fetch.brokerclient, "identity_token", return_value="a.b.c"), mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=self.store.answer):
            brought = [(ledgers_fetch.bring("http://broker:8080", parts, {t}, NOW), [{"id": n, "status": "completed", "path": "p", "created_at": "c"}]) for n, t in enumerate(("app#7", "app#9"), 1)]
        plan_step.leave_more(self.first, brought)
        for read in (ledgerread.load_file, ledger_sources.parts_of):
            again = read(self.first)
            self.assertEqual({name: (self.ids(part), part["left"]) for name, part in again.items()}, {name: (self.ids(part), part["left"]) for name, part in parts.items()})
        self.assertEqual(self.ids(again["reviews"]), [11, 12, 13, 14, 15, 16, 17])
        with open(self.first, encoding="utf-8") as handle:
            data = json.load(handle)
        data["runs"] = {"repo": "control", "records": [], "jobs": {}}
        with open(self.first, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        self.assertEqual(set(ledgerread.runs_of(self.first)[0]), {("control", 1), ("control", 2)})

    def test_a_strict_reader_takes_no_copy_s_word_for_a_ticket_left_out(self):
        self.begin()
        self.file()
        parts, cfg = ledgerread.load_file(self.first), fx.cfg()
        with mock.patch.object(runtime, "STORE_LEDGERS", parts), mock.patch.object(ledgerread.runtime if hasattr(ledgerread, "runtime") else runtime, "ledger_comments", return_value=[]) as whole:
            self.assertEqual(ledgerread.matching(fx.FakeGitHub(), cfg, "Reviews", "repo=app issue=9 "), [])
            whole.assert_called_once()
            parts["reviews"]["sources"] = [{"source": "github", "from": None, "to": "2026-12-01T00:00:00Z"}, {"source": "dual", "from": "2026-12-01T00:00:00Z", "to": None}]
            with self.assertRaises(ledgerread.NoCopy), mock.patch.dict(ledgerread.AWAY):
                ledgerread.matching(fx.FakeGitHub(), cfg, "Reviews", "repo=app issue=9 ")


if __name__ == "__main__":
    unittest.main()
