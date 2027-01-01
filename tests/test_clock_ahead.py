"""The suites with the clock ahead (docs/clock-ahead.md): which failures are
a date's, and how the shift doctor hears of them.

Business-neutral: every fixture here is made up."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from fake_github import CONTROL

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import doctor as doctor_steps  # noqa: E402
from agentlib import doctor  # noqa: E402



def load(name):
    spec = importlib.util.spec_from_file_location(f"clock_ahead_{name}", os.path.join(ROOT, "tests", "clock_ahead", f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run, say = load("run"), load("say")

OUTPUT = """test_a (test_mail.Box.test_a) ... FAIL
FAIL: test_a (test_mail.Box.test_a)
----
ERROR: setUpClass (test_store.Rows)
----
FAIL: test_a (test_mail.Box.test_a)
Ran 41 tests in 1.2s
"""


class Sorting(unittest.TestCase):
    def test_the_failed_tests_are_read_from_a_suites_output_once_each(self):
        self.assertEqual(run.failed(OUTPUT), ["test_mail.Box.test_a", "test_store.Rows"])

    def test_only_what_fails_ahead_alone_is_a_dates(self):
        names = [f"test_x.T.test_{kind}" for kind in ("date", "now", "tool", "flaky")]
        output = "".join(f"FAIL: {n.rsplit('.', 1)[1]} ({n})\n" for n in names) + "Ran 9 tests in 1s\n"
        passes = {("date", "real"), ("date", "0"), ("tool", "real"), ("flaky", "real"), ("flaky", "0"), ("flaky", str(30 * 86400))}

        def one(name, _directory, environ, timeout=0):
            return (name.rsplit("_", 1)[1], environ.get("CLOCK_AHEAD", "real")) in passes
        with mock.patch.object(run, "one", one), mock.patch.object(run, "run_whole", return_value=(1, output, "")):
            found = run.sweep(30, "tests", ["true"])
        self.assertEqual((found["ran"], found["date"], found["now"], found["tool"], found["flaky"]), (9, names[:1], names[1:2], names[2:3], names[3:]))

    def test_a_suite_broken_ahead_is_listed_not_run_again_one_by_one(self):
        output = "".join(f"FAIL: test_{n} (test_x.T.test_{n})\n" for n in range(run.MOST + 1)) + "Ran 99 tests in 1s\n"
        with mock.patch.object(run, "one", side_effect=AssertionError), mock.patch.object(run, "run_whole", return_value=(1, output, "")):
            self.assertEqual(len(run.sweep(30, "tests", ["true"])["unsorted"]), run.MOST + 1)


class Hangs(unittest.TestCase):
    def test_a_suite_that_hangs_is_ended_and_the_test_is_named(self):
        """The broker's suite hung for 45 minutes on 2026-12-17, and nothing said so."""
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "test_x.py"), "w", encoding="utf-8") as file:
                file.write("import threading, unittest\nclass A(unittest.TestCase):\n    def test_a(self): pass\n"
                           "    def test_b(self): threading.Lock().acquire() and threading.Event().wait()\n")
            code, _output, hung = run.run_whole([sys.executable, "-u", "-m", "unittest", "discover", "-s", folder, "-v"], dict(os.environ), 5)
        self.assertEqual((code, hung), (124, "test_x.A.test_b"))
        self.assertEqual(run.run_whole([sys.executable, "-c", "print(1)"], dict(os.environ), 60), (0, "1\n", ""))


class Said(unittest.TestCase):
    def found(self, *late, suites=None, **more):
        return [{"days": 30, "suite": suite, "ran": 10, "date": list(late) if suite == "sessions/tests" else [], "unsorted": [], **more}
                for suite in (suites or sorted(say.SUITES))]

    def test_the_note_names_each_test_once_and_says_whether_the_run_was_whole(self):
        twice = self.found("test_mail.Box.test_a") + self.found("test_mail.Box.test_a")       # the copy runs a suite again
        self.assertEqual(say.note(twice), {"days": 30, "whole": True, "tests": ["sessions/tests: test_mail.Box.test_a"], "more": 0})
        self.assertFalse(say.note(self.found(suites=["tests"]))["whole"])
        self.assertFalse(say.note(self.found(ran=0))["whole"])
        self.assertEqual(say.note([]), {"days": 0, "whole": False, "tests": [], "more": 0})

    def test_the_doctor_files_one_ticket_that_names_them(self):
        said = {**say.note(self.found("test_mail.Box.test_a", "test_mail.Box.test_b")), "url": "https://example.org/run/1", "at": "2026-12-21T09:23:00Z"}
        (finding,) = doctor.check_clock_ahead({"control_repo": CONTROL, "clock_ahead": said})
        self.assertEqual((finding.title, finding.action, finding.repo, finding.lane),
                         ("2 tests will fail within 30 days from a fixed date in them", "ticket", CONTROL, "coordinator"))
        self.assertIn("`sessions/tests: test_mail.Box.test_b`", finding.ticket_body)
        self.assertEqual(doctor.check_clock_ahead({"clock_ahead": say.note(self.found())}), [])
        self.assertEqual(doctor.check_clock_ahead({"clock_ahead": None}), [], "never run, or not read")

    def test_the_collector_reads_the_note_of_the_newest_run(self):
        pages = {"workflows/clock-ahead.yml/runs": [{"id": 5, "html_url": "https://example.org/run/5", "created_at": "2026-12-21T09:23:00Z"}],
                 "runs/5/jobs": [{"id": 50}], "check-runs/50/annotations": [{"title": "", "message": "x"}, {"title": "clock-ahead", "message": json.dumps(say.note(self.found("a.B.c")))}]}
        gh = mock.Mock(paginate=lambda path, *_a, **_k: next(rows for end, rows in pages.items() if path.endswith(end)))
        collector = mock.Mock(control_repo=CONTROL, org="acme", gh=gh, attempt=lambda _what, ask, _default: ask(), engine=gh, unread=lambda *_a: False,
                              there=lambda *_a: False, side=lambda *_a: gh)
        collector.said = lambda *a, **k: doctor_steps.Collector.said(collector, *a, **k)
        found = doctor_steps.Collector.clock_ahead(collector)
        self.assertEqual((found["tests"], found["url"]), (["sessions/tests: a.B.c"], "https://example.org/run/5"))
        pages["check-runs/50/annotations"] = []
        self.assertIsNone(doctor_steps.Collector.clock_ahead(collector))


if __name__ == "__main__":
    unittest.main()
