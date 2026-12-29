"""The weekly improvement check (agentlib/improvecheck.py; docs/shift-doctor.md,
"How we're improving: the weekly check"): it names the bottleneck that cost
the most hours in the last whole week, by the store's numbers, files its fix
on the lead's lane with the mark the store reads, and holds it until the
number has halved. The companies and numbers are made up."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from fake_github import NOW  # noqa: F401  (sets up the import path)

import ledgers_fetch
from agentlib import doctor, improvecheck, ledgerread, prompts

TAKEN = datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc)


def answer(publish=412.0, review=30.0, ci=50.0, older=(300.0, 380.0)):
    hours = [None] * 5 + [{"review": 10.0, "merge": 0.0, "pin": 0.0, "roll": 0.0, "publish": older[0]},
                          {"review": 20.0, "merge": 4.0, "pin": 6.0, "roll": 2.0, "publish": older[1]},
                          {"review": review, "merge": 5.0, "pin": 8.0, "roll": 1.0, "publish": publish}]
    return {"schema": 1, "metrics": {"ci_waited_h": {"all": [None] * 6 + [40.0, ci]}},
            "hours_by_step": {"all": hours}, "weeks": {"by_company": {"example-co": [{"from": "x", "to": "2026-12-18T08:00:00Z"}] * 8}}}


class Plan(unittest.TestCase):
    def test_the_worst_by_hours_is_named_with_its_target(self):
        entries, seen = improvecheck.plan(answer(), {}, TAKEN)
        (entry,) = entries
        self.assertEqual((entry["key"], entry["before"], entry["target"], entry["week_to"]), ("hours.publish", 412.0, 206.0, "2026-12-18T08:00:00Z"))
        self.assertEqual(seen, {"hours.publish": {"before": 412.0, "target": 206.0, "week_to": "2026-12-18T08:00:00Z", "filed_at": "2026-12-19T01:00:00Z"}})

    def runs(self, answers, seen=None, start=TAKEN):
        """The check over several runs, an hour apart, its state carried: each run's held keys and fingerprints."""
        out = []
        for n, found in enumerate(answers):
            entries, seen = improvecheck.plan(found, seen, start + timedelta(hours=n))
            findings = doctor.check_improving({"control_repo": "agents", "improving": {"answer": found, "entries": entries}})
            out.append({f.key: f.fingerprint for f in findings})
        return out, seen

    def test_one_ticket_while_it_holds_closing_only_after_passes_in_a_row(self):
        self.assertEqual(doctor.CLOSE_AFTER_PASSES, 2)
        runs, seen = self.runs([answer(), answer(publish=250.0), answer(publish=180.0), answer(publish=260.0), answer(publish=180.0), None,
                               answer(publish=150.0), answer(publish=140.0)])
        publish = "improving:hours.publish"
        self.assertEqual([publish in r for r in runs], [True, True, False, True, False, True, False, False],
                         "held, held, clearing, a rebound holds it, clearing, no number holds it, clearing, closed")
        self.assertEqual(len({r[publish] for r in runs if publish in r}), 1, "the same finding, so the same ticket, all the while")
        self.assertEqual(seen["hours.publish"], {"fixed_at": "2026-12-19T08:00:00Z"}, "fixed after two passes in a row: it rests")
        self.assertEqual(runs[-1], {}, "the week's worst is still the publish, resting: nothing else is named in its place")
        later, _seen = self.runs([answer(publish=20.0, ci=60.0)], seen, TAKEN + timedelta(hours=9))
        self.assertEqual(list(later[0]), ["improving:ci_waited_h"], "once CI waits are the worst, they are named")

    def test_a_resting_bottleneck_is_not_named_until_its_rest_is_over(self):
        seen = {"hours.publish": {"fixed_at": "2026-12-19T01:00:00Z"}}
        entries, kept = improvecheck.plan(answer(publish=400.0, ci=10.0), seen, TAKEN + timedelta(days=1))
        self.assertEqual((entries, kept), ([], seen))
        entries, _kept = improvecheck.plan(answer(publish=400.0, ci=10.0), seen, TAKEN + timedelta(days=improvecheck.REST_DAYS))
        self.assertEqual([e["key"] for e in entries], ["hours.publish"])

    def test_no_number_keeps_what_was_named_and_names_nothing_new(self):
        _entries, seen = improvecheck.plan(answer(), {}, TAKEN)
        kept, again = improvecheck.plan(None, seen, TAKEN)
        self.assertEqual(([e["key"] for e in kept], again), (["hours.publish"], seen))
        self.assertEqual(improvecheck.plan(None, {}, TAKEN), ([], {}))

    def test_small_waits_are_no_bottleneck_and_at_most_three_are_open(self):
        self.assertEqual(improvecheck.plan(answer(publish=5.0, review=3.0, ci=2.0, older=(1.0, 1.0)), {}, TAKEN)[0], [])
        full = {k: {"before": 100.0, "target": 1.0, "week_to": None, "filed_at": "x"} for k in ("hours.review", "hours.pin", "hours.merge")}
        entries, _seen = improvecheck.plan(answer(review=90.0), full, TAKEN)
        self.assertNotIn("hours.publish", [e["key"] for e in entries])

    def test_the_ticket_is_decision_ready_and_ends_with_the_mark_the_store_reads(self):
        entry = improvecheck.plan(answer(), {}, TAKEN)[0][0]
        text = improvecheck.body(entry, answer())
        for heading in ("## Why", "## The numbers", "## Done when", "## Size"):
            self.assertIn(heading, text)
        self.assertIn("206 hours", text)
        self.assertIn("300, 380, 412", text, "the weeks before it, oldest first")
        self.assertTrue(text.rstrip().endswith("-->"), "the mark last")
        found = json.loads(text[text.index("<!-- improving ") + 15:text.rindex(" -->")])
        self.assertEqual(found, {"metric": "hours.publish", "before": 412.0, "week_to": "2026-12-18T08:00:00Z"})

    def test_the_mark_survives_filing_and_nothing_else_does(self):
        import schedule as schedule_steps
        entry = improvecheck.plan(answer(), {}, TAKEN)[0][0]
        filed = schedule_steps.filed_text("Text with <!-- a fake marker --> and @someone.\n\n" + improvecheck.body(entry, answer()))
        self.assertEqual(filed.count("<!--"), 1, "the fake marker is neutralised; the check's mark is kept")
        self.assertNotIn("@someone", filed)
        found = json.loads(filed[filed.index("<!-- improving ") + 15:filed.rindex(" -->")])
        self.assertEqual(found, {"metric": "hours.publish", "before": 412.0, "week_to": "2026-12-18T08:00:00Z"})
        self.assertEqual(improvecheck.split_mark("a model's text <!-- improving {\"metric\": \"anything\"} -->"),
                         ("a model's text <!-- improving {\"metric\": \"anything\"} -->", ""))
        self.assertEqual(improvecheck.split_mark(improvecheck.mark(entry) + " and more")[1], "", "only at the very end")
        self.assertEqual(schedule_steps.filed_text("plain <!-- x -->"), prompts.neutralise("plain <!-- x -->"))

    def test_the_target_is_exactly_half(self):
        entry = improvecheck.plan(answer(publish=25.5, review=1.0, ci=1.0, older=(1.0, 1.0)), {}, TAKEN)[0][0]
        self.assertEqual(entry["target"], 12.75)
        held, _seen = improvecheck.plan(answer(publish=12.8, review=1.0, ci=1.0, older=(1.0, 1.0)), {"hours.publish": {k: entry[k] for k in ("before", "target", "week_to", "filed_at")}}, TAKEN)
        self.assertEqual([e["key"] for e in held], ["hours.publish"], "12.8 is not yet half of 25.5")
        self.assertIn("at most 12.75 hours (half of 25.5 hours)", improvecheck.body(entry, answer(publish=25.5)), "the words say the exact numbers")


