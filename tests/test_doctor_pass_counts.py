"""A cleared finding's pass count, read back from the doctor's saved state
(agentlib/doctor.py `track_clearing`, `due_to_close`, `pass_count`;
agentlib/doctorclose.py `shift_comment`; docs/shift-doctor.md, "Tickets
close when fixed"). The state is JSON the doctor wrote into an issue's body:
valid JSON whose `passes` is text, a float, true or negative is not a count,
and must not stop the whole run. Business-neutral: made-up fixtures only."""
import unittest
from datetime import timedelta

from fake_github import NOW

from agentlib import doctor, doctorclose

KEY = "ci_gap:app"


def clearing(passes):
    return {"schema": 1, "findings": {}, "clearing": {KEY: {"ticket": "acme/app#1", "title": "It is broken", "check": "ci_gap", "repo": "app",
                                                             "fingerprint": "f", "gone_at": doctor.iso(NOW - timedelta(hours=3)),
                                                             "passed_at": doctor.iso(NOW - timedelta(hours=2)), "passes": passes}}}


def saved(state):
    """The state as the next run reads it back from the issue: packed, then read."""
    return doctor.read_state(f"{doctor.STATE_START}{doctor.pack_state(state)}{doctor.STATE_END}")


NOT_COUNTS = ("two", "", "1.5", [1], {"n": 1}, True, -3, 1.0, None)


class PassCounts(unittest.TestCase):
    def test_a_count_that_is_not_a_whole_number_reads_as_none(self):
        for value in NOT_COUNTS:
            with self.subTest(value=value):
                self.assertEqual(doctor.pass_count({"passes": value}), 0)
        self.assertEqual(doctor.pass_count({"passes": 1}), 1)
        self.assertEqual(doctor.pass_count({}), 0)

    def test_a_run_over_a_state_with_a_text_count_does_not_raise_and_counts_afresh(self):
        for value in NOT_COUNTS:
            with self.subTest(value=value):
                previous = saved(clearing(value))
                self.assertEqual(previous["clearing"][KEY]["passes"], value, "the state is valid JSON and is read as it was written")
                state = {"schema": 1, "findings": {}}
                doctor.track_clearing(previous, state, [], {"ci_gap"}, NOW)
                self.assertEqual(state["clearing"][KEY]["passes"], 1, "an unreadable count starts again from this run's pass")
                self.assertEqual(doctor.due_to_close(state), [], "one pass closes nothing")

    def test_a_state_with_a_text_count_closes_nothing(self):
        for value in NOT_COUNTS:
            with self.subTest(value=value):
                self.assertEqual(doctor.due_to_close(saved(clearing(value))), [])

    def test_a_whole_count_still_closes_after_its_passes(self):
        previous = saved(clearing(1))
        state = {"schema": 1, "findings": {}}
        doctor.track_clearing(previous, state, [], {"ci_gap"}, NOW)
        self.assertEqual(state["clearing"][KEY]["passes"], doctor.CLOSE_AFTER_PASSES)
        (due,) = doctor.due_to_close(state)
        self.assertEqual(due["ticket"], "acme/app#1")

    def test_the_closing_comment_says_no_count_it_cannot_read(self):
        for value in NOT_COUNTS:
            with self.subTest(value=value):
                said = doctorclose.shift_comment({"key": KEY, "check": "ci_gap", "passes": value, "title": "It is broken"}, "shift doctor")
                self.assertIn("passed again on 0 runs in a row", said)
        self.assertIn("passed again on 2 runs in a row", doctorclose.shift_comment({"key": KEY, "check": "ci_gap", "passes": 2}, "shift doctor"))


if __name__ == "__main__":
    unittest.main()
