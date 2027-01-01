"""The shift doctor's `gpu_render` check (docs/media.md, "Renders on the lab's
GPU"): the lab's GPU render job down, failing every render, or its queue not
moving, read from its alarms (lab-infra helm/blender-render) through the
existing `lab_alarms` query, so no query of its own."""

from __future__ import annotations

import unittest

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, schedules


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"control_repo": "example/agents", "lab_repo": "example/lab-infra", "taken_at": "2026-12-16T11:30:00Z"}
DOWN = {"alertname": "BlenderRenderDown", "namespace": "blender-render"}
FAILING = {"alertname": "BlenderRenderFailing", "namespace": "blender-render"}


class GpuRender(unittest.TestCase):
    def test_an_alarm_is_a_ticket_in_the_lab_for_the_lead(self):
        (found,) = doctor.check_gpu_render(GITHUB, answer(lab_alarms=[(FAILING, 1), ({"alertname": "PlaneDown"}, 1)]))
        self.assertEqual((found.check, found.action, found.repo, found.lane, found.kind), ("gpu_render", "ticket", "example/lab-infra", "lead", "ops"))
        self.assertEqual(found.key, "gpu_render:blender-render:2026-12-16")
        self.assertEqual(found.facts["signals"], ["failing"])
        self.assertIn("BlenderRenderFailing", found.summary)
        self.assertIn("Cycles found no GPU", found.ticket_body)
        self.assertIn("--context default", found.ticket_body)
        self.assertIn("## Done when", found.ticket_body)
        self.assertEqual(found.ticket_title, "Fix the lab's GPU render job: failing")

    def test_each_alarm_says_its_own_step(self):
        (found,) = doctor.check_gpu_render(GITHUB, answer(lab_alarms=[(DOWN, 1), (FAILING, 1), ({"alertname": "BlenderRenderQueueStuck"}, 1)]))
        self.assertEqual(found.facts["signals"], ["down", "failing", "stuck"])
        for words in ("**Down**", "**Failing**", "**Stuck**", "never preempts"):
            self.assertIn(words, found.ticket_body)

    def test_one_ticket_a_day(self):
        a = doctor.check_gpu_render(GITHUB, answer(lab_alarms=[(DOWN, 1)]))[0]
        b = doctor.check_gpu_render(GITHUB, answer(lab_alarms=[(DOWN, 2)]))[0]
        c = doctor.check_gpu_render({**GITHUB, "taken_at": "2026-12-17T11:30:00Z"}, answer(lab_alarms=[(DOWN, 1)]))[0]
        self.assertEqual(a.key, b.key)
        self.assertNotEqual(a.key, c.key)

    def test_nothing_when_fine_or_unanswered(self):
        self.assertEqual(doctor.check_gpu_render(GITHUB, answer(lab_alarms=[({"alertname": "PlaneDown"}, 1)])), [])
        self.assertEqual(doctor.check_gpu_render(GITHUB, answer(lab_alarms=[])), [])
        self.assertEqual(doctor.check_gpu_render(GITHUB, None), [])
        self.assertEqual(doctor.check_gpu_render(GITHUB, {"results": {"lab_alarms": {"status": "error", "reason": "x"}}}), [])

    def test_registered_and_no_query_of_its_own(self):
        self.assertIn("gpu_render", dict(doctor.CHECKS))
        self.assertIn("gpu_render", schedules.DOCTOR_CHECKS)
        self.assertIn("gpu_render", doctor.LAB_CHECKS)
        self.assertNotIn("gpu_render", doctor.CONTROL_REPO_CHECKS, "its ticket is the lab's")
        self.assertFalse([name for name in doctor.LAB_QUERIES if "render" in name])


if __name__ == "__main__":
    unittest.main()
