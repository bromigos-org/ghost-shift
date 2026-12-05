"""The business's goals (docs/goals.md): goals.md parsed strictly
(agentlib/goals.py), a change drafted from an edit (agentlib/goalsdraft.py),
policy.yml's decision for each provenance, the planner's actions, and act.py
drafting the pull request and merging it only on the owner's yes."""

import json
import os
import unittest
from datetime import date
from unittest import mock

import fake_github as fx
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)
from fake_github import NOW, FakeGitHub

import act
from agentlib import config, goals, goalsdraft, leadtickets, markers, planner, policy
from agentlib.github import ACTIONS_BOT

POLICY = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n')
LEAD_ISSUE = 90
MAIN = "e" * 40
TODAY = date(2026, 11, 30)
GOALS = """---
status: draft
owner: alice
quarter: 2026-Q4
reviewed: "2026-11-29"
---
# Goals

## North star
- G1: Ship reviewed changes end to end.
- G2: One product on every screen.

## Objectives
- O1 (G1): Schedules run on local models. Check: only two jobs use the subscription for a week.
- O2 (G2): The Command Center everywhere. Check: five surfaces show it from the store.

## Non-goals
- N1: No real money.

## Standing priorities
- P1: Safety holds.
"""


class Parses(unittest.TestCase):
    def test_the_shape(self):
        held = goals.parse(GOALS)
        self.assertEqual((held.status, held.owner, held.quarter, held.reviewed), ("draft", "alice", "2026-Q4", date(2026, 11, 29)))
        self.assertEqual([item.id for item in held.items()], ["G1", "G2", "O1", "O2", "N1", "P1"])
        self.assertEqual((held.objectives[0].goal, held.objectives[0].check), ("G1", "only two jobs use the subscription for a week."))
        self.assertEqual(goals.parse(goals.render(held)), held)

    def test_this_repositorys_goals_load(self):
        held = goals.load()
        if held is None:
            self.skipTest("this copy has no goals.md")
        cfg = own_business()
        self.assertIn(held.owner, cfg.allowed_actors)

    def test_what_is_refused(self):
        cases = {
            "an unknown key": GOALS.replace("owner: alice", "owner: alice\nmood: good"),
            "a status": GOALS.replace("status: draft", "status: final"),
            "a quarter": GOALS.replace("2026-Q4", "Q4"),
            "a stray line": GOALS.replace("## Non-goals", "Some prose.\n## Non-goals"),
            "a section twice": GOALS + "## Objectives\n- O3 (G1): x. Check: y\n",
            "a section missing": GOALS.replace("## Standing priorities\n- P1: Safety holds.\n", ""),
            "sections out of order": GOALS.replace("## Non-goals\n- N1: No real money.\n", "") + "## Non-goals\n- N1: No real money.\n",
            "a duplicate id": GOALS.replace("- G2:", "- G1:").replace("(G2)", "(G1)"),
            "a wrong letter": GOALS.replace("- N1:", "- P2:"),
            "an objective without a check": GOALS.replace(" Check: five surfaces show it from the store.", ""),
            "an objective naming no north star": GOALS.replace("(G2)", "(G7)"),
            "a north star naming a goal": GOALS.replace("- G2:", "- G2 (G1):"),
            "a comment": GOALS.replace("Safety holds.", "Safety <!-- hidden --> holds."),
            "too long": GOALS.replace("Safety holds.", "x" * 301),
            "no title": GOALS.replace("# Goals\n", ""),
            "no north star": GOALS.replace("- G1: Ship reviewed changes end to end.\n- G2: One product on every screen.\n", ""),
        }
        for what, text in cases.items():
            with self.assertRaises(goals.GoalsError, msg=what):
                goals.parse(text)


def edit(action="add", **more) -> str:
    return json.dumps({"goals_edit": 1, "action": action, **more})


