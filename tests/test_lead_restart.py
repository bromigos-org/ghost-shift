"""A founder's "restart GS-n" to VECTOR: the lead's
request of kind `restart` names the session and its ticket (`org/repo#n`,
as the session store shows it); the tick starts that stuck ticket again,
fresh, once, exactly as an owner's "try again" on its card: Act writes its
Choices line, then the start label off and on as the bot, so the next tick
starts it with every check a fresh labelling gets. No network.

    python3 -m unittest discover -s tests -v
"""

import unittest

import fake_github as fx
import test_triage as tt
from fake_github import NOW, FakeGitHub

import act
from agentlib import choices, planner, policy as policies
from agentlib.github import ACTIONS_BOT

RID = "c" * 32
HOUR = "20261127T19"


def restart_request(ticket="acme/app#7", session="GS-41", request_id=RID, **changes) -> dict:
    repo, number = ticket.split("/", 1)[1].split("#")
    base = {"request_id": request_id, "business": "acme", "kind": "restart", "repo": repo, "title": f"Restart {session} ({ticket})",
            "body": f"A founder asked VECTOR to restart {session}, the session of {ticket}.", "paths": [], "size": 1,
            "source": {"intake_id": "f" * 32, "provenance": "lead_restart", "quote": f"restart {session}"}, "agreement": "agreed",
            "decided_at": "2026-11-27T19:30:00Z", "target": "restart", "key": f"restart/{repo}#{number}/{HOUR}", "decision": "restart",
            "session": session, "ticket": ticket}
    base.update(changes)
    return base


class Shape(unittest.TestCase):
    def test_the_request_is_strict(self):
        made = restart_request()
        self.assertEqual(policies.parse_request(made), made)
        for bad in (dict(made, key=f"restart/app#8/{HOUR}"), dict(made, repo="other"), dict(made, ticket="acme/app"), dict(made, session="ses_x"),
                    dict(made, decision="start"), dict(made, paths=["src/x.py"]), dict(made, target="unstick"),
                    dict(made, source={**made["source"], "provenance": "owner_verified"}), {k: v for k, v in made.items() if k != "ticket"}):
            with self.assertRaises(policies.RequestError, msg=str(bad)[:120]):
                policies.parse_request(bad)
        with self.assertRaises(policies.PolicyError):
            policies.parse(tt.POLICY.replace("kinds: [feature-large, release, migration, follow-up]", "kinds: [feature-large, release, restart]"))

    def test_one_request_one_choice_id(self):
        cid = choices.restart_id(RID)
        self.assertEqual(cid, choices.restart_id(RID))
        self.assertNotEqual(cid, choices.restart_id("d" * 32))
        text = choices.comment(cid, "retry", "app", 7, fx.TICK_RUN, None, None, choices.LINES["retry"])
        (found,) = choices.lines([{"user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5), "updated_at": fx.ago(minutes=5), "body": text}],
                                 ACTIONS_BOT)
        self.assertEqual(found["id"], cid, "of the store's id shape, so its line reads like any choice's")


class Deciding(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, *requests):
        policy = tt.policy()
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": policy, "autostart": True})

    def test_a_stuck_ticket_is_started_again_as_an_owners_try_again(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-stuck"))
        p = self.plan(restart_request())
        (a,) = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertEqual((a["repo"], a["issue"], a["kind"], a["choice_id"], a["session"]), ("app", 7, "retry", choices.restart_id(RID), "GS-41"))
        self.assertEqual([r for r in p["lead_results"] if r["request_id"] == RID], [], "answered once its line is there")
        self.assertEqual(p["choice_outcomes"], [], "no card choice to answer")

    def test_once_its_line_is_there_it_is_answered_and_not_done_twice(self):
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        at = fx.ago(minutes=5)
        self.gh.state_issue("Choices", 30, [{"user": {"login": ACTIONS_BOT}, "created_at": at, "updated_at": at,
                                             "body": choices.comment(choices.restart_id(RID), "retry", "app", 7, fx.TICK_RUN, None, None,
                                                                     choices.LINES["retry"])}])
        p = self.plan(restart_request())
        self.assertFalse([a for a in p["actions"] if a["type"] == "choice"])
        self.assertIn({"request_id": RID, "outcome": "start", "rule": "restart", "repo": "app", "issue": 7}, p["lead_results"])

    def test_what_is_refused_says_why(self):
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        cases = {"other/app#7": ("restart.other-business", "", 0), "acme/elsewhere#7": ("restart.not-ours", "elsewhere", 0),
                 "acme/app#99": ("restart.closed", "app", 99), "acme/app#7": ("restart.not-stuck", "app", 7)}
        for ticket, (rule, repo, issue) in cases.items():
            p = self.plan(restart_request(ticket=ticket))
            self.assertFalse([a for a in p["actions"] if a["type"] == "choice"], ticket)
            self.assertIn({"request_id": RID, "outcome": "never", "rule": rule, "repo": repo, "issue": issue}, p["lead_results"], ticket)


class Acting(unittest.TestCase):
    def test_the_line_first_then_the_label_and_vectors_words(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        actor = act.Actor(fx.cfg(), gh, gh, "main")
        actor.choice({"type": "choice", "repo": "app", "issue": 7, "choice_id": choices.restart_id(RID), "kind": "retry", "brief": None,
                      "labels": ["agent-ready", "agent-stuck"], "coordinator": "", "session": "GS-41"})
        comments = [str(e) for e in gh.log if e[0] == "comment"]
        self.assertIn("agent-choice", comments[0], "the ledger line before any label")
        self.assertTrue(any("Started again by a founder through VECTOR (GS-41)" in c for c in comments))
        kinds = [e[0] for e in gh.log]
        self.assertLess(kinds.index("remove_label"), kinds.index("add_labels"))
        self.assertEqual(actor.choice_outcomes, [], "no card choice to answer")


if __name__ == "__main__":
    unittest.main()
