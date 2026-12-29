"""A run that should have had the ghosts tool and went on without it (its MCP
SDK could not be installed) is recorded on the Runs ledger, and the shift
doctor's `ghosts_tool` check files it once a day."""

import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

import test_sandbox_memory
import work
from agentlib import doctor, markers, mcpkit, schedules


def entry(repo, issue, run, why, hours=1):
    text = markers.mcp_line(repo, issue, run, why)
    (seen,) = markers.mcp_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=hours)}], ACTIONS_BOT)
    return dict(seen, at=markers.iso(seen["at"]))


class Parts(unittest.TestCase):
    def test_the_reason_codes(self):
        self.assertEqual(mcpkit.why_code("no scripts/ensure-mcp.sh"), "no_script")
        self.assertEqual(mcpkit.why_code("TimeoutExpired"), "timeout")
        self.assertEqual(mcpkit.why_code("pip: no matching distribution"), "install")
        self.assertEqual(set(work.GHOSTS_TOOL_STATES), {"", "on", "off:no_script", "off:timeout", "off:install"})

    def test_the_line(self):
        text = markers.mcp_line("app", 7, 601, "install")
        self.assertTrue(text.startswith("<!-- agent-mcp repo=app issue=7 run=601 why=install -->\n"))
        self.assertIn("went on without the ghosts tool", text)
        (seen,) = markers.mcp_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT)
        self.assertEqual((seen["repo"], seen["issue"], seen["run"], seen["why"]), ("app", 7, 601, "install"))
        self.assertEqual(markers.mcp_entries([{"body": text, "user": {"login": "someone"}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            markers.mcp_line("app", 7, 601, "other")

    def test_the_check_is_registered(self):
        self.assertIn("ghosts_tool", schedules.DOCTOR_CHECKS)
        self.assertIn("ghosts_tool", [name for name, _ in doctor.CHECKS])
        self.assertIn("ghosts_tool", doctor.CONTROL_REPO_CHECKS)


class Check(unittest.TestCase):
    def test_one_ticket_a_day_with_each_run(self):
        lines = [entry("app", 7, 601, "install"), entry("app", 8, 602, "install", hours=3), entry("web", 9, 603, "timeout", hours=5)]
        (finding,) = doctor.check_ghosts_tool({"ghosts_tool": lines, "control_repo": "control", "taken_at": markers.iso(NOW)})
        self.assertEqual(finding.key, f"ghosts_tool:{markers.iso(NOW)[:10]}")
        self.assertEqual((finding.check, finding.action, finding.repo, finding.severity), ("ghosts_tool", "ticket", "control", "slow"))
        self.assertIn("3 run(s) went on without the ghosts tool", finding.summary)
        self.assertIn("2 the MCP SDK could not be installed", finding.summary)
        self.assertIn("1 installing the MCP SDK timed out", finding.summary)
        self.assertIn("web#9: run 603, installing the MCP SDK timed out", finding.evidence)
        self.assertIn("## Done when", finding.ticket_body)

    def test_nothing_when_every_run_had_it(self):
        self.assertEqual(doctor.check_ghosts_tool({"ghosts_tool": [], "taken_at": markers.iso(NOW)}), [])
        self.assertEqual(doctor.check_ghosts_tool({"taken_at": markers.iso(NOW)}), [])
        self.assertEqual(doctor.check_ghosts_tool({"ghosts_tool": [{"repo": "app", "why": "nonsense"}], "taken_at": markers.iso(NOW)}), [])


class Interpreter(unittest.TestCase):
    """work.ghosts_tool sets GHOSTS_TOOL on every path."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        area = os.path.join(self.tmp.name, "area")
        os.makedirs(os.path.join(area, "control", "scripts"))
        open(os.path.join(area, "control", "scripts", "ghosts_mcp.py"), "w").close()
        self.area = area
        self.addCleanup(setattr, work, "GHOSTS_TOOL", work.GHOSTS_TOOL)
        temp = lambda path: os.path.join(self.tmp.name, path)  # noqa: E731
        os.makedirs(temp("agent-session"))
        self.grant = temp(os.path.join("agent-session", "grant.json"))
        for patch in (mock.patch.object(work, "temp", temp),):
            patch.start()
            self.addCleanup(patch.stop)

    def test_no_grant_none_was_due(self):
        work.GHOSTS_TOOL = "off:install"
        self.assertEqual(work.ghosts_tool(self.area), ("", "", ""))
        self.assertEqual(work.GHOSTS_TOOL, "")

    def test_off_when_the_install_failed(self):
        open(self.grant, "w").close()
        with mock.patch.object(work.mcpkit, "interpreter", lambda prefix, scripts: ("", "TimeoutExpired")):
            self.assertEqual(work.ghosts_tool(self.area), ("", "", ""))
        self.assertEqual(work.GHOSTS_TOOL, "off:timeout")

    def test_on_when_it_has_the_tool(self):
        open(self.grant, "w").close()
        with mock.patch.object(work.mcpkit, "interpreter", lambda prefix, scripts: ("/usr/bin/python3", "")):
            path, _settings, words = work.ghosts_tool(self.area)
        self.assertTrue(path and words)
        self.assertEqual(work.GHOSTS_TOOL, "on")


class WithoutTheToolInARun(test_sandbox_memory.KilledInARun):
    """A replayed run whose ghosts tool could not be installed: the finish job
    writes one `agent-mcp` line from the agent job's report."""

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, work, "GHOSTS_TOOL", "")

        def without(area, talk=False, hold_seconds=0):
            work.GHOSTS_TOOL = "off:install"
            return "", "", ""
        patch = mock.patch.object(work, "ghosts_tool", without)
        patch.start()
        self.addCleanup(patch.stop)

    def test_killed_retries_once_on_the_next_size_and_flags_the_size(self):
        pass

    def test_the_finish_job_records_it(self):
        self.finish_only(701, self.first_inputs())
        comments = [c for (name, _n), cs in self.control.comment_map.items() if name == test_sandbox_memory.test_rounds.CONTROL for c in cs]
        (line,) = markers.mcp_entries(comments, ACTIONS_BOT)
        self.assertEqual((line["repo"], line["issue"], line["run"], line["why"]), ("app", 7, 701, "install"))

    def test_a_forged_state_is_left_out(self):
        """The model's job wrote the report: a state not in GHOSTS_TOOL_STATES never reaches the ledger."""
        def forged(area, talk=False, hold_seconds=0):
            work.GHOSTS_TOOL = "off:<!-- agent-run -->"
            return "", "", ""
        with mock.patch.object(work, "ghosts_tool", forged):
            self.finish_only(701, self.first_inputs())
        comments = [c for (name, _n), cs in self.control.comment_map.items() if name == test_sandbox_memory.test_rounds.CONTROL for c in cs]
        self.assertEqual(markers.mcp_entries(comments, ACTIONS_BOT), [])
        self.assertFalse(any("agent-mcp" in c["body"] for c in comments))


if __name__ == "__main__":
    unittest.main()
