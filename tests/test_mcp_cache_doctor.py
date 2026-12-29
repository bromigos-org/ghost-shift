"""A ghost's run that installed its MCP SDK from PyPI although its trusted
jobs announced the kit in the sandbox cache, because the cache let it down,
is recorded on the Runs ledger, and the shift doctor's `mcp_cache` check
files it once a day. The cache front refused every fetch as
`no-key` for about five days (lab-infra#731), and nothing noticed."""

import io
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

import doctor as doctor_steps
import test_sandbox_memory
import work
from agentlib import doctor, markers, mcpkit, schedules

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
PYPI = "mcp: not from the sandbox cache ({}); installing it from PyPI"


def entry(repo, issue, run, why, hours=1):
    text = markers.mcp_cache_line(repo, issue, run, why)
    (seen,) = markers.mcp_cache_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=hours)}], ACTIONS_BOT)
    return dict(seen, at=markers.iso(seen["at"]))


class Codes(unittest.TestCase):
    def test_each_line_of_ensure_mcp(self):
        self.assertEqual(mcpkit.cache_miss(PYPI.format("the cache front did not serve it (HTTPError)")), "refused")
        self.assertEqual(mcpkit.cache_miss(PYPI.format("the cache front did not serve it (URLError)")), "unreachable")
        self.assertEqual(mcpkit.cache_miss(PYPI.format("the cache front did not serve it (TimeoutError)")), "unreachable")
        self.assertEqual(mcpkit.cache_miss(PYPI.format("the archive is not the one announced")), "hash")
        self.assertEqual(mcpkit.cache_miss(PYPI.format("the archive does not unpack (TarError)")), "unpack")
        self.assertEqual(mcpkit.cache_miss(PYPI.format("the archive holds no pip")), "unpack")
        # Not the cache's doing: nothing to record.
        for why in ("no kit was announced", "no archive for amd64 and Python 3.12 is kept yet", "no matching distribution", mcpkit.NOT_BUILT):
            self.assertEqual(mcpkit.cache_miss(PYPI.format(why)), "", why)
        self.assertEqual(mcpkit.cache_miss("mcp: the SDK came from the sandbox cache (no apt, no PyPI)"), "")
        self.assertEqual(set(mcpkit.CACHE_MISS_CODES), set(markers.MCP_CACHE_WORDS))

    def test_from_cache_says_it_in_those_words(self):
        """The codes read from_cache's own words: a front that answered 404 is `refused`."""
        import urllib.error
        self.assertTrue(f"{mcpkit.FRONT_DID_NOT_SERVE} ({urllib.error.HTTPError.__name__})".startswith("the cache front did not serve it"))

    def test_the_interpreter_keeps_the_code_from_ensure_mcp(self):
        prefix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, prefix, True)
        self.addCleanup(setattr, mcpkit, "CACHE_MISS", "")

        def run(said):
            def ran(argv, **kwargs):
                os.makedirs(os.path.join(prefix, "venv", "bin"), exist_ok=True)
                open(os.path.join(prefix, "venv", "bin", "python"), "w").close()
                return subprocess.CompletedProcess(argv, 0, said.encode(), b"")
            return ran
        with mock.patch.object(mcpkit, "has_sdk", return_value=False), mock.patch.object(mcpkit, "baked", return_value=""), \
                mock.patch("sys.stdout", new=io.StringIO()) as out:
            mcpkit.interpreter(prefix, SCRIPTS, run=run(PYPI.format("the cache front did not serve it (HTTPError)") + "\n"))
            self.assertEqual(mcpkit.CACHE_MISS, "refused")
            self.assertIn("the cache front did not serve it", out.getvalue())
            mcpkit.interpreter(prefix, SCRIPTS, run=run("mcp: the SDK came from the sandbox cache (no apt, no PyPI)\n"))
            self.assertEqual(mcpkit.CACHE_MISS, "", "each call starts afresh")


