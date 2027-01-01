"""The planner's per-issue reads from one GraphQL query per repository
(agentlib/batchreads.py, agentlib/github.py `issue_reads`; docs/how-it-works.md,
"What Plan cost").

The planner is a gated path. Two proofs that it decides the same:

* every test module that builds a plan is run again with each plan's GitHub
  client wrapped as the tick wraps it, its label events and branch pull
  requests answered by GitHub's GraphQL shape through the real client's
  parser (fake_github.py, AGENTS_BATCHED_READS=1): the same tests pass;
* a busy organisation gives byte for byte the same plan both ways, with no
  REST read of events or branch pull requests left.
"""

import copy
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from unittest import mock
from pathlib import Path
from unittest import mock

import fake_github as fx
import run_suite
from fake_github import BOT, NOW, OWNER, SHA, FakeGitHub

from agentlib import batchreads, forgetickets, github, homes, incremental, markers, planner, projects, pullkeys, readonce
from agentlib.forgeread import ForgeError
from agentlib.github import GitHubError
from test_forge_read import Asked, Recorded, asked
from test_forge_tickets import FIXTURE, HOME, PEOPLE, comment, given, label, row, ticket

from agentlib import builderprs, forgechecks
from test_forge_checks import FOLDER, run
from test_forge_read import pull as forge_pull

TESTS = Path(__file__).resolve().parent
# Its re-run of every planner module is long for its 15 tests: tests/run_suite.py starts it first.
SUITE_RUN_FIRST = True


def batched(gh: FakeGitHub) -> batchreads.Batched:
    return fx.batched_reads(gh, fx.cfg())


def busy() -> FakeGitHub:
    """Ready issues in two repositories, each with something of its own to
    decide by: a trusted start, an untrusted one, the label taken off and put
    back, the stuck label taken off by a person, a title changed by an
    outsider, an open pull request, a closed one after the label, a bot's
    label, a working label gone stale, a proof label; and the bot's pull
    requests with their issues."""
    gh = FakeGitHub()
    for name in ("app", "web"):
        gh.add_repo(name)
    gh.add_issue("app", 1)
    gh.add_issue("app", 2, actor="mallory")
    gh.add_issue("app", 3, labeled_at=fx.ago(hours=5))
    gh.events[("app", 3)] += [{"event": "unlabeled", "label": {"name": "agent-ready"}, "actor": {"login": OWNER}, "created_at": fx.ago(hours=4)},
                              fx.labeled("agent-ready", "mallory", at=fx.ago(hours=3))]
    gh.add_issue("app", 4, labeled_at=fx.ago(hours=6))
    gh.events[("app", 4)] += [fx.labeled("agent-stuck", BOT, at=fx.ago(hours=5)),
                              {"event": "unlabeled", "label": {"name": "agent-stuck"}, "actor": {"login": OWNER}, "created_at": fx.ago(hours=2)}]
    gh.add_issue("app", 5)
    gh.events[("app", 5)].append({"event": "renamed", "actor": {"login": "mallory"}, "created_at": fx.ago(minutes=30),
                                  "rename": {"from": "Old", "to": "New"}})
    gh.add_issue("app", 6)
    gh.branch_pulls[("app", "agent/issue-6")] = [{"number": 60, "state": "open", "user": {"login": BOT}, "created_at": fx.ago(hours=1),
                                                  "head": {"ref": "agent/issue-6", "sha": SHA, "repo": {"full_name": f"{fx.ORG}/app"}}}]
    gh.add_issue("web", 7, labeled_at=fx.ago(hours=3))
    gh.branch_pulls[("web", "agent/issue-7")] = [{"number": 70, "state": "closed", "closed_at": fx.ago(hours=1), "user": {"login": BOT},
                                                  "created_at": fx.ago(hours=2),
                                                  "head": {"ref": "agent/issue-7", "sha": SHA, "repo": {"full_name": f"{fx.ORG}/web"}}}]
    gh.add_issue("web", 8, actor=BOT)
    gh.add_issue("web", 9, labels=("agent-ready", "agent-working"), labeled_at=fx.ago(hours=4))
    gh.add_issue("web", 10, labels=("agent-ready", "proof:any"))
    gh.add_pull("web", 12, 11)
    gh.add_issue("web", 11)
    gh.checks[("web", SHA)] = [fx.check()]
    gh.state_issue("Reviews", 2, [fx.ledger("web", 11, SHA, "approve", "low")])
    return gh


def rerun_names(name: str) -> list:
    """What the batched run runs of a module: the whole module, or the tests
    its BATCHED_READS_ONLY names. The module as the suite's discovery already
    loaded it, else loaded now."""
    module = sys.modules.get(name) or importlib.import_module(name)
    only = getattr(module, "BATCHED_READS_ONLY", None)
    return [name] if only is None else [f"{name}.{entry}" for entry in only]


def plan_of(gh, wrap=False) -> str:
    client = batched(gh) if wrap else gh
    return json.dumps(planner.build_plan(fx.cfg(), client, NOW, 2, ()), sort_keys=True)


def rest_reads(gh) -> list:
    """Wrap a fake so that its REST reads of events and branch pull
    requests are written down."""
    seen = []
    for name in ("issue_events", "pulls_for_branch"):
        original = getattr(gh, name)
        setattr(gh, name, lambda *a, _n=name, _o=original, **k: (seen.append((_n, a[1:])), _o(*a, **k))[1])
    return seen