class Drafts(unittest.TestCase):
    def make(self, body):
        return goalsdraft.make(goalsdraft.parse_edit(body), GOALS, TODAY)[1]

    def test_each_action_and_the_yes_it_carries(self):
        made = self.make(edit("add", section="objectives", text="Retro weekly.", check="a retro digest every Friday.", goal="G1"))
        self.assertEqual([o.id for o in made.objectives], ["O1", "O2", "O3"])
        self.assertEqual((made.status, made.reviewed), ("approved", TODAY), "a merged change is the owner's yes")
        made = self.make(edit("change", id="O2", check="six surfaces."))
        self.assertEqual(made.get("O2").check, "six surfaces.")
        made = self.make(edit("remove", id="N1"))
        self.assertEqual(made.non_goals, ())
        made = self.make(edit("approve"))
        self.assertEqual([i.text for i in made.items()], [i.text for i in goals.parse(GOALS).items()])
        self.assertEqual(made.status, "approved")
        self.assertEqual(self.make(edit("quarter", quarter="2027-Q1")).quarter, "2027-Q1")
        made = self.make(edit("add", section="priorities", text="Docs with every feature."))
        self.assertEqual(made.priorities[-1].id, "P2")

    def test_refusals(self):
        bad = [
            ("goals-invalid", edit("add", section="objectives", text="No check.")),
            ("goals-invalid", edit("add", section="priorities", text="x", check="y")),
            ("goals-invalid", edit("change", id="O1")),
            ("goals-invalid", edit("remove", id="G1")),
            ("goals-missing", edit("remove", id="O9")),
            ("goals-invalid", edit("explode")),
            ("goals-invalid", edit("approve", text="x")),
            ("goals-invalid", edit("quarter", quarter="next")),
            ("goals-invalid", json.dumps({"schedule_edit": 1})),
            ("goals-invalid", edit("add", section="objectives", text="x <!-- y -->", check="z", goal="G1")),
        ]
        for rule, body in bad:
            with self.assertRaises(goalsdraft.DraftError, msg=body) as raised:
                goalsdraft.make(goalsdraft.parse_edit(body), GOALS, TODAY)
            self.assertEqual(raised.exception.rule, rule, body)
        with self.assertRaises(goalsdraft.DraftError):
            goalsdraft.make(goalsdraft.parse_edit(edit("approve")), None, TODAY)


def request(n=1, action="approve", provenance="owner_verified", **changes) -> dict:
    base = {
        "request_id": (f"{n:x}" * 32)[:32], "business": "acme", "kind": "goal-change", "repo": "control", "title": "Goals: approve them",
        "body": edit(action), "paths": ["goals.md"], "size": 1,
        "source": {"intake_id": f"{n + 100:032x}", "provenance": provenance, "quote": "approve the goals"}, "agreement": "agreed",
        "decided_at": "2026-11-30T19:00:00Z",
    }
    base.update(changes)
    if provenance in policy.ANSWER_PROVENANCES:
        base["resolution"] = {"v": 1, "tenant": "acme", "request_id": "req_" + "0123456789abcdefghjkmnpqrs", "short_id": "Q-7", "version": 1,
                              "choice": "yes", "option_kind": "choose", "answered_by": "sub-1", "role": policy.ANSWER_PROVENANCES[provenance],
                              "via": "phone", "device": None, "answered_at": "2026-11-30T19:30:00Z",
                              "event": {"session_id": "ses_" + "0123456789abcdefghjkmnpqrs", "seq": 9}}
        base["sig"] = "ed25519:" + "A" * 86 + "=="
    return base


class Policy(unittest.TestCase):
    def check(self, req):
        return policy.check(req, fx.cfg(), POLICY, policy.Counters(today=TODAY))

    def test_only_the_owner_changes_the_goals(self):
        self.assertEqual(self.check(request()), ("propose", "goals.draft"))
        self.assertEqual(self.check(request(provenance="owner_direction")), ("propose", "goals.draft"))
        self.assertEqual(self.check(request(provenance="request_answer_owner")), ("start", "goals.merge"))
        self.assertEqual(self.check(request(provenance="request_answer_member")), ("propose", "goals.member"))
        self.assertEqual(self.check(request(source={"intake_id": "a" * 32, "provenance": "guest", "quote": "x"})), ("never", "goals-provenance"))
        # Any other goal-change is an ask kind, as before.
        other = request(repo="app", paths=["docs/x.md"])
        self.assertFalse(policy.is_goals_request(other, fx.cfg()))
        self.assertIn("goal-change", POLICY.ask_kinds)


