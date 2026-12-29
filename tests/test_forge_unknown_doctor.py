"""The shift doctor on a repository that moved to the lab forge: what it reads
from GitHub's job logs and annotations can't be read there yet, so it says
"not known yet on the forge", never fine, and reads nothing of it."""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import doctor as doctor_script  # noqa: E402
from agentlib import doctor, projects  # noqa: E402

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


class NoGitHub:
    def __getattr__(self, name):
        raise AssertionError(f"read GitHub for a moved repository: {name}")


def collector(homes):
    one = doctor_script.Collector.__new__(doctor_script.Collector)
    one.gh, one.org, one.control_repo, one.now, one.repos, one.problems = NoGitHub(), "example-org", "agents", NOW, [{"name": "agents"}], []
    one.engine = one.left = one.gh
    one._homes = homes
    return one


class Unknown(unittest.TestCase):
    def homes(self, home):
        return projects.parse(f"projects:\n  agents:\n    status: paused\n    about: \"The engine.\"\n    visibility: private\n    home: {home}\n")

    def test_a_moved_control_repository_reads_nothing_and_says_not_known(self):
        one = collector(self.homes("forge"))
        self.assertEqual(one.failed_runs(), [])
        self.assertIsNone(one.early_deaths())
        self.assertIsNone(one.clock_ahead())
        one.failing_causes("agents", [{"runs": [{"status": "completed", "conclusion": "failure", "id": 1}] * 5}])
        beat = one.failed_beat([{"status": "completed", "conclusion": "failure", "id": 7, "created_at": "2026-12-26T08:00:00Z", "url": "u"}])
        self.assertTrue(beat["not_known"])
        self.assertIsNone(one.latest_build({"repo": "agents", "name": "Image"}, {"image": "x", "sha": "a" * 40}))
        found = doctor.check_forge_unknown({"forge_unknown": {w: sorted(r) for w, r in one.forge_unknown.items()}})
        self.assertEqual([(f.check, f.severity) for f in found], [("forge_unknown", "info")])
        self.assertIn("Not known yet on the forge", found[0].summary)
        self.assertIn("not the same as nothing wrong", " ".join(found[0].evidence))
        self.assertIn("not known yet on the forge", doctor._failure_line({"id": 1, "not_known": True}))

    def test_a_pin_built_on_the_forge_gives_no_drift_and_no_ticket(self):
        from unittest import mock
        one = collector(self.homes("forge"))
        one.lab_repo, one.repos = "lab-infra", [{"name": "lab-infra", "default_branch": "master"}, {"name": "agents"}]
        pin = {"image": "ghcr.io/example-org/agents", "sha": "a" * 40, "file": "helm/x/values.yaml", "line": 3}
        with mock.patch.object(one, "attempt", lambda what, fetch, default=None: {"tree": [{"path": "helm/x/values.yaml"}]} if what.endswith("tree") else {} if what.endswith(" files") else "x"), \
                mock.patch.object(doctor, "parse_pins", lambda text, path, org: [dict(pin)]), \
                mock.patch.object(one, "source", lambda pin, known: {"repo": "agents", "workflow": 1, "name": "Image"}), \
                mock.patch.object(one, "drift", side_effect=AssertionError("drift read for a pin built on the forge")):
            self.assertEqual(one.pins(), [])
        self.assertIn("pins", one.unread_checks)
        self.assertEqual(doctor.check_pins({"pins": []}), [])
        # A source not found at all (search found the commit, no workflow named it): still no clean pass.
        two = collector(self.homes("forge"))
        two.lab_repo, two.repos = "lab-infra", [{"name": "lab-infra", "default_branch": "master"}, {"name": "agents"}]
        with mock.patch.object(two, "attempt", lambda what, fetch, default=None: {"tree": [{"path": "helm/x/values.yaml"}]} if what.endswith("tree") else {} if what.endswith(" files") else "x"), \
                mock.patch.object(doctor, "parse_pins", lambda text, path, org: [dict(pin)]), \
                mock.patch.object(two, "source", lambda pin, known: None):
            self.assertEqual(two.pins(), [])
        github = {"forge_unknown": {w: sorted(r) for w, r in two.forge_unknown.items()}, "unread_checks": sorted(two.unread_checks)}
        self.assertNotIn("pins", doctor.checks_that_ran(github, None, []))

    def test_a_failed_tick_on_the_forge_is_not_known_not_refused_by_github(self):
        one = collector(self.homes("forge"))
        found = one.last_failure([{"status": "completed", "conclusion": "startup_failure", "id": 3, "created_at": "2026-12-26T08:00:00Z"}], "tick")
        self.assertTrue(found["not_known"])
        self.assertIn("not known yet on the forge", doctor._failure_line(found))
        self.assertNotIn("GitHub refused", doctor._failure_line(found))

    def test_a_check_that_read_nothing_on_the_forge_is_no_clean_pass(self):
        one = collector(self.homes("forge"))
        one.clock_ahead()
        one.early_deaths()
        github = {"forge_unknown": {w: sorted(r) for w, r in one.forge_unknown.items()}, "unread_checks": sorted(one.unread_checks)}
        ran = doctor.checks_that_ran(github, None, [])
        self.assertFalse({"clock_ahead", "early_deaths"} & ran)
        # Asked for one check alone: what is not known is still said.
        findings, _ = doctor.run_checks({**github, "checks": ["clock_ahead"]}, None)
        self.assertIn("forge_unknown", [f.check for f in findings])

    def test_a_projects_file_that_cannot_be_read_is_not_known(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "projects.yml")
            with open(path, "wb") as handle:
                handle.write(b"\xff\xfe not text")
            real = projects.load_homes
            with mock.patch.object(projects, "load_homes", lambda path_=None: real(path)):
                one = collector(None)
                del one._homes
                self.assertTrue(one.on_forge("agents"))

    def test_an_unknown_home_is_not_known_too_and_github_is_read_as_before(self):
        self.assertTrue(collector(None).on_forge("agents"), "projects.yml unread: nobody can tell")
        self.assertFalse(collector(self.homes("github")).on_forge("agents"))
        self.assertEqual(doctor.check_forge_unknown({}), [])
        self.assertIn("forge_unknown", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