class SamePlan(unittest.TestCase):
    def test_the_same_inputs_give_the_same_plan(self):
        rest, graph = busy(), busy()
        before = plan_of(rest)
        left = rest_reads(graph)
        after = plan_of(graph, wrap=True)
        self.assertEqual(after, before)
        self.assertEqual(left, [])                          # every one from the batch
        made = json.loads(before)
        # The fixture reaches the decisions it is there for.
        kinds = {(w["repo"], w["number"]): w["kind"] for w in made["waiting"]}
        self.assertEqual(kinds[("app", 2)], "untrusted")
        self.assertEqual(kinds[("app", 6)], "has-pr")
        self.assertEqual(kinds[("web", 7)], "has-pr")
        self.assertIn(("work", "app"), {(a["type"], a["repo"]) for a in made["actions"]})
        self.assertIn("merge", {a["type"] for a in made["actions"]})

    def test_who_wrote_the_tickets_comes_from_the_batch_in_a_plan(self):
        """So that the planner tests run again below go through it: a ticket whose text a file permission is in."""
        rest, graph = busy(), busy()
        for gh in (rest, graph):
            for number in (1, 3):
                gh.items["app"][number - 1].update(body="agent-may-edit: scripts/x.py", updated_at=fx.ago(hours=1))
        self.assertEqual(plan_of(graph, wrap=True), plan_of(rest))
        self.assertGreater(rest.trust_calls, 0)
        self.assertEqual((graph.trust_calls, sorted(repo for repo, _ in graph.who_batches)), (0, ["app", "web"]))

    def test_fewer_calls(self):
        rest, graph = busy(), busy()
        plan_of(rest)
        plan_of(graph, wrap=True)
        self.assertLessEqual(graph.calls, rest.calls - 10)

    def test_an_answer_that_does_not_explain_a_start_label_is_read_again_from_rest(self):
        """2 Dec 2026: GitHub answered the newest issues' timelines empty, with
        no error, in a query of 35 (control#989, #996-#998, #1026, #1039), so
        the planner saw `agent-ready` with no one who put it on and held
        them as "applied by an unknown account" tick after tick. A start
        label the batch's events do not explain now sends the item to REST,
        and the plan is the one REST gives."""
        rest, graph = busy(), busy()
        real = graph.issue_reads

        def emptied(owner, repo, numbers, branches):
            found = real(owner, repo, numbers, branches)
            for number in found.get("events") or {}:
                found["events"][number] = []
            return found

        graph.issue_reads = emptied
        self.assertEqual(plan_of(graph, wrap=True), plan_of(rest))

    def test_an_answer_missing_the_latest_label_change_is_read_again_from_rest(self):
        """2 Dec 2026: older issues' batched timelines missed their latest
        label change (control#965, #888, #722, #664, ...), so the planner held
        them as "events have not caught up" for hours. Events that do not
        account for the item's labels both ways send it to REST."""
        rest, graph = busy(), busy()
        real = graph.issue_reads

        def stale(owner, repo, numbers, branches):
            found = real(owner, repo, numbers, branches)
            for number, events in (found.get("events") or {}).items():
                labelled = [i for i, event in enumerate(events) if event.get("event") in ("labeled", "unlabeled")]
                if labelled:
                    found["events"][number] = events[:labelled[-1]] + events[labelled[-1] + 1:]
            return found

        graph.issue_reads = stale
        self.assertEqual(plan_of(graph, wrap=True), plan_of(rest))

    def test_explains(self):
        on = {"event": "labeled", "label": {"name": "agent-ready"}, "created_at": "2026-12-02T10:00:00Z"}
        off = {"event": "unlabeled", "label": {"name": "agent-ready"}, "created_at": "2026-12-02T11:00:00Z"}
        self.assertTrue(batchreads._explains([on], {"agent-ready"}))
        self.assertTrue(batchreads._explains([on, off], set()))
        self.assertFalse(batchreads._explains([], {"agent-ready"}), "a label with no event")
        self.assertFalse(batchreads._explains([on], set()), "the events say on, the item has it off")
        self.assertFalse(batchreads._explains([on, off], {"agent-ready"}), "the events say off, the item has it on")

    def test_a_failed_query_reads_everything_as_before(self):
        rest, graph = busy(), busy()
        graph.fail["issue_reads"] = GitHubError(502, "POST", "graphql", "bad gateway")
        before = plan_of(rest)
        self.assertEqual(plan_of(graph, wrap=True), before)

    def test_a_read_that_fails_fails_the_same_way(self):
        rest, graph = busy(), busy()
        for gh in (rest, graph):
            gh.fail["issue_events"] = GitHubError(500, "GET", "events", "boom")
        self.assertEqual(plan_of(graph, wrap=True), plan_of(rest))

    @unittest.skipIf(os.environ.get("AGENTS_BATCHED_READS") == "1", "already the batched run")
    def test_every_planner_test_passes_through_the_batched_reads(self):
        """Every test module that builds a plan, again, with every plan's
        reads batched (fake_github.py AGENTS_BATCHED_READS=1): the whole
        module, or the tests its BATCHED_READS_ONLY names (every one of its
        tests that builds a plan, or that test fails in the plain run)."""
        modules = sorted(path.stem for path in TESTS.glob("test_*.py") if "build_plan" in path.read_text(encoding="utf-8")
                         and path.stem != "test_batched_reads")
        self.assertGreater(len(modules), 30)
        names = sum((rerun_names(module) for module in modules), [])
        # In as many processes at once as the suite has workers (tests/run_suite.py sizes them
        # from the runner's CPUs and memory), every module in one of them: one process took 95 s
        # of CI's suite (2026-12-10), a quarter of it, and the suite's workers waited on it.
        count = run_suite.workers_wanted()
        parts = [part for part in (names[i::count] for i in range(count)) if part]
        logs = [tempfile.TemporaryFile("w+") for _ in parts]   # never a pipe: a full one would stall its run
        for log in logs:
            self.addCleanup(log.close)
        runs = [subprocess.Popen([sys.executable, "-m", "unittest", *part], cwd=TESTS, stdout=subprocess.DEVNULL, stderr=log,
                                 text=True, env={**os.environ, "AGENTS_BATCHED_READS": "1"}) for part, log in zip(parts, logs)]
        try:
            for run in runs:
                run.wait(timeout=900)
        finally:
            for run in runs:
                if run.poll() is None:
                    run.kill()
        for part, run, log in zip(parts, runs, logs):
            log.seek(0)
            err = log.read()
            tail = err.strip().splitlines()[-1:] if err else []
            self.assertEqual(run.returncode, 0, f"{' '.join(part)}:\n" + "\n".join(err.splitlines()[-40:]))
            self.assertRegex(tail[0] if tail else "", r"^OK( \(skipped=\d+\))?$", " ".join(part))
        self.assertEqual(sorted(sum(parts, [])), sorted(names))

    @unittest.skipIf(os.environ.get("AGENTS_BATCHED_READS") == "1", "already the batched run")
    def test_a_plan_its_module_leaves_out_of_the_batched_run_fails(self):
        """A module's BATCHED_READS_ONLY never hides a test that builds a
        plan: the plain run fails it, by name."""
        module = type(sys)("test_left_out_example")
        module.BATCHED_READS_ONLY = ("Listed", "Mixed.test_named")
        self.addCleanup(sys.modules.pop, module.__name__, None)
        sys.modules[module.__name__] = module

        def plans(self):
            planner.build_plan(fx.cfg(), busy(), NOW, 2, ())

        def plain(self):
            pass

        made = {}
        for name, methods in (("Listed", {"test_plans": plans}), ("Mixed", {"test_named": plans, "test_other": plans, "test_plain": plain})):
            made[name] = type(name, (unittest.TestCase,), {"__module__": module.__name__, **methods})
        result = unittest.TestResult()
        unittest.TestSuite([made["Listed"]("test_plans"), made["Mixed"]("test_named"), made["Mixed"]("test_other"),
                            made["Mixed"]("test_plain")])(result)
        self.assertEqual(result.testsRun, 4)
        self.assertEqual([test.id() for test, _ in result.errors + result.failures], ["test_left_out_example.Mixed.test_other"])
        self.assertIn("BATCHED_READS_ONLY does not name it", (result.errors + result.failures)[0][1])
        self.assertEqual(rerun_names("test_left_out_example"), ["test_left_out_example.Listed", "test_left_out_example.Mixed.test_named"])
        self.assertEqual(rerun_names("test_batched_reads"), ["test_batched_reads"])


class Parser(unittest.TestCase):
    """agentlib/github.py `parse_issue_reads` on GitHub's answers."""

    def answer(self, repository, errors=None):
        return {"data": {"repository": repository}, **({"errors": errors} if errors else {})}

    def test_events_as_rest_gives_them(self):
        timeline = {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"__typename": "LabeledEvent", "createdAt": "2026-11-27T10:00:00Z", "actor": {"__typename": "Bot", "login": "acme-agent"},
             "label": {"name": "agent-ready"}},
            {"__typename": "UnlabeledEvent", "createdAt": "2026-11-27T11:00:00Z", "actor": {"__typename": "User", "login": "bob"}, "label": {"name": "agent-stuck"}},
            {"__typename": "RenamedTitleEvent", "createdAt": "2026-11-27T12:00:00Z", "actor": {"__typename": "User", "login": "alice"},
             "previousTitle": "a", "currentTitle": "b"}]}
        found = github.parse_issue_reads(self.answer({"e7": {"timelineItems": timeline}}), "acme", [7], [])
        self.assertEqual(found["events"][7], [
            {"event": "labeled", "actor": {"login": BOT}, "created_at": "2026-11-27T10:00:00Z", "label": {"name": "agent-ready"}},
            {"event": "unlabeled", "actor": {"login": "bob"}, "created_at": "2026-11-27T11:00:00Z", "label": {"name": "agent-stuck"}},
            {"event": "renamed", "actor": {"login": "alice"}, "created_at": "2026-11-27T12:00:00Z", "rename": {"from": "a", "to": "b"}}])

    def test_an_event_without_its_actor_is_left_to_rest(self):
        """2 Dec 2026: control#989 and #996-#998, filed and labelled by the app,
        waited as "applied by an unknown account" tick after tick: the
        batched answer had their label events without the actor. Who
        labelled is what the start check reads, so such an item is read from
        REST, which names it; the others still come from the batch."""
        bare = {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"__typename": "LabeledEvent", "createdAt": "2026-12-03T00:15:03Z", "actor": None, "label": {"name": "agent-ready"}}]}
        named = {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"__typename": "LabeledEvent", "createdAt": "2026-12-03T00:15:03Z", "actor": {"__typename": "Bot", "login": "acme-agent"},
             "label": {"name": "agent-ready"}}]}
        found = github.parse_issue_reads(self.answer({"e1": {"timelineItems": bare}, "e2": {"timelineItems": named}}), "acme", [1, 2], [])
        self.assertEqual(sorted(found["events"]), [2], "the one without its actor goes to REST")

    def test_what_is_not_whole_is_left_to_rest(self):
        more = {"pageInfo": {"hasNextPage": True}, "nodes": []}
        whole = {"pageInfo": {"hasNextPage": False}, "nodes": []}
        other = {"pageInfo": {"hasNextPage": False}, "nodes": [{"__typename": "ClosedEvent"}]}
        found = github.parse_issue_reads(self.answer({"e1": {"timelineItems": more}, "e2": {"timelineItems": whole}, "e3": None,
                                                      "e4": {"timelineItems": other}, "e5": {"timelineItems": whole}, "b0": more},
                                                     errors=[{"path": ["repository", "e5", "timelineItems"]}]), "acme", [1, 2, 3, 4, 5, 6], ["x"])
        self.assertEqual(found, {"events": {2: []}, "pulls": {}})
        # An error without a place: nothing.
        self.assertEqual(github.parse_issue_reads(self.answer({"e2": {"timelineItems": whole}}, errors=[{"message": "x"}]), "acme", [2], []),
                         {"events": {}, "pulls": {}})
        self.assertEqual(github.parse_issue_reads(None, "acme", [2], []), {"events": {}, "pulls": {}})

    def test_branch_pull_requests_only_from_the_owners_branch(self):
        node = {"number": 5, "state": "MERGED", "createdAt": "c", "closedAt": "d", "mergedAt": "d", "headRefName": "agent/issue-1",
                "headRefOid": SHA, "headRepositoryOwner": {"login": "ACME"}, "headRepository": {"nameWithOwner": "acme/app"},
                "author": {"__typename": "Bot", "login": "acme-agent"}, "labels": {"nodes": [{"name": "forge-shipped"}]}}
        fork = dict(node, number=6, headRepositoryOwner={"login": "mallory"}, headRepository={"nameWithOwner": "mallory/app"})
        gone = dict(node, number=7, state="CLOSED", mergedAt=None, headRepositoryOwner=None, headRepository=None)
        found = github.parse_issue_reads(self.answer({"b0": {"pageInfo": {"hasNextPage": False}, "nodes": [node, fork, gone]}}), "acme", [],
                                         ["agent/issue-1"])
        self.assertEqual(found["pulls"]["agent/issue-1"], [{
            "number": 5, "state": "closed", "created_at": "c", "closed_at": "d", "merged_at": "d", "user": {"login": BOT},
            # Its labels, as REST lists them: the lab merge queue's `forge-shipped` (agentlib/mergequeue.py `lab_shipped`).
            "labels": [{"name": "forge-shipped"}],
            "head": {"ref": "agent/issue-1", "sha": SHA, "repo": {"full_name": "acme/app"}}}])

    def test_the_query_asks_for_each_and_batches(self):
        client = github.GitHub("no-token")
        asked = []

        def request(method, path, params=None, body=None):
            asked.append(body)
            return {"data": {"repository": {}}}
        client.request = request
        client.issue_reads("acme", "app", list(range(1, 61)), [f"agent/issue-{n}" for n in range(1, 31)])
        self.assertEqual(len(asked), 3)                     # 90 reads, 40 to a query
        self.assertIn("e1:issueOrPullRequest(number:1)", asked[0]["query"])
        self.assertEqual(asked[2]["variables"]["b0"], "agent/issue-21")
        client.request = lambda *a, **k: (_ for _ in ()).throw(GitHubError(502, "POST", "graphql", "x"))
        self.assertEqual(client.issue_reads("acme", "app", [1], []), {"events": {}, "pulls": {}})

    def capped(self, events: dict, most: int = 310):
        """A client whose GitHub gives at most `most` events a query, as measured: the rest is cut and nothing says so."""
        client, asked = github.GitHub("no-token"), []

        def request(method, path, params=None, body=None):
            numbers, left, found = [int(n) for n in re.findall(r"\be(\d+):issueOrPullRequest", body["query"])], most, {}
            for n in numbers:
                given = events[n][:left]
                left -= len(given)
                found[f"e{n}"] = {"timelineItems": fx.graphql_timeline(given)}
            asked.append(numbers)
            return {"data": {"repository": {**found, **{f"b{i}": {"pageInfo": {"hasNextPage": False}, "nodes": []}
                                                        for i in range(body["query"].count(":pullRequests("))}}}}
        client.request = request
        return client, asked

    def labels(self, count: int) -> list:
        return [{**fx.labeled("agent-ready", OWNER, at=fx.ago(minutes=count - i)), "event": ("labeled", "unlabeled")[i % 2]} for i in range(count)]

    def test_a_query_github_cut_short_is_asked_again_in_halves(self):
        """2026-12-23: GitHub gave 310 events a query and cut the rest without a word; 78 of 207 tickets were short or empty."""
        events = {n: self.labels(15) for n in range(1, 41)}                  # 600 in one query
        client, asked = self.capped(events)
        found = client.issue_reads("acme", "app", list(events), [])
        self.assertEqual({n: len(e) for n, e in found["events"].items()}, {n: 15 for n in events})
        self.assertEqual([len(numbers) for numbers in asked], [40, 20, 20, 10, 10, 10, 10])
        # The branches were answered whole the first time, and aren't asked again.
        client, asked = self.capped({n: self.labels(20) for n in range(1, 21)})
        found = client.issue_reads("acme", "app", list(range(1, 21)), ["agent/issue-1"])
        self.assertEqual((len(found["events"]), found["pulls"]), (20, {"agent/issue-1": []}))

    def test_a_cut_that_still_adds_up_is_never_taken_for_whole(self):
        """The last ticket's label goes off and on again after the cut: what is left still explains its labels."""
        events = {n: self.labels(30) for n in range(1, 11)}
        events[11] = self.labels(21)
        client, _asked = self.capped(events, most=311)
        with mock.patch.object(github, "EVENTS_MOST", 10 ** 9):
            cut = client.issue_reads("acme", "app", list(events), [])["events"][11]
        self.assertEqual((len(cut), batchreads._explains(cut, {"agent-ready"})), (11, True))
        self.assertEqual(len(client.issue_reads("acme", "app", list(events), [])["events"][11]), 21)

    def test_one_ticket_alone_is_never_asked_twice(self):
        client, asked = self.capped({1: self.labels(100)})
        with mock.patch.object(github, "EVENTS_MOST", 50):
            self.assertEqual(len(client.issue_reads("acme", "app", [1], [])["events"][1]), 100)
        self.assertEqual(asked, [[1]])


