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

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import fake_github as fx
from fake_github import BOT, NOW, OWNER, SHA, FakeGitHub

from agentlib import batchreads, github, planner
from agentlib.github import GitHubError

TESTS = Path(__file__).resolve().parent


def batched(gh: FakeGitHub) -> batchreads.Batched:
    cfg = fx.cfg()
    return batchreads.Batched(gh, cfg.org, {"ready": cfg.label("ready"), "working": cfg.label("working")})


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
        reads batched (fake_github.py AGENTS_BATCHED_READS=1)."""
        modules = sorted(path.stem for path in TESTS.glob("test_*.py") if "build_plan" in path.read_text(encoding="utf-8")
                         and path.stem != "test_batched_reads")
        self.assertGreater(len(modules), 30)
        done = subprocess.run([sys.executable, "-m", "unittest", *modules], cwd=TESTS, capture_output=True, text=True, timeout=900,
                              env={**os.environ, "AGENTS_BATCHED_READS": "1"})
        tail = done.stderr.strip().splitlines()[-1:] if done.stderr else []
        self.assertEqual(done.returncode, 0, "\n".join(done.stderr.splitlines()[-40:]))
        self.assertRegex(tail[0] if tail else "", r"^OK( \(skipped=\d+\))?$")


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
                "author": {"__typename": "Bot", "login": "acme-agent"}}
        fork = dict(node, number=6, headRepositoryOwner={"login": "mallory"}, headRepository={"nameWithOwner": "mallory/app"})
        gone = dict(node, number=7, state="CLOSED", mergedAt=None, headRepositoryOwner=None, headRepository=None)
        found = github.parse_issue_reads(self.answer({"b0": {"pageInfo": {"hasNextPage": False}, "nodes": [node, fork, gone]}}), "acme", [],
                                         ["agent/issue-1"])
        self.assertEqual(found["pulls"]["agent/issue-1"], [{
            "number": 5, "state": "closed", "created_at": "c", "closed_at": "d", "merged_at": "d", "user": {"login": BOT},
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


if __name__ == "__main__":
    unittest.main()
