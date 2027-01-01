"""How much one pass of the lead reads (lead/passtime.py; docs/lead.md, "How
much one pass reads")."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import passtime  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Log(list):
    def say(self, **line):
        self.append(line)


class Passes(unittest.TestCase):
    def setUp(self):
        self.clock, self.log = Clock(), Log()
        self.passes = passtime.PassTime(self.log, "keep", self.clock)

    def each(self, count, seconds, result="queued"):
        def handle(entry):
            self.clock.now += seconds
            return result
        return self.passes.each(list(range(count)), handle)

    def test_everything_waiting_is_read_when_it_fits(self):
        self.assertEqual(self.each(40, 3), 40)
        self.assertEqual(self.passes.ended, "all")
        self.assertEqual(self.passes.wait(300.0), 300.0)
        self.assertEqual(self.log[-1], {"event": "keep_pass", "read": 40, "left": 0, "ended": "all", "seconds": 120.0, "typical": 3.0})

    def test_a_pass_stops_before_the_item_that_would_not_fit_and_goes_straight_on(self):
        self.assertEqual(self.each(40, 60), 5)
        self.assertEqual((self.passes.ended, self.passes.left, self.passes.wait(300.0)), ("time", 35, passtime.AGAIN_SECONDS))

    def test_one_is_read_however_long_the_last_ones_took(self):
        self.each(1, 900)
        self.assertEqual(self.each(3, 900), 1)

    def test_a_pass_that_moved_nothing_never_goes_straight_on(self):
        self.each(40, 60, "not_decided")
        self.assertEqual((self.passes.ended, self.passes.wait(300.0)), ("time", 300.0))

    def test_a_list_that_never_empties_ends_at_the_one_ceiling(self):
        self.assertEqual(self.each(1000, 0), passtime.RUNAWAY)
        self.assertEqual((self.passes.ended, self.passes.wait(300.0)), ("runaway", 300.0))

    def test_the_broker_taking_no_more_ends_it_at_once_and_says_which(self):
        for said, ended in (("queue_full", "queue_full"), ("ids_full", "ids_full"), ("full", "queue_full"), ("unreachable", "unreachable"), ("paused", "paused")):
            self.assertEqual(self.each(9, 3, said), 1, said)
            self.assertEqual((self.log[-1]["ended"], self.passes.wait(300.0)), (ended, 300.0))

    def test_three_refused_in_a_row_end_it(self):
        for said in ("not_taken", "refused", "answered_503", "no_answer", "no_reading", "unreadable", "unsure"):
            self.assertEqual(self.each(9, 3, said), passtime.REFUSALS, said)
        answers = iter(["not_taken", "not_taken", "queued"] * 3)
        self.assertEqual(self.passes.each(list(range(9)), lambda entry: next(answers)), 9, "one taken in between: it goes on")

    def test_three_that_never_get_an_answer_do_not_keep_the_rest_waiting(self):
        seen = []

        def handle(entry):
            seen.append(entry["key"])
            return "no_answer" if entry["key"] < 4 else "queued"
        waiting = [{"key": n} for n in range(1, 7)]
        self.assertEqual((self.passes.each(waiting, handle), self.passes.ended), (3, "refused"))
        seen.clear()
        self.assertEqual((self.passes.each(waiting, handle), self.passes.ended), (6, "refused"))
        self.assertEqual(seen, [4, 5, 6, 1, 2, 3], "the ones never tried first")
        self.passes.each([{"key": 9}], handle)
        self.assertEqual(self.passes._before, {9: 1}, "one no longer offered is forgotten")

    def test_one_that_stays_undecided_does_not_keep_the_rest_waiting_either(self):
        for word in ("not_decided", "figures_unread", "not_recorded"):
            seen = []

            def handle(entry):
                seen.append(entry)
                self.clock.now += 160
                return word if entry.startswith("slow") else "decided"
            waiting = [f"slow {word} 1", f"slow {word} 2", f"quick {word}"]
            for _pass in waiting:          # each has room for one
                self.passes.each(waiting, handle)
            self.assertEqual(seen, waiting)

    def test_an_item_with_nothing_to_read_uses_up_nothing(self):
        answers = iter([""] * 300 + ["queued"] * 3)
        self.assertEqual(self.passes.each(list(range(303)), lambda entry: next(answers)), 3)
        self.assertEqual((self.passes.ended, self.passes.left), ("all", 0))

    def test_an_item_that_raises_is_timed_and_the_error_is_the_callers(self):
        def handle(entry):
            self.clock.now += 7
            raise RuntimeError("the model went away")
        with self.assertRaises(RuntimeError):
            self.passes.each([1], handle)
        self.assertEqual(self.passes.typical(), 7.0)


if __name__ == "__main__":
    unittest.main()
