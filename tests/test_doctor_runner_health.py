"""A runner path's health, read from the lab's listener numbers without
starting a run or spending an attempt (agentlib/doctor.py `runner_health`): a reachable runner is healthy, an unreachable one is not, and
an infrastructure hold on a shell set says which."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_script
from agentlib import doctor

SET = "acme-agents-shell"


def lab(remade=None, unready=None):
    results = {}
    if remade is not None:
        results["lane_listener_remade_10m"] = {"status": "ok", "series": [{"labels": {"pool": p}, "value": n} for p, n in remade.items()]}
    if unready is not None:
        results["lane_listener_unready_minutes_10m"] = {"status": "ok", "series": [{"labels": {"pool": p}, "value": n} for p, n in unready.items()]}
    return {"schema": 1, "taken_at": "2026-12-11T07:00:00Z", "results": results}


class RunnerHealth(unittest.TestCase):
    def test_a_reachable_runner_is_healthy(self):
        health = doctor.runner_health(lab({SET: 1, "other": 1}, {}), SET)
        self.assertIs(health["healthy"], True)
        self.assertIn("is ready", health["why"])
        self.assertIs(doctor.runner_health(lab({SET: 2}, {SET: 1}), SET)["healthy"], True, "a minute not ready is a restart, not an outage")

    def test_an_unreachable_runner_is_not(self):
        self.assertIs(doctor.runner_health(lab({"other": 1}, {}), SET)["healthy"], False, "no listener: no runner of it can start")
        self.assertIn("no runner listener", doctor.runner_health(lab({"other": 1}, {}), SET)["why"])
        looping = doctor.runner_health(lab({SET: 12}, {SET: 9}), SET)
        self.assertIs(looping["healthy"], False)
        self.assertIn("made 12 times", looping["why"])
        gone = doctor.runner_health(lab({}, {SET: 10}), SET)
        self.assertIs(gone["healthy"], False)
        self.assertIn("no ready pod for 10", gone["why"])

    def test_a_lab_that_cannot_be_asked_says_unknown(self):
        for answer in (None, lab(), lab(remade={SET: 1}), {"schema": 1, "results": {"lane_listener_remade_10m": {"status": "error", "reason": "timeout"},
                                                                                        "lane_listener_unready_minutes_10m": {"status": "ok", "series": []}}}):
            with self.subTest(answer=answer):
                self.assertIsNone(doctor.runner_health(answer, SET)["healthy"])

    def test_only_a_shell_sets_path_is_a_runner_path(self):
        answer = lab({SET: 1}, {})
        self.assertIs(doctor.runner_path_health(answer, f"shell:{SET}")["healthy"], True)
        for path in ("*", "repo:app", "shell:"):
            self.assertIsNone(doctor.runner_path_health(answer, path))


class Holds(unittest.TestCase):
    def hold(self, path):
        return {"cause": "runner_lost", "path": path, "failures": 2, "first": "2026-12-11T06:00:00Z", "until": "2026-12-11T06:50:00Z", "tool": "",
                "fix": "look at the runner pool's pods"}

    def test_a_hold_on_a_shell_set_says_whether_its_runner_is_healthy_now(self):
        github = {"infra_holds": [self.hold(f"shell:{SET}")], "control_repo": "control", "taken_at": "2026-12-11T07:00:00Z"}
        (finding,) = doctor.check_infra_holds(github, lab({SET: 1}, {}))
        self.assertTrue(any(line.startswith("its runner now: healthy") for line in finding.evidence))
        (finding,) = doctor.check_infra_holds(github, lab({}, {}))
        self.assertTrue(any(line.startswith("its runner now: not healthy") for line in finding.evidence))
        (finding,) = doctor.check_infra_holds(github, None)
        self.assertTrue(any(line.startswith("its runner now: unknown") for line in finding.evidence))

    def test_another_path_says_nothing_of_a_runner(self):
        github = {"infra_holds": [self.hold("repo:app")], "control_repo": "control", "taken_at": "2026-12-11T07:00:00Z"}
        (finding,) = doctor.check_infra_holds(github, lab({SET: 1}, {}))
        self.assertFalse(any("its runner now" in line for line in finding.evidence))


class Command(unittest.TestCase):
    def run_it(self, answer, pool=SET):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "observe.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(answer, handle)
            out = io.StringIO()
            with redirect_stdout(out):
                code = doctor_script.main(["runner-health", pool, "--observe", path])
        return code, out.getvalue()

    def test_the_command_exits_by_health_and_starts_nothing(self):
        self.assertEqual(self.run_it(lab({SET: 1}, {}))[0], 0)
        code, said = self.run_it(lab({"other": 1}, {}))
        self.assertEqual(code, 1)
        self.assertIn("not healthy", said)
        self.assertEqual(self.run_it(lab())[0], 3)


if __name__ == "__main__":
    unittest.main()
