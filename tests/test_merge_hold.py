"""A hold on an issue holds its pull request, whatever would merge it
(docs/security.md, "A hold on a merge"). On 2026-12-17 three public pages
merged that a person was to read first: the label was on the issue, and no
merge path read the issue. Each path the engine has is held here; the lab
queue's are in mergequeue/tests/test_hold.py.

Business-neutral: every fixture here is made up."""

import ast
import dataclasses
import os
import re
import unittest
from unittest import mock

import fake_github as fx
import test_planner as tp
from fake_github import SHA

import act
from agentlib import controlpaths
from agentlib.github import GitHubError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELD = ("agent-ready", controlpaths.GATED_LABEL)


class Plan(unittest.TestCase):
    def merges(self, labels=("agent-ready",), unread=False):
        """The merges planned for an approved, green pull request whose issue has these labels."""
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7, labels=labels)
        pull = gh.add_pull("app", 12, 7)
        gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "approve", "low")])
        if unread:
            gh.items["app"] = [i for i in gh.items["app"] if i["number"] != 7]
            gh.missing.add(("app", 7))
        p = tp.plan(gh)
        return [a for a in p["actions"] if a["type"] == "merge"], [w["why"] for w in p["waiting"] if w.get("number") == 12]

    def test_the_tick_plans_no_merge_of_a_held_issues_pull_request(self):
        self.assertEqual(len(self.merges()[0]), 1, "the same one with no hold is merged")
        merges, why = self.merges(HELD)
        self.assertEqual(merges, [])
        self.assertTrue(any("its issue is held" in w and "a person merges" in w for w in why), why)

    def test_nor_when_the_issue_cannot_be_read(self):
        self.assertEqual(self.merges(unread=True)[0], [])


class Act(unittest.TestCase):
    """The last check, just before the merge and before the queueing."""

    def outcome(self, labels, fail=False, **over):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7, labels=labels)
        gh.pulls[("app", 12)] = fx.pull(12, 7)
        control = fx.FakeGitHub()
        actor = act.Actor(fx.cfg(), gh, control, "main")
        action = {"type": "merge", "repo": "app", "pr": 12, "issue": 7, "sha": SHA, "method": "squash", "branch": "agent/issue-7", "title": "Handle empty input",
                  "why": "green", **over}
        with mock.patch.object(act.reviewguard, "check", return_value=None):
            if fail:
                with mock.patch.object(gh, "issue", side_effect=GitHubError(502, "GET", "issue", "bad gateway")):
                    actor.run({"actions": [action]})
            else:
                actor.run({"actions": [action]})
        return [e for e in gh.log if e[0] in ("merge", "add_labels")], actor.results

    def test_a_hold_put_on_after_the_plan_still_holds(self):
        self.assertEqual([e[0] for e in self.outcome(("agent-ready",))[0]], ["merge"])
        for over in ({}, {"queue": True}):
            did, results = self.outcome(HELD, **over)
            self.assertEqual(did, [], over)
            self.assertIn("its issue is held", results[0][2])

    def test_an_issue_that_cannot_be_read_is_not_merged(self):
        did, results = self.outcome(("agent-ready",), fail=True)
        self.assertEqual(did, [])
        self.assertIn("could not be read", results[0][2])


