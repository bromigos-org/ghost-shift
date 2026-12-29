"""The lead's question budget in its intake and its answer (ticket 976,
ticket 1316; docs/lead.md, "Open points, within a question budget").

    python3 -m unittest discover -s lead/tests -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_lead import GITHUB_SHAPED, REPOS, Base, brief, reading, ticket_reading  # noqa: E402  (puts lead/ on the path too)

import lead  # noqa: E402


OPEN = [{"id": "scope", "question": "Only the parser, or every reader of empty files too?", "assumption": "only the parser"},
        {"id": "keep-errors", "question": "Should empty input still log a warning?", "assumption": "it logs nothing"},
        {"id": "release", "question": "Ship it in the next release or right away?", "assumption": "the next release"},
        {"id": "backport", "question": "Backport the fix to the 2.x line?", "assumption": "no backport"}]


class QuestionBudgets(Base):
    """ticket 976, ticket 1316: the lead goes ahead under stated assumptions
    and asks at most one to three questions per job, never one it already
    asked about the same work; the answer says what it assumed and what it
    did not ask."""

    def open_reading(self, points=OPEN, **changes):
        self.local = lambda body: (200, json.dumps(reading(**changes)))
        self.frontier = lambda model, body: (200, json.dumps(brief() if "write the brief" in body["instructions"] else reading(open=points, **changes)))

    def test_a_job_states_its_assumptions_and_asks_one_to_three_questions(self):
        self.open_reading()
        answer = self.process()
        line = answer["line"]
        self.assertEqual(answer["outcome"], "starting", "a clear, reversible step goes ahead")
        self.assertIn("Assuming: only the parser; it logs nothing; the next release; no backport.", line)
        self.assertIn("Asking: (1) Only the parser, or every reader of empty files too? (2) Should empty input still log a warning? "
                      "(3) Ship it in the next release or right away?", line)
        self.assertNotIn("Backport", line, "the fourth question is past the budget")
        self.assertIn("Not asked: 1 more point(s)", line)
        self.assertLessEqual(len(line), 600, "within the store's line")
        body = self.taken[-1]["body"]
        self.assertIn("The lead went ahead on these assumptions, and asked the owner about the open ones: only the parser; it logs nothing", body)
        outcome = [e for e in self.log_entries() if e["event"] == "outcome"][-1]
        self.assertEqual([key.split(":")[1] for key in outcome["asked"]], ["scope", "keep-errors", "release"])

    def test_the_cap_is_the_settings(self):
        self.lead = self.make(lead.parse_settings(json.dumps(self.settings_dict(question_cap=1))))
        self.open_reading()
        line = self.process()["line"]
        self.assertIn("Asking: (1) Only the parser, or every reader of empty files too?", line)
        self.assertNotIn("(2)", line)
        self.assertIn("Not asked: 3 more point(s)", line)
        for bad in (0, 4, 2.5, True, "2"):
            with self.assertRaises(lead.SettingsError, msg=bad):
                lead.parse_settings(json.dumps(self.settings_dict(question_cap=bad)))

    def test_a_question_asked_about_the_same_work_is_not_asked_again(self):
        self.open_reading()
        self.process()
        line = self.process()["line"]
        self.assertNotIn("Only the parser, or every reader", line, "he was asked that already: its assumption stands")
        self.assertIn("Asking: (1) Backport the fix to the 2.x line?", line)
        self.assertIn("Assuming: only the parser", line)
        # A restart reads what was asked back from the log.
        self.lead = self.make()
        self.assertNotIn("Asking:", self.process()["line"])
        # Other work is asked about afresh.
        self.open_reading(title="Fix the tokenizer on tabs")
        self.assertIn("(1) Only the parser, or every reader", self.process()["line"])

    def test_a_clear_job_asks_nothing(self):
        self.open_reading(points=[])
        line = self.process()["line"]
        self.assertNotIn("Assuming", line)
        self.assertNotIn("Asking", line)
        self.assertNotIn("assumptions", self.taken[-1]["body"])

    def test_an_unclear_repository_is_the_first_question(self):
        self.open_reading(repo=None)
        answer = self.process()
        self.assertEqual((answer["outcome"], self.taken), ("noted", []))
        self.assertIn("so nothing was filed", answer["line"])
        self.assertIn("Assuming: nothing is filed until you say which", answer["line"])
        self.assertIn("Asking: (1) Which repository is it for: app, site, lab? (2) Only the parser", answer["line"])
        self.assertNotIn("(4)", answer["line"])

    def test_open_points_are_held_to_their_shape(self):
        points = lead.open_points([
            {"id": "scope", "question": "Which screens?", "assumption": "all of them"},
            {"id": "scope", "question": "Twice the same id?", "assumption": "x x"},
            {"id": "Bad Id", "question": "A bad id?", "assumption": "x x"},
            {"id": "noq", "question": "Not a question.", "assumption": "x x"},
            {"id": "extra", "question": "An extra key?", "assumption": "x x", "more": 1},
            {"id": "secret", "question": f"Use {GITHUB_SHAPED} there?", "assumption": "yes"},
            "not a point"])
        self.assertEqual([p["id"] for p in points], ["scope", "secret"])
        self.assertNotIn(GITHUB_SHAPED, json.dumps(points))
        self.assertEqual(lead.open_points(None), [])
        # A reading from before `open`, with an assignee, still reads.
        self.assertIsNotNone(lead.parse_reading(json.dumps(ticket_reading()), ("fix", "ticket"), tuple(REPOS)))
        self.assertEqual(lead.parse_reading(json.dumps(reading(assignee=None, open=OPEN)), ("fix",), tuple(REPOS))["open"][0]["id"], "scope")


if __name__ == "__main__":
    unittest.main()
