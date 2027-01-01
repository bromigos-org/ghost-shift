"""Acceptance contracts in the checkable shape
(agentlib/contract.py; docs/how-it-works.md, "The contract's checks"): who is
affected, each line's exact check or action and one pass/fail observable,
what the system can judge itself, and the verify job's hand-over to the
tests job. No network."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import contract as C

GOOD = """Affected: a founder running `bromigos connect`: the GitHub row says the events App is connected.

1. The connect command lists the events App.
   check: `bromigos connect --json`
   pass: prints "events"
2. The tests for the receiver pass.
   run: python3 -m unittest sessions.tests.test_connect
   expect: exit 0
3. The Connections screen shows the row.
   do: open the Connections screen and find GitHub
   pass: the row reads "Events App: connected"
"""


class Shape(unittest.TestCase):
    def test_the_affected_person_and_each_line(self):
        parsed = C.parse(GOOD)
        self.assertEqual(parsed["affected"], "a founder running `bromigos connect`: the GitHub row says the events App is connected.")
        self.assertEqual([(r["n"], r["check"], r["do"], r["pass"]) for r in parsed["rows"]], [
            (1, "bromigos connect --json", "", 'prints "events"'),
            (2, "python3 -m unittest sessions.tests.test_connect", "", "exit 0"),
            (3, "", "open the Connections screen and find GitHub", 'the row reads "Events App: connected"')])
        self.assertEqual(C.shape_problems(GOOD), [])

    def test_what_a_contract_lacks(self):
        self.assertEqual(C.shape_problems("The page loads faster."), ["it names no affected person (an `Affected:` line)",
                                                                       "it has no numbered done-when lines"])
        self.assertEqual(C.shape_problems("Affected: users\n\n1. It works.\n   pass: exit 0\n2. It is fast.\n   check: make bench\n"),
                         ["line 1 gives no `check:` command or `do:` action", "line 2 gives no `pass:` observable"])

    def test_at_most_twenty_lines_and_display_controls_cleaned(self):
        text = "Affected: x\n" + "".join(f"{n}. b{n}\n   check: true\n   pass: exit 0\n" for n in range(1, 30))
        self.assertEqual(len(C.parse(text)["rows"]), C.MAX_ROWS)
        self.assertEqual(C.parse("1. \x1b[31mred\n   check: true\n   pass: exit 0")["rows"][0]["behaviour"], "[31mred")


class Observables(unittest.TestCase):
    def test_what_the_system_judges_itself(self):
        cases = {"exit 0": ("exit", 0), "exits 3": ("exit", 3), "exit code 2": ("exit", 2), "passes": ("exit", 0),
                 'prints "ok"': ("prints", "ok"), "output contains `done`": ("prints", "done"), 'does not print "TODO"': ("lacks", "TODO"),
                 "file docs/events.md exists": ("file", "docs/events.md"), "the page looks right": ("other", "")}
        for text, expected in cases.items():
            self.assertEqual(C.observable(text), expected, text)

    def test_judging_a_line(self):
        with tempfile.TemporaryDirectory() as checkout:
            open(os.path.join(checkout, "made.txt"), "w").close()
            self.assertEqual(C.judge({"pass": "exit 0"}, 0, "", checkout), "passed")
            self.assertEqual(C.judge({"pass": "exit 0"}, 1, "", checkout), "failed")
            self.assertEqual(C.judge({"pass": 'prints "ok"'}, 0, "all ok here", checkout), "passed")
            self.assertEqual(C.judge({"pass": 'prints "ok"'}, 1, "ok", checkout), "failed", "a command that failed proves nothing")
            self.assertEqual(C.judge({"pass": 'does not print "TODO"'}, 0, "clean", checkout), "passed")
            self.assertEqual(C.judge({"pass": "file made.txt exists"}, 0, "", checkout), "passed")
            self.assertEqual(C.judge({"pass": "file ../outside exists"}, 0, "", checkout), "failed", "never a path outside the checkout")
            self.assertEqual(C.judge({"pass": "it looks right"}, 0, "", checkout), "unchecked")
            self.assertEqual(C.judge({"pass": "exit 0"}, None, "", checkout), "error")


class HandOver(unittest.TestCase):
    def test_the_verify_jobs_output_and_the_tests_jobs_reading(self):
        out = work.qa_output(GOOD)
        self.assertEqual(json.loads(out), [{"n": 1, "check": "bromigos connect --json", "pass": 'prints "events"'},
                                           {"n": 2, "check": "python3 -m unittest sessions.tests.test_connect", "pass": "exit 0"}])
        self.assertTrue(out.isascii())
        self.assertEqual(work.qa_rows(out), json.loads(out))
        self.assertEqual(work.qa_output("no shape at all"), "")
        self.assertEqual(work.qa_rows('[{"n": 0, "check": "x", "pass": ""}, {"n": 2, "check": "", "pass": ""}, "x"]'), [])
        self.assertEqual(work.qa_rows("not json"), [])

    def test_execution_fields_keep_significant_whitespace_and_control_characters(self):
        command = "printf '%s' 'a\tb\x1bc" + "x" * 400 + "'"
        passes = 'prints "' + "x" * 200 + '"'
        text = f"1. Check bytes.\n   check: {command}\n   pass: {passes}"
        self.assertEqual(work.qa_rows(work.qa_output(text)), [{"n": 1, "check": command, "pass": passes}])

    def test_oversized_handoffs_fail_without_dropping_or_truncating_checks(self):
        text = "Affected: x\n" + "".join(f"{n}. b\n   check: echo {'y' * (work.MAX_QA_OUTPUT // 20)}\n   pass: exit 0\n" for n in range(1, 21))
        with self.assertRaises(SystemExit):
            work.qa_output(text)
        oversized = json.dumps([{"n": 1, "check": "x" * work.MAX_QA_OUTPUT, "pass": "exit 0"}])
        with self.assertRaises(SystemExit):
            work.qa_rows(oversized)

    def test_bounded_long_handoff_keeps_complete_rows(self):
        command = "printf '%s' '" + "x" * 1000 + "'"
        text = f"1. Print.\n   check: {command}\n   pass: exit 0"
        out = work.qa_output(text)
        self.assertLessEqual(len(out), work.MAX_QA_OUTPUT)
        self.assertEqual(work.qa_rows(out), [{"n": 1, "check": command, "pass": "exit 0"}])


class CouldNotRunHere(unittest.TestCase):
    """ticket 1836: a `check:` naming what only the writer's sandbox had is
    "could not run here", never failed and never passed; a check that ran
    and failed stays failed. The outputs are the tests job's, as the Reviews
    ledger kept them for the runs of 2026-12-07 and 08."""

    def setUp(self):
        self.checkout = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.checkout, ignore_errors=True))
        self.missing = os.path.join(tempfile.gettempdir(), "no-such-dir-bromi-1836", "issue-1237-venv")

    def says(self, output, command="true", code=1, own=frozenset()):
        return C.unrunnable(command, code, output, self.checkout, own)

    def test_a_system_library_pkg_config_does_not_find(self):
        """brodec#1513 and #1549 (2026-12-25): a desktop `cargo test` on the lab's shell, which has no gtk4-layer-shell
        (Ubuntu 24.04 does not package it). Counted only when the machine's own pkg-config does not find the library."""
        crate = ("error: failed to run custom build command for `gtk4-layer-shell-sys v0.4.0`\n--- stderr\n"
                 "The system library `gtk4-layer-shell-0` required by crate `gtk4-layer-shell-sys` was not found.\n"
                 "The file `gtk4-layer-shell-0.pc` needs to be installed and the PKG_CONFIG_PATH environment variable must contain its parent directory.\n")
        plain = "Package gtk4-layer-shell-0 was not found in the pkg-config search path.\nPerhaps you should add the directory containing `gtk4-layer-shell-0.pc'\n"
        asked = []
        for output in (crate, plain):
            note = C.unrunnable("cargo test -p brodec-desktop", 101, output, self.checkout, present=lambda kind, name: asked.append((kind, name)) or False)
            self.assertEqual(note, "the system library `gtk4-layer-shell-0` is not installed on the clean runner (pkg-config does not find it)")
            self.assertEqual(C.unrunnable("cargo test -p brodec-desktop", 101, output, self.checkout, present=lambda kind, name: True), "",
                             "the machine has it: a failure")
        self.assertEqual(asked, [("library", "gtk4-layer-shell-0")] * 2)
        self.assertEqual(C.unrunnable("cargo test", 101, crate + "\ntest tests::walls ... FAILED\nFAILED tests::walls\n2 failed", self.checkout,
                                      present=lambda kind, name: False), "", "tests that ran and failed stay failed")

    def test_the_machine_not_the_output_says_what_is_missing(self):
        """2026-12-25: a check that couldn't run on the check machine was held against the ghost's commit (lab-infra#2385,
        bromigOS#826 and #863: pytest as a module; a website with no node_modules). Now those shapes are "could not run
        here" too, and only when the runner itself does not find what the output names: a test that prints the words
        while the tool, the module or the package is there stays failed."""
        none = lambda kind, name: False   # noqa: E731
        there = lambda kind, name: True   # noqa: E731
        for output, code in (("/usr/bin/python3: No module named pytest", 1), ("bash: line 1: pytest: command not found", 127),
                             ("ModuleNotFoundError: No module named 'jsonschema'", 1),
                             ("Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'typescript' imported from /repo/scripts/t.mjs", 1)):
            with self.subTest(output=output):
                self.assertTrue(C.unrunnable("x", code, output, self.checkout, present=none))
                self.assertEqual(C.unrunnable("x", code, output, self.checkout, present=there), "", "the machine has it: a real failure")
        asked = []
        C.unrunnable("x", 1, "ModuleNotFoundError: No module named 'jsonschema'", self.checkout, present=lambda kind, name: asked.append((kind, name)))
        self.assertEqual(asked, [("module", "jsonschema")])

    def test_a_command_the_runner_does_not_have(self):
        # brodec#688, run 47995580999: exit 1 under `set -e` in a subshell.
        self.assertEqual(self.says("bash: line 1: rustc: command not found"), "the command `rustc` is not installed on the clean runner")
        self.assertIn("`flutter`", self.says("bash: line 1: flutter: command not found\n", code=127))
        self.assertIn("`mdbook`", self.says("sh: 1: mdbook: not found", code=127))
        # A script of the repository's own, run by its bare name, is the change's to provide.
        self.assertEqual(self.says("bash: line 1: make-fixtures: command not found", own=frozenset({"make-fixtures"})), "")

    def test_a_path_outside_the_checkout_that_is_not_there(self):
        # control#1237 run 47880005384 and control#1872 run 47946059300: the writer's own venv.
        python = os.path.join(self.missing, "bin", "python")
        said = self.says(f"bash: line 1: {python}: No such file or directory", code=127)
        self.assertEqual(said, f"`{python}` is outside the checkout and does not exist on the clean runner")
        # A file in a directory that exists (a report the command failed to write) ran and failed.
        self.assertEqual(self.says(f"bash: line 1: {tempfile.gettempdir()}/report.json: No such file or directory"), "")
        # A path inside the checkout is the change's: the change may have removed it.
        inside = os.path.join(self.checkout, "gone", "run.sh")
        self.assertEqual(self.says(f"bash: line 1: {inside}: No such file or directory", code=127), "")

    def test_a_database_or_server_that_is_not_running_here(self):
        socket = os.path.join(self.missing, ".s.PGSQL.55483")
        self.assertIn("no database is listening", self.says(f'connection to server on socket "{socket}" failed: No such file or directory'))
        self.assertIn("connection to localhost was refused",
                      self.says('psql: error: connection to server at "127.0.0.1", port 55437 failed: Connection refused'))
        # Python's own words do not name the address; the command does.
        self.assertIn("refused", self.says("ConnectionRefusedError: [Errno 111] Connection refused",
                                           command="python3 -c 'import socket; socket.create_connection((\"127.0.0.1\", 9))'"))
        # Refused by a host elsewhere is not this machine's.
        self.assertEqual(self.says("ConnectionRefusedError: [Errno 111] Connection refused", command="curl http://db.example.com:5432"), "")

    def test_a_python_module_that_is_not_installed(self):
        # control#1283 run 47996769997.
        tail = ("E ====================================================================== ERROR: setUpClass (test_decision_log.DecisionLogTest) "
                "Traceback (most recent call last): File \"/home/runner/_work/_temp/agent-area/repo/sessions/tests/test_sessions.py\", line 400, "
                "in setUpClass import psycopg ModuleNotFoundError: No module named 'psycopg' Ran 0 tests in 0.001s FAILED (errors=1)")
        self.assertEqual(self.says(tail, code=5), "the Python module `psycopg` is not installed on the clean runner")
        # The repository's own module, missing, is the change's doing.
        self.assertEqual(self.says("ModuleNotFoundError: No module named 'agentlib.planner'", own=frozenset({"agentlib"})), "")

    def test_a_check_that_ran_and_failed_stays_failed(self):
        # control#1694 run 47987252120: the check ran; its exit code is the finding.
        self.assertEqual(self.says("unhealthy: no runner answers on the label `no-such-set` — none of the organisation's 3 runners carries it"), "")
        self.assertEqual(self.says("Traceback (most recent call last):\nAssertionError: 2 != 3"), "")
        # A failed test with a missing tool in the same output is still a failure.
        self.assertEqual(self.says("FAIL: test_render (test_x.T)\nbash: line 1: rustc: command not found"), "")
        self.assertEqual(self.says("bash: line 1: rustc: command not found", code=0), "", "exit 0 is never this")
        self.assertEqual(self.says("bash: line 1: rustc: command not found", code=None), "", "a timeout is an error, as before")
        self.assertEqual(self.says("1 failing\nError: connect ECONNREFUSED 127.0.0.1:5432"), "")


