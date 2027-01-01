"""A change to the goals through VECTOR (lead/goaling.py; docs/goals.md,
"Changing the goals"): both readings must agree on the change, read against
the goals the status feed carries, before anything is drafted; the draft is
a start request of kind `goal-change` for goals.md; the owner's card follows
the tick's `goals.draft`. Stand-in servers on 127.0.0.1 only."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import goaling  # noqa: E402
import lead  # noqa: E402
from test_lead import Base, brief, reading  # noqa: E402

GOALS = {"status": "draft", "quarter": "2026-Q4", "reviewed": "2026-11-29", "items": [
    {"id": "G1", "text": "Ship reviewed changes end to end."}, {"id": "G2", "text": "One product on every screen."},
    {"id": "O1", "text": "Schedules run on local models.", "goal": "G1", "check": "two jobs use the subscription."},
    {"id": "N1", "text": "No real money."}, {"id": "P1", "text": "Safety holds."}]}
TEXT = "Add an objective for the goals: a weekly retro of the engine, done when a retro digest lands every Friday."


def goal_reading(**changes) -> dict:
    base = {"action": "add", "section": "objectives", "id": None, "text": "A weekly retro of the engine.", "check": "a retro digest lands every Friday.",
            "goal": "G1", "quarter": None, "order": None}
    base.update(changes)
    return base


class Goals(Base):
    def setUp(self):
        super().setUp()
        self.local_goal = goal_reading()
        self.frontier_goal = goal_reading()
        self.goals = GOALS
        self.local = lambda body: (200, json.dumps(self.local_goal if "The business's goals today" in body["messages"][0]["content"]
                                                   else reading(kind="goal-change", repo=None, paths=[], size=0)))
        self.frontier = lambda model, body: (200, json.dumps(self.frontier_goal if "The business's goals today" in body["instructions"]
                                                             else brief() if "write the brief" in body["instructions"]
                                                             else reading(kind="goal-change", repo=None, paths=[], size=0)))

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "control_repo": "example-org/agents", "timezone": "UTC", "schedules": [], "goals": self.goals}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "feed": feed}]}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def process(self, text=TEXT, provenance="owner_verified"):
        return super().process(text, provenance)

    def test_an_agreed_change_is_a_goal_change_request_with_its_edit(self):
        answer = self.process()
        self.assertEqual(answer["outcome"], "proposing", answer)
        self.assertIn("add an objective: A weekly retro of the engine.", answer["line"])
        self.assertIn("nothing changes until you say yes", answer["line"])
        (request,) = self.taken
        self.assertEqual((request["kind"], request["repo"], request["paths"], request["size"], request["agreement"]),
                         ("goal-change", "agents", ["goals.md"], 1, "agreed"))
        self.assertEqual(json.loads(request["body"]), {"goals_edit": 1, "action": "add", "section": "objectives", "text": "A weekly retro of the engine.",
                                                       "check": "a retro digest lands every Friday.", "goal": "G1"})
        outcome = [e for e in self.log_entries() if e.get("event") == "outcome"][-1]
        self.assertEqual((outcome["kind"], outcome["paths"]), ("goal-change", ["goals.md"]), "what a follow-up of the owner's yes reuses")

    def test_he_puts_the_goals_in_order(self):
        said = goal_reading(action="order", section=None, text=None, check=None, goal=None, order=["O1", "G1"])
        self.local_goal, self.frontier_goal = said, dict(said)
        answer = self.process()
        self.assertEqual(answer["outcome"], "proposing", answer)
        self.assertIn("put the goals in this order: 1. ", answer["line"])
        self.assertEqual(json.loads(self.taken[-1]["body"]), {"goals_edit": 1, "action": "order", "order": ["O1", "G1"]})

    def test_two_orders_that_differ_draft_nothing(self):
        self.local_goal = goal_reading(action="order", section=None, text=None, check=None, goal=None, order=["O1", "G1"])
        self.frontier_goal = dict(self.local_goal, order=["G1", "O1"])
        self.assertEqual(self.process()["outcome"], "kept")

    def test_readings_that_disagree_draft_nothing(self):
        for change in ({"section": "priorities", "check": None, "goal": None}, {"goal": "G2"}, {"action": "remove", "section": None, "id": "O1", "text": None,
                                                                                               "check": None, "goal": None}):
            self.taken.clear()
            self.local_goal = goal_reading(**change)
            self.assertEqual((self.process()["outcome"], self.taken), ("kept", []), change)
        # Other wording is not a disagreement: the frontier's stands.
        self.local_goal = goal_reading(text="Weekly engine retro.")
        self.assertEqual(self.process()["outcome"], "proposing")

    def test_an_id_that_is_not_there_or_a_bad_shape_is_no_reading(self):
        for change in ({"action": "remove", "section": None, "id": "O9", "text": None, "check": None, "goal": None}, {"goal": "G7"},
                       {"check": None}, {"text": "x <!-- y -->"}):
            self.taken.clear()
            self.local_goal = self.frontier_goal = goal_reading(**change)
            self.assertEqual((self.process()["outcome"], self.taken), ("kept", []), change)

    def test_approve_and_without_goals(self):
        self.local_goal = self.frontier_goal = goal_reading(action="approve", section=None, text=None, check=None, goal=None)
        answer = self.process("The goals look right, approve them.")
        self.assertIn("approve the goals as they are", answer["line"])
        self.assertEqual(json.loads(self.taken[-1]["body"]), {"goals_edit": 1, "action": "approve"})
        self.goals = None
        self.taken.clear()
        self.assertEqual((self.process()["outcome"], self.taken), ("kept", []))

    def test_the_tick_s_draft_brings_the_owner_s_card_once(self):
        settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url="http://127.0.0.1:9", sessions_token_file=os.path.join(self.dir.name, "x"))))
        self.lead = self.make(settings)
        self.process()
        request_id = self.taken[-1]["request_id"]
        self.results = {"schema": 1, "results": [{"seq": 1, "request_id": request_id, "outcome": "propose", "rule": "goals.draft", "repo": "agents",
                                                  "issue": 14}], "next": 1}
        self.lead.poll_results()
        self.lead.poll_results()
        with open(settings.outbox_path, encoding="ascii") as handle:
            cards = [json.loads(line) for line in handle if '"request.opened"' in line]
        (card,) = cards
        payload = card["payload"]
        self.assertEqual(card["session"]["anchor"], f"lead:{request_id}")
        self.assertTrue(payload["question"].startswith("Goals: add an objective"))
        self.assertEqual(payload["scope"], "Merge the pull request #14 in agents: goals.md")
        self.assertEqual(([o["kind"] for o in payload["options"]], payload["eligible"]["roles"]), (["choose", "decline"], ["owner"]))
        self.assertNotIn("schedule", payload)
        self.assertIn("Drafted for your yes: the goals: add an objective", self.lead.earlier()[0])


class Parses(unittest.TestCase):
    def test_goals_of_the_feed(self):
        held = goaling.goals_of({"goals": GOALS})
        self.assertEqual(list(held["items"]), ["G1", "G2", "O1", "N1", "P1"])
        self.assertIsNone(goaling.goals_of({}))
        self.assertIn("- O1 (G1): Schedules run on local models.", goaling.listing(held))


if __name__ == "__main__":
    unittest.main()
