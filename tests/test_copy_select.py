"""tests/copy_select.py: what "Unit tests (as a copy)" runs on a pull request, the whole copy or a short one (2026-12-23)."""
import contextlib
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import copy_select  # noqa: E402

ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


class Choose(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        files = {
            "scripts/agentlib/money.py": "X = 1\n",
            "scripts/agentlib/other.py": "Y = 1\n",
            "tests/test_money.py": "from agentlib import money\n",
            "tests/test_other.py": "from agentlib import other\n",
            "tests/test_guard.py": "import pathlib\nfiles = list(pathlib.Path('.').rglob('*.py'))\n",
            "tests/test_copy_only.py": "import unittest\n",
            "tests/test_unrelated.py": "import json\n",
            "tests/copy_only_failures.txt": "# one a line\ntest_copy_only\n",
            "tests/run_suite.py": "",
            "docs/page.md": "words\n",
        }
        for path, body in files.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(body)
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "-b", "change")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], env=ENV, capture_output=True, text=True, check=True).stdout.strip()

    def change(self, path, body):
        (self.root / path).write_text(body)
        self.git("commit", "-q", "-am", "change")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "change")        # as GitHub's refs/pull/N/merge: base first

    def select(self, short="true"):
        out = self.root / "only.txt"
        old = copy_select.HERE
        copy_select.HERE = self.root / "tests"
        self.addCleanup(setattr, copy_select, "HERE", old)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(copy_select.main(["--short", short, "--out", str(out)]), 0)
        return out.read_text().split(), said.getvalue().strip()

    def test_a_ghosts_change_runs_what_is_near_it_the_guards_and_the_list(self):
        self.change("scripts/agentlib/money.py", "X = 2\n")
        run, said = self.select()
        self.assertEqual(run, ["test_copy_only", "test_guard", "test_money"])
        self.assertTrue(said.startswith("short copy: 3 of 5 modules, because 1 changed file(s): 1 near the change, 1 guard(s) over all files, "
                                        "1 that once failed only in the copy"), said)

    def test_a_changed_test_and_a_named_file_bring_their_tests(self):
        (self.root / "tests/test_unrelated.py").write_text("import json\nPAGE = 'page.md'\n")
        self.git("commit", "-q", "-am", "names the page")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "change")
        self.git("checkout", "-q", "-B", "change")
        self.change("docs/page.md", "other words\n")
        run, _ = self.select()
        self.assertIn("test_unrelated", run)
        self.assertNotIn("test_money", run)

    def test_the_whole_copy_when_it_is_no_ghosts_pull_request(self):
        self.change("scripts/agentlib/money.py", "X = 2\n")
        run, said = self.select("false")
        self.assertEqual(run, [])
        self.assertTrue(said.startswith("whole copy, because this is no ghost's pull request"), said)

    def test_the_whole_copy_when_the_change_touches_what_runs_the_copy(self):
        self.change("tests/run_suite.py", "# changed\n")
        run, said = self.select()
        self.assertEqual(run, [])
        self.assertIn("whole copy, because the change touches what decides or runs the copy: tests/run_suite.py", said)
        self.assertLessEqual({"tests/run_suite.py", "tests/run_suite.sh", "tests/make_copy.py", "tests/copy_select.py"}, copy_select.WHOLE_ON)

    def test_the_whole_copy_when_the_change_cannot_be_read(self):
        (self.root / "scripts/agentlib/money.py").write_text("X = 3\n")
        self.git("commit", "-q", "-am", "no merge")
        run, said = self.select()
        self.assertEqual(run, [])
        self.assertIn("whole copy, because the change can't be read", said)


class OnlyPullRequests(unittest.TestCase):
    def test_the_line_main_and_merge_groups_never_ask_the_selection(self):
        """2026-12-24: the line tests a change with its own copy_select.py, so a change that made it answer "short" on a
        push could shorten the line's copy. The workflow asks it on a pull request only; without its list the copy is whole."""
        text = (HERE.parent / ".github/workflows/ci.yml").read_text()
        step = text[text.index("      - name: Choose what the copy runs"):]
        step = step[:step.index("\n\n")]
        self.assertIn("        if: github.event_name == 'pull_request'\n", step)
        run = text[text.index("      - name: Run the tests in the copy"):]
        self.assertIn('if [ -s "$RUNNER_TEMP/copy-only.txt" ]; then only="$RUNNER_TEMP/copy-only.txt"; fi', run)


class TheList(unittest.TestCase):
    def test_every_listed_module_exists_and_no_timing_file_is_in_it(self):
        listed = copy_select.ever_failed()
        self.assertTrue(listed)
        self.assertEqual(sorted(n for n in listed if not (HERE / f"{n}.py").exists()), [])
        self.assertFalse({"test_batched_reads", "test_plan_sampler"} & listed, "timing failures were never the copy's own")


if __name__ == "__main__":
    unittest.main()
