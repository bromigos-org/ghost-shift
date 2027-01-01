"""What a run published before its ticket moved to the lab forge still proves that commit (agentlib/effectivescope.py `check_published`).
A ticket the lead narrowed is reviewed only when its commit was published for that very "Done when", and the mark saying so has GitHub's number."""
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, CONTROL, FakeGitHub

import test_effective_scope as tes
from agentlib import effectivescope, markers, runtime, unstick
from agentlib.github import GitHubError
from test_moved_numbers import FIRST, at_home


class Proven(unittest.TestCase):
    """What was published counts for its whole commit and for the ticket that moved from that number, as the store says it. The day of
    the move 31 finished changes stayed behind; 9 of the first 13 were of tickets the lead had narrowed."""
    TITLE, BODY, NOW_AT, EPOCH = "Lookup", "Original integration", FIRST + 7, "20261127T190000Z"
    TASK = markers.task_hash(TITLE, BODY)

    def setUp(self):
        self.enterContext(mock.patch.object(runtime, "now", return_value=fx.NOW))       # a reader looks at this month and the last: the ledgers here are November's
        self.gh, self.cfg = FakeGitHub(), fx.cfg()
        self.gh.add_repo("app")
        self.gh.add_repo(CONTROL)
        self.gh.add_issue("app", self.NOW_AT, user=BOT, labeled_at=fx.ago(minutes=40))      # labelled again on the day of the move
        self.gh.items["app"][-1].update(title=self.TITLE, body=self.BODY, created_at=fx.ago(hours=9))
        fx.register(123, "tick.yml", created="2026-11-27T18:55:00Z", updated="2026-11-27T18:59:00Z")
        fx.register(334, "work.yml", "work app#7 new a1", created="2026-11-27T19:01:00Z")
        fx.register(335, "work.yml", "work app#8 new a1", created="2026-11-27T19:01:00Z")
        self.inputs = {"repo": "app", "issue": self.NOW_AT, "epoch": self.EPOCH, "task_hash": self.TASK}
        self.away = ()
        self.narrowed()
        self.published()

    def narrowed(self, *more):
        self.gh.state_issue("Unstick", 90, [tes.decision(at="2026-11-27T18:58:00Z", task_hash=self.TASK), *more])

    def mark(self, number=7, sha=fx.SHA, run=334):
        """What the run wrote down when it published: before the move, under GitHub's number."""
        inputs = {**self.inputs, "issue": number}
        with mock.patch.object(effectivescope, "_decisions", lambda *_a: unstick.lines([dict(row, body=row["body"].replace("app#7", f"app#{number}"))
                                                                                       for row in self.gh.comment_map[(CONTROL, 90)]], ACTIONS_BOT)):
            scope = effectivescope.resolve(self.gh, self.cfg, inputs)
        return fx.comment(effectivescope.publication_marker(inputs, scope, sha, run), user=ACTIONS_BOT, at=fx.ago(minutes=20))

    def published(self, **over):
        self.gh.state_issue("Reviews", 91, [self.mark(**over)])

    def client(self):
        return at_home(self.gh, self.away, app=(7,))

    def check(self, **inputs):
        gh, inputs = self.client(), {**self.inputs, **inputs}
        scope = effectivescope.resolve(gh, self.cfg, inputs)
        effectivescope.check_published(gh, self.cfg, inputs, fx.SHA, scope)
        return scope

    def test_its_commit_stands_for_the_narrowing_it_was_published_for(self):
        old = self.mark()["body"]
        scope = self.check()
        self.assertEqual(scope.done_when, "Exact path matches pass")
        self.assertFalse(scope.covers(old.split("digest=")[1].split()[0]), "it proves the commit alone, never a verdict or saved work")

    def test_another_commit_does_not(self):
        self.published(sha=fx.SHA2)
        with self.assertRaises(effectivescope.ScopeError):
            self.check()

    def test_nor_a_proof_of_a_ticket_that_did_not_move(self):
        for number, run in ((8, 335), (8, 334), (7, 335)):
            with self.subTest(number=number, run=run):
                self.published(number=number, run=run)
                with self.assertRaises(effectivescope.ScopeError):
                    self.check()

    def test_nor_for_a_ticket_made_here(self):
        self.narrowed(dict(tes.decision(at="2026-11-27T18:58:00Z", task_hash=self.TASK)))
        self.gh.comment_map[(CONTROL, 90)][-1]["body"] = self.gh.comment_map[(CONTROL, 90)][-1]["body"].replace("app#7", "app#100300")
        with self.assertRaises(effectivescope.ScopeError):
            self.check(issue=100300)

    def test_unreadable_origins_refuse(self):
        self.away = ("app",)
        with self.assertRaises(GitHubError):
            self.check()
        with self.assertRaises(GitHubError):
            effectivescope.published(self.client(), self.cfg, self.inputs, fx.SHA)


if __name__ == "__main__":
    unittest.main()
