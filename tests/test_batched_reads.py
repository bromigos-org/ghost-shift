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
from unittest import mock
from pathlib import Path
from unittest import mock

import fake_github as fx
import run_suite
from fake_github import BOT, NOW, OWNER, SHA, FakeGitHub

from agentlib import batchreads, forgetickets, github, homes, planner, projects, pullkeys, readonce
from agentlib.forgeread import ForgeError
from agentlib.github import GitHubError
from test_forge_read import Asked, Recorded, asked
from test_forge_tickets import FIXTURE, HOME, PEOPLE, given, label, row, ticket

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

    def test_the_same_answers_as_alone_from_one_batch(self):
        self.edit(2, at="2026-11-27T09:00:00Z")
        self.client.open_items(fx.ORG, "app")
        got = [(self.trust(n), self.client.issue_edits(fx.ORG, "app", n)) for n in (1, 2, 3)]
        self.assertEqual((self.alone, len(self.gh.who_batches)), ([], 1))
        self.assertEqual(got, [(self.gh.issue_trust(fx.ORG, "app", n), self.gh.issue_edits(fx.ORG, "app", n)) for n in (1, 2, 3)])
        self.assertEqual(got[1][0]["editors"], ["mallory"])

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

            def seen_at(self, owner, repo, number, who, at):
                test.asked.append(("seen", number, who, at))
                return super().seen_at(owner, repo, number, who, at)
        self.hub = mock.Mock(spec=github.GitHub, **{"issue_edits.side_effect": GitHubError(404, "GET", "x", "not there")})
        self.addCleanup(lambda: self.assertEqual({call.args[0] for call in self.hub.method_calls} - {"other"}, set(), "GitHub was asked for one on the forge"))
        self.client = by_home(Forge(self.server, fx.ORG, people=PEOPLE, edits=lambda _repo, number: self.texts[number]), self.hub)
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

    def test_another_read_error_than_the_forges_is_left_to_its_own_ticket(self):
        with mock.patch.object(forgetickets.ForgeTickets, "_raw", autospec=True, side_effect=lambda forge, owner, repo, number, real=forgetickets.ForgeTickets._raw:
                               (_ for _ in ()).throw(GitHubError(0, "GET", "x", "out of time")) if number == 100126 else real(forge, owner, repo, number)):
            self.assertEqual(self.client.issue_edits(fx.ORG, "app", 100127), [])
            with self.assertRaises(GitHubError):
                self.client.issue_edits(fx.ORG, "app", 100126)


if __name__ == "__main__":
    unittest.main()
