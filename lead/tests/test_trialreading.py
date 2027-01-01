"""A second reader nobody has measured yet (lead/trialreading.py; docs/lead.md, "A reader on trial"; 2026-12-23).

    python3 -m unittest discover -s lead/tests -p test_trialreading.py
"""

import json
import unittest

import test_one_reading as O
import lead
from test_lead import TEXT, reading

HYDROGEN = "gemini-4-hydrogen"
CHAIN = ["lead-main", "copilot-claude-opus-5.5", HYDROGEN, "hive"]
START, HOUR = O.START, O.HOUR


class OnTrial(O.OneReading):
    for _name in [n for n in vars(O.OneReading) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        self.answering[HYDROGEN] = "gemini/gemini-4-hydrogen"
        self.its = reading()
        self.settings = self.with_settings()
        self.lead = self.make()

    def with_settings(self, **more):
        return lead.parse_settings(json.dumps(self.settings_dict(**{"frontier_models": CHAIN, "only_for": {HYDROGEN: ["reading"]}, "on_trial": [HYDROGEN], **more})))

    def chain_frontier(self, model, body):
        if model == HYDROGEN:
            return 200, json.dumps(self.its)
        return super().chain_frontier(model, body)

    def trials(self, lines=None):
        return [e for e in map(json.loads, lines or self.lines) if e.get("event") == "trial_reading"]

    def test_what_it_agrees_to_is_a_proposal_that_says_what_was_understood(self):
        answer = self.process()
        self.assertEqual(answer["outcome"], "proposing", answer)
        (request,) = self.taken
        self.assertEqual(request["agreement"], "one-reading", "never taken for agreement, so nothing starts")
        self.assertIn(f"I understood it as work in {request['repo']}, done when: ", answer["line"])
        self.assertIn("not measured yet, so nothing starts without your yes", answer["line"])
        self.assertNotIn("looked urgent", answer["line"])
        self.assertEqual([(e["result"], e["model"], e["filed"]) for e in self.trials()], [("agreed", HYDROGEN, True)])

    def test_what_they_differ_on_waits_for_a_measured_model(self):
        for its in (reading(kind="feature"), reading(intent="statement", kind=None, repo=None, title=None, quote=None, paths=[], size=0)):
            with self.subTest(its["intent"]):
                self.its = its
                answer = self.process()
                self.assertEqual((answer["outcome"], self.taken), ("kept", []))
                self.assertIn("until a plan is back (about 1:00 AM Pacific)", answer["line"], "not read again by the one on trial")
        self.assertEqual({e["result"] for e in self.trials()}, {"split"})

    def test_a_kind_with_a_path_of_its_own_waits(self):
        its = reading(kind="ticket", repo=None, paths=[], size=0)
        self.its = its
        self.local = lambda *_a: json.dumps(its)
        self.assertFalse(self.lead.trials.agree(its, its, ("ticket",)))
        self.assertFalse(self.lead.trials.agree(reading(kind="ticket"), reading(kind="ticket"), ("ticket",)))
        self.assertTrue(self.lead.trials.agree(reading(), reading(), ("ticket",)))
        self.assertFalse(self.lead.trials.agree(None, reading(), ("ticket",)))

    def test_a_measured_model_that_has_room_counts_as_before(self):
        self.spent_plans.clear()
        self.assertEqual(self.process()["outcome"], "starting")
        self.assertEqual((self.taken[0]["agreement"], self.trials()), ("agreed", []))

    def test_off_trial_it_counts_fully(self):
        self.lead = self.make(self.with_settings(on_trial=[]))
        self.assertEqual(self.process()["outcome"], "starting")

    def test_a_substitute_under_its_name_is_one_reading_and_no_trial(self):
        self.answering[HYDROGEN] = "hive"
        self.assertEqual((self.process()["outcome"], self.trials()), ("kept", []))

    def test_it_is_compared_once_when_a_plan_is_back_and_after_a_restart(self):
        self.process()
        self.assertFalse(self.lead.trials.compare(), "no measured model has room")
        self.lead = self.make()
        self.now[0] = START + HOUR + 1
        self.spent_plans.pop("lead-main")
        self.its = reading(kind="feature")
        self.assertTrue(self.lead.trials.compare())
        said = self.trials()[-1]
        self.assertEqual((said["result"], said["differs"], said["model"], said["against"], said["compared"], said["same"]),
                         ("same", [], HYDROGEN, "chatgpt/gpt-6.3-astra", 1, 1), "with what it said then, not what it would say now")
        self.assertFalse(self.lead.trials.compare())
        self.assertEqual((self.make().trials.waiting, self.make().trials.compared), ({}, 1), "nor after another restart")
        self.assertNotIn(TEXT[:30], "".join(line for line in self.lines if "trial_reading" in line), "the message is not said in the log")

    def test_it_is_compared_as_if_read_then(self):
        def read():
            return [b for b in (s["body"].decode() for s in self.gateway.seen) if "OWNER MESSAGE" in b and "write the brief" not in b]
        self.lead.process(lead.Job("d" * 32, TEXT, "owner_verified", "matrix", "$event", lead.utc(START)))
        before = len(read())
        self.now[0] = START + 3 * 86400
        self.spent_plans.clear()
        self.assertTrue(self.lead.trials.compare())
        self.assertGreater(len(read()), before)
        self.assertFalse([b for b in read() if "The message was written on" in b], "three days later, read as on that day")

    def test_the_fields_that_differ_are_named(self):
        self.its = reading(kind="feature")
        self.process()
        self.now[0] = START + HOUR + 1
        self.spent_plans.pop("lead-main")
        self.assertTrue(self.lead.trials.compare())
        self.assertEqual((self.trials()[-1]["result"], self.trials()[-1]["differs"], self.trials()[-1]["same"]), ("differs", ["kind"], 0))

    def test_a_measured_model_that_does_not_answer_is_asked_again_half_an_hour_later(self):
        self.process()
        self.now[0] = START + HOUR + 1
        self.spent_plans.pop("lead-main")
        plain, self.frontier = self.frontier, lambda model, body: (500, "{}")
        self.assertFalse(self.lead.trials.compare())
        self.frontier = plain
        self.assertFalse(self.lead.trials.compare(), "not in a row")
        self.now[0] += 1801
        self.assertTrue(self.lead.trials.compare())

    def test_a_measured_model_paid_for_by_the_answer_is_not_bought_for_it(self):
        self.process()
        neon = "gemini-4-neon"
        self.lead = self.make(self.with_settings(frontier_models=[*CHAIN[:2], neon, *CHAIN[2:]], only_for={neon: ["reading"], HYDROGEN: ["reading"]}))
        before = len(self.gateway.seen)
        self.lead.trials.lead.gateway.spent.until.update({m: START + 9 * HOUR for m in CHAIN[:2]})
        self.assertTrue(self.lead.gateway.other_family_has_room("reading"))
        self.assertFalse(self.lead.trials.compare())
        self.assertEqual(len(self.gateway.seen), before, "nothing asked")

    def test_the_first_ten_are_compared(self):
        job = lead.Job("e" * 32, TEXT, "owner_verified", "matrix", "$event")
        for n in range(12):
            job.intake_id = f"{n:032x}"
            self.lead.trials.keep(job, HYDROGEN, reading(), reading(), True)
        self.assertEqual((len(self.lead.trials.waiting), len(self.make().trials.waiting)), (10, 10))

    def test_only_a_model_held_to_reading_can_be_on_trial(self):
        for only_for, on_trial in (({}, [HYDROGEN]), ({HYDROGEN: ["reading", "triage"]}, [HYDROGEN]), ({HYDROGEN: ["reading"]}, HYDROGEN),
                                   ({HYDROGEN: ["reading"]}, ["lead-main"])):
            with self.subTest(only_for=only_for, on_trial=on_trial), self.assertRaises(lead.SettingsError):
                self.with_settings(only_for=only_for, on_trial=on_trial)


if __name__ == "__main__":
    unittest.main()