if __name__ == "__main__":
    unittest.main()


class CannotHold(unittest.TestCase):
    """contract.cannot_hold (2026-12-25, lab-infra#2304, control#4409): a line no commit can meet as written, narrowly."""

    def test_the_two_shapes_and_their_near_misses(self):
        from agentlib import contract
        for check, passes, fix_round, impossible in (
            ('grep -c "until the bot can move it too" docs/OPERATIONS.md', 'prints "0"', False, True),
            ("cat f | grep -c x", 'prints "0"', False, True),
            ("grep --count x f", 'prints "0"', False, True),
            ('grep -c "x" a || true', 'prints "0"', False, False),
            ("grep -rc x docs | wc -l", 'prints "0"', False, False),
            ("grep -c x f", 'prints "3"', False, False),
            ("grep -c x f", "exits 1", False, False),
            ("git show --stat --format= HEAD", 'prints "1 file changed, 88 insertions(+)"', True, True),
            ("git log -1 --stat", 'prints "2 files changed"', True, True),
            ("git show --stat --format= HEAD", 'prints "1 file changed, 88 insertions(+)"', False, False),
            ("git show --stat --format= HEAD~1", 'prints "1 file changed, 88 insertions(+)"', True, False),
            ("git show --stat a72d786", 'prints "1 file changed, 88 insertions(+)"', True, False),
            ("git log --stat main..HEAD -1", 'prints "2 files changed"', True, False),
            ("git diff --stat main..HEAD", 'prints "1 file changed"', True, False),
            ("git show --stat HEAD", 'prints "tests pass"', True, False),
        ):
            with self.subTest(check=check, fix_round=fix_round):
                self.assertEqual(bool(contract.cannot_hold({"check": check, "pass": passes}, fix_round=fix_round)), impossible)

    def test_the_shape_problems_name_them_for_the_writer_and_the_gate(self):
        from agentlib import contract
        text = ("Affected: operators: the old words are gone.\n\n1. Gone.\n   check: grep -c \"old\" docs/a.md\n   pass: prints \"0\"\n\n"
                "2. Newest.\n   check: git show --stat --format= HEAD\n   pass: prints \"1 file changed, 4 insertions(+)\"\n\n"
                "3. Fine.\n   check: grep -q new docs/a.md\n   pass: exit 0\n")
        problems = contract.shape_problems(text)
        self.assertEqual([p.split(":")[0] for p in problems], ["line 1 cannot pass as written"],
                         "the newest-commit diffstat holds in the first round, where the gate reads these: not called impossible to it")
        only_diffstat = ("Affected: operators: it is the newest.\n\n1. Newest.\n   check: git show --stat --format= HEAD\n"
                         "   pass: prints \"1 file changed, 4 insertions(+)\"\n")
        self.assertEqual(contract.shape_problems(only_diffstat), [])
        only_count = "Affected: operators: gone.\n\n1. Gone.\n   check: grep -c \"old\" docs/a.md\n   pass: prints \"0\"\n"
        self.assertEqual([p.split(":")[0] for p in contract.shape_problems(only_count)], ["line 1 cannot pass as written"])