class WhoWrote(unittest.TestCase):
    """Who wrote and edited the tickets, in batches (agentlib/batchreads.py `_ask_who`, agentlib/github.py `who_wrote_many`)."""

    def setUp(self):
        self.gh = gh = FakeGitHub()
        gh.add_repo("app")
        for number in (1, 2, 3):
            gh.add_issue("app", number)
            item = self.item(number)
            item.update(body=f"text {number}", updated_at="2026-11-27T10:00:00Z")
            gh.opt_comments[("app", number)] = [{"id": 10 + number, "author": OWNER, "created_at": "2026-11-27T10:00:00Z", "body": "a word", "editors": []}]
        self.alone = []
        for name in ("issue_trust", "issue_edits"):
            real = getattr(gh, name)
            setattr(gh, name, lambda *a, _n=name, _r=real: (self.alone.append((_n, a[2])), _r(*a))[1])
        self.client = batched(gh)
        self.client.open_items(fx.ORG, "app")

    def item(self, number):
        return next(i for i in self.gh.items["app"] if i["number"] == number)

    def edit(self, number, who="mallory", text="changed", at="2026-11-27T12:00:00Z"):
        items = self.gh.items["app"]            # another answer than the one the code holds
        items[items.index(self.item(number))] = {**self.item(number), "body": text, "updated_at": at}
        self.gh.edits.setdefault(("app", number), []).insert(0, {"at": at, "editor": who, "deleted_at": None})

    def trust(self, number):
        return self.client.issue_trust(fx.ORG, "app", number)

    def test_a_ticket_edited_since_the_batch_is_asked_again_by_a_fresh_read_too(self):
        """`fresh_issue`, for a check that acts on the text: who edited it must be of that same text."""
        self.assertFalse(hasattr(self.client, "fresh_issue"), "the client behind has no memory, so no such word")
        real = self.gh.issue

        def fresh(owner, repo, number):
            self.assertEqual((owner, repo), (fx.ORG, "app"))
            return real(owner, repo, number)
        self.gh.fresh_issue = fresh
        before = self.trust(2)
        del self.alone[:]
        self.client.fresh_issue(fx.ORG, "app", 1)
        self.trust(1)
        self.assertEqual(self.alone, [], "the same text: the batch's word stands")
        self.edit(2)
        self.assertEqual(self.client.fresh_issue(fx.ORG, "app", 2)["body"], "changed")
        self.assertNotEqual(self.trust(2), before)
        self.assertIn(("issue_trust", 2), self.alone)
        self.gh.fresh_issue = mock.Mock(side_effect=GitHubError(502, "GET", "x", "no answer"))
        with self.assertRaises(GitHubError):
            self.client.fresh_issue(fx.ORG, "app", 3)
        self.trust(3)
        self.assertIn(("issue_trust", 3), self.alone, "a read that failed leaves nothing to stand on")

    def test_a_ticket_renamed_since_the_list_is_not_held_to_the_batchs_events(self):
        """The scope's check reads the text afresh and then asks what happened to the ticket: both of the same moment."""
        for name, wrap in (("the batch", lambda client: client), ("the round's memory in front of it", readonce.Remembered)):
            with self.subTest(name):
                self.setUp()
                asked, real = [], self.gh.issue_events
                self.gh.issue_events = lambda owner, repo, number, asked=asked, real=real: (asked.append(number), real(owner, repo, number))[1]
                self.gh.fresh_issue = self.gh.issue
                front = wrap(self.client)
                was = {n: front.issue_events(fx.ORG, "app", n) for n in (1, 2)}
                self.assertEqual(asked, [], "from the batch")
                self.edit(2, text=self.item(2)["body"])
                self.gh.events[("app", 2)].append({"event": "renamed", "actor": {"login": "mallory"}, "created_at": "2026-11-27T12:00:00Z"})
                front.fresh_issue(fx.ORG, "app", 1)
                self.assertEqual((front.issue_events(fx.ORG, "app", 1), asked), (was[1], []), "one that did not change: the batch's word stands")
                front.fresh_issue(fx.ORG, "app", 2)
                self.assertEqual((front.issue_events(fx.ORG, "app", 2)[-1]["event"], asked), ("renamed", [2]))

    def test_the_batchs_events_stand_only_where_nothing_can_have_changed_since(self):
        """A ticket's time is of a whole second. A rename and one back in the second of the list leave the same ticket with two events more, so
        the same words prove nothing until the last change lies well before the list was asked for."""
        def at(seconds):
            return (NOW - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for changed, now, stands in ((at(0), {}, False), (at(-1), {}, False), (at(299), {}, False), (at(300), {}, True), (at(86400), {}, True), ("no time", {}, False), (None, {}, False),
                                     (at(86400), {"title": "Another"}, False), (at(86400), {"body": "Another"}, False), (at(86400), {"labels": [{"name": "nice"}]}, False),
                                     (at(86400), {"updated_at": at(0)}, False), (at(86400), {"updated_at": None}, False)):
            with self.subTest(changed=changed, now=now):
                self.setUp()
                self.client._now = lambda: NOW
                self.client._open.clear()           # as before a round's first list
                asked, real = [], self.gh.issue_events
                self.gh.issue_events = lambda owner, repo, number, asked=asked, real=real: (asked.append(number), real(owner, repo, number))[1]
                self.item(2)["updated_at"] = changed
                listed = next(item for item in self.client.open_items(fx.ORG, "app") if item["number"] == 2)
                self.gh.fresh_issue = lambda owner, repo, number, listed=listed, now=now: {**listed, **now}
                self.client.issue_events(fx.ORG, "app", 2)
                self.assertEqual(asked, [], "from the batch")
                self.client._who[("app", 2)] = {"title": listed["title"], "body": listed.get("body") or "", "updated_at": changed, "issue_trust": {"comments": []}, "issue_edits": []}
                self.gh.events[("app", 2)] += [{"event": "renamed", "actor": {"login": "mallory"}, "created_at": at(0)}] * 2
                self.client.fresh_issue(fx.ORG, "app", 2)
                found = self.client.issue_events(fx.ORG, "app", 2)
                self.assertEqual((asked, [event["event"] for event in found].count("renamed")), ([], 0) if stands else ([2], 2))
                self.assertIs(("app", 2) in self.client._who, stands, "who wrote and edited it too")

    def test_a_newer_list_does_not_vouch_for_what_came_with_the_older_one(self):
        """A round lists the control repository more than once. Changed after the first list, and quiet again for long when the second is asked for:
        by the second alone nothing has changed."""
        for renamed, gone, first in ((None, False, True), (60, False, True), (0, False, True), (60, True, True), (0, False, False), (None, False, False)):
            with self.subTest(renamed=renamed, gone=gone, asked_before_the_second=first):
                self.setUp()
                asked, real, clock = [], self.gh.issue_events, [NOW]
                self.client._now = lambda clock=clock: clock[0]
                self.client._open.clear()           # as before a round's first list
                self.gh.issue_events = lambda owner, repo, number, asked=asked, real=real: (asked.append(number), real(owner, repo, number))[1]
                self.gh.fresh_issue = self.gh.issue
                for number in (1, 2):
                    self.item(number)["updated_at"] = "2026-11-01T00:00:00Z" if renamed != 0 or number == 1 else NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
                self.client.open_items(fx.ORG, "app")
                before = {number: self.gh.issue_events(fx.ORG, "app", number) for number in (1, 2)}
                asked.clear()
                if first:
                    self.assertEqual({number: self.client.issue_events(fx.ORG, "app", number) for number in (1, 2)}, before)
                    self.assertEqual(asked, [], "from the batch")
                else:                       # the forge's client gives a batch what its first list read (forgetickets.py `_known`)
                    self.gh.issue_reads = lambda *args, kept=self.gh.issue_reads(fx.ORG, "app", [1, 2], []): kept
                if renamed is not None:
                    self.gh.events[("app", 2)] += [{"event": "renamed", "actor": {"login": "mallory"}, "created_at": "2026-11-27T12:00:00Z"}] * 2
                if renamed:
                    items = self.gh.items["app"]
                    items[items.index(self.item(2))] = {**self.item(2), "updated_at": (NOW + timedelta(seconds=renamed)).strftime("%Y-%m-%dT%H:%M:%SZ")}
                clock[0] = NOW + timedelta(minutes=20)
                there = self.gh.items["app"]
                self.gh.items["app"] = [item for item in there if not gone or item["number"] != 2]
                self.client.open_items(fx.ORG, "app")
                self.gh.items["app"] = there
                for number in (1, 2):
                    self.client.fresh_issue(fx.ORG, "app", number)
                self.assertEqual(self.client.issue_events(fx.ORG, "app", 1), before[1])
                found = self.client.issue_events(fx.ORG, "app", 2)
                self.assertEqual((asked, len(found) - len(before[2])), ([], 0) if renamed is None else ([2], 2))

    def test_the_rounds_memory_has_the_fresh_text_from_then_on(self):
        self.gh.fresh_issue = self.gh.issue
        front = readonce.Remembered(self.client)
        self.assertEqual(front.issue(fx.ORG, "app", 2)["body"], "text 2")
        self.edit(2)
        self.assertEqual(front.issue(fx.ORG, "app", 2)["body"], "text 2", "one round, one answer")
        self.assertEqual(front.fresh_issue(fx.ORG, "app", 2)["body"], "changed")
        replayed = front.replayed
        self.assertEqual((front.issue(fx.ORG, "app", 2)["body"], front.replayed), ("changed", replayed + 1), "and is not asked for it once more")
        self.gh.fresh_issue = mock.Mock(side_effect=GitHubError(502, "GET", "x", "no answer"))
        self.edit(2, text="changed again", at="2026-11-27T13:00:00Z")
        with self.assertRaises(GitHubError):
            front.fresh_issue(fx.ORG, "app", 2)
        self.assertEqual(front.issue(fx.ORG, "app", 2)["body"], "changed again", "nothing of before is left to stand on")

    def test_the_same_answers_as_alone_from_one_batch(self):
        self.edit(2, at="2026-11-27T09:00:00Z")
        self.client.open_items(fx.ORG, "app")
        got = [(self.trust(n), self.client.issue_edits(fx.ORG, "app", n)) for n in (1, 2, 3)]
        self.assertEqual((self.alone, len(self.gh.who_batches)), ([], 1))
        self.assertEqual(got, [(self.gh.issue_trust(fx.ORG, "app", n), self.gh.issue_edits(fx.ORG, "app", n)) for n in (1, 2, 3)])
        self.assertEqual(got[1][0]["editors"], ["mallory"])

    def test_a_ticket_is_the_same_however_a_call_names_it(self):
        """By place or by name, in part or whole: what one said of it goes with the other's fresh read, also when that fails, and nobody else's does."""
        calls = (((fx.ORG, "app", 2), {}), ((fx.ORG, "app"), {"number": 2}), ((), {"owner": fx.ORG, "repo": "app", "number": 2}))
        reads = ("issue", "issue_events", "issue_trust", "issue_edits")
        for named, more in calls:
            for args, kwargs in calls:
                with self.subTest(named=more, fresh=kwargs):
                    turn, behind = iter(range(1, 100)), mock.create_autospec(github.GitHub, instance=True)
                    behind.fresh_issue = mock.create_autospec(incremental.Incremental, instance=True).fresh_issue      # by the signature of each
                    for read in (*reads, "fresh_issue"):
                        getattr(behind, read).side_effect = lambda *a, **k: {"at": next(turn)}
                    front = readonce.Remembered(behind)
                    ask = lambda *a, **k: [getattr(front, read)(*a, **k) for read in reads]  # noqa: E731
                    before, another = ask(*named, **more), ask(fx.ORG, "app", 3)
                    self.assertEqual(ask(*named, **more), before)
                    behind.fresh_issue.side_effect = GitHubError(502, "GET", "x", "no answer")
                    self.assertRaises(GitHubError, front.fresh_issue, *args, **kwargs)
                    after = ask(*named, **more)
                    self.assertEqual([a["at"] > max(b["at"] for b in before + another) for a in after], [True] * 4)
                    behind.fresh_issue.side_effect = lambda *a, **k: {"at": next(turn)}
                    fresh = front.fresh_issue(*args, **kwargs)
                    self.assertEqual(front.issue(*args, **kwargs), fresh)
                    self.assertEqual(ask(fx.ORG, "app", 3), another)

    def test_a_ticket_edited_between_the_batch_and_the_decision_is_asked_afresh(self):
        self.assertEqual(self.trust(1)["editors"], [])          # the batch, of all three
        self.edit(2)
        # The code decides on the text as it is now: whoever edited it since the batch is seen.
        self.assertEqual(self.client.issue(fx.ORG, "app", 2)["body"], "changed")
        self.assertEqual(self.trust(2)["editors"], ["mallory"])
        self.assertEqual([e["editor"] for e in self.client.issue_edits(fx.ORG, "app", 2)], ["mallory"])
        self.assertEqual(self.alone, [("issue_trust", 2), ("issue_edits", 2)])
        self.trust(3)
        self.assertEqual(len(self.alone), 2, "the others stand")

    def test_a_ticket_read_again_unchanged_keeps_the_batchs_answer(self):
        """2026-12-23: 65 of a round's 112 tickets were read again as a whole issue, and each was then asked alone."""
        for again in (lambda: self.client.issue(fx.ORG, "app", 2), lambda: self.client.open_items(fx.ORG, "app"), lambda: self.client.issues(fx.ORG, "app", labels="agent-ready")):
            self.setUp()
            self.trust(1)
            again()
            self.assertEqual((self.trust(2)["author"], self.alone), (OWNER, []))

    def test_any_difference_in_the_ticket_read_again_drops_it(self):
        for change in ({"title": "another"}, {"body": "another"}, {"body": None}, {"updated_at": "2026-11-27T10:00:01Z"}, {"updated_at": None}):
            self.setUp()
            self.trust(1)
            items = self.gh.items["app"]
            items[items.index(self.item(2))] = {**self.item(2), **change}
            self.client.issue(fx.ORG, "app", 2)
            self.trust(2)
            self.assertEqual(self.alone, [("issue_trust", 2)], change)

    def test_a_ticket_that_could_not_be_read_again_drops_it(self):
        self.trust(1)
        with mock.patch.object(self.gh, "issue", side_effect=GitHubError(502, "GET", "issue", "x")), self.assertRaises(GitHubError):
            self.client.issue(fx.ORG, "app", 2)
        self.trust(2)
        self.assertEqual(self.alone, [("issue_trust", 2)])

    def test_the_list_read_again_and_a_label_list_drop_it_too(self):
        for again in (lambda: self.client.open_items(fx.ORG, "app"), lambda: self.client.issues(fx.ORG, "app", labels="agent-ready")):
            self.setUp()
            self.trust(1)
            self.edit(2)
            again()
            self.assertEqual(self.trust(2)["editors"], ["mallory"])

    def test_a_ticket_edited_between_the_list_and_the_batch_is_asked_alone(self):
        self.edit(2)                    # after setUp's list, before the first question
        self.trust(1)
        self.assertEqual(self.trust(2)["editors"], ["mallory"])
        self.assertEqual(self.alone, [("issue_trust", 2)], "the batch speaks of another text than the listed one")

    def test_a_text_that_was_not_read_again_is_still_the_one_the_batch_vouches_for(self):
        listed = self.item(2)["body"]
        self.trust(1)
        self.edit(2)
        self.assertEqual((listed, self.trust(2)["editors"], self.alone), ("text 2", [], []))

    def test_what_the_batch_leaves_out_is_asked_alone_and_never_taken_as_unedited(self):
        self.edit(2, at="2026-11-27T09:00:00Z")
        self.client.open_items(fx.ORG, "app")
        real = self.gh.who_wrote_many
        self.gh.who_wrote_many = lambda *a: {n: said for n, said in real(*a).items() if n != 2}
        self.trust(1)
        self.assertEqual(self.trust(2)["editors"], ["mallory"])
        self.assertEqual(self.alone, [("issue_trust", 2)])
        # And when it can't be read alone either, that is an error, as before.
        self.gh.fail["issue_edits"] = GitHubError(502, "POST", "graphql", "x")
        with self.assertRaises(GitHubError):
            self.client.issue_edits(fx.ORG, "app", 2)

    def test_a_batch_that_fails_leaves_everything_to_be_asked_alone(self):
        self.gh.fail["who_wrote_many"] = GitHubError(502, "POST", "graphql", "x")
        for n in (1, 2, 3):
            self.trust(n)
        self.assertEqual(self.alone, [("issue_trust", n) for n in (1, 2, 3)])

    def test_other_comments_than_the_batchs_are_asked_afresh(self):
        self.trust(1)
        for number, comments, dropped in ((1, [{"id": 11, "body": "a word"}], False), (2, [{"id": 12, "body": "another"}], True), (3, [], True)):
            self.gh.comment_map[("app", number)] = comments
            self.client.comments(fx.ORG, "app", number)
            self.alone.clear()
            self.trust(number)
            self.assertEqual(bool(self.alone), dropped, number)

    def test_only_what_the_round_before_asked(self):
        self.client.memory.old = {("app", 1): {"reads": {"issue_trust": ""}}, ("app", 2): {"reads": {"issue_edits": ""}}, ("app", 3): {"reads": {"comments": ""}}}
        for n in (1, 2, 3):
            self.trust(n)
        self.assertEqual(self.gh.who_batches, [("app", {1: True, 2: False})])
        self.assertEqual(self.alone, [("issue_trust", 2), ("issue_trust", 3)], "a batch without comments says nothing of the comments")

    def test_a_text_read_afresh_is_not_answered_from_the_rounds_own_memory(self):
        reads = readonce.Remembered(self.client)
        self.assertEqual(reads.issue_trust(fx.ORG, "app", 2)["editors"], [])
        self.edit(2)
        reads.issue(fx.ORG, "app", 2)
        self.assertEqual(reads.issue_trust(fx.ORG, "app", 2)["editors"], ["mallory"])

    def answer(self, **changes):
        issue = {"number": 7, "title": "t", "body": "b", "updatedAt": "2026-11-27T10:00:00Z", "lastEditedAt": "2026-11-27T09:00:00Z", "author": {"login": "nico"},
                 "userContentEdits": {"totalCount": 1, "nodes": [{"editedAt": "2026-11-27T09:00:00Z", "deletedAt": None, "editor": {"login": "eve"}}]},
                 "comments": {"pageInfo": {"hasNextPage": False}, "nodes": [{"databaseId": 1, "author": None, "createdAt": "c", "body": "x",
                                                                              "userContentEdits": {"totalCount": 0, "nodes": []}}]}}
        return {"data": {"repository": {"i7": {**issue, **changes}}}}

    def test_the_parser_takes_only_a_whole_answer_that_agrees_with_itself(self):
        found = github.parse_who_wrote(self.answer(), [7])[7]
        self.assertEqual(found["issue_trust"], {"author": "nico", "editors": ["eve"], "comments": [{"id": 1, "author": "", "created_at": "c", "body": "x", "editors": []}]})
        self.assertEqual(found["issue_edits"], [{"at": "2026-11-27T09:00:00Z", "deleted_at": None, "editor": "eve"}])
        none = {"totalCount": 0, "nodes": []}
        long = {"pageInfo": {"hasNextPage": False}, "nodes": [{"databaseId": 1, "author": None, "createdAt": "c", "body": "x", "userContentEdits": {"totalCount": 101, "nodes": []}}]}
        for name, answer in {
                "edited, and no edit is named": self.answer(userContentEdits=none),
                "more edits than read": self.answer(userContentEdits={"totalCount": 101, "nodes": self.answer()["data"]["repository"]["i7"]["userContentEdits"]["nodes"]}),
                "more comments than read": self.answer(comments={"pageInfo": {"hasNextPage": True}, "nodes": []}),
                "a comment with more edits than read": self.answer(comments=long),
                "no history": self.answer(userContentEdits=None),
                "another ticket": self.answer(number=8),
                "an error for it": {**self.answer(), "errors": [{"path": ["repository", "i7"]}]},
                "an error of the whole": {**self.answer(), "errors": [{"message": "x"}]},
                "no ticket": {"data": {"repository": {"i7": None}}},
                "nothing": None}.items():
            with self.subTest(name):
                self.assertEqual(github.parse_who_wrote(answer, [7]), {})

    def test_the_queries(self):
        client = github.GitHub("no-token")
        asked, lock = [], threading.Lock()

        def request(method, path, params=None, body=None):
            with lock:
                asked.append(body["query"])
            if "i11:" in body["query"]:
                raise GitHubError(502, "POST", "graphql", "x")
            return {"data": {"repository": {f"i{n}": {**self.answer()["data"]["repository"]["i7"], "number": int(n)} for n in re.findall(r"i([0-9]+):issue", body["query"])}}}
        client.request = request
        found = client.who_wrote_many("acme", "app", {**{n: True for n in range(1, 26)}, **{n: False for n in range(30, 80)}})
        self.assertEqual(len(asked), 3 + 2)
        self.assertEqual(sorted(found), [*range(1, 11), *range(21, 26), *range(30, 80)], "those of the refused query are left out")
        self.assertEqual(sum("comments(" in query for query in asked), 3)


class Wrapper(unittest.TestCase):
    def test_the_labels_are_the_planners(self):
        self.assertEqual((batchreads.PROOF_LABEL, batchreads.CREATE_LABEL), (planner.PROOF_LABEL, planner.CREATE_LABEL))

    def test_only_listed_repositories_and_the_whole_state(self):
        gh = busy()
        client = batched(gh)
        left = rest_reads(gh)
        client.issue_events(fx.ORG, "app", 1)               # app not listed yet: REST
        client.open_items(fx.ORG, "app")
        client.issue_events(fx.ORG, "app", 1)
        client.issue_events(fx.ORG, "app", 1)               # again: the same answer, no read
        client.pulls_for_branch(fx.ORG, "app", "agent/issue-1", state="open")   # another state: REST
        client.issue_events(fx.ORG, "app", 99)              # not in the batch: REST
        self.assertEqual(left, [("issue_events", ("app", 1)), ("pulls_for_branch", ("app", "agent/issue-1")), ("issue_events", ("app", 99))])
        self.assertEqual(client.answered, 2)
        # A copy each time.
        client.issue_events(fx.ORG, "app", 1).clear()
        self.assertTrue(client.issue_events(fx.ORG, "app", 1))
        self.assertIs(client.log, gh.log)

    def test_a_working_issues_branch_is_in_the_batch(self):
        """The reviewer's scope (planner `verdict_scope`) reads the branch
        pull requests of issues in work: 48 REST calls a Plan on 2026-12-13."""
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 21, labels=("agent-working",))
        gh.add_issue("app", 22)
        gh.add_issue("app", 23, labels=("proof:any",))
        self.assertEqual(batched(gh).wanted("app"), ([], []))
        client = batched(gh)
        client.open_items(fx.ORG, "app")
        numbers, branches = client.wanted("app")
        self.assertEqual(branches, ["agent/issue-21", "agent/issue-22"])
        self.assertEqual(numbers, [21, 22, 23])


