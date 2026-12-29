"""Why a run failed (agentlib/failcause.py): the error lines of
the runs that failed on 2026-12-03, each named as the infrastructure it was;
a change's own failure named as none. No network."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from agentlib import failcause, markers

DEC3 = {
    "github_allowance": "##[error]GitHub's allowance ran out and did not come back within this step's wait: GitHub GET /repos/example-org/control/issues: "
                        "403 API rate limit exceeded for installation.",
    "account_held": "##[error]account 1 is at its limit until 04:02 UTC on 2026-12-09: a run of a business that shares it reported the limit, "
                    "so the account broker hands out no token for it until then",
    "broker_refused": "##[error]the account broker refused to make a ticket for this job. It makes one only for the ticket jobs of the work",
    "network": "##[error]Failed to FinalizeArtifact: Unable to make request: ECONNRESET",
    "lane_mismatch": "##[error]agents is `arch: amd64`, so its agent runs belong on `example-agents-amd64` (amd64 machines only), not `example-shell`.",
}


class Classify(unittest.TestCase):
    def test_the_failures_of_december_3(self):
        for cause, line in DEC3.items():
            with self.subTest(cause=cause):
                self.assertEqual(failcause.classify(line), cause)
                self.assertTrue(failcause.words(cause))
        self.assertEqual(failcause.classify("getaddrinfo EAI_AGAIN egress-proxy"), "network")

    def test_a_missing_tool_only_by_its_bare_name_and_exit_127(self):
        self.assertEqual(failcause.classify("bash: line 1: flutter: command not found", 127), "tool_missing")
        self.assertEqual(failcause.tool_missing("sh: 1: pnpm: not found", 127), "pnpm")
        self.assertEqual(failcause.tool_missing("bash: genchart: command not found", 1), "", "exit 127 only, for a name not in KNOWN_TOOLS")
        self.assertEqual(failcause.tool_missing("bash: flutter: command not found", 1), "flutter", "a known tool whatever the exit code")
        self.assertEqual(failcause.classify("bash: ./scripts/check.sh: No such file or directory", 127), "",
                         "a path the change could have removed is the change's")

    def test_a_known_tool_missing_whatever_the_exit_code(self):
        """Yield audit, 2026-12-14: the shell's 127 turned into 1 by a script
        or a Python wrapper, and the red tests went back to the writer."""
        for text, code, tool in (("scripts/chart-test.sh: line 4: helm: command not found", 1, "helm"),
                                 ("FileNotFoundError: [Errno 2] No such file or directory: 'helm'", 1, "helm"),
                                 ("error: linker `cc` not found\n  = note: No such file or directory (os error 2)", 101, "cc"),
                                 ("make: rustc: command not found", 2, "rustc")):
            with self.subTest(tool=tool, code=code):
                self.assertEqual(failcause.tool_missing(text, code), tool)
                self.assertEqual(failcause.classify(text, code), "tool_missing")

    def test_a_missing_file_or_an_unknown_program_is_still_the_changes(self):
        for text, code in (("FileNotFoundError: [Errno 2] No such file or directory: 'config.yaml'", 1),
                           ("bash: mytool: command not found", 1),
                           ("FileNotFoundError: [Errno 2] No such file or directory: 'data'", 1),
                           ("helm: command not found", 0)):
            with self.subTest(text=text):
                self.assertEqual(failcause.tool_missing(text, code), "")

    def test_the_changes_own_failures_are_not_infrastructure(self):
        for text, code in (("AssertionError: 1 != 2", 1), ("FAILED tests/test_x.py::test_y", 1), ("error[E0308]: mismatched types", 101), ("", None)):
            self.assertEqual(failcause.classify(text, code), "")

    def test_an_untrusted_cause_is_held_to_the_list(self):
        self.assertEqual(failcause.checked("tool_missing"), "tool_missing")
        for bad in ("", "made_up", None, 3, ["tool_missing"]):
            self.assertEqual(failcause.checked(bad), "")


class Ledger(unittest.TestCase):
    def test_a_refund_line_names_its_cause(self):
        line = markers.run_marker("refund", "app", 7, "20261203T000000Z", run=55, infra="github_allowance")
        self.assertIn("infra=github_allowance", line)
        (entry,) = markers.run_entries([{"body": line, "user": {"login": "github-actions[bot]"}, "created_at": "2026-12-03T00:00:00Z"}], "github-actions[bot]")
        self.assertEqual(entry["infra"], "github_allowance")
        for kind, cause in (("start", "tool_missing"), ("refund", "made_up")):
            with self.assertRaises(ValueError):
                markers.run_marker(kind, "app", 7, "20261203T000000Z", run=55, infra=cause)


class ShellHealth(unittest.TestCase):
    def test_disk_and_the_egress_proxy_before_the_model(self):
        import work  # noqa: PLC0415 - the engine's script, as the other tests import it
        with mock.patch.object(work.shutil, "disk_usage", return_value=mock.Mock(free=10 * 1024 * 1024)):
            self.assertEqual(work.shell_health("/tmp")[0], "disk_full")
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://no-such-proxy.invalid:3128"}), \
                mock.patch.object(work.socket, "getaddrinfo", side_effect=OSError("EAI_AGAIN")):
            self.assertEqual(work.shell_health("/tmp")[0], "network")
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": ""}):
            self.assertIsNone(work.shell_health("/tmp"))


if __name__ == "__main__":
    unittest.main()
