"""Offline replay of actual Claude Grep and shell search results."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import fake_github  # noqa: F401 - puts scripts/ on the path
from agentlib.searchfindings import SearchFindings


RECORDING = Path(__file__).parent / "fixtures/search_findings/claude-grep.json"
SAMPLE = "alpha\nneedle one\nneedle two\n"


class SearchFindingReplay(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "src").mkdir()
        (self.root / "src/example.txt").write_text(SAMPLE)
        (self.root / "example.txt").write_text(SAMPLE)
        self.findings = SearchFindings(self.root)

    def claude(self, label):
        case = json.loads(RECORDING.read_text())[label]
        return self.findings.claude_grep(self.root, case["input"], case["result"])

    def shell(self, cwd, pattern, path):
        run = subprocess.run(["grep", "-Hn", "--", pattern, path], cwd=cwd,
                             capture_output=True, text=True)
        return self.findings.shell_grep(cwd, run.stdout, run.returncode)

    def test_claude_replay_counts_only_new_matching_lines(self):
        self.assertEqual(self.claude("one"), {("src/example.txt", 2, "needle one")})
        self.assertEqual(self.claude("single"), set())
        self.assertEqual(self.claude("both"), {("src/example.txt", 3, "needle two")})
        self.assertEqual(self.claude("both"), set())

    def test_claude_empty_filename_only_and_error_replays(self):
        for label in ("empty", "files", "error"):
            with self.subTest(label=label):
                self.assertEqual(self.claude(label), set())
        self.assertEqual(self.claude("one"), {("src/example.txt", 2, "needle one")})

    def test_shell_resolves_paths_against_the_search_working_directory(self):
        self.assertEqual(self.shell(self.root, "needle one", "src/example.txt"),
                         {("src/example.txt", 2, "needle one")})
        self.assertEqual(self.shell(self.root / "src", "needle one", "./example.txt"), set())
        self.assertEqual(self.shell(self.root / "src", "needle", str(self.root / "src/example.txt")),
                         {("src/example.txt", 3, "needle two")})
        self.assertEqual(self.shell(self.root, "needle one", "./example.txt"),
                         {("example.txt", 2, "needle one")})

    def test_shell_and_claude_share_the_same_match_identity(self):
        self.assertEqual(self.claude("single"), {("src/example.txt", 2, "needle one")})
        self.assertEqual(self.shell(self.root / "src", "needle", "example.txt"),
                         {("src/example.txt", 3, "needle two")})

    def test_shell_changed_line_text_is_a_new_finding(self):
        self.assertEqual(self.shell(self.root, "needle one", "src/example.txt"),
                         {("src/example.txt", 2, "needle one")})
        (self.root / "src/example.txt").write_text(SAMPLE.replace("needle one", "needle edited"))
        self.assertEqual(self.shell(self.root, "needle edited", "src/example.txt"),
                         {("src/example.txt", 2, "needle edited")})

    def test_shell_no_match_or_partial_output_on_failure(self):
        self.assertEqual(self.shell(self.root, "absent", "src/example.txt"), set())
        # GNU grep can print matches and still fail when a later input is missing.
        run = subprocess.run(["grep", "-Hn", "needle", "src/example.txt", "missing"], cwd=self.root,
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 2)
        self.assertTrue(run.stdout)
        self.assertEqual(self.findings.shell_grep(self.root, run.stdout, run.returncode), set())
        self.assertEqual(self.shell(self.root, "needle one", "src/example.txt"),
                         {("src/example.txt", 2, "needle one")})