def by_home(forge, gh) -> batchreads.OnForge:
    """The batch in front of the real client by home: `app` and the control repository on the forge, `web` at GitHub."""
    entry = '  {}:\n    status: paused\n    about: "An app for testing."\n    visibility: private\n    home: {}\n'
    where = projects.parse("projects:\n" + "".join(entry.format(name, home) for name, home in (("app", "forge"), (fx.CONTROL, "forge"), ("web", "github"))))
    inner = homes.ByHome(gh, forge, where, fx.ORG, records=(fx.CONTROL, lambda _labels: False))
    return batchreads.OnForge(inner, fx.ORG, {"ready": "agent-ready", "working": "agent-working"})


class Hub:
    """GitHub with the comments of these tickets and nothing else: any other is a 404 alone, and left out of many (github.py `comments_many`)."""

    def __init__(self, said: dict):
        self.said, self.many, self.away = said, [], False

    def is_record(self, number):
        return (fx.ORG, fx.CONTROL, number) in self.said

    def comments(self, owner, repo, number, since=None):
        if (owner, repo, number) not in self.said:
            raise GitHubError(404, "GET", f"{owner}/{repo}#{number}", "Not Found")
        return [dict(comment) for comment in self.said[(owner, repo, number)]]

    def comments_many(self, owner, wanted):
        self.many.append(list(wanted))
        if self.away:
            raise GitHubError(502, "POST", "graphql", "no answer")
        return {key: self.comments(owner, *key) for key in wanted if (owner, *key) in self.said}


