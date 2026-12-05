"""The backlog's texts are read in waves (broker.PlaneDesk._waves): the budget
and the deadline's margin are checked before each wave, the reads of a wave
run at once, and an error is raised as one read at a time raised it."""
import os
import sys
import threading
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import broker  # noqa: E402


def desk(clock):
    return SimpleNamespace(_monotonic=clock)


class Waves(unittest.TestCase):
    def test_the_budget_is_spent_row_by_row_and_kept_in_order(self):
        rows, left, read = list(range(20)), [8], []
        lock = threading.Lock()

        def take(row):
            with lock:
                read.append(row)

        broker.PlaneDesk._waves(desk(lambda: 0.0), rows, left, 0, 100.0, take)
        self.assertEqual(sorted(read), list(range(8)), "the first eight, as the budget allows")
        self.assertEqual(left, [0])

    def test_no_budget_reads_every_row(self):
        read = []
        broker.PlaneDesk._waves(desk(lambda: 0.0), list(range(13)), None, None, 100.0, read.append)
        self.assertEqual(sorted(read), list(range(13)))

    def test_it_stops_before_a_wave_when_the_deadline_is_near(self):
        now = [0.0]
        read = []

        def take(row):
            read.append(row)
            now[0] = 100.0 - broker.PLANE_BACKLOG_TEXT_MARGIN_SECONDS + 1   # after the first wave, inside the margin

        broker.PlaneDesk._waves(desk(lambda: now[0]), list(range(30)), [30], 0, 100.0, take)
        self.assertEqual(len(read), broker.PLANE_TEXT_WORKERS, "one wave, then the margin stops it")

    def test_a_wave_reads_at_once(self):
        workers = broker.PLANE_TEXT_WORKERS
        barrier = threading.Barrier(workers, timeout=5)
        broker.PlaneDesk._waves(desk(lambda: 0.0), list(range(workers)), None, None, 100.0, lambda row: barrier.wait())

    def test_an_error_is_raised(self):
        def take(row):
            if row == 3:
                raise broker.PlaneError("deadline")

        with self.assertRaises(broker.PlaneError):
            broker.PlaneDesk._waves(desk(lambda: 0.0), list(range(10)), None, None, 100.0, take)


if __name__ == "__main__":
    unittest.main()
