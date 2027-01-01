"""The bug-fix audit's tally over a synthetic sample in which every count of
both rules is non-zero and the two rules' rates differ (agentlib/adherence.py
`audit`, `format_audit`).

tests/test_adherence_audit.py checks each verdict one run at a time; its
sample for the tally never has an unclear rerun. Here a sample has followed,
skipped and unclear runs for reproduce-before-editing and for
rerun-the-same-test-after-editing alike, so a tally that mixed the two rules,
folded unclear into skipped, or counted unclear in a rate would fail.

The transcripts are synthetic, built through the real normalizer
(agentlib/transcript.py `Lines`, from Codex's paired command events), so the
numbers are no historical adherence rate; the real audit reads the session
store from a lab runner.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agentlib import adherence, transcript

F, S, U = adherence.FOLLOWED, adherence.SKIPPED, adherence.UNCLEAR
COMMAND = "python3 -m unittest discover -s tests -p test_parser.py"
OTHER = "python3 -m pytest tests/test_parser.py"
UNRECOGNIZED = "cd repo && pytest tests/test_parser.py"
FAILURE = "Ran 1 test in 0.001s\n\nFAILED (failures=1)"
ERRORED = "Ran 1 test in 0.001s\n\nFAILED (errors=1)"
SUCCESS = "Ran 1 test in 0.001s\n\nOK"


class Run:
    """One run's lines, through the real normalizer."""

    def __init__(self, bug_fix=True):
        self.normalizer = transcript.Lines()
        self.record = {"bug_fix": bug_fix, "lines": []}

    def event(self, event_type, **item):
        self.record["lines"].extend(self.normalizer.of({"type": event_type, "item": item}))
        return self

    def edit(self, path="src/parser.py"):
        return self.event("item.completed", type="file_change",
                          changes=[{"path": path, "kind": "update"}])

    def test(self, ref, status=0, output=SUCCESS, command=COMMAND):
        self.event("item.started", type="command_execution", id=ref, command=command)
        return self.event("item.completed", type="command_execution", id=ref,
                          exit_code=status, aggregated_output=output)


def sample():
    """Each bug-fix run with the verdicts it should get, and two runs neither
    rule applies to."""
    return [
        # reproduced, fixed, same test again
        (Run().test("red", 1, FAILURE).edit().test("green"), (F, F)),
        (Run().test("red", 1, FAILURE).edit().test("green"), (F, F)),
        # reproduced, fixed, then a different invocation: may not be the same test
        (Run().test("red", 1, FAILURE).edit().test("green", command=OTHER), (F, U)),
        # reproduced, fixed, never tested again
        (Run().test("red", 1, FAILURE).edit(), (F, S)),
        # edited first, tested after: nothing earlier to compare with
        (Run().edit().test("green"), (S, U)),
        # edited, never tested
        (Run().edit(), (S, S)),
        # edited first, then a runner in a form the scorer cannot read
        (Run().edit().test("green", command=UNRECOGNIZED), (S, U)),
        # an error with no failure summary before the fix, the same test after
        (Run().test("red", 1, ERRORED).edit().test("green"), (U, F)),
    ], [
        Run(bug_fix=False).test("red", 1, FAILURE).edit("src/feature.py").test("green"),
        Run().edit("tests/test_parser.py").test("green"),
    ]


