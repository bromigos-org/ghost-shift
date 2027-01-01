"""The shift doctor's `tick_duration` check (docs/shift-doctor.md): ticks
that take longer and longer while every one says "success". 2026-12-16: from
04:15 UTC no tick kept its answers for the next (the kept file was too big and
only runs were shed), each Plan asked about 100 more runs of GitHub, and the
ticks went from 18 to 30 minutes. No network."""

import unittest
from datetime import datetime, timedelta, timezone

from agentlib import doctor

NOW = datetime(2026, 12, 16, 21, 0, tzinfo=timezone.utc)


def ticks(lengths):
    out = []
    for n, length in enumerate(lengths):
        start = NOW - timedelta(hours=23) + timedelta(minutes=12 * n)
        out.append({"id": 1000 + n, "created_at": doctor.iso(start), "updated_at": doctor.iso(start + timedelta(minutes=length)),
                    "status": "completed", "conclusion": "success", "url": f"https://example.invalid/runs/{1000 + n}"})
    return out


def github(lengths, kept=None):
    data = {"tick": ticks(lengths), "heartbeat": []}
    if kept is not None:
        data["kept_answers"] = {"run": 1999, "url": "https://example.invalid/runs/1999", "kept": kept}
    return {"tick_runs": data, "taken_at": doctor.iso(NOW), "control_repo": "agent-control"}


class TickDuration(unittest.TestCase):
    def test_ticks_that_grew_are_found_with_their_kept_answers(self):
        (found,) = doctor.check_tick_duration(github([18] * 8 + [30] * 8, kept=False))
        self.assertEqual((found.check, found.action), ("tick_duration", "ticket"))
        self.assertIn("Ticks take 30 min now", found.summary)
        self.assertTrue(any("kept no answers for the next" in line for line in found.evidence))

    def test_steady_ticks_say_nothing(self):
        self.assertEqual(doctor.check_tick_duration(github([17] * 16, kept=True)), [])
        self.assertEqual(doctor.check_tick_duration(github([18] * 5)), [], "too few to judge")

    def test_slow_from_the_start_is_found_too(self):
        (found,) = doctor.check_tick_duration(github([25] * 16, kept=True))
        self.assertTrue(any("kept its answers" in line for line in found.evidence))

    def test_it_runs_with_the_other_checks(self):
        self.assertIn(("tick_duration", doctor.check_tick_duration), doctor.CHECKS)
        self.assertIn("tick_duration", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
