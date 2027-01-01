"""A ticket that opens a gated engine path stays with the family that began it
(planner `one_family`): a change both Claude and GPT wrote for leaves no two
other families to approve it (docs/security.md, "What ghosts never change")."""

import dataclasses
import os
import unittest
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import FakeGitHub

import act
import work
from agentlib import approvals, controlpaths, handoffnote, markers, mergequeue, planner, task, trackers, unstick
from agentlib.github import ACTIONS_BOT, GitHubError

GATED = "scripts/agentlib/planner.py"


class OneFamily(unittest.TestCase):
    def planner(self, body="", families=("claude",), labels=(), repo=fx.CONTROL, mode=approvals.TWO, grants=()):
        c = dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol", accounts_source="broker", review_gated_merge=mode)
        p = planner._Planner(c, FakeGitHub(), fx.NOW, 2, [])
        p.open_issues = {repo: {7: dict(fx.issue(7, labels), body=body, created_at=fx.ago(hours=5))}}
        p.run_lines = [{"repo": repo, "issue": 7, "kind": "start", "mode": "new", "family": f, "epoch": fx.EPOCH, "at": fx.NOW} for f in families]
        p.grant_lines = [{"repo": repo, "issue": 7, "path": path, "run": run} for path, run in grants]
        p.lead_line_ok = lambda line: line.get("run") == 1
        p.started_at = lambda *a: (None, fx.NOW)
        self.enterContext(mock.patch.object(planner.tasks, "read", self.read))
        return p

    def read(self, gh, cfg, repo, item, since, vouched=""):
        """What a member's comment opens (task.py), read only when nothing else says."""
        self.reads = getattr(self, "reads", 0) + 1
        if self.comments is None:
            raise GitHubError(502, "GET", "/x", "down")
        return task.Task("h", tuple(self.comments), (), False, ())
    comments = ()

    def one(self, repo=fx.CONTROL, **kw):
        return self.planner(repo=repo, **kw).one_family(repo, 7)

    def test_a_ticket_that_opens_a_gated_path_keeps_the_family_that_began_it(self):
        named = f"agent-may-edit: {GATED}"
        self.assertEqual((self.one(body=named), self.one(body=named, families=("gpt", "gpt"))), ("claude", "gpt"))
        for pattern in ("scripts/agentlib/*.py", "mergequeue/m*", "scripts/agentlib/plan?er.py", "scripts/**"):
            self.assertEqual(self.one(body=f"agent-may-edit: {pattern}"), "claude", pattern)
        self.assertEqual(self.one(body=named, families=("gpt", "lab")), "gpt", "the lab's model leaves two to approve it")
        self.assertEqual(self.one(grants=((GATED, 1),), families=("gpt",)), "gpt", "opened by VECTOR after the first try")
        self.assertEqual(self.one(body=named, labels=("model:claude",)), "claude", "a label for its own family opens no other")
        self.assertEqual(getattr(self, "reads", 0), 0)
        self.assertEqual(self.one(grants=((GATED, 2),)), "", "a grant line no run of ours wrote")
        self.assertEqual(self.one(body="agent-may-edit: docs/*"), "")

    def test_a_members_comment_opens_it_too(self):
        self.comments = (GATED,)
        self.assertEqual(self.one(), "claude")
        self.comments = None
        self.assertEqual(self.one(), "claude", "not readable now: it stays for now")
        self.comments = ("docs/x.md",)
        p = self.planner()
        self.reads = 0
        self.assertEqual((p.one_family(fx.CONTROL, 7), p.one_family(fx.CONTROL, 7), self.reads), ("", "", 1), "read once a tick")

    def test_the_second_try_stays_with_it_when_the_tick_starts_it(self):
        """Through the tick's own start, not the helper: Claude's failed attempt is followed by Claude's."""
        for body, wanted in ((f"agent-may-edit: {GATED}", "claude"), ("", "gpt")):
            p, asked = self.planner(body=body), []
            with mock.patch.object(p, "second_try_family", lambda *a: "gpt"), mock.patch.object(
                    p, "writer_for", lambda name, issue, second="", keep="", fix=False: asked.append(keep or second) or ("claude", None, "held here")):
                p.slots = 5
                p.dispatch_work({"name": fx.CONTROL, "default_branch": "main"}, 7, "new", "again", fx.EPOCH, "h" * 32, 2)
            self.assertEqual(asked, [wanted])

    def test_every_other_ticket_goes_on_as_before(self):
        named = f"agent-may-edit: {GATED}"
        for kw in (dict(), dict(body="agent-may-edit: docs/x.md"), dict(body=named, repo="app"), dict(body=named, mode=approvals.PERSON),
                   dict(body=named, labels=("model:gpt",)), dict(body=named, families=("claude", "gpt")), dict(body=named, families=()),
                   dict(body="agent-may-edit: policy.yml")):
            self.assertEqual(self.one(**kw), "", kw)

    def test_the_ladder_never_hands_it_to_the_other_family(self):
        for body, move in ((f"agent-may-edit: {GATED}", "vector"), ("", "writer")):
            p = self.planner(body=body)
            with mock.patch.object(p, "ladder_on", lambda: True), mock.patch.object(p, "unstick_ok", lambda: [
                    {"repo": fx.CONTROL, "issue": 7, "card": f"{fx.CONTROL}#7", "move": "again", "request": "", "at": fx.NOW, "run": 1, "writer": ""}]), \
                    mock.patch.object(planner.ladder, "LADDER_FROM", fx.NOW.replace(year=2020)), \
                    mock.patch.object(p, "findings", lambda *a: []), mock.patch.object(p, "gpt_ready", lambda *a, **k: ""):
                self.assertEqual(p.ladder_step(fx.CONTROL, 7, 7, "red", fx.EPOCH, None, "Needs a person", "checks"), move)