class PublicWords(unittest.TestCase):
    """The same paths, for a promise or a price on a public page."""

    SITE = {"app": {"paths": ("app/**",), "always": ()}}
    PAGE = [{"filename": "app/page.tsx", "status": "modified", "changes": 1, "patch": "@@ -1 +1 @@\n+<p>It stays free forever.</p>"}]

    def setUp(self):
        self.cfg = dataclasses.replace(fx.cfg(), public_words=self.SITE)

    def test_the_tick_plans_no_merge_of_it(self):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7, labels=("agent-ready",))
        pull = gh.add_pull("app", 12, 7)
        gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "approve", "low")])
        self.assertEqual(len([a for a in tp.plan(gh, cfg=self.cfg)["actions"] if a["type"] == "merge"]), 1, "an ordinary change merges")
        gh.files[("app", 12)] = self.PAGE
        p = tp.plan(gh, cfg=self.cfg)
        self.assertEqual([a for a in p["actions"] if a["type"] == "merge"], [])
        self.assertTrue(any("a promise on a public page" in w["why"] for w in p["waiting"] if w.get("number") == 12))

    def test_nor_does_the_last_check_let_it_through(self):
        for queue in (False, True):
            gh = fx.FakeGitHub()
            gh.add_repo("app")
            gh.add_issue("app", 7)
            gh.pulls[("app", 12)] = fx.pull(12, 7)
            gh.files[("app", 12)] = self.PAGE
            actor = act.Actor(self.cfg, gh, fx.FakeGitHub(), "main")
            with mock.patch.object(act.reviewguard, "check", return_value=None):
                actor.run({"actions": [{"type": "merge", "repo": "app", "pr": 12, "issue": 7, "sha": SHA, "method": "squash", "branch": "agent/issue-7",
                                        "title": "x", "why": "green", "queue": queue}]})
            self.assertEqual([e for e in gh.log if e[0] in ("merge", "add_labels")], [])
            self.assertIn("a promise on a public page", actor.results[0][2])

    def test_no_ghost_starts_such_a_ticket_while_it_is_switched_off(self):
        def starts(**over):
            gh = fx.FakeGitHub()
            gh.add_repo("app")
            gh.add_issue("app", 7, labels=("agent-ready",))
            gh.items["app"][-1]["title"] = "Say on the website what stays free"
            p = tp.plan(gh, cfg=dataclasses.replace(self.cfg, **over))
            return [a for a in p["actions"] if a["type"] == "work"], [w["kind"] for w in p["waiting"] if w.get("number") == 7]
        self.assertEqual(starts(public_words_start=False), ([], ["public-words"]))
        self.assertEqual(len(starts(public_words_start=True)[0]), 1)

    def test_every_new_run_passes_the_one_door_that_asks(self):
        with open(os.path.join(ROOT, "scripts", "agentlib", "planner.py"), encoding="utf-8") as file:
            text = file.read()
        self.assertEqual(text.count('self.act(\n            "work",') + text.count('self.act("work"'), 1, "a run started another way would not ask")
        door = re.split(r"\n    def ", text.split("\n    def dispatch_work(", 1)[1], maxsplit=1)[0]
        self.assertIn("self.public_start_held(", door)
        self.assertIn("self.public_start_held(", re.split(r"\n    def ", text.split("\n    def start_item(", 1)[1], maxsplit=1)[0])