def ledger_line(req, number, outcome, rule, draft=None, run=fx.TICK_RUN):
    return fx.comment(leadtickets.comment("control", number, req, outcome, rule, 1, run, "noted", draft), user=ACTIONS_BOT, at=fx.ago(minutes=30))


class Plans(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, *requests):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), lead={"requests": list(requests), "policy": POLICY, "policy_error": "", "autostart": True})

    def test_a_draft_then_the_yes_merges_it(self):
        (draft,) = [a for a in self.plan(request())["actions"] if a["type"] == "draft_schedule"]
        self.assertEqual((draft["outcome"], draft["rule"], draft["mode"]), ("propose", "goals.draft", "draft"))
        line = {"path": "goals.md", "sha256": "1" * 64, "branch": "goals-draft/11111111", "action": "approve"}
        self.gh.state_issue("Lead", LEAD_ISSUE, [ledger_line(request(), 41, "propose", "goals.draft", line)])
        (merge,) = [a for a in self.plan(request(2, provenance="request_answer_owner"))["actions"] if a["type"] == "merge_schedule"]
        self.assertEqual((merge["pr"], merge["branch"], merge["rule"]), (41, "goals-draft/11111111", "goals.merge"))


class Acts(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.branches[("control", "main")] = MAIN
        self.gh.contents[("control", MAIN, "goals.md")] = GOALS
        self.actor = act.Actor(fx.cfg(), None, self.gh, "main")
        patcher = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "LEAD_AUTOSTART": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def lines(self):
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        return leadtickets.lines(comments, ACTIONS_BOT)

    def test_draft_then_merge_only_that_file(self):
        req = request(action="add", body=edit("add", section="non_goals", text="No public product name yet."))
        self.actor.run({"actions": [{"type": "draft_schedule", "repo": "control", "request": req, "outcome": "propose", "rule": "goals.draft",
                                     "mode": "draft", "why": "asked"}]})
        (put,) = self.gh.did("put_file")
        self.assertEqual((put[2], put[3]), ("goals.md", "goals-draft/11111111"))
        self.assertIn("- N2: No public product name yet.", put[4])
        self.assertIn("status: approved", put[4])
        (pull,) = self.gh.did("create_pull")
        self.assertEqual(pull[2], "Goals add: non_goals")
        (written,) = self.lines()
        self.assertEqual((written["rule"], written["draft"]["path"], written["draft"]["branch"]), ("goals.draft", "goals.md", "goals-draft/11111111"))
        self.gh.files[("control", 40)] = [{"filename": "goals.md"}]
        self.actor.run({"actions": [{"type": "merge_schedule", "repo": "control", "request": request(2, provenance="request_answer_owner"),
                                     "outcome": "start", "rule": "goals.merge", "pr": 40, "sha256": written["draft"]["sha256"],
                                     "branch": written["draft"]["branch"], "action": "add", "draft_request": req["request_id"], "why": "yes"}]})
        (merged,) = self.gh.did("merge")
        self.assertEqual(merged[5], "Goals add (#40)")
        self.assertEqual((self.lines()[-1]["outcome"], self.lines()[-1]["rule"]), ("start", "goals.merge"))

    def test_a_pull_request_that_changes_more_never_merges(self):
        req = request()
        self.actor.run({"actions": [{"type": "draft_schedule", "repo": "control", "request": req, "outcome": "propose", "rule": "goals.draft",
                                     "mode": "draft", "why": "asked"}]})
        (written,) = self.lines()
        self.gh.files[("control", 40)] = [{"filename": "goals.md"}, {"filename": "policy.yml"}]
        self.actor.run({"actions": [{"type": "merge_schedule", "repo": "control", "request": request(2, provenance="request_answer_owner"),
                                     "outcome": "start", "rule": "goals.merge", "pr": 40, "sha256": written["draft"]["sha256"],
                                     "branch": written["draft"]["branch"], "action": "approve", "draft_request": req["request_id"], "why": "yes"}]})
        self.assertEqual(self.gh.did("merge"), [])
        self.assertEqual(self.lines()[-1]["rule"], "schedule-draft-changed")


if __name__ == "__main__":
    unittest.main()
