"""Send-backs by cause (agentlib/refusals.py; docs/how-it-works.md,
"Refusals by cause"): each send-back of the Reviews ledger gets one cause,
the retro counts them, and a cause of the system's own checks that recurs in
a repository becomes a rule, in the system's own words, in the next writer's
brief there. Business-neutral: made-up fixtures only."""
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import markers, refusals, retro

NOW = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)


def entry(verdict="request_changes", error="", engine="gate", reasons=(), repo="app", days=1):
    return markers.ReviewEntry(repo, 7, "a" * 40, verdict, "medium", error=error, reasons=list(reasons), at=NOW - timedelta(days=days), engine=engine)


class Causes(unittest.TestCase):
    def test_each_send_back_has_one_cause(self):
        cases = [(entry(), "gate"), (entry(engine="second"), "second"), (entry(error="tests", engine="checks"), "tests"),
                 (entry(error="standins"), "standins"),
                 (entry(error="checks", reasons=["too large: split the task (1400 changed lines; the limit is 1000)"]), "size"),
                 (entry(error="checks", reasons=["it changes tests/test_parser.py, a protected file"]), "protected"),
                 (entry(error="checks", reasons=["the change adds a string shaped like a credential"]), "secret"),
                 (entry(error="checks", reasons=[f"{markers.UNCHANGED_SENDBACK} abcdef1 was sent back (gate, round 2)"]), "unchanged"),
                 (entry(error="checks", reasons=["the commit is not the bot's"]), "checks"),
                 (entry(verdict="approve"), ""), (entry(verdict="unavailable"), "")]
        for found, want in cases:
            self.assertEqual(refusals.cause(found), want, found.reasons)

    def test_the_retro_counts_them_and_names_what_recurs(self):
        entries = [entry(error="tests") for _ in range(3)] + [entry(), entry(engine="second"), entry(error="tests", repo="site"),
                                                               entry(error="tests", days=30)]
        found = refusals.measure(entries, NOW)
        self.assertEqual((found["total"], found["by_cause"]), (6, {"gate": 1, "second": 1, "tests": 4}))
        self.assertEqual(found["by_repo"]["site"], {"tests": 1})
        self.assertEqual(found["recurring"], [{"repo": "app", "cause": "tests", "count": 3}], "the gate's own findings recur as headings instead")
        text = retro.render(retro.compute([], entries, {}, "bot", NOW))
        self.assertIn("| Send-backs by cause | 6: gate 1, second 1, tests 4 (recurring, now a rule in the brief: tests in app 3) |", text)

    def test_a_recurring_cause_becomes_a_rule_in_the_brief_of_that_repository_only(self):
        entries = [entry(error="tests") for _ in range(3)] + [entry(error="standins") for _ in range(4)] + [entry() for _ in range(9)]
        rules = refusals.brief(entries, "app", NOW)
        self.assertEqual(len(rules), 2)
        self.assertTrue(rules[0].startswith(refusals.RULES["standins"]) and rules[0].endswith("(4 changes here were sent back for this in 14 days.)"))
        self.assertTrue(rules[1].startswith(refusals.RULES["tests"]))
        self.assertEqual(refusals.brief(entries, "site", NOW), [])
        self.assertEqual(refusals.brief(entries[:2], "app", NOW), [], "twice is not yet a pattern")


if __name__ == "__main__":
    unittest.main()