class EveryPath(unittest.TestCase):
    """A new way to merge is added here on purpose, with its hold."""

    # The folders whose code can merge, and each function there that does. GitHub is called by these alone.
    FOLDERS = ("scripts", "mergequeue", "broker", "lead", "controller", "desk", "deskview", "sessions")
    KNOWN = {("scripts/act.py", "merge"), ("scripts/act.py", "builder_merge"), ("scripts/act.py", "release_merge"), ("scripts/act.py", "merge_schedule"), ("scripts/act.py", "_edit_schedule"),
             ("scripts/agentlib/github.py", "merge"),          # the client the five above call
             ("mergequeue/merge_queue.py", "merge"),           # the lab queue's, called by the next
             ("mergequeue/merge_queue.py", "merge_prefix"), ("mergequeue/merge_queue.py", "land"),
             ("mergequeue/merge_queue.py", "land_proven"),     # those a refused member's green group proved (docs/merge-queue.md)
             ("mergequeue/forge_main.py", "land")}            # the forge's own main, where the pull request itself is on the forge

    @staticmethod
    def merges(text):
        """The methods and functions of a file that merge, by its parsed code."""
        tree, found = ast.parse(text), set()
        tops = [f for node in tree.body for f in ([node] if not isinstance(node, ast.ClassDef) else node.body)]
        for top in tops:
            for node in ast.walk(top):
                call = isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "merge"
                client = call and (len(node.args) >= 4 or (isinstance(node.func.value, ast.Name) and node.func.value.id == "self"))
                route = isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(
                    r"^/merge$|/pulls/[^ ]*/merge$|^/merges$|enablePullRequestAutoMerge\(|mergePullRequest\(|gh pr merge", node.value)
                if client or route:
                    found.add(getattr(top, "name", "(top)"))
        return found

    def test_every_merge_call_in_the_engine_is_a_known_one(self):
        found = set()
        for start in self.FOLDERS:
            for folder, dirs, files in os.walk(os.path.join(ROOT, start)):
                dirs[:] = [d for d in dirs if d not in ("tests", "node_modules")]
                for name in (n for n in files if n.endswith(".py")):
                    path = os.path.join(folder, name)
                    with open(path, encoding="utf-8") as file:
                        found |= {(os.path.relpath(path, ROOT), inside) for inside in self.merges(file.read())}
        # A copy for another business has no mergequeue/ (tests/make_copy.py): only what is here is expected.
        here = {known for known in self.KNOWN if os.path.isfile(os.path.join(ROOT, known[0]))}
        self.assertEqual(found, here, "a new merge path needs its hold, and its line here")

    def test_it_would_see_a_new_one(self):
        for new in ('def land(gh):\n    gh.merge(a, b, 1, sha)\n', 'def land(gh):\n    gh.request("PUT", f"repos/{r}/pulls/{n}/merge")\n',
                    'def land(gh):\n    gh.graphql("mutation { enablePullRequestAutoMerge(input: {}) { x } }")\n'):
            self.assertEqual(self.merges(new), {"land"}, new)

    def test_each_of_them_asks_for_the_hold(self):
        def body(path, name):
            with open(os.path.join(ROOT, path), encoding="utf-8") as file:
                text = file.read()
            return re.split(r"\n    def ", text.split(f"\n    def {name}(self", 1)[1], maxsplit=1)[0]
        for name in ("merge_schedule", "_edit_schedule"):
            self.assertIn("controlpaths.held(", body("scripts/act.py", name), name)
        if os.path.isfile(os.path.join(ROOT, "mergequeue", "merge_queue.py")):      # not in a copy for another business
            self.assertIn("self.held(e)", body("mergequeue/merge_queue.py", "merge_prefix"))
            self.assertIn("self.held(e)", body("mergequeue/merge_queue.py", "land_proven"))
            self.assertIn("held_by(", body("mergequeue/merge_queue.py", "land"))
            # Read again right before each ask to merge. The ticket's own label is the approval rule's to ask.
            self.assertIn("self.judged(", body("mergequeue/forge_main.py", "land"))
            self.assertIn("in HOLDS if h in labels", body("mergequeue/forge_main.py", "judged"))

    def test_the_two_that_merge_a_ghosts_or_a_builders_work_ask_both_rules(self):
        with open(os.path.join(ROOT, "scripts", "act.py"), encoding="utf-8") as file:
            text = file.read()
        for name in ("merge", "builder_merge"):
            body = re.split(r"\n    def ", text.split(f"\n    def {name}(self, a: dict)", 1)[1], maxsplit=1)[0]
            self.assertIn("controlpaths.merge_refused(", body, name)
            self.assertIn("self.public_wording(", body, name)

    def test_each_of_the_ticks_asks_where_the_repository_lives(self):
        """projects.yml `home`: nothing merges on GitHub for one whose main is on the lab forge."""
        with open(os.path.join(ROOT, "scripts", "act.py"), encoding="utf-8") as file:
            text = file.read()
        for path, name in self.KNOWN:
            if path == "scripts/act.py":
                self.assertIn("self.moved(", re.split(r"\n    def ", text.split(f"\n    def {name}(self", 1)[1], maxsplit=1)[0], name)


if __name__ == "__main__":
    unittest.main()