class EveryCountOfBothRules(unittest.TestCase):
    def test_each_run_gets_its_verdicts(self):
        scored, _ = sample()
        for index, (run, expected) in enumerate(scored):
            with self.subTest(run=index):
                self.assertEqual(adherence.verdicts(run.record["lines"]), expected)

    def test_runs_neither_rule_applies_to_are_counted_only_as_runs(self):
        _, others = sample()
        self.assertEqual(adherence.audit(run.record for run in others),
                         adherence.Audit(2, 0, adherence.RuleTally(), adherence.RuleTally()))

    def test_sample_size(self):
        """Ten runs go in; the two neither rule applies to are counted as runs
        but not as bug fixes."""
        scored, others = sample()
        score = adherence.audit([run.record for run, _ in scored] + [run.record for run in others])
        self.assertEqual((score.runs, score.bug_fixes),
                         (len(scored) + len(others), len(scored)))

    def test_tally_is_the_sum_of_the_expected_verdicts(self):
        """The counts come from the verdicts written by hand next to each run
        in `sample()`, not from the scorer's output."""
        scored, others = sample()
        expected = {rule: {F: 0, S: 0, U: 0} for rule in (0, 1)}
        for _, verdict in scored:
            for rule in (0, 1):
                expected[rule][verdict[rule]] += 1
        score = adherence.audit([run.record for run, _ in scored] + [run.record for run in others])
        for rule, tally in ((0, score.reproduce_first), (1, score.same_test_rerun)):
            with self.subTest(rule=rule):
                self.assertEqual((tally.followed, tally.skipped, tally.unclear),
                                 (expected[rule][F], expected[rule][S], expected[rule][U]))
                self.assertTrue(all(expected[rule].values()), "every count is non-zero")
                self.assertAlmostEqual(
                    tally.rate, expected[rule][F] / (expected[rule][F] + expected[rule][S]))

    def test_tally_matches_counts_taken_by_hand(self):
        """The audit's counts and rates against fixed numbers counted by hand
        from the run descriptions in `sample()`, not from its verdict column
        or the scorer: reproduce before editing is followed by the four runs
        that saw a failure before the edit, skipped by the three that edited
        first, unclear for the one that only errored; rerun the same test is
        followed by the three runs that ran the first command again after the
        edit, skipped by the two that never tested after it, unclear for the
        three whose later test has nothing to match or an unreadable runner.
        So the audit is held to an oracle that `verdicts` and the
        annotations do not feed, and the annotations to the same numbers."""
        by_hand = {0: (4, 3, 1), 1: (3, 2, 3)}
        scored, others = sample()
        score = adherence.audit([run.record for run, _ in scored] + [run.record for run in others])
        self.assertEqual((score.runs, score.bug_fixes), (10, 8))
        for rule, tally in ((0, score.reproduce_first), (1, score.same_test_rerun)):
            followed, skipped, unclear = by_hand[rule]
            with self.subTest(rule=rule):
                self.assertEqual((tally.followed, tally.skipped, tally.unclear),
                                 (followed, skipped, unclear))
                self.assertEqual(tally.eligible, 8)
                self.assertAlmostEqual(tally.rate, followed / (followed + skipped))
                self.assertEqual(tuple(sum(1 for _, verdict in scored if verdict[rule] == v)
                                       for v in (F, S, U)), by_hand[rule])
        self.assertAlmostEqual(score.reproduce_first.rate, 4 / 7)
        self.assertAlmostEqual(score.same_test_rerun.rate, 3 / 5)

    def test_an_unclear_run_moves_no_rate(self):
        scored, _ = sample()
        before = adherence.audit(run.record for run, _ in scored)
        ambiguous = Run().test("red", 1, ERRORED).edit().test("green", command=OTHER)
        self.assertEqual(adherence.verdicts(ambiguous.record["lines"]), (U, U))
        after = adherence.audit([run.record for run, _ in scored] + [ambiguous.record])
        for old, new in ((before.reproduce_first, after.reproduce_first),
                         (before.same_test_rerun, after.same_test_rerun)):
            self.assertEqual(new.unclear, old.unclear + 1)
            self.assertEqual((new.followed, new.skipped), (old.followed, old.skipped))
            self.assertEqual(new.rate, old.rate)
            self.assertEqual(new.eligible, old.eligible + 1)

    def test_each_rule_moves_on_its_own(self):
        """A run that reproduced and never reran raises the first rule's rate
        and lowers the second's."""
        scored, _ = sample()
        before = adherence.audit(run.record for run, _ in scored)
        after = adherence.audit([run.record for run, _ in scored]
                                + [Run().test("red", 1, FAILURE).edit().record])
        self.assertEqual(after.reproduce_first.followed, before.reproduce_first.followed + 1)
        self.assertEqual(after.same_test_rerun.skipped, before.same_test_rerun.skipped + 1)
        self.assertGreater(after.reproduce_first.rate, before.reproduce_first.rate)
        self.assertLess(after.same_test_rerun.rate, before.same_test_rerun.rate)

    def test_report_carries_each_rules_own_counts(self):
        """Each rule's line in the report shows the counts of the verdicts
        written by hand in `sample()`, and a rate over followed and skipped
        only; the two lines differ, so a report that printed one rule's
        numbers twice would fail."""
        scored, others = sample()
        report = adherence.format_audit(
            adherence.audit([run.record for run, _ in scored] + [run.record for run in others]))
        lines = report.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn(f"{len(scored) + len(others)} runs, {len(scored)} bug fixes", lines[0])
        for rule, (line, label) in enumerate(((lines[1], "Reproduce before editing"),
                                              (lines[2], "Rerun the same test after editing"))):
            followed = sum(1 for _, verdict in scored if verdict[rule] == F)
            skipped = sum(1 for _, verdict in scored if verdict[rule] == S)
            unclear = sum(1 for _, verdict in scored if verdict[rule] == U)
            with self.subTest(rule=label):
                self.assertTrue(line.startswith(f"- {label}: "))
                self.assertIn(f"{followed} followed, {skipped} skipped, {unclear} unclear", line)
                self.assertIn(f"rate {followed}/{followed + skipped} "
                              f"({followed / (followed + skipped):.1%})", line)
        self.assertNotEqual(lines[1].split(": ", 1)[1], lines[2].split(": ", 1)[1])


if __name__ == "__main__":
    unittest.main()