class OnForge(unittest.TestCase):
    """The comments of tickets on the lab forge, for the reads that name many: the forge's real client on what a real Forgejo
    answered (tests/forge_tickets_proof.py keeps it; an ask it doesn't have fails the test)."""
    THERE, WEB, RECORD = [{"id": 2, "body": "GitHub's"}], (fx.ORG, "web", 3), (fx.ORG, fx.CONTROL, 7)

    def setUp(self):
        with open(FIXTURE, encoding="utf-8") as handle:
            self.kept = json.load(handle)
        self.story, self.long, self.none = self.kept["numbers"]["story"], self.kept["numbers"]["long"], 9999      # the recording's 404
        self.paths, self.beside, self.most, self.lock = [], 0, 0, threading.Lock()
        self.hub = Hub({self.WEB: self.THERE, self.RECORD: self.THERE, ("other", "app", self.story): self.THERE})
        # The recording's forge numbers from 1.
        self.enterContext(mock.patch.object(pullkeys, "FIRST", 1))
        self.client = by_home(self.forge(self.counted), self.hub)

    def forge(self, ask) -> forgetickets.ForgeTickets:
        return forgetickets.ForgeTickets(ask, fx.ORG, people=PEOPLE, edits=lambda repo, number: self.kept["edits"].get(str(number), []), first=1)

    def counted(self, path, params):
        with self.lock:
            answer = Recorded(self.kept["asks"])(path, params)
            self.paths.append(asked(path, params))
            self.beside += 1
            self.most = max(self.most, self.beside)
        time.sleep(0.02)
        with self.lock:
            self.beside -= 1
        return answer

    def alone(self, number) -> list:
        return self.forge(Recorded(self.kept["asks"])).comments(fx.ORG, "app", number)

    def test_many_are_read_side_by_side_and_each_once_a_round(self):
        wanted = [("app", self.story), ("app", self.none), ("web", 3), ("app", self.long), ("app", self.story), ("web", 4), ("nobody's", self.story)]
        found = self.client.comments_many(fx.ORG, iter(wanted))         # it may be read once only
        self.assertEqual(found, {("app", self.story): self.alone(self.story), ("app", self.long): self.alone(self.long), ("web", 3): self.THERE},
                         "one without an answer, or whose home nobody knows, is left to its caller")
        self.assertEqual((len(found[("app", self.story)]), len(found[("app", self.long)])), (2, 60))
        self.assertEqual(self.hub.many, [[("web", 3), ("web", 4)]])
        self.assertEqual(self.most, forgetickets.AT_ONCE)
        first = len(self.paths)
        found[("app", self.story)].clear()                  # a copy each time
        self.assertEqual(self.client.comments(fx.ORG, "app", self.story), self.alone(self.story))
        self.assertEqual(self.client.comments_many(fx.ORG, [("app", self.long)]), {("app", self.long): self.alone(self.long)})
        self.assertEqual(self.paths[first:], [])

    def test_when_github_refuses_its_part_the_forges_are_held(self):
        self.hub.away = True
        with self.assertRaises(GitHubError):
            self.client.comments_many(fx.ORG, [("web", 3), ("app", self.story), ("app", self.long)])
        first = len(self.paths)
        self.assertEqual(self.client.comments(fx.ORG, "app", self.long), self.alone(self.long))
        self.assertEqual(self.paths[first:], [])

    def test_one_whose_home_nobody_knows_has_no_comments_but_an_error(self):
        self.assertEqual(self.client.comments_many(fx.ORG, [("nobody's", self.story)]), {})
        with self.assertRaisesRegex(ForgeError, "nobody knows where it lives"):
            self.client.comments(fx.ORG, "nobody's", self.story)
        self.assertEqual(self.paths, [])

    def test_another_owners_repository_of_the_same_name_gets_none_of_it(self):
        self.client.comments_many(fx.ORG, [("app", self.story)])
        first = len(self.paths)
        self.assertEqual(self.client.comments("other", "app", self.story), self.THERE)
        self.assertEqual(self.client.comments_many("other", [("app", self.story)]), {("app", self.story): self.THERE})
        self.assertEqual(self.paths[first:], [])

    def test_a_record_of_the_control_repositorys_stays_githubs_and_an_old_number_is_no_tickets(self):
        """By the numbers of a repository that moved: the forge's start at 100001."""
        with mock.patch.object(pullkeys, "FIRST", 100001):
            client = by_home(forgetickets.ForgeTickets(self.counted, fx.ORG, people=PEOPLE), self.hub)
            self.assertEqual(client.comments_many(fx.ORG, [("app", 7), (fx.CONTROL, 7)]), {(fx.CONTROL, 7): self.THERE})
            self.assertEqual(client.comments(fx.ORG, fx.CONTROL, 7), self.THERE)
            with self.assertRaises(ForgeError):
                client.comments(fx.ORG, "app", 7)
        self.assertEqual(self.paths, [])

    def test_a_failure_is_asked_again_and_part_of_a_list_is_never_kept(self):
        for _ in range(2):
            first = len(self.paths)
            with self.assertRaises(ForgeError):
                self.client.comments(fx.ORG, "app", self.none)
            self.assertGreater(len(self.paths), first)
        self.assertEqual(self.client.comments(fx.ORG, "app", self.story, since="2040-01-01T00:00:00Z"), [])
        self.assertEqual(self.client.comments(fx.ORG, "app", self.story), self.alone(self.story))
        self.assertEqual(self.client.comments(fx.ORG, "web", 3), self.THERE)


