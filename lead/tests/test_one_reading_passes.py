"""One reading is not two, in the Lead's other second readings (ticket 4699;
docs/lead.md, "One reading is not two").

test_one_reading.py covers the owner's message, and test_triaging.py the
lead's lane, with the ChatGPT plan and Claude both used up and hive
answering for the frontier. These cover the same day in the goals pass, the
schedule pass and the size check's second look: the chain the Leads run
(lab-infra#1820, helm/lead frontierModels) is [lead-main,
copilot-claude-opus-5.5, hive]; both plans refuse in their own words, so the
gateway's last route, the lab's own model, answers. Its answer is never the
second reading: goals and jobs wait for a plan and are read again by
themselves at its reset, and the size check keeps the local answer as if no
second look were had. With the plans in, all three are unchanged.

The stand-in gateway is test_lead.py's: a usage limit is a 429 whose words
the real gateway passes on from the plan (agentlib/responses.py
`spent_for`, the same words test_one_reading.py uses), and each reply names
the route that answered, as the gateway's `model` field does.

    python3 -m unittest discover -s lead/tests -p test_one_reading_passes.py
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import lead  # noqa: E402
import test_goaling as G  # noqa: E402
import test_scheduling as S  # noqa: E402
import test_sizing as Z  # noqa: E402
from agentlib import responses  # noqa: E402
from test_lead import brief, reading  # noqa: E402

CHAIN = ["lead-main", "copilot-claude-opus-5.5", "hive"]
START = 1800000000.0
HOUR = 3600
SPENT = {"lead-main": "You have hit your usage limit. Try again in 60 minutes.",
         "copilot-claude-opus-5.5": "usage_limit_reached: try again in 120 minutes"}


class Chain:
    """The Leads' chain on a clock the test moves; `spend(marker)`: both plans refuse every request whose text has `marker`."""

    def chain_setup(self):
        self.now = [START]
        self.spent_on = None
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(frontier_models=CHAIN)))
        self.lead = self.make()

    def make(self, settings=None):
        settings = settings or self.settings
        ids = iter(f"{n:032x}" for n in range(1, 1000))
        now = self.__dict__.setdefault("now", [START])      # the bases' setUp makes one before chain_setup
        clock = lambda: now[0]  # noqa: E731
        gateway = lead.Gateway(settings, spent=responses.SpentRoutes("", clock=clock), sleep=lambda seconds: None)
        return lead.Lead(settings, gateway, lead.Broker(settings), lead.Log(settings.log_path, settings.max_log_bytes, self.lines.append),
                         clock=clock, new_id=lambda: next(ids))

    def spend(self, marker):
        said = self.frontier

        def frontier(model, body):
            if self.spent_on is not None and model in SPENT and self.spent_on in json.dumps(body):
                return 429, json.dumps({"error": {"message": SPENT[model]}})
            return said(model, body)
        self.spent_on = marker
        self.frontier = frontier

    def receipts(self, purpose):
        return [(e["model"], e["status"], e["response_model"]) for e in self.log_entries()
                if e["event"] == "model_response" and e["purpose"] == purpose]

    def outcomes(self):
        return [e for e in self.log_entries() if e["event"] == "outcome"]

    def waits_then_reads_again(self, purpose):
        """The pass with hive answering for the frontier, then the ChatGPT plan's reset: what each said."""
        first = self.process()
        self.assertEqual(self.receipts(purpose), [("lead-main", "unavailable", ""), ("copilot-claude-opus-5.5", "unavailable", ""), ("hive", "ok", "hive")],
                         "both plans used up: hive answered for the frontier")
        self.assertEqual((first["outcome"], self.taken), ("kept", []), "one reading drafts nothing")
        self.assertIn("one reading is not enough to act on", first["line"])
        self.assertIn("until a plan is back (about 1:00 AM Pacific)", first["line"], "lead-main's own reset, the sooner of the two")
        self.assertEqual((self.outcomes()[-1]["agreement"], self.outcomes()[-1]["waits_for"]), ("one-reading", "plan"))
        self.assertEqual(self.lead.plan_waits(), 1)
        self.now[0] = START + HOUR - 1
        self.assertIsNone(self.lead.due_plan_wait(), "not read again before the reset")
        # The ChatGPT plan is back: read again by itself, with two readings now.
        self.spent_on = None
        self.now[0] = START + HOUR + 1
        job = self.lead.due_plan_wait()
        self.assertIsNotNone(job, "picked up again at the plan's reset")
        again = self.lead.process(job)
        self.lead.plan_pass_done(job)
        return again