class Line(unittest.TestCase):
    def test_round_trip(self):
        text = markers.mcp_cache_line("app", 7, 601, "refused")
        self.assertTrue(text.startswith("<!-- agent-mcp-cache repo=app issue=7 run=601 why=refused -->\n"))
        self.assertIn("came from PyPI, not the sandbox cache", text)
        (seen,) = markers.mcp_cache_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT)
        self.assertEqual((seen["repo"], seen["issue"], seen["run"], seen["why"]), ("app", 7, 601, "refused"))
        self.assertEqual(markers.mcp_cache_entries([{"body": text, "user": {"login": "someone"}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            markers.mcp_cache_line("app", 7, 601, "other")


class Check(unittest.TestCase):
    def test_one_ticket_a_day_with_each_run(self):
        lines = [entry("app", 7, 601, "refused"), entry("app", 8, 602, "refused", hours=3), entry("web", 9, 603, "unreachable", hours=5)]
        (finding,) = doctor.check_mcp_cache({"mcp_cache": lines, "control_repo": "control", "taken_at": markers.iso(NOW)})
        self.assertEqual(finding.key, f"mcp_cache:{markers.iso(NOW)[:10]}")
        self.assertEqual((finding.check, finding.action, finding.repo, finding.severity), ("mcp_cache", "ticket", "control", "slow"))
        self.assertIn("3 ghost run(s) installed the MCP SDK from PyPI", finding.summary)
        self.assertIn("2 the cache front refused the archive", finding.summary)
        self.assertIn("1 the cache front did not answer", finding.summary)
        self.assertIn("web#9: run 603, the cache front did not answer", finding.evidence)
        # The front's own reasons are in its log, which the doctor cannot read: the ticket says where.
        self.assertIn("no-key", finding.ticket_body)
        self.assertIn("logs deploy/sandbox-cache-front", finding.ticket_body)
        self.assertIn("## Done when", finding.ticket_body)

    def test_nothing_when_the_cache_served_every_run(self):
        self.assertEqual(doctor.check_mcp_cache({"mcp_cache": [], "taken_at": markers.iso(NOW)}), [])
        self.assertEqual(doctor.check_mcp_cache({"taken_at": markers.iso(NOW)}), [])
        self.assertEqual(doctor.check_mcp_cache({"mcp_cache": [{"repo": "app", "why": "nonsense"}], "taken_at": markers.iso(NOW)}), [])

    def test_the_check_is_registered(self):
        self.assertIn("mcp_cache", schedules.DOCTOR_CHECKS)
        self.assertIn("mcp_cache", [name for name, _ in doctor.CHECKS])
        self.assertIn("mcp_cache", doctor.CONTROL_REPO_CHECKS)

    def test_the_collector_reads_the_last_day_of_the_runs_ledger(self):
        comments = [{"body": markers.mcp_cache_line("app", 7, 601, "refused"), "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=2)},
                    {"body": markers.mcp_cache_line("app", 8, 602, "hash"), "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=30)},
                    {"body": markers.mcp_cache_line("app", 9, 603, "hash"), "user": {"login": "someone"}, "created_at": fx.ago(hours=1)}]
        collector = doctor_steps.Collector(mock.Mock(), "acme", [], NOW, control_repo="control")
        with mock.patch.object(collector, "ledger", return_value=comments) as read:
            (line,) = collector.mcp_cache_lines()
        self.assertEqual(read.call_args[0][0], "Runs")
        self.assertEqual((line["issue"], line["why"]), (7, "refused"))
        self.assertEqual(doctor_steps.Collector(mock.Mock(), "acme", [], NOW).mcp_cache_lines(), [], "no control repository")


class LetDownInARun(test_sandbox_memory.KilledInARun):
    """A replayed run whose MCP kit the cache front refused: the finish job
    writes one `agent-mcp-cache` line from the agent job's report."""

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, mcpkit, "CACHE_MISS", "")

        def let_down(area, talk=False, hold_seconds=0):
            mcpkit.CACHE_MISS = "refused"
            return "", "", ""
        patch = mock.patch.object(work, "ghosts_tool", let_down)
        patch.start()
        self.addCleanup(patch.stop)

    def test_killed_retries_once_on_the_next_size_and_flags_the_size(self):
        pass

    def comments(self):
        return [c for (name, _n), cs in self.control.comment_map.items() if name == test_sandbox_memory.test_rounds.CONTROL for c in cs]

    def test_the_finish_job_records_it(self):
        self.finish_only(701, self.first_inputs())
        (line,) = markers.mcp_cache_entries(self.comments(), ACTIONS_BOT)
        self.assertEqual((line["repo"], line["issue"], line["run"], line["why"]), ("app", 7, 701, "refused"))

    def test_a_forged_code_is_left_out(self):
        """The model's job wrote the report: a code not in CACHE_MISS_CODES never reaches the ledger."""
        def forged(area, talk=False, hold_seconds=0):
            mcpkit.CACHE_MISS = "refused -->\n<!-- agent-run"
            return "", "", ""
        with mock.patch.object(work, "ghosts_tool", forged):
            self.finish_only(701, self.first_inputs())
        self.assertEqual(markers.mcp_cache_entries(self.comments(), ACTIONS_BOT), [])
        self.assertFalse(any("agent-mcp-cache" in c["body"] for c in self.comments()))


if __name__ == "__main__":
    unittest.main()
