"""The shift doctor's `ghost_runs` check: runs stuck `waiting` or `queued`.
2026-12-15: run 48584782925 (ideas-filer, 10 Dec) waited forever on the
`agents` environment, refused every cancel, and held `schedule-ideas-filer`."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, schedules

SCHEDULE_YML = """name: Schedule
permissions: {}

concurrency:
  # Model trials share one line.
  group: ${{ inputs.trial != '' && 'schedule-trial' || format('schedule-2-{0}', inputs.schedule) }}
  cancel-in-progress: false
"""


def run(id_, status="queued", group="", waits_on="a runner labelled bromigos-mac", title="schedule mail-design"):
    return {"id": id_, "status": status, "path": ".github/workflows/schedule.yml", "title": title, "created": "2026-12-15T04:00:00Z",
            "waits_on": waits_on, "group": group}


class Group(unittest.TestCase):
    def test_the_group_a_run_holds(self):
        self.assertEqual(doctor.concurrency_group(SCHEDULE_YML, "schedule ideas-filer (late)"), "schedule-2-ideas-filer")
        self.assertEqual(doctor.concurrency_group("on: push\nconcurrency:\n  group: agents-sessions\n  cancel-in-progress: false\n"), "agents-sessions")
        self.assertEqual(doctor.concurrency_group("on: push\njobs: {}\n"), "")
        self.assertEqual(doctor.concurrency_group("concurrency:\n  group: lead-${{ github.ref }}\n"), "", "an expression it cannot read")


class Check(unittest.TestCase):
    def data(self, runs):
        return {"control_repo": "agents", "stuck_runs": runs}

    def test_a_new_stuck_run_files_one_ticket_naming_what_it_waits_on_and_its_group(self):
        (found,) = doctor.check_ghost_runs(self.data([run(4_950_000_001, "waiting", "schedule-2-mail-design", "the environment agents")]))
        self.assertEqual((found.key, found.action, found.lane, found.facts), ("ghost_runs:4950000001", "ticket", "coordinator",
                                                                             {"what": "ghost_runs", "run": 4_950_000_001}))
        for words in ("waiting since 2026-12-15T04:00:00Z", "the environment agents", "`schedule-2-mail-design`"):
            self.assertIn(words, found.summary)

    def test_runs_that_hold_no_group_are_one_line_of_the_report(self):
        few = doctor.check_ghost_runs(self.data([run(n, title=f"work app#{n}") for n in (5, 6, 7)]))
        self.assertEqual([f.key for f in few], ["ghost_runs:waiting"])
        self.assertEqual((few[0].action, few[0].severity), ("none", "info"))
        for number in (5, 6, 7):
            self.assertIn(f"run {number} (work app#{number})", " ".join(few[0].evidence))
        many = doctor.check_ghost_runs(self.data([run(n) for n in range(5, 100)] + [run(200, group="agents-tick")]))
        self.assertEqual({f.key for f in many}, {"ghost_runs:waiting", "ghost_runs:200"}, "one that holds a group keeps its own")
        queued = next(f for f in many if f.key == "ghost_runs:waiting")
        self.assertEqual(queued.fingerprint, few[0].fingerprint)
        self.assertIn("and 55 more", queued.evidence[-1])

    def test_known_ghost_runs_are_one_finding_filed_once_never_new(self):
        found = doctor.check_ghost_runs(self.data([run(48584782925, "waiting", "schedule-ideas-filer"), run(47899783263)]))
        self.assertEqual([f.key for f in found], ["ghost_runs:known"])
        self.assertEqual(found[0].facts, {"what": "ghost_runs", "known": sorted(doctor.KNOWN_GHOST_RUNS)}, "a fixed fingerprint: filed once")
        self.assertIn("Cannot cancel a workflow run that is completed", found[0].ticket_body)

    def test_nothing_stuck_says_nothing_and_it_is_registered(self):
        self.assertEqual(doctor.check_ghost_runs(self.data([])), [])
        self.assertIn("ghost_runs", dict(doctor.CHECKS))
        self.assertIn("ghost_runs", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("ghost_runs", schedules.DOCTOR_CHECKS)


if __name__ == "__main__":
    unittest.main()
