"""A protected file opened for a ticket is opened for writing only (control#7070, ticket 7193; CR-205).

tests/test_preflight_opened_here.py pins that the planner's pre-flight holds a
ticket no more, tick after tick, for a gated file VECTOR opened for it, and
still holds it for a file nobody opened or one opened only for another ticket.
This file follows the same ticket on to its pull request, with the business
switched to `review.gated_merge: two_approvals` and the real rule judging the
Reviews ledger (agentlib/approvals.py `pair`, through the planner's
`two_approvals`): no stand-in verdict. The opening lowers nothing: two
approvals of two families, neither the writer's, still decide; two of one
family, an approval by the writer's own family, or a refusal of the same
commit queue nothing. No network."""

import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, SHA, TIP, FakeGitHub

from agentlib import grants, planner, preflight

import test_unstick as tu
from test_approvals import BUSINESS, cfg, line

GATED = "scripts/agentlib/planner.py"
WHY = "The ticket is about the planner's own hold, which lives in that file."


class OpenedThenLanded(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo(fx.CONTROL)
        self.gh.trees = {fx.CONTROL: [GATED, "tests/test_parser.py"]}
        self.gh.add_issue(fx.CONTROL, 7, labels=("agent-ready",))
        self.gh.items[fx.CONTROL][-1].update(title="Wait an hour", body=f"Change `{GATED}` so it waits an hour.", user={"login": "mallory"},
                                             created_at=fx.ago(hours=5))
        self.gh.events[(fx.CONTROL, 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=2))]
        self.gh.state_issue("Grants", 90, [])

    def plan(self, c=None):
        policy = tu.pol()
        with mock.patch.object(planner._Planner, "merge_queue", lambda this, name: name == fx.CONTROL):
            return planner.build_plan(c or cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": [], "policy": policy, "autostart": True})

    @staticmethod
    def held(p):
        return [w["why"].split(":")[0] for w in p["waiting"] if w.get("number") == 7 and w["kind"] == preflight.WAIT_KIND]

    @staticmethod
    def acts(p, kind):
        return [a for a in p["actions"] if a["type"] == kind]

    def open_it(self):
        """VECTOR opens the file for this labelling (its Grants line, by=lead), and the pre-flight lets the ticket start."""
        p = self.plan()
        self.assertEqual(self.held(p), [GATED], "nothing opened it yet: held, with two approvals switched on too")
        epoch = next(e for e in p["unstick_queue"] if e["card"] == f"{fx.CONTROL}#7" and e["class"] == "needs_file")["open_epoch"]
        self.gh.comment_map[(fx.CONTROL, 90)].append(
            fx.comment(grants.line(fx.CONTROL, 7, epoch, GATED, fx.TICK_RUN, WHY, "lead"), user=ACTIONS_BOT, at=fx.ago(seconds=30)))
        p = self.plan()
        self.assertEqual(self.held(p), [])
        self.assertIn(7, [a["issue"] for a in self.acts(p, "work")])
        return epoch

    def landed(self, *lines):
        """The run the opening let start made pull request #12 on the gated file; its reviews are `lines`."""
        epoch = self.open_it()
        self.gh.add_pull(fx.CONTROL, 12, 7, labels=("agent",))
        self.gh.checks[(fx.CONTROL, SHA)] = [fx.check()]
        self.gh.run_ledger(fx.started(fx.CONTROL, 7, epoch=epoch, at=fx.ago(hours=1)))
        self.gh.state_issue("Reviews", 2, list(lines))
        self.gh.tips[fx.CONTROL] = TIP
        self.gh.searches = {f"repos/acme/control/compare/{TIP}...{SHA}": {"status": "ahead", "files": [{"filename": GATED}]}}
        return self.plan()

    @staticmethod
    def mine(**over):
        return line(issue=7, run=fx.work_run(fx.CONTROL, 7), **over)

    def test_two_families_neither_the_writers_queue_it(self):
        p = self.landed(self.mine())
        self.assertEqual(self.held(p), [], "still open for the ticket: no hold on the tick after")
        (merge,) = self.acts(p, "merge")
        self.assertEqual((merge["queue"], merge["approvals"], merge["writers"]), (True, [501], ["claude"]))
        self.assertIn("big-model (gpt)", merge["approved_by"])
        self.assertIn("other-model (gemini)", merge["approved_by"])

    def test_two_approvals_of_one_family_queue_nothing(self):
        p = self.landed(self.mine(model="spare-model", gate="big-model"))
        self.assertEqual(self.held(p), [])
        self.assertEqual(self.acts(p, "merge"), [], "gpt twice is one family: the opening does not make it two")
        self.assertTrue(any("only one model family (gpt) approved this exact commit" in w["why"] and "a person merges" in w["why"]
                            for w in p["waiting"] if w.get("number") == 12), p["waiting"])

    def test_an_approval_by_the_writers_own_family_does_not_count(self):
        p = self.landed(self.mine(model="claude-sonnet"))
        self.assertEqual(self.acts(p, "merge"), [])
        self.assertTrue(any("only one model family (gpt) approved this exact commit" in w["why"] and "a person merges" in w["why"]
                            for w in p["waiting"] if w.get("number") == 12), "claude wrote it: its claude reviewer is no seat")

    def test_a_refusal_of_the_same_commit_queues_nothing(self):
        p = self.landed(self.mine(), self.mine(cid=502, said="request_changes"))
        self.assertEqual(self.acts(p, "merge"), [])

    def test_with_the_switch_at_person_a_person_merges_it_though_it_was_opened(self):
        self.open_it()
        self.gh.add_pull(fx.CONTROL, 12, 7, labels=("agent",))
        self.gh.checks[(fx.CONTROL, SHA)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [self.mine()])
        self.gh.tips[fx.CONTROL] = TIP
        self.gh.searches = {f"repos/acme/control/compare/{TIP}...{SHA}": {"status": "ahead", "files": [{"filename": GATED}]}}
        p = self.plan(cfg(BUSINESS.replace("gated_merge: two_approvals", "gated_merge: person")))
        self.assertEqual(self.acts(p, "merge"), [])


if __name__ == "__main__":
    unittest.main()