class WrittenAgain(unittest.TestCase):
    """planner `write_again` and Act's half: the item goes back to the backlog first, and only then is anything closed."""
    ITEM = "11111111-1111-4111-8111-111111111111"
    SHARED = "22222222-2222-4222-8222-222222222222"
    MAX = {"id": "33333333-3333-4333-8333-333333333333", "ghost": "builder", "bot": True}

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo(fx.CONTROL)
        self.gh.add_issue(fx.CONTROL, 7)
        self.gh.add_pull(fx.CONTROL, 12, 7)

    def planner(self, group="started", items=1, more=False, moves=(), policy=object(), ledger=True, on=(), row_labels=(), shared=SHARED, reviews=None):
        p = planner._Planner(dataclasses.replace(fx.cfg(), review_gated_merge=approvals.TWO), self.gh, fx.NOW, 2, [])
        p.ticket_lines = {"plane": [{"item": self.ITEM if n == 0 else f"other-{n}", "project": "p", "ref": f"ACME-{7 + n}", "repo": fx.CONTROL, "issue": 7,
                                     "at": fx.NOW} for n in range(items)]}
        rows = [{"id": self.ITEM, "state": {"group": group}, "assignees": list(on), "labels": list(row_labels)}] if group else []
        p.docs = {"plane": {"assignment": True, "accounts": {trackers.SHARED: shared} if shared else {}, "projects": [{"id": "p", "backlog": rows, "backlog_more": more}]}}
        p.lead_line_ok = lambda line: ledger
        p.review_lines = [self.review()] if reviews is None else list(reviews)
        p.ghost_policy, p.unstick_lines = {"policy": SimpleNamespace(unstick=policy)}, list(moves)
        return p

    def review(self, gate="copilot-gpt-6.2-sol", model="copilot-gemini-4-neon", engine="second", verdict="approve", hours=1, error=""):
        """Two seats' verdicts of one review, as the ledger has it: anybody's, on any change."""
        e = markers.ReviewEntry("app", 3, fx.SHA2, verdict, "low", error=error, at=markers.parse_time(fx.ago(hours=hours)), engine=engine, model=model)
        e.gate_model, e.review_context = gate, "fresh"
        return e

    def ask(self, labels=("agent",), judged=fx.SHA, **kw):
        p = self.planner(**kw)
        said = p.write_again(fx.CONTROL, 7, self.gh.pull("acme", fx.CONTROL, 12), set(labels), judged)
        p.say_written_again()
        return said, [a for a in p.actions if a["type"] == "unstick"], p.ticket_updates["plane"], p.groom_report[-1]

    def move(self, issue=7, home="ACME-7", pr=12, head=fx.SHA):
        text = unstick.comment((fx.CONTROL, issue), "one_writer", "drop", False, "issue", pr, "", fx.TICK_RUN, {"why": "Both wrote it.", "home": home, "head": head}, None)
        (line,) = unstick.lines([fx.comment(text, user=ACTIONS_BOT)], ACTIONS_BOT)
        return line

    def test_the_backlog_first_and_nothing_closed(self):
        said, moves, (update,), log = self.ask()
        self.assertEqual((said, moves, update["item"], update["state"]), (True, [], self.ITEM, "group:backlog"))
        self.assertEqual({k for k, v in update.items() if v} - {"project", "item", "key", "text", "state", "links", "assignee"}, set(), "its text, title and labels stay")
        self.assertEqual((update["assignee"], [link["title"] for link in update["links"]]), (self.SHARED, ["The first change: control#12"]))
        self.assertIn("control#7 and its pull request #12 (ACME-7)", log)
        self.assertIn("closed once its item is back in the backlog", log)

    def test_closed_once_plane_itself_lists_it_there(self):
        said, (move,), updates, log = self.ask(group="backlog")
        self.assertEqual((said, updates, move["issue"], move["pr"], move["sha"], move["fields"]["home"], move["refile"], move["finish"]),
                         (True, [], 7, 12, fx.SHA, "ACME-7", None, False))
        self.assertIn("closed now, its item is in the backlog: control#7", log)

    def test_its_ghost_comes_off_before_anything_closes(self):
        """A named ghost on it counts as someone having it (groom `waiting`): in the backlog like that, nobody would promote it."""
        said, moves, (update,), _log = self.ask(group="backlog", on=(self.MAX,))
        self.assertEqual((said, moves, update["assignee"]), (True, [], self.SHARED))
        self.assertEqual(len(self.ask(group="backlog", on=({"id": self.SHARED, "ghost": trackers.SHARED, "bot": True},))[1]), 1)

    def test_never_without_a_ticket_to_go_back_to(self):
        for kw in (dict(items=0), dict(items=2), dict(group=""), dict(group="backlog", ledger=False),
                   dict(on=({"id": "nick", "ghost": None, "bot": False},)), dict(row_labels=("needs-owner",)), dict(on=(self.MAX,), shared=""),
                   dict(group="backlog", policy=None), dict(group="backlog", labels=("agent", controlpaths.GATED_LABEL)), dict(group="backlog", moves=[self.move(issue=5)])):
            said, moves, updates, log = self.ask(**{**kw, "moves": kw.get("moves", ())})
            self.assertEqual((said, moves, updates), (False, [], []), kw)
            self.assertIn("left as it is: control#7 (", log)

    def test_what_the_next_tick_may_read_waits_and_nothing_else_starts(self):
        p = self.planner(group="backlog", more=True)
        self.assertTrue(p.write_again(fx.CONTROL, 7, self.gh.pull("acme", fx.CONTROL, 12), {"agent"}, fx.SHA))
        self.assertEqual((p.ticket_updates["plane"], [w["why"] for w in p.waiting]),
                         ([], ["Claude and GPT both wrote it, so one of them writes it again from the start, but not yet: Plane did not list every open item this tick"]))

    def test_it_waits_until_two_others_really_review(self):
        """Claude writes it again, so by the ledger GPT and Gemini must both have given verdicts lately, in the two seats of one review."""
        for reviews in ((), (self.review(hours=13),), (self.review(verdict="unavailable"),), (self.review(error="no answer"),), (self.review(engine="gate"),),
                        (self.review(gate="gpt-6.2-sol", model="copilot-gpt-6.2-sol"),), (self.review(gate="copilot-gemini-4-neon", model="claude-sonnet"),),
                        (self.review(gate=""),), (self.review(gate="who-knows"),), (self.review(gate="hive"),)):
            said, moves, updates, log = self.ask(reviews=reviews)
            self.assertEqual((said, moves, updates), (True, [], []), "neither sent back nor reviewed")
            self.assertIn("no review of the last 12 hours had verdicts of two model families other than Claude", log)
            self.assertEqual(len(self.ask(group="backlog", reviews=reviews)[1]), 1, "once its item is in the backlog it is finished")
        for reviews in ((self.review(hours=13), self.review(hours=11)), (self.review(verdict="request_changes"),), (self.review("copilot-gemini-4-neon", "gpt-6.2-sol"),)):
            self.assertEqual(len(self.ask(reviews=reviews)[2]), 1)
        self.gh.items[fx.CONTROL][0]["labels"].append({"name": "model:gpt"})
        self.assertEqual(self.ask()[2], [], "labelled for GPT, GPT is no reviewer")
        self.assertEqual(len(self.ask(reviews=(self.review("copilot-gemini-4-neon", "claude-sonnet"),))[2]), 1)

    def test_a_person_holding_it_or_opening_it_again_wins(self):
        item = self.gh.items[fx.CONTROL][0]
        item["labels"].append({"name": controlpaths.GATED_LABEL})
        self.assertEqual(self.ask(group="backlog")[1], [])
        item["labels"].pop()
        item["state_reason"] = "reopened"
        self.assertEqual(self.ask(group="backlog", moves=[self.move()])[1], [])
        item["state_reason"] = None
        self.assertEqual(len(self.ask(group="backlog")[1]), 1)
        self.gh.events[(fx.CONTROL, 12)] = [{"event": "reopened", "actor": {"login": "nick"}}]
        self.assertEqual(self.ask(group="backlog")[1], [], "its pull request too")

    def test_a_commit_pushed_while_the_tick_looked_is_never_closed(self):
        self.assertEqual(self.ask(group="backlog", judged=fx.SHA2)[:3], (False, [], []))
        with mock.patch.dict(self.gh.pulls[(fx.CONTROL, 12)], draft=True):
            self.assertEqual(self.ask(group="backlog")[1], [])

    def test_a_line_for_another_commit_is_not_this_ones(self):
        """The line written and the close cut off, then a newer commit: it gets a line of its own, or nothing could finish its close."""
        self.assertTrue(self.ask(group="backlog", moves=[self.move()])[1][0]["finish"])
        for other in (dict(head=fx.SHA2), dict(pr=11)):
            self.assertFalse(self.ask(group="backlog", moves=[self.move(**other)])[1][0]["finish"])

    def test_what_one_tick_left_the_next_finishes(self):
        """The ticket closed, its pull request not: through the tick's own look at the pull request, though the ticket is
        in no list any more and its item may be promoted already."""
        def look(moves, listed, labels=("agent",)):
            p = self.planner(items=0, moves=moves)
            p.open_issues = {fx.CONTROL: {7: fx.issue(7)} if listed else {}}
            with mock.patch.object(p, "verdict_scope", side_effect=GitHubError(502, "GET", "/x", "down")):
                p.handle_pull({"name": fx.CONTROL, "default_branch": "main"}, fx.pr_item(12, labels))
            return [a for a in p.actions if a["type"] == "unstick"]
        (move,) = look([self.move()], False)
        self.assertEqual((move["finish"], move["pr"], move["fields"]["home"]), (True, 12, "ACME-7"))
        old = {**self.move(), "at": fx.NOW.replace(year=2020)}
        self.assertEqual(len(look([old], False)), 1, "however old, while the ledger is read that far")
        self.assertEqual(look([self.move()], False, ("agent", "agent-working")), [], "the label left behind goes first")
        self.assertEqual((look([self.move()], True), look([self.move(issue=5)], False), look([], False)), ([], [], []))
        for other in (dict(pr=13), dict(head=fx.SHA2), dict(head="")):
            self.assertEqual(look([self.move(**other)], False), [], "another pull request, or a newer commit: never on this line's word")
        self.gh.events[(fx.CONTROL, 12)] = [{"event": "reopened", "actor": {"login": "nick"}}]
        self.assertEqual(look([self.move()], False), [], "closed, and opened again by a person")

    # -- Act

    def act(self, **over):
        control = FakeGitHub()
        control.add_repo(fx.CONTROL)
        control.state_issue(unstick.TITLE, 88, month=f"{act.runtime.now():%Y-%m}")
        _said, (move,), _updates, _log = self.ask(group="backlog")
        self.gh.log.clear()
        actor = act.Actor(fx.cfg(), self.gh, control, "main")
        actor.unstick({**move, **over})
        return [entry[0] for entry in self.gh.log], [entry for entry in control.log if entry[0] == "comment"], actor

    def test_the_line_the_words_the_ticket_then_the_pull_request(self):
        did, (line,), _actor = self.act()
        self.assertEqual(did, ["comment", "close_issue", "close_pull"])
        (read,) = unstick.lines([fx.comment(line[3], user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((read["class"], read["move"], read["home"], read["issue"], read["pr"], read["head"]), ("one_writer", "drop", "ACME-7", 7, 12, fx.SHA))
        self.assertEqual(self.act(finish=True)[:2], (["close_pull"], []), "the ticket is closed already")

    def test_a_commit_that_comes_while_the_ticket_is_closed_keeps_the_pull_request(self):
        pull, close = self.gh.pulls[(fx.CONTROL, 12)], self.gh.close_issue
        def pushed(*args, **kwargs):
            close(*args, **kwargs)
            pull["head"] = {**pull["head"], "sha": fx.SHA2}
        with mock.patch.object(self.gh, "close_issue", pushed):
            did, _lines, actor = self.act()
        self.assertEqual(did, ["comment", "close_issue"])
        self.assertIn("its pull request kept", str(actor.records if hasattr(actor, "records") else vars(actor)))

    def test_act_reads_it_again_and_closes_nothing_that_changed(self):
        pull = self.gh.pulls[(fx.CONTROL, 12)]
        for change in (dict(state="closed"), dict(draft=True), dict(head={**pull["head"], "sha": fx.SHA2}), dict(user={"login": "nick"}), dict(labels=[{"name": controlpaths.GATED_LABEL}]),
                       dict(labels=[{"name": mergequeue.LABEL}]), dict(head={**pull["head"], "ref": markers.branch_for(8)})):
            with mock.patch.dict(pull, change):
                plan = {"type": "unstick", "klass": "one_writer", "move": "drop", "repo": fx.CONTROL, "issue": 7, "pr": 12, "sha": fx.SHA, "fields": {"home": "ACME-7"},
                        "refile": None, "line": "x", "finish": False}
                actor = act.Actor(fx.cfg(), self.gh, self.gh, "main")
                self.gh.log.clear()
                actor.unstick(plan)
                self.assertEqual(self.gh.log, [], change)
        real = self.gh.comment
        for change in (dict(head={**pull["head"], "sha": fx.SHA2}), dict(labels=[{"name": controlpaths.GATED_LABEL}])):
            def meanwhile(*args, change=change):
                self.gh.pulls[(fx.CONTROL, 12)] = dict(pull, **change)
                return real(*args)
            with mock.patch.object(self.gh, "comment", meanwhile):
                actor.unstick(plan)
            self.assertEqual([c[0] for c in self.gh.log if c[0].startswith("close")], [], ("while it was written down", change))
            self.gh.pulls[(fx.CONTROL, 12)] = pull
            self.gh.log.clear()
        self.gh.events[(fx.CONTROL, 12)] = [{"event": "reopened", "actor": {"login": "nick"}}]
        actor.unstick(plan)
        self.assertEqual(self.gh.log, [], "opened again between the plan and now")
        self.gh.events.clear()
        self.gh.fail["issue_history"] = GitHubError(502, "GET", "/x", "down")
        with self.assertRaises(GitHubError):
            actor.unstick(plan)
        self.assertEqual(self.gh.log, [], "not known, so nothing is closed")
        self.gh.fail.clear()
        actor.unstick({**plan, "fields": {}})
        self.assertEqual(self.gh.log, [], "no ticket to go back to")


class TheNextWriterIsNotBlind(unittest.TestCase):
    """What the first attempts found goes to the one family that writes it again, never their code (work.py)."""
    REPO = fx.CONTROL

    def ask(self, body, home="ACME-7", by=ACTIONS_BOT, klass="one_writer", move="drop", repo=None, issue=20, fail=False, ran=True, files=(), last="approve"):
        dropped = unstick.comment((self.REPO, 7), klass, move, False, "issue", 12, "", fx.TICK_RUN, {"why": "Both wrote it.", "home": home}, None)
        ghost = {**{key: [] for key in handoffnote.GHOST_KEYS}, "dead_ends": [{"what": "A second table", "why": "it reads twice"}],
                 "pointers": ["scripts/old.py on agent/issue-7"]}
        note = handoffnote.note("Fix the parser", "pushed", "agent/issue-7 at 1111", 5, fx.NOW, ghost, "handoff")
        reviews = [fx.ledger(self.REPO, 7, fx.SHA, "request_changes", "high", reasons=["The empty file is not covered. See https://github.com/acme/control/commit/abc and agent/issue-7 at 0123abc:```def f(): pass```"]),
                   fx.ledger(self.REPO, 7, fx.SHA2, last, "low", reasons=["The parser is right now." if last == "approve" else "It reads twice."]),
                   fx.ledger(self.REPO, 8, fx.SHA2, "request_changes", "high", reasons=["Another ticket's finding."]),
                   fx.comment(handoffnote.comment(self.REPO, 7, "a" * 32, {**note, "ref": "refs/agents/kept/7"}), user=ACTIONS_BOT)]
        ledgers = {unstick.TITLE: [fx.comment(dropped, user=by)], planner.REVIEWS_TITLE: reviews}

        def comments(control, cfg, title, *a, **k):
            if fail:
                raise GitHubError(502, "GET", "/x", "down")
            return ledgers[title]
        with mock.patch.dict(os.environ, {"CONTROL_TOKEN": "t"}), mock.patch.object(work.runtime, "ledger_comments", comments), \
                mock.patch.object(work.controlreads, "wrap", lambda *a: mock.Mock(**{"repo.return_value": {"default_branch": "main"}, "pull_files.side_effect": [files]})), mock.patch.object(work.starts, "checked_run", lambda *a, **k: ran):
            return work.written_again_context(fx.cfg(), {"repo": repo or self.REPO, "issue": issue}, {"body": body}, "TAG")

    def test_it_is_given_what_was_said_and_never_the_code(self):
        said = self.ask("Fix it.\n\nPlane item: [ACME-7](https://plane.example/ACME-7/) (x)")
        for words in ("asked earlier, not again since: The empty file is not covered.", "approved: The parser is right now.", "Handoff from run 5", "A second table",
                      "do not fetch, open or copy the closed change's code"):
            self.assertIn(words, said)
        for words in ("Another ticket's finding", "refs/agents/kept", "agent/issue-7", "https://", "0123abc", "def f()", "scripts/old.py"):
            self.assertNotIn(words, said)

    def test_what_was_open_and_the_files_and_tests_by_name(self):
        item = "Plane item: [ACME-7](https://plane.example/ACME-7/) (x)"
        files = [{"filename": "scripts/agentlib/planner.py", "status": "modified", "patch": "@@ -1 +1 @@\n+    return secret_shape()"},
                 {"filename": "tests/test_parser.py", "status": "added", "patch": "@@\n+    def test_the_empty_file(self):\n+        self.assertEqual(parse(''), [])\n-    def test_gone(self):\n def test_there_before():"},
                 {"filename": "docs/big.md", "status": "modified"}]
        said = self.ask(item, files=files, last="request_changes")
        for words in ("still open: It reads twice.", "asked earlier, not again since: The empty file is not covered.", "- scripts/agentlib/planner.py (modified)",
                      "- docs/big.md (modified)", "- tests/test_parser.py: test_the_empty_file"):
            self.assertIn(words, said)
        for words in ("secret_shape", "assertEqual", "test_gone", "test_there_before"):
            self.assertNotIn(words, said)
        many = self.ask(item, files=[{"filename": f"docs/{n}.md", "status": "added"} for n in range(100)])
        self.assertIn("(20 more)", many)
        self.assertIn("still open: It reads twice.", self.ask(item, files=GitHubError(502, "GET", "/x", "down"), last="request_changes"), "without the names")

    def test_only_the_engines_own_line_makes_it_so(self):
        item = "Plane item: [ACME-7](https://plane.example/ACME-7/) (x)"
        for kw in (dict(by="someone"), dict(ran=False), dict(klass="starts"), dict(move="builder"), dict(home="ACME-70"), dict(repo="app"), dict(issue=7), dict(fail=True)):
            self.assertEqual(self.ask(item, **kw), "", kw)
        self.assertEqual(self.ask("It is like ACME-7."), "", "a ticket that only mentions it")


if __name__ == "__main__":
    unittest.main()
