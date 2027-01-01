"""Concurrency groups past GitHub ghost runs (2026-12-15): run 48584782925,
ideas-filer of 10 Dec, waits forever on the `agents` environment and refuses
every cancel, even the owner's force-cancel ("completed"). It held
`schedule-ideas-filer`, so every ideas-filer run since pended a day and was
replaced by the next. No workflow may name a group such a run holds."""

from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
# The groups GitHub ghost runs hold, by the run: never to be used again.
HELD = {"schedule-ideas-filer": 48584782925}


def group_of(path: str, schedule: str) -> str:
    with open(os.path.join(ROOT, ".github", "workflows", path), encoding="utf-8") as handle:
        text = handle.read()
    found = re.search(r"^concurrency:\n(?:\s*#[^\n]*\n)*\s*group: \$\{\{ inputs.trial != '' && 'schedule-trial' \|\| format\('([^']+)', inputs.schedule\) \}\}",
                      text, re.M)
    if found is None:
        raise AssertionError(f"{path}: its concurrency group is not in the shape this test reads")
    return found.group(1).replace("{0}", schedule)


class Groups(unittest.TestCase):
    def test_no_schedule_runs_in_a_group_a_ghost_run_holds(self):
        for schedule in ("ideas-filer", "shift-doctor", "ci-doctor"):
            with self.subTest(schedule=schedule):
                self.assertNotIn(group_of("schedule.yml", schedule), HELD)


if __name__ == "__main__":
    unittest.main()
