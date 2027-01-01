"""A scheduled job stopped by GitHub's rate limit (docs/schedules.md, "When
GitHub's allowance is spent"): 2026-12-14, 8 jobs' runs failed red on "403
API rate limit exceeded for installation" while the tick and the work runs
shared that allowance. A step stopped so ends cleanly, says until when, and
asks nothing again; a stopped prepare runs no model and files nothing.
No network."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import fake_github  # noqa: F401 - puts scripts/ on the path
import schedule
from agentlib.github import GitHubError, RateLimited

RESET = 1797263940  # 2026-12-14T15:59:00Z


def limited(*_args, **_kwargs):
    raise RateLimited(403, "GET", "/repos/acme/control/issues?state=open", "API rate limit exceeded for installation", RESET)


def run(command, env=None, fails=limited):
    outputs, out = {}, io.StringIO()
    env = env or {}
    with mock.patch.dict(schedule.COMMANDS, {command: fails}), \
            mock.patch.object(schedule.runtime, "env", side_effect=lambda name, default="": env.get(name, default)), \
            mock.patch.object(schedule.runtime, "set_output", side_effect=lambda name, value: outputs.__setitem__(name, value)), \
            redirect_stdout(out):
        code = schedule.main([command])
    return code, outputs, out.getvalue()


class AllowanceSpent(unittest.TestCase):
    def test_a_rate_limited_step_ends_cleanly_and_says_until_when(self):
        for command, words in (("file", "files nothing"), ("tickets", "plans no tickets")):
            code, outputs, said = run(command)
            self.assertEqual(code, 0, command)
            self.assertIn("::warning::GitHub's allowance for this job's token is spent until 15:59 UTC (403 GET /repos/acme/control/issues)", said)
            self.assertIn(f"this run {words}; the job's next run does it.", said)
            self.assertNotIn("::error::", said)
            self.assertEqual(outputs, {})

    def test_a_rate_limited_prepare_says_so_for_the_later_jobs(self):
        code, outputs, said = run("prepare")
        self.assertEqual((code, outputs), (0, {"skipped": "allowance"}))
        self.assertIn("takes no snapshot and runs no model", said)

    def test_after_a_skipped_prepare_nothing_is_decided_or_filed(self):
        called = []
        for command in ("tickets", "file"):
            code, _outputs, said = run(command, {"PREPARE_SKIPPED": "allowance"}, fails=lambda: called.append(command))
            self.assertEqual(code, 0)
            self.assertIn("the snapshot was not taken, GitHub's allowance was spent", said)
        self.assertEqual(called, [])

    def test_any_other_refusal_still_fails_the_step(self):
        def refused():
            raise GitHubError(404, "GET", "/repos/acme/control", "Not Found")
        code, _outputs, said = run("file", fails=refused)
        self.assertEqual(code, 1)
        self.assertIn("::error::GitHub GET /repos/acme/control: 404 Not Found", said)

    def test_the_workflow_hands_the_skip_on(self):
        with open(schedule.os.path.join(schedule.os.path.dirname(schedule.__file__), "..", ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("      skipped: ${{ steps.prepare.outputs.skipped }}\n", text)
        self.assertIn("        if: steps.prepare.outputs.skipped != 'allowance'\n", text, "no snapshot handed on, so no model runs")
        self.assertEqual(text.count("          PREPARE_SKIPPED: ${{ needs.prepare.outputs.skipped }}\n"), 2)


if __name__ == "__main__":
    unittest.main()