class Check(unittest.TestCase):
    def test_one_ticket_on_the_leads_lane(self):
        entries, _seen = improvecheck.plan(answer(), {}, TAKEN)
        (finding,) = doctor.check_improving({"control_repo": "agents", "improving": {"answer": answer(), "entries": entries}})
        self.assertEqual((finding.key, finding.action, finding.repo, finding.lane, finding.check), ("improving:hours.publish", "ticket", "agents", "lead", "improving"))
        self.assertEqual(finding.ticket_title, "Work waits for the publish 412 hours a week: halve it")
        self.assertEqual(finding.facts, {"metric": "hours.publish", "named": "2026-12-19"}, "the same ticket all the while it holds")
        self.assertIn("improving", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("improving", [name for name, _fn in doctor.CHECKS])
        self.assertEqual(doctor.check_improving({"control_repo": "agents"}), [])


class Fetch(unittest.TestCase):
    def test_the_ledgers_file_carries_it_for_the_doctor(self):
        with tempfile.TemporaryDirectory() as where:
            path = os.path.join(where, "ledgers.json")
            with open(path, "w") as out:
                json.dump({"schema": 2, "run": 7, "job": "ledgers", "ledgers": {}, "improving": answer() | {"metrics": {}}}, out)
            self.assertEqual(ledgerread.improving(path, 7)["schema"], 1)
            self.assertIsNone(ledgerread.improving(path, 8), "another run's file")
            self.assertIsNone(ledgerread.improving("", 7))
        self.assertEqual(ledgers_fetch.IMPROVING_ROUTE, "/v1/sessions/improving/read")


if __name__ == "__main__":
    unittest.main()
