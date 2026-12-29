"""The workflow's part of the owners' feedback (docs/schedules.md, "Feedback"): a
`feedback-read` schedule's observe job asks the account broker for the
owners' feedback window, by its identity token and with the job's audience
(a members job gets counts only), and hands the answer to exactly two
steps: the model's prompt and the file job's ranking, in its sealed file
(never a job output in a step's env). No other job gets it.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOW = os.path.join(os.path.dirname(HERE), ".github", "workflows", "schedule.yml")


def step(text: str, name: str) -> str:
    """One step of the workflow, from its name to the next step."""
    start = text.index(f"- name: {name}")
    end = text.find("\n      - name:", start + 1)
    return text[start:end if end != -1 else len(text)]


def job(text: str, name: str) -> str:
    start = text.index(f"\n  {name}:\n")
    following = [text.find(f"\n  {other}:\n", start + 1) for other in ("observe", "ticket", "model", "file", "keep") if other != name]
    ends = [end for end in following if end != -1]
    return text[start:min(ends) if ends else len(text)]


def source(name: str) -> str:
    with open(os.path.join(os.path.dirname(HERE), "scripts", name), encoding="utf-8") as handle:
        return handle.read()


def doctor_source() -> str:
    return source("doctor.py")


def schedule_source() -> str:
    return source("schedule.py")


class FeedbackWiring(unittest.TestCase):
    def setUp(self):
        with open(WORKFLOW, encoding="utf-8") as handle:
            self.text = handle.read()

    def test_the_observe_job_is_told_to_read_it_and_hands_the_answer_on(self):
        self.assertIn("feedback_read: ${{ steps.prepare.outputs.feedback_read }}", job(self.text, "prepare"))
        observe = job(self.text, "observe")
        # Handed on in the observe job's sealed file, never as a job output
        # (docs/security.md, "Nothing sensitive in a step's env").
        self.assertNotIn("outputs.feedback", observe.split("steps:", 1)[0])
        self.assertIn('"feedback": "FEEDBACK_WINDOW"', doctor_source())
        asked = step(observe, "Get the lab's numbers")
        self.assertIn("FEEDBACK_READ: ${{ needs.prepare.outputs.feedback_read }}", asked)
        # The broker decides counts or words by the job's audience: it must be sent.
        self.assertIn("SCHEDULE_AUDIENCE: ${{ needs.prepare.outputs.audience }}", asked)

    def test_only_the_planners_prompt_and_the_ranking_get_it(self):
        """In the observe job's sealed file, which only the model and file jobs
        fetch; no step's env carries it."""
        self.assertIsNone(re.search(r"outputs\.feedback\b(?!_)", self.text), "no job output carries the window")
        self.assertIn('"FEEDBACK_WINDOW"', schedule_source())
        for taker in ("model", "file"):
            self.assertIn("needs.observe.outputs.sealed_id", job(self.text, taker), taker)
        for other in ("ticket", "keep"):
            self.assertNotIn("needs.observe.outputs", job(self.text, other), other)

if __name__ == "__main__":
    unittest.main()