class GoalsOnOneReading(Chain, G.Goals):
    def setUp(self):
        super().setUp()
        self.chain_setup()
        # The Copilot plan's Claude route carries the instructions in the user's message (agentlib/responses.py `request_parts`).
        self.frontier = lambda model, body: (200, json.dumps(self.frontier_goal if "The business's goals today" in json.dumps(body)
                                                             else brief() if "write the brief" in json.dumps(body)
                                                             else reading(kind="goal-change", repo=None, paths=[], size=0)))

    def test_both_plans_spent_and_hive_answering_for_the_goals_waits_and_is_read_again_after_the_reset(self):
        self.spend("The business's goals today")
        again = self.waits_then_reads_again("goals")
        self.assertEqual(again["outcome"], "proposing", again)
        (request,) = self.taken
        self.assertEqual((request["kind"], request["agreement"]), ("goal-change", "agreed"))

    def test_two_models_of_different_families_are_unchanged(self):
        answer = self.process()
        self.assertEqual(answer["outcome"], "proposing", answer)
        self.assertEqual(self.receipts("goals"), [("lead-main", "ok", "lead-main")])
        self.assertEqual(self.taken[0]["agreement"], "agreed")
        self.assertEqual(self.lead.plan_waits(), 0)


class ScheduleOnOneReading(Chain, S.Jobs):
    def setUp(self):
        super().setUp()
        self.chain_setup()
        self.frontier = lambda model, body: (200, json.dumps(self.frontier_job if "scheduled jobs" in json.dumps(body)
                                                             else brief() if "write the brief" in json.dumps(body)
                                                             else reading(kind="schedule", repo=None, paths=[], size=0)))

    def test_both_plans_spent_and_hive_answering_for_the_job_waits_and_is_read_again_after_the_reset(self):
        self.spend("scheduled jobs")
        again = self.waits_then_reads_again("schedule")
        self.assertEqual(again["outcome"], "proposing", again)
        (request,) = self.taken
        self.assertEqual((request["kind"], request["agreement"]), ("schedule", "agreed"))

    def test_two_models_of_different_families_are_unchanged(self):
        answer = self.process()
        self.assertEqual(answer["outcome"], "proposing", answer)
        self.assertEqual(self.receipts("schedule"), [("lead-main", "ok", "lead-main")])
        self.assertEqual(self.taken[0]["agreement"], "agreed")
        self.assertEqual(self.lead.plan_waits(), 0)


class SizeSecondLookOnOneReading(Chain, Z.Sizing):
    def setUp(self):
        super().setUp()
        self.chain_setup()
        self.local = lambda body: (200, json.dumps(dict(json.loads(Z.answer("whole")), sure=False)))
        self.frontier = lambda model, body: (200, Z.answer("question", reason="Should the cache live in memory or on disk?"))

    def test_both_plans_spent_and_hive_answering_is_no_second_look(self):
        self.spend("TICKET")
        self.assertEqual(self.lead.sizing.pass_once(), 1)
        self.assertEqual(self.receipts("size"), [("lead-main", "unavailable", ""), ("copilot-claude-opus-5.5", "unavailable", ""), ("hive", "ok", "hive")])
        (sent,) = self.taken
        self.assertEqual((sent["decision"], json.loads(sent["body"])["by"]), ("whole", "local"),
                         "hive's 'question' is not a second look: the local answer stands")
        (looked,) = [e for e in map(json.loads, self.lines) if e.get("event") == "size_frontier"]      # the process's own log (Log.say)
        self.assertEqual((looked["local"], looked["frontier"]), ("whole", "none"))

    def test_two_models_of_different_families_are_unchanged(self):
        self.lead.sizing.pass_once()
        self.assertEqual(self.receipts("size"), [("lead-main", "ok", "lead-main")])
        (sent,) = self.taken
        self.assertEqual((sent["decision"], json.loads(sent["body"])["by"]), ("question", "frontier"))


def load_tests(loader, tests, pattern):
    """Only the cases above: their bases' own tests run in their own files."""
    suite = unittest.TestSuite()
    for case in (GoalsOnOneReading, ScheduleOnOneReading, SizeSecondLookOnOneReading):
        for name in loader.getTestCaseNames(case):
            if name in vars(case):
                suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
