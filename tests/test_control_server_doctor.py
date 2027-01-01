"""The shift doctor's `control_server` check: the lab's control server too slow
for its controllers (2026-12-16: four lost their leases and nothing said so).
And the lab's own alarms are the last optional answer it drops."""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import doctor, schedules  # noqa: E402

GITHUB = {"control_repo": "example/agents", "lab_repo": "lab", "taken_at": "2026-12-17T05:00:00Z"}


def answer(slow=None, busy=None):
    series = [{"labels": {"what": what}, "value": value} for what, value in (("updates_over_5s_1h", slow), ("cpu_15m", busy)) if value is not None]
    return {"results": {"control_server": {"status": "ok", "series": series}}}


class ControlServer(unittest.TestCase):
    def test_slow_writes_or_a_busy_server_block(self):
        # The lab's own readings at 21:00 PT on 2026-12-16.
        (found,) = doctor.check_control_server(GITHUB, answer(185.55, 0.75))
        self.assertEqual((found.check, found.severity, found.action, found.repo, found.lane), ("control_server", "block", "ticket", "lab", "lead"))
        self.assertIn("186 writes", found.evidence[0])
        self.assertIn("at least 75% busy", found.evidence[1])
        self.assertIn("## Done when", found.ticket_body)
        for one in (answer(10, 0.2), answer(0, 0.8), answer(None, 0.8)):
            self.assertEqual(len(doctor.check_control_server(GITHUB, one)[0].evidence), 1)

    def test_a_good_day_and_no_answer_are_nothing(self):
        # 12:00 PT on 2026-12-09.
        self.assertEqual(doctor.check_control_server(GITHUB, answer(0.0, 0.35)), [])
        self.assertEqual(doctor.check_control_server(GITHUB, answer(9, 0.74)), [])
        for lab in (None, {"results": {}}, {"results": {"control_server": {"status": "error", "reason": "x"}}}):
            self.assertEqual(doctor.check_control_server(GITHUB, lab), [])

    def test_it_is_registered_everywhere_a_check_must_be(self):
        self.assertIn("control_server", dict(doctor.CHECKS))
        self.assertIn("control_server", schedules.DOCTOR_CHECKS)
        self.assertIn("control_server", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("control_server", doctor.LAB_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["control_server"], ("what",))


class AlarmsLast(unittest.TestCase):
    def test_the_largest_other_optional_answer_goes_before_the_alarms(self):
        spec = importlib.util.spec_from_file_location("doctor_script", os.path.join(ROOT, "scripts", "doctor.py"))
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)

        def rows(n):
            return {"status": "ok", "series": [{"labels": {"alertname": f"A{i}"}, "value": 1} for i in range(n)]}
        each = len(str(rows(1)["series"][0]))
        big = script.MAX_LAB_BYTES // each
        lab = {"schema": 1, "results": {"lab_alarms": rows(int(big * 0.7)), "forge_runners": rows(int(big * 0.5)), "control_server": rows(2)}}
        text, dropped = script.pack_lab_kept(lab)
        self.assertEqual(dropped, ["forge_runners"], "not the alarms, though they are larger")
        self.assertTrue(text)
        lab["results"]["lab_alarms"] = rows(big * 2)      # alone too large: it goes too, and is named
        self.assertIn("lab_alarms", script.pack_lab_kept(lab)[1])


if __name__ == "__main__":
    unittest.main()
