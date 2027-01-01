"""A slow Done-when check gets the time it asks for (ticket 4648, control#5516).

The engine ran every `check:` line of a contract for at most QA_MINUTES
(five) and judged a line the clock stopped as it judged one that failed:
`error`, which the tests job counts as red. The largest engine test,
test_act_and_work, did not finish in 15 minutes in a sealed run on
21 December 2026, so a ticket whose check was that test could not pass
(control#3574, Q-242).

Now a line the clock stopped is `out_of_time`, never failed; a line may ask
for more with `# minutes: <n>` at its end, up to QA_MAX_MINUTES; and the
tests job's own limit still holds over any line's.

Real bash, a real clock (fractions of a second) and the tests job as
work.yml runs it (test_rounds' harness, with its stand-ins for GitHub and
the CLI); no network."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

# Run as `python3 -m unittest tests.test_check_time_limit` from the root too (the ticket's own check).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github  # noqa: F401  (puts scripts/ on the path)
import test_rounds
import work


def bash_runner(cwd: str, seconds: float, asked: list):
    """`execute(line, minutes)` as the QA step calls it, on real bash, the
    minutes it was given recorded and the clock set to `seconds`."""
    def execute(line, minutes):
        asked.append(minutes)
        return work.run_check_line(line, cwd, dict(os.environ), seconds)
    return execute


class LineMinutes(unittest.TestCase):
    """The minutes a line gets, and what the clock stopping it is recorded as."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def judge(self, line, passes="exit 0", seconds=5.0):
        asked = []
        (row,) = work.judge_contract_rows([{"n": 1, "check": line, "pass": passes}], bash_runner(self.tmp.name, seconds, asked), self.tmp.name)
        return row, asked

    def test_a_line_the_clock_stopped_is_out_of_time_not_failed(self):
        row, asked = self.judge("sleep 5", seconds=0.3)
        self.assertEqual((row["state"], row["exit"]), (work.OUT_OF_TIME, None))
        self.assertNotIn(row["state"], ("failed", "error"))
        self.assertIn("timed out", row["output"])
        self.assertIn(f"at most {work.QA_MINUTES} minute(s)", row["note"])
        self.assertEqual(asked, [work.QA_MINUTES], "a line that asks nothing gets the default")

    def test_a_line_that_fails_in_time_is_still_failed(self):
        row, _asked = self.judge("exit 3")
        self.assertEqual((row["state"], row["exit"]), ("failed", 3))

    def test_a_longer_limit_is_honoured(self):
        row, asked = self.judge("echo slow but fine  # minutes: 12", passes='prints "slow but fine"')
        self.assertEqual(asked, [12])
        self.assertEqual(row["state"], "passed", "the comment is the shell's: the line runs as written")
        self.assertEqual(work.check_minutes("python3 -m unittest tests.test_act_and_work #minutes=20"), 20)

    def test_a_limit_over_the_cap_is_cut_to_the_cap(self):
        _row, asked = self.judge("true  # minutes: 600")
        self.assertEqual(asked, [work.QA_MAX_MINUTES])
        self.assertLess(work.QA_MINUTES, work.QA_MAX_MINUTES)
        self.assertEqual(work.check_minutes("true # minutes: 0"), work.QA_MINUTES, "zero asks for nothing")
        self.assertEqual(work.check_minutes("echo '# minutes: 20' | cat"), work.QA_MINUTES, "only a comment at the line's end asks")


class TestsJobOutOfTime(test_rounds.ContractChecks):
    """The tests job: a line the clock stopped goes to the gate as out of
    time, the job stays green, and the job's own limit holds over a line's."""

    # The harness's own tests run once, in test_rounds.
    locals().update({name: None for name in dir(test_rounds.ContractChecks) if name.startswith("test_")})

    def test_a_line_out_of_time_does_not_fail_the_job_and_the_gate_is_told(self):
        gates = len(self.prompts["gate"])
        # The job's limit about a second and a half away, so the 20 minutes the
        # second line asks are cut to what the job has left.
        with mock.patch.object(work, "TESTS_JOB_MINUTES", work.TESTS_KEEP_MINUTES + 0.025):
            _nxt, _kept, code = self.run_with_tests(681, self.first_inputs(), "true", qa=self.rows(
                ("true", "exit 0"), ("sleep 30  # minutes: 20", "exit 0")))
        self.assertEqual(code, 0, "out of time is not red")
        self.assertEqual(len(self.prompts["gate"]), gates + 1, "the gate was asked")
        self.assertFalse([line for line in self.reviews() if line.error == "tests"], "nothing went back to the writer before review")
        rows = work.read_json_file(os.path.join(self.tmp.name, "681", "tests", "tests-out", "qa.json"))["rows"]
        self.assertEqual([r["state"] for r in rows], ["passed", work.OUT_OF_TIME])
        prompt = self.prompts["gate"][-1]
        self.assertIn("2 check line(s) on these commits, with no credential and no network (1 passed, 1 out of time)", prompt)
        block = prompt.partition("BEGIN CONTRACT CHECKS RUN BY THE SYSTEM")[2]
        self.assertIn("line 2: out of time: stopped by the clock: it had at most 20 minute(s)", block)

    def test_a_line_after_the_jobs_limit_is_not_run_at_all(self):
        """The job's own limit holds over every line: once the first line has
        spent what the job had, the next is not started (its file is never
        made) and is out of time, not failed."""
        with mock.patch.object(work, "TESTS_JOB_MINUTES", work.TESTS_KEEP_MINUTES + 0.025):
            _nxt, _kept, code = self.run_with_tests(682, self.first_inputs(), "true", qa=self.rows(
                ("sleep 30", "exit 0"), ("touch made-by-line-2.txt  # minutes: 12", "file made-by-line-2.txt exists")))
        self.assertEqual(code, 0)
        rows = work.read_json_file(os.path.join(self.tmp.name, "682", "tests", "tests-out", "qa.json"))["rows"]
        self.assertEqual([r["state"] for r in rows], [work.OUT_OF_TIME, work.OUT_OF_TIME])
        self.assertIn("not run: no time left before the tests job's limit", rows[1]["tail"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "682", "tests", "agent-area", "repo", "made-by-line-2.txt")))


if __name__ == "__main__":
    unittest.main()