class TheMachineSaysWhichLibraryItHas(unittest.TestCase):
    """work.runner_has("library", ...): the machine's own pkg-config, with the job's PKG_CONFIG_PATH; none at all is missing."""

    def test_pkg_config_decides(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        asked = os.path.join(folder, "asked")
        with open(os.path.join(folder, "pkg-config"), "w") as handle:
            handle.write(f'#!/bin/sh\necho "$@" >> {asked}\n[ "$1" = --exists ] && [ "$2" = -- ] || exit 9\n'
                         '[ "$3" = gtk4 ] && exit 0\n[ "$3" = extra ] && [ "$PKG_CONFIG_PATH" = /x ] && exit 0\nexit 1\n')
        os.chmod(os.path.join(folder, "pkg-config"), 0o755)
        env = {"PATH": folder + os.pathsep + "/usr/bin:/bin"}
        self.assertTrue(work.runner_has("library", "gtk4", env, folder))
        self.assertFalse(work.runner_has("library", "gtk4-layer-shell-0", env, folder))
        self.assertTrue(work.runner_has("library", "extra", dict(env, PKG_CONFIG_PATH="/x"), folder))
        self.assertTrue(work.runner_has("library", "gtk4-layer-shell-0", {"PATH": os.path.join(folder, "none")}, folder),
                        "no pkg-config on the machine: nothing says it is missing, so nothing is excused")
        for name in ("--version", "-foo"):
            self.assertTrue(work.runner_has("library", name, env, folder), name)
        with open(asked) as handle:
            self.assertEqual(handle.read().split("\n")[:-1], ["--exists -- gtk4", "--exists -- gtk4-layer-shell-0", "--exists -- extra"],
                             "an option-shaped name never reaches pkg-config")

    def test_an_option_shaped_name_is_not_read_from_the_output(self):
        checkout = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(checkout, ignore_errors=True))
        for name in ("--version", "-foo"):
            for output in (f"Package {name} was not found in the pkg-config search path.\n",
                           f"The system library `{name}` required by crate `x-sys` was not found.\n"):
                self.assertEqual(C.unrunnable("cargo build", 101, output, checkout, present=lambda kind, n: False), "", output)
