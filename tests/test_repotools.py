"""What tools a repository's CI needs, and the shift doctor's `shell_tools`
check against the ghosts' shell's own list (agentlib/repotools.py; the
throughput analysis of 2026-12-12)."""

import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from agentlib import doctor, repotools, schedules  # noqa: E402

BRODEC_CI = """
name: CI
on: [pull_request]
jobs:
  flutter:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: subosito/flutter-action@v2
        with: {flutter-version: 3.47.9}
      - uses: android-actions/setup-android@v3
      - run: flutter test
  engine:
    steps:
      - uses: dtolnay/rust-toolchain@stable
      - run: |
          cargo test --manifest-path engine/Cargo.toml
          echo done
  deploy:
    steps:
      - uses: google-github-actions/setup-gcloud@v2
      - uses: docker/setup-buildx-action@v3
"""
HOMELAB_VALIDATE = """
jobs:
  validate:
    steps:
      - run: |
          "$dir/bin/helm" version --short; "$dir/bin/kubeconform" -v
          promtool check rules x.yaml && shellcheck a.sh
      - run: python3 -m unittest discover -s helm/business/tests
"""
SHELL = json.dumps({"tools": {"flutter": {"version": "3.47.9", "arch": ["amd64", "arm64"]}, "dart": {"version": "x", "arch": ["amd64"]},
                              "cargo": {"version": "stable", "arch": ["amd64", "arm64"]}, "rustc": {"version": "stable", "arch": ["amd64"]},
                              "corepack": {"version": "x", "arch": ["amd64"]}, "node": {"version": "24", "arch": ["amd64"]},
                              "sdkmanager": {"version": "x", "arch": ["amd64"]}, "kubeconform": {"version": "x", "arch": ["arm64"]}}})


class Needed(unittest.TestCase):
    def test_setup_actions_and_called_programs(self):
        self.assertEqual(repotools.needed(BRODEC_CI), {
            "flutter": "uses: subosito/flutter-action", "dart": "uses: subosito/flutter-action", "sdkmanager": "uses: android-actions/setup-android",
            "cargo": "uses: dtolnay/rust-toolchain", "rustc": "uses: dtolnay/rust-toolchain"})
        self.assertEqual(sorted(repotools.needed(HOMELAB_VALIDATE)), ["helm", "kubeconform", "promtool", "shellcheck"])

    def test_deploy_steps_and_odd_text_need_nothing(self):
        self.assertEqual(repotools.needed("jobs: {x: {steps: [{uses: docker/build-push-action@v6}, {run: gcloud deploy}]}}"), {})
        self.assertEqual(repotools.needed(""), {})
        self.assertEqual(repotools.needed(None), {})


class ShellList(unittest.TestCase):
    def test_the_amd64_names(self):
        self.assertEqual(repotools.shell_list(SHELL), {"flutter", "dart", "cargo", "rustc", "corepack", "node", "sdkmanager"})
        for bad in (None, "", "not json", "[]", json.dumps({"tools": []})):
            self.assertIsNone(repotools.shell_list(bad), bad)

    def test_the_labs_own_list_parses(self):
        path = os.path.join(os.path.dirname(__file__), "..", "..", "lab-infra-shelltools", "images", "agent-shell", "tools.json")
        if not os.path.exists(path):
            self.skipTest("the lab's checkout is not beside this one")
        self.assertIn("helm", repotools.shell_list(open(path).read()))

    def test_gaps_with_what_stands_for_a_tool(self):
        repos = [{"repo": "app", "tools": {"pnpm": "uses: pnpm/action-setup", "npm": "uses: actions/setup-node", "helm": "run: helm"}},
                 {"repo": "lab", "tools": {"helm": "validate.yml: run: helm", "kubeconform": "run: kubeconform"}}]
        self.assertEqual(repotools.gaps(repos, repotools.shell_list(SHELL)),
                         {"helm": [("app", "run: helm"), ("lab", "validate.yml: run: helm")], "kubeconform": [("lab", "run: kubeconform")]})


class Check(unittest.TestCase):
    def data(self, shell=None):
        files = [{"repo": "brodec", "default_branch": "main", "gaps": [], "tools": {"flutter": ".github/workflows/ci.yml: uses: subosito/flutter-action"}},
                 {"repo": "lab-infra", "default_branch": "master", "gaps": [], "tools": {"helm": ".github/workflows/validate.yml: run: helm"}},
                 {"repo": "bromigOS", "default_branch": "main", "gaps": [], "tools": {"helm": ".github/workflows/ci.yml: uses: azure/setup-helm"}}]
        return {"workflow_files": files, "shell_tools": shell, "lab_repo": "lab-infra", "control_repo": "agents"}

    def test_one_ticket_per_missing_tool_for_the_lab(self):
        (finding,) = doctor.check_shell_tools(self.data(["flutter", "dart"]))
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo, finding.facts),
                         ("shell_tools:helm", "shell_tools", "ticket", "lab-infra", {"tool": "helm"}))
        self.assertIn("bromigOS, lab-infra", finding.title)
        self.assertIn("images/agent-shell", finding.ticket_body)
        self.assertTrue(finding.ticket_title.startswith("The ghosts' shell lacks `helm`"))
        again = doctor.check_shell_tools({**self.data(["flutter"]), "workflow_files": self.data()["workflow_files"][1:]})
        self.assertEqual([f.fingerprint for f in again if f.key == "shell_tools:helm"], [finding.fingerprint], "the tool alone is the fingerprint")

    def test_nothing_proved_without_the_shells_list(self):
        self.assertEqual(doctor.check_shell_tools(self.data(None)), [])
        ran = doctor.checks_that_ran(self.data(None), None, [])
        self.assertNotIn("shell_tools", ran, "a run that could not read the list does not count as a pass")
        self.assertIn("shell_tools", doctor.checks_that_ran(self.data([]), None, []))

    def test_it_is_a_doctor_check(self):
        self.assertIn("shell_tools", schedules.DOCTOR_CHECKS)
        self.assertIn("shell_tools", dict(doctor.CHECKS))


if __name__ == "__main__":
    unittest.main()