class BeforeAFirstStart(unittest.TestCase):
    """Who edited a ticket, and was it on record when its label went on: of the listed ones on the lab forge, asked ahead. The
    forge's real client, on documents of the shape it was recorded in (tests/test_forge_tickets.py)."""
    AT, PATH = "2026-12-22T07:00:00Z", "repos/acme/app/issues"
    READY, WORKING, NICE = label(1, "agent-ready"), label(2, "agent-working"), label(3, "nice")

    def setUp(self):
        self.asked, self.texts, test = [], {}, self
        self.server = Asked({"repos/acme/app": (200, HOME)})
        self.rows = []
        for number in range(100130, 100100, -1):
            labels = {100130: [self.READY, self.WORKING], 100129: [self.NICE]}.get(number, [self.READY])
            self.rows.append(ticket(number, title=f"t{number}", labels=labels, user={"login": "owner", "id": 2} if number % 2 else {"login": "author", "id": 3},
                                    pull_request={"merged": False, "merged_at": None, "draft": False, "html_url": ""} if number == 100128 else None))
            self.server.answers[f"{self.PATH}/{number}/timeline"] = (200, [given(n, one) for n, one in enumerate(labels, 1)], len(labels))
            self.server.answers[f"{self.PATH}/{number}/comments"] = (200, [], 0)
            # How it was opened; and, but for one, how it read when `nick` gave the label.
            self.texts[number] = [row(None, "text", editor=(3, "author"))] + ([row("text", "text")] if number != 100120 else [])
            self.serve(number)
        self.server.answers[self.PATH] = (200, self.rows, len(self.rows))

        class Forge(forgetickets.ForgeTickets):
            """The real one, which notes what it was asked."""
            def who_wrote_many(self, owner, repo, tickets):
                test.asked += [("ahead", number) for number in tickets]
                return super().who_wrote_many(owner, repo, tickets)

            def issue_edits(self, owner, repo, number):
                test.asked.append(("alone", number))
                return super().issue_edits(owner, repo, number)

            def issue_trust(self, owner, repo, number):
                test.asked.append(("trust", number))
                return super().issue_trust(owner, repo, number)

            def seen_at(self, owner, repo, number, who, at):
                test.asked.append(("seen", number, who, at))
                return super().seen_at(owner, repo, number, who, at)
        self.hub = mock.Mock(spec=github.GitHub, **{"issue_edits.side_effect": GitHubError(404, "GET", "x", "not there")})
        self.addCleanup(lambda: self.assertEqual({call.args[0] for call in self.hub.method_calls} - {"other"}, set(), "GitHub was asked for one on the forge"))
        self.forge = Forge(self.server, fx.ORG, people=PEOPLE, edits=lambda _repo, number: self.texts[number])
        self.client = by_home(self.forge, self.hub)
        self.client.open_items(fx.ORG, "app")

    def serve(self, number, answer=None, **now):
        """What the forge says of this ticket from now on; the list was read before."""
        self.server.answers[f"{self.PATH}/{number}"] = answer or (200, {**next(one for one in self.rows if one["number"] == number), **now})

    def test_the_next_ones_are_asked_with_the_first(self):
        starts = [one["number"] for one in self.rows if one["number"] <= 100127]
        self.texts[100110] = [row(None, "older"), row("older", "text", editor=(7, "mallory"))]
        said = {number: [edit["editor"] for edit in self.client.issue_edits(fx.ORG, "app", number)] for number in starts}
        self.assertEqual(said, {**{number: [] for number in starts}, 100110: ["mallory@forge"]})
        self.assertEqual(sorted(self.asked), [("ahead", number) for number in sorted(starts)], "each once; none in work, without the label, or a pull request")

    def test_an_answer_about_another_text_or_none_at_all_is_asked_alone(self):
        self.serve(100126, title="another")
        self.serve(100125, body="written since")
        self.texts[100125].append(row("text", "written since", editor=(7, "mallory")))
        self.serve(100124, updated_at="2026-12-22T07:00:01Z")
        self.serve(100123, answer=(502, {}))
        for number in (100127, 100126, 100124, 100122):
            first = len(self.asked)
            self.assertEqual(self.client.issue_edits(fx.ORG, "app", number), [])
            self.assertEqual(("alone", number) in self.asked[first:], number not in (100127, 100122), number)
        with self.assertRaisesRegex(ForgeError, "its text changed while it was read"):
            self.client.issue_edits(fx.ORG, "app", 100125)
        for number in (100125, 100123, 7):                  # and no answer; and a number the forge has no ticket of
            with self.assertRaises(ForgeError):
                self.client.issue_edits(fx.ORG, "app", number)
            self.assertEqual(self.asked[-1], ("alone", number))
        self.assertEqual(self.client.issue_edits(fx.ORG, "app", 100130), [])
        self.assertEqual(self.asked[-1], ("alone", 100130), "in work: never asked ahead")

    def test_how_it_read_when_it_was_labelled_is_asked_ahead_for_the_same_author_and_the_very_same_label(self):
        self.client.issue_events(fx.ORG, "app", 100126)     # the planner reads the history first
        self.serve(100122, answer=(502, {}))
        self.assertIs(self.client.seen_at(fx.ORG, "app", 100126, "nick", self.AT), True)
        first = len(self.asked)
        self.assertEqual({one[1] % 2 for one in self.asked}, {0}, "none that somebody else wrote")
        self.assertIs(self.client.seen_at(fx.ORG, "app", 100120, "nick", self.AT), False)
        self.assertEqual(len(self.asked), first)
        self.assertIs(self.client.seen_at(fx.ORG, "app", 100124, "nick", "2026-12-28T11:00:00Z"), False)
        self.assertIs(self.client.seen_at(fx.ORG, "app", 100124, "mallory", self.AT), False)
        self.assertEqual(self.asked[first:], [("seen", 100124, "nick", "2026-12-28T11:00:00Z"), ("seen", 100124, "mallory", self.AT)], "another label's is not that one's")
        with self.assertRaises(ForgeError):
            self.client.seen_at(fx.ORG, "app", 100122, "nick", self.AT)

    def test_what_the_forge_said_of_a_ticket_is_no_answer_about_another_owners(self):
        self.client.issue_events(fx.ORG, "app", 100126)
        self.assertIs(self.client.seen_at(fx.ORG, "app", 100126, "nick", self.AT), True)
        self.client.issue_edits(fx.ORG, "app", 100126)
        first = len(self.asked)
        with self.assertRaisesRegex(ForgeError, "asked of a repository on GitHub"):
            self.client.seen_at("other", "app", 100126, "nick", self.AT)
        with self.assertRaises(GitHubError):
            self.client.issue_edits("other", "app", 100126)
        self.hub.issue_edits.assert_called_once_with("other", "app", 100126)
        self.assertEqual(self.asked[first:], [])

    def test_a_ticket_read_with_another_text_or_not_at_all_is_asked_again(self):
        self.client.issue_events(fx.ORG, "app", 100126)
        self.client.seen_at(fx.ORG, "app", 100126, "nick", self.AT)
        first = len(self.asked)
        self.client.issue(fx.ORG, "app", 100124)            # the same text: the answer stands
        self.assertIs(self.client.seen_at(fx.ORG, "app", 100124, "nick", self.AT), True)
        self.assertEqual(self.asked[first:], [])
        self.serve(100124, body="written while nobody was told")
        self.client.issue(fx.ORG, "app", 100124)
        self.serve(100122, answer=(502, {}))
        with self.assertRaises(ForgeError):
            self.client.issue(fx.ORG, "app", 100122)
        self.serve(100122)
        self.assertIs(self.client.seen_at(fx.ORG, "app", 100124, "nick", self.AT), False)
        self.assertIs(self.client.seen_at(fx.ORG, "app", 100122, "nick", self.AT), True)
        self.assertEqual(self.asked[first:], [("seen", 100124, "nick", self.AT), ("seen", 100122, "nick", self.AT)])

    def test_who_wrote_the_next_ones_is_asked_with_the_first(self):
        self.texts[100125] = [row(None, "older"), row("older", "text", editor=(7, "mallory"))]
        self.serve(100123, answer=(502, {}))
        alone = {number: self.forge.issue_trust(fx.ORG, "app", number) for number in (100127, 100126, 100125, 100124)}
        self.client.issue_edits(fx.ORG, "app", 100127)      # another question, with a turn of its own
        self.asked.clear()
        for number, said in alone.items():
            found = self.client.issue_trust(fx.ORG, "app", number)
            self.assertEqual(found, said)
            found["comments"].append("a copy each time")
            self.assertEqual(self.client.issue_trust(fx.ORG, "app", number), said)
        self.assertEqual((alone[100125]["editors"], alone[100125]["author"]), (["mallory@forge"], "nick"))
        self.assertEqual(sorted(self.asked), [("trust", number) for number in range(100116, 100128)], "twelve, each once")
        with self.assertRaises(ForgeError):
            self.client.issue_trust(fx.ORG, "app", 100123)
        self.assertEqual(self.asked[-1], ("trust", 100123), "one without an answer is asked alone")
        self.client.issue_trust(fx.ORG, "app", 100130)
        self.assertEqual(self.asked[-1], ("trust", 100130), "in work: never asked ahead")
        first = len(self.asked)
        self.assertIs(self.client.issue_trust("other", "app", 100126), self.hub.issue_trust.return_value, "nor is it an answer about another owner's")
        self.assertEqual(self.asked[first:], [])

    def test_who_wrote_it_is_asked_again_after_another_text_or_other_words(self):
        def says(number, *bodies):
            return (200, [comment(n, number, body) for n, body in enumerate(bodies, 1)], len(bodies))
        for number in (100127, 100126, 100125, 100124):
            self.server.answers[f"{self.PATH}/{number}/comments"] = says(number, "first")
            self.serve(number, comments=1)
            self.texts[number].append({**row(None, "first", editor=(3, "author")), "comment": 1})
        self.client.comments(fx.ORG, "app", 100127)         # read before the answer ahead: the words as they were then
        self.server.answers[f"{self.PATH}/100127/comments"] = says(100127, "first", "second")
        self.serve(100127, comments=2)
        self.texts[100127].append({**row(None, "second", editor=(3, "author")), "comment": 2})
        self.assertEqual([c["body"] for c in self.client.issue_trust(fx.ORG, "app", 100127)["comments"]], ["first", "second"])
        self.assertEqual(self.asked.count(("trust", 100127)), 2, "it spoke of other words than the comments read: asked alone")
        first = len(self.asked)
        for number, read in ((100125, self.client.comments), (100124, lambda *key: self.client.comments_many(key[0], [key[1:]]))):
            read(fx.ORG, "app", number)                     # the same words: the answer stands
            self.client.issue_trust(fx.ORG, "app", number)
        self.assertEqual(self.asked[first:], [])
        for number, now in ((100123, {"title": "another"}), (100122, {"updated_at": "2026-12-22T07:00:01Z"})):
            self.serve(number, **now)
            self.client.issue(fx.ORG, "app", number)
            self.client.issue_trust(fx.ORG, "app", number)
            self.assertEqual(self.asked[-1], ("trust", number))
        for number, read in ((100121, self.client.comments), (100120, lambda *key: self.client.comments_many(key[0], [key[1:]]))):
            self.server.answers[f"{self.PATH}/{number}/comments"] = says(number, "since")
            self.serve(number, comments=1)
            self.texts[number].append({**row(None, "since", editor=(3, "author")), "comment": 1})
            read(fx.ORG, "app", number)
            self.assertEqual([c["body"] for c in self.client.issue_trust(fx.ORG, "app", number)["comments"]], ["since"])

    def test_what_was_asked_ahead_stands_only_where_nothing_can_have_changed_since(self):
        """The tickets last changed at 07:00:00. In the second of the list a change and its undoing leave the same ticket."""
        self.client.issue_events(fx.ORG, "app", 100126)
        for listed, again in (("2026-12-22T07:05:00Z", False), ("2026-12-22T07:04:59Z", True)):
            with self.subTest(listed):
                self.client._listed_at["app"] = markers.parse_time(listed)
                self.client.issue_trust(fx.ORG, "app", 100126)
                self.client.seen_at(fx.ORG, "app", 100126, "nick", self.AT)
                self.client.issue(fx.ORG, "app", 100126)
                first = len(self.asked)
                self.client.issue_trust(fx.ORG, "app", 100126)
                self.assertIs(self.client.seen_at(fx.ORG, "app", 100126, "nick", self.AT), True)
                self.assertEqual(self.asked[first:], [("trust", 100126), ("seen", 100126, "nick", self.AT)] if again else [])

    def test_some_of_the_comments_tell_of_other_words_too(self):
        def says(number, *bodies, edited=False):
            """Its comments as they are now, the last one changed at `late`, or new then."""
            self.server.answers[f"{self.PATH}/{number}/comments"] = (200, [comment(n, number, body, updated_at=late if n == len(bodies) else "2026-12-22T07:00:00Z")
                                                                           for n, body in enumerate(bodies, 1)], len(bodies))
            self.serve(number, comments=len(bodies))
            told = [{**row(None, body, editor=(3, "author")), "comment": n} for n, body in enumerate(bodies, 1)]
            if edited:
                told[-1:] = [{**row(None, "second", editor=(3, "author")), "comment": len(bodies)},
                             {**row("second", bodies[-1], editor=(7, "mallory"), at=late), "comment": len(bodies)}]
            self.texts[number] = [one for one in self.texts[number] if one["comment"] is None] + told
        late = "2026-12-22T07:30:00Z"
        for number in range(100127, 100123, -1):
            says(number, "first", "second")
        self.client.issue_trust(fx.ORG, "app", 100127)
        first = len(self.asked)
        says(100126, "first", "other", edited=True)
        says(100125, "first", "second", "third")
        for number, words in ((100127, ["first", "second"]), (100125, ["first", "second", "third"]), (100124, ["first", "second"])):
            self.client.comments(fx.ORG, "app", number, since="2026-12-22T07:15:00Z")
            self.assertEqual([c["body"] for c in self.client.issue_trust(fx.ORG, "app", number)["comments"]], words)
        self.assertEqual(self.asked[first:], [("trust", 100125)], "where some of them say the same it stands")
        says(100127, "first", "other", edited=True)
        for number, args, named in ((100126, (), {"since": late}), (100127, (late,), {})):
            self.client.comments(fx.ORG, "app", number, *args, **named)
            with self.assertRaisesRegex(ForgeError, "its text changed while it was read"):      # as each was refused when asked alone
                self.client.issue_trust(fx.ORG, "app", number)
            self.assertEqual(self.asked[-1], ("trust", number))

    def test_another_read_error_than_the_forges_is_left_to_its_own_ticket(self):
        with mock.patch.object(forgetickets.ForgeTickets, "_raw", autospec=True, side_effect=lambda forge, owner, repo, number, real=forgetickets.ForgeTickets._raw:
                               (_ for _ in ()).throw(GitHubError(0, "GET", "x", "out of time")) if number == 100126 else real(forge, owner, repo, number)):
            self.assertEqual(self.client.issue_edits(fx.ORG, "app", 100127), [])
            with self.assertRaises(GitHubError):
                self.client.issue_edits(fx.ORG, "app", 100126)


class TheBuildersPulls(unittest.TestCase):
    """A builder's pull requests on the lab forge and the checks of their branches, read together. The forge's real client, on documents of
    the shapes it was recorded in (tests/test_forge_read.py, tests/test_forge_checks.py, tests/test_forge_builders.py)."""
    PULLS, RUNS, THERE = "repos/acme/app/pulls", "repos/acme/app/actions/runs", "repos/acme-work/app/actions/runs"

    def setUp(self):
        self.numbers, self.now, self.lock, self.most, self.server = list(range(100130, 100120, -1)), 0, threading.Lock(), 0, Asked(dict(FOLDER))
        self.runs = {n: "success" for n in self.numbers}
        rows = []
        for n in self.numbers:
            self.serve(n)
            merged = {"merged": False, "merged_at": None, "draft": n == 100126, "html_url": ""}
            rows.append(ticket(n, pull_request=merged, user={"login": "nick" if n != 100129 else "bot", "id": 1}))
            self.server.answers[f"repos/acme/app/issues/{n}/timeline"] = (200, [], 0)
            self.server.answers[f"repos/acme/app/commits/{self.head(n)}/statuses"] = (200, [], 0)
            self.server.answers[f"repos/acme/app/contents/.forgejo/workflows"] = FOLDER["repos/acme/app/contents/.forgejo/workflows"]
        self.server.answers["repos/acme/app/issues"] = (200, rows, len(rows))
        self.server.answers[self.THERE] = lambda params: self.page([run(n - 100000, commit_sha=self.head(n), prettyref=f"builder/{n}", status=self.runs[n])
                                                                    for n in self.numbers if self.head(n) == params["head_sha"]])
        self.server.answers[self.RUNS] = lambda params: self.page([])
        forge = forgechecks.ForgeChecks(self.counted, fx.ORG, people={1: "nick"})
        self.client = by_home(forge, mock.Mock(spec=github.GitHub, **{"pull.side_effect": GitHubError(404, "GET", "x", "not there")}))
        self.client.looked_at = lambda item: item["number"] != 100129
        self.client.open_items(fx.ORG, "app")
        self.server.seen.clear()

    @staticmethod
    def page(rows):
        return 200, {"workflow_runs": rows, "total_count": len(rows)}

    @staticmethod
    def head(number) -> str:
        return f"{number:040x}"

    def serve(self, n, answer=None, **now):
        there = forge_pull(n, ref=f"builder/{n}", draft=n == 100126, **now)
        there["head"]["sha"] = now.get("sha") or self.head(n)
        self.server.answers[f"{self.PULLS}/{n}"] = answer or (200, there)

    def counted(self, path, params):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(0.01)
        try:
            return self.server(path, params)
        finally:
            with self.lock:
                self.now -= 1

    def asked(self) -> list:
        """The pull requests read, in order; and whose checks."""
        seen, self.server.seen = [(path, params) for path, params in self.server.seen], []
        return (sorted(int(path.rsplit("/", 1)[1]) for path, _ in seen if path.startswith(self.PULLS + "/")),
                sorted(int(params["head_sha"], 16) for path, params in seen if path == self.THERE))

    def both(self, n):
        found = self.client.pull(fx.ORG, "app", n)
        return found, self.client.branch_checks(fx.ORG, "app", found["head"]["sha"], found["head"]["ref"])

    def test_the_next_ones_are_read_with_the_first_and_each_answer_is_given_once(self):
        alone = forgechecks.ForgeChecks(self.server, fx.ORG, people={1: "nick"})
        want = {n: (alone.pull(fx.ORG, "app", n), alone.branch_checks(fx.ORG, "app", self.head(n), f"builder/{n}")) for n in self.numbers}
        self.server.seen.clear()
        six = [100130, 100128, 100127, 100126, 100125, 100124]
        self.assertEqual(self.both(100130), want[100130])
        self.assertEqual(self.asked(), (sorted(six), sorted(set(six) - {100126})), "none that isn't looked at, and no checks of a draft")
        self.assertEqual(self.most, forgetickets.AT_ONCE)
        self.assertEqual(want[100130][1][2][0]["conclusion"], "success")
        for n in six[1:]:
            self.assertEqual(self.client.pull(fx.ORG, "app", n), want[n][0])
            if n != 100126:
                self.assertEqual(self.client.branch_checks(fx.ORG, "app", self.head(n), f"builder/{n}"), want[n][1])
        self.assertEqual(self.asked(), ([], []))
        self.runs[100128] = "failure"
        self.assertEqual(self.both(100128)[1][2][0]["conclusion"], "failure", "read again, it is as it is then")
        self.assertEqual(self.asked(), ([100128], [100128]))
        self.both(100123)
        self.assertEqual(self.asked(), ([100121, 100122, 100123], [100121, 100122, 100123]))
        self.client.pull(fx.ORG, "app", 100129)
        self.assertEqual(self.asked(), ([100129], []), "one that isn't looked at asks for nobody else")

    def test_the_plan_step_reads_those_together_that_the_planner_looks_at(self):
        import plan as plan_script
        from test_pace import PlanStep, ledger

        made, real = [], batchreads.OnForge.__init__
        entry = '  {}:\n    status: paused\n    about: "An app for testing."\n    visibility: private\n    home: github\n'
        where = projects.parse("projects:\n" + "".join(entry.format(name) for name in ("app", fx.CONTROL)))
        with mock.patch.object(plan_script.homes, "by_home", lambda gh, _cfg, _identity, **_more: homes.ByHome(gh, None, where, fx.ORG)), \
                mock.patch.object(batchreads.OnForge, "__init__", autospec=True, side_effect=lambda it, *args: (made.append(it), real(it, *args))[1]):
            code, said, written, _cost = PlanStep().run_plan("heartbeat", ledger([(30, 5000, "ok")]))
        self.assertEqual((code, written, len(made)), (0, True, 1), said)
        item = {"number": 100130, "place": pullkeys.FORGE, "user": {"login": "nick"}, "labels": []}
        with mock.patch.object(builderprs, "looked_at", autospec=True, side_effect=lambda settings, one: (settings, one)) as asked:
            self.assertEqual(made[0].looked_at(item), (fx.cfg().builders, item))
        asked.assert_called_once()

    def test_checks_nobody_asked_for_are_gone_when_a_pull_request_is_read_again(self):
        """Read ahead while they passed, not asked for, run again and failed: the second reader sees the failure."""
        for between in ((), (100127,)):
            with self.subTest(between):
                self.setUp()
                self.client.pull(fx.ORG, "app", 100130)
                self.client.pull(fx.ORG, "app", 100128)
                self.runs[100128] = "failure"
                for n in between or (100128,):
                    self.client.pull(fx.ORG, "app", n)
                self.asked()
                self.assertEqual(self.client.branch_checks(fx.ORG, "app", self.head(100128), "builder/100128")[2][0]["conclusion"], "failure")
                self.assertEqual(self.asked(), ([], [100128]))

    def test_what_has_no_answer_is_asked_alone_and_says_why(self):
        self.serve(100128, answer=(502, {}))
        self.server.answers[f"repos/acme/app/commits/{self.head(100127)}/statuses"] = (502, {})
        self.both(100130)
        self.asked()
        with self.assertRaises(ForgeError):
            self.client.pull(fx.ORG, "app", 100128)
        found = self.client.pull(fx.ORG, "app", 100127)
        self.assertEqual(self.asked(), ([100128], []))
        with self.assertRaises(ForgeError):
            self.client.branch_checks(fx.ORG, "app", found["head"]["sha"], found["head"]["ref"])

    def test_it_is_no_answer_about_another_head_branch_or_owner(self):
        self.client.pull(fx.ORG, "app", 100130)
        self.asked()
        self.assertEqual(self.client.branch_checks(fx.ORG, "app", self.head(100130), "another"), ([], [], []))
        self.assertEqual(self.client.branch_checks(fx.ORG, "app", self.head(100999), "builder/100130"), ([], [], []))
        self.assertEqual(self.asked()[1], [100130, 100999])
        with self.assertRaises(GitHubError):
            self.client.pull("other", "app", 100128)
        self.assertEqual(self.asked(), ([], []))


if __name__ == "__main__":
    unittest.main()
