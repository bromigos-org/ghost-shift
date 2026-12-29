"""Score process adherence from supplied run records, without fetching history.

Each record contains one run's transcript lines in chronological order
(agentlib.transcript.Lines, or the corresponding session transcript lines)
and a caller-supplied bug_fix flag. Keep runs separate because tool references
are local to a run. Scores measure observable transcript evidence. Edits
made inside shell commands and test invocations outside the recognized
command forms are not inferred. An edit to a test, to test configuration
(conftest.py, pytest.ini, jest.config.*, ...) or to a snapshot is a test
edit: it is never a run's first code edit.

`audit` scores the sample of bug-fix runs a one-time audit reads, rule by
rule: each eligible run followed the rule, skipped it, or left evidence
that cannot settle it (unclear). Unclear runs are counted, never guessed
into either side, and stay out of the rate's denominator.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TypedDict

from .protected import is_test_config, is_test_path

__all__ = ["RunRecord", "RuleScore", "Adherence", "analyze", "format_report",
           "FOLLOWED", "SKIPPED", "UNCLEAR", "RuleTally", "Audit", "verdicts", "audit",
           "format_audit"]


class RunRecord(TypedDict):
    bug_fix: bool
    lines: Sequence[Mapping[str, object]]


@dataclass(frozen=True)
class RuleScore:
    followed: int
    eligible: int

    @property
    def rate(self) -> float | None:
        return self.followed / self.eligible if self.eligible else None


@dataclass(frozen=True)
class Adherence:
    runs: int
    reproduce_first: RuleScore
    post_edit: RuleScore


_TEST_FAILURE = re.compile(
    r"^FAILED \((?:[^\n)]*, )?failures=[1-9]\d*(?:, [^\n)]+)?\)$"
    r"|^(?:=+ )?[1-9]\d* failed(?:, [^\n]+)? in \d+(?:\.\d+)?s(?: =+)?$",
    re.MULTILINE,
)
_NO_EXECUTION = {"-h", "--help", "--version", "--collect-only", "--collectonly",
                 "--co", "--fixtures", "--fixtures-per-test", "--list-tests"}
_NO_TESTS = re.compile(r"^Ran 0 tests?\b|^(?:=+ )?no tests ran\b", re.MULTILINE)


def _test_command(command: str) -> bool:
    """Recognize a direct invocation, including a shell's -c/-lc wrapper."""
    try:
        args = shlex.split(command, comments=True)
        if (len(args) == 3 and PurePosixPath(args[0]).name in {"bash", "sh", "zsh"}
                and args[1] in {"-c", "-lc"}):
            command = args[2]
            args = shlex.split(command, comments=True)
    except ValueError:
        return False
    if (not args or _NO_EXECUTION.intersection(args)
            or any(char in command for char in "\n;&|<>`$")):
        return False
    executable = PurePosixPath(args[0]).name
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", executable):
        return args[1:3] in (["-m", "unittest"], ["-m", "pytest"])
    return (executable in {"pytest", "py.test"}
            or args[:2] == ["npm", "test"]
            or args[:2] == ["cargo", "test"]
            or args[:2] == ["go", "test"]
            or args[:2] == ["bash", "tests/run_suite.sh"])


def _test_edit(path: object) -> bool:
    """Whether an edit touched a test, test configuration or a snapshot
    (agentlib/protected.py: `is_test_path`, `is_test_config`), so it is not
    a code edit. An edit with no path counts as code."""
    return isinstance(path, str) and (is_test_path(path) or is_test_config(path))


def _run_evidence(lines: Sequence[Mapping[str, object]]) -> tuple[bool, bool, bool, bool]:
    """Return whether the run edited files and code, reproduced and re-ran."""
    last_edit = None
    first_code_edit = None
    first_failure = None
    last_test_start = None
    pending: dict[str, int] = {}
    failed_edits = {
        (line["ref"], line["tool"])
        for line in lines
        if line.get("kind") == "output" and line.get("error") and not line.get("expired")
        and isinstance(line.get("ref"), str) and isinstance(line.get("tool"), str)
    }
    for index, line in enumerate(lines):
        kind, ref, body = line.get("kind"), line.get("ref"), line.get("text")
        if line.get("expired"):
            continue
        if kind == "edit":
            tool = line.get("tool")
            if isinstance(ref, str) and isinstance(tool, str) and (ref, tool) in failed_edits:
                continue
            path = line.get("path")
            last_edit = index
            if first_code_edit is None and not _test_edit(path):
                first_code_edit = index
        elif kind == "run" and isinstance(ref, str):
            if isinstance(body, str) and not line.get("cut") and _test_command(body):
                pending[ref] = index
        elif kind == "output" and isinstance(ref, str):
            start = pending.pop(ref, None)
            if start is None or not isinstance(body, str) or _NO_TESTS.search(body):
                continue
            failed_test = bool(_TEST_FAILURE.search(body))
            if failed_test and first_failure is None:
                first_failure = index
            if failed_test or not line.get("error"):
                last_test_start = max(start, last_test_start) if last_test_start is not None else start

    return (
        last_edit is not None,
        first_code_edit is not None,
        first_failure is not None and first_code_edit is not None and first_failure < first_code_edit,
        last_test_start is not None and last_edit is not None and last_test_start > last_edit,
    )


def analyze(records: Iterable[RunRecord]) -> Adherence:
    """Count reproduce-first for bug fixes with code edits, and re-runs for
    any run with edits. Reproduction needs a failing test summary before
    the first code edit. Re-runs need a completed test invocation started
    after the last edit, including edits to tests.
    """
    runs = bug_fixes = reproduced = edited = retested = 0
    for record in records:
        runs += 1
        has_edits, has_code_edits, reproduced_first, reran = _run_evidence(record["lines"])
        if record["bug_fix"] and has_code_edits:
            bug_fixes += 1
            reproduced += reproduced_first
        if has_edits:
            edited += 1
            retested += reran
    return Adherence(runs, RuleScore(reproduced, bug_fixes), RuleScore(retested, edited))


def format_report(score: Adherence) -> str:
    """Render the sample size, counted runs and rate for each rule."""
    lines = [f"Process adherence across {score.runs} runs"]
    for label, rule in (("Reproduce-first", score.reproduce_first),
                        ("Post-edit test re-run", score.post_edit)):
        rate = rule.rate
        percentage = "n/a" if rate is None else f"{rate:.1%}"
        lines.append(f"- {label}: {rule.followed}/{rule.eligible} ({percentage})")
    return "\n".join(lines)


FOLLOWED, SKIPPED, UNCLEAR = "followed", "skipped", "unclear"


@dataclass(frozen=True)
class RuleTally:
    """One rule's verdicts over the eligible runs of a sample."""

    followed: int = 0
    skipped: int = 0
    unclear: int = 0

    @property
    def eligible(self) -> int:
        return self.followed + self.skipped + self.unclear

    @property
    def rate(self) -> float | None:
        """Followed among the runs the evidence settles; unclear runs are
        left out, not counted as either."""
        settled = self.followed + self.skipped
        return self.followed / settled if settled else None


@dataclass(frozen=True)
class Audit:
    runs: int
    bug_fixes: int
    reproduce_first: RuleTally
    same_test_rerun: RuleTally


# A test runner named in a command the recognizer does not accept (a pipe,
# `cd x && pytest`, a script): it may have run tests, so it is unclear.
# An error that still shows tests ran (unittest's summary line, pytest's
# "N error(s) in"): unclear as a reproduction, but the same test was run.
_TESTS_RAN = re.compile(
    r"^Ran [1-9]\d* tests? in |^(?:=+ )?(?:[^\n]*, )?[1-9]\d* errors? in \d+(?:\.\d+)?s",
    re.MULTILINE)

# The runner failed to load a test module, so no test ran even though its
# summary says "1 error in" (pytest) or "Ran 1 test" (unittest stands in a
# `_FailedTest` for the module). Recorded output: tests/test_adherence_audit.py
# PYTEST_COLLECTION_ERROR and UNITTEST_IMPORT_ERROR.
_COLLECTION_FAILED = re.compile(
    r"\berrors? during collection\b|^_* ?ERROR collecting |unittest\.loader\._FailedTest\b"
    r"|^ImportError: Failed to import test module:",
    re.MULTILINE)

_RUNNER_WORD = re.compile(
    r"(?:^|[\s/;&|(])(?:pytest|py\.test|unittest|npm\s+test|cargo\s+test|go\s+test|run_suite\.sh)\b")


def _gone(line: Mapping[str, object]) -> bool:
    """A line whose words the reader cannot see: the store's line view turns
    a line past its keep time into kind `expired` with no text or path
    (sessions/transcripts.py `line_view`), and a viewer gets no text."""
    if line.get("expired") or line.get("kind") == "expired":
        return True
    return line.get("kind") in ("run", "output") and not isinstance(line.get("text"), str)


def _argv(command: str) -> tuple[str, ...]:
    """A recognized test command's arguments, shell wrapper removed, so two
    spellings of the same invocation compare equal."""
    args = shlex.split(command, comments=True)
    if (len(args) == 3 and PurePosixPath(args[0]).name in {"bash", "sh", "zsh"}
            and args[1] in {"-c", "-lc"}):
        args = shlex.split(args[2], comments=True)
    return tuple(args)


@dataclass(frozen=True)
class _Test:
    argv: tuple[str, ...]
    start: int
    end: int | None        # the index of its output; None when it never finished
    outcome: str           # "failed", "passed", "none" (no tests ran), "errored"
                           # (an error, tests ran), "unclear" (no sign tests ran)


def _tests(lines: Sequence[Mapping[str, object]]) -> tuple[list[_Test], list[int]]:
    """Every recognized test invocation with its outcome, and the indexes of
    lines that may be test evidence the scorer cannot read."""
    started: dict[str, tuple[int, tuple[str, ...]]] = {}
    tests: list[_Test] = []
    doubtful: list[int] = []
    for index, line in enumerate(lines):
        kind, ref, body = line.get("kind"), line.get("ref"), line.get("text")
        if _gone(line):
            doubtful.append(index)
            continue
        if kind == "run" and isinstance(ref, str) and isinstance(body, str):
            if line.get("cut"):
                if _RUNNER_WORD.search(body):
                    doubtful.append(index)
            elif _test_command(body):
                started[ref] = (index, _argv(body))
            elif _RUNNER_WORD.search(body):
                doubtful.append(index)
        elif kind == "output" and isinstance(ref, str) and ref in started:
            start, argv = started.pop(ref)
            if not body.strip():
                # no words at all (a viewer's empty text, or a silent exit):
                # nothing shows a test ran
                outcome = "unclear"
            elif _TEST_FAILURE.search(body):
                outcome = "failed"
            elif _NO_TESTS.search(body):
                outcome = "none"
            elif line.get("error"):
                # an error with no failure summary; a collection failure
                # shows no test ran, whatever its summary says, and a cut
                # output may have lost the line that says so
                outcome = ("errored" if _TESTS_RAN.search(body) and not line.get("cut")
                           and not _COLLECTION_FAILED.search(body) else "unclear")
            else:
                outcome = "passed"
            tests.append(_Test(argv, start, index, outcome))
    tests.extend(_Test(argv, start, None, "unclear") for start, argv in started.values())
    return tests, doubtful


def _edits(lines: Sequence[Mapping[str, object]]) -> tuple[int | None, int | None]:
    """The first code edit and the last edit of any kind, as `analyze` sees
    them (a failed edit tool call is no edit)."""
    failed = {
        (line["ref"], line["tool"])
        for line in lines
        if line.get("kind") == "output" and line.get("error") and not _gone(line)
        and isinstance(line.get("ref"), str) and isinstance(line.get("tool"), str)
    }
    first_code = last = None
    for index, line in enumerate(lines):
        if line.get("kind") != "edit" or _gone(line):
            continue
        if (line.get("ref"), line.get("tool")) in failed:
            continue
        last = index
        if first_code is None and not _test_edit(line.get("path")):
            first_code = index
    return first_code, last


def verdicts(lines: Sequence[Mapping[str, object]]) -> tuple[str, str] | None:
    """One bug-fix run's verdict on each rule, or None when the run made no
    code edit (neither rule applies).

    Reproduce before editing: followed when a recognized test finished with
    a failure summary before the first code edit; unclear when, before that
    edit, a test ended in an error without a failure summary, a test started
    before it and finished only after it (whatever its outcome) or never, a test runner ran in a form the
    recognizer does not accept, or a line's words are gone; skipped
    otherwise (only passing tests, or none).

    Rerun the same test after editing: the reference is the reproducing
    test (or, without one, every test that finished before the last edit
    and shows tests ran: a summary, a clean exit, or an error with a
    "Ran N tests" or "N errors in" line; a command that ran no test, such
    as one not found or one whose test collection or module import failed,
    is no reference, and neither is an error whose output was cut or any
    output with no words).
    Followed when a recognized test with exactly the same arguments started
    after the last edit and finished with a summary or a clean exit;
    unclear when the only test after the last edit is a different
    invocation (it may or may not include the same test), there was no
    earlier test to compare with, a test after it has no readable outcome,
    or a line after it is unreadable; skipped when no test ran after it.
    """
    first_code, last_edit = _edits(lines)
    if first_code is None or last_edit is None:
        return None
    tests, doubtful = _tests(lines)

    reproducing = [t for t in tests if t.outcome == "failed" and t.end is not None
                   and t.end < first_code]
    if reproducing:
        reproduce = FOLLOWED
    elif any(i < first_code for i in doubtful) or any(
            t.start < first_code
            and (t.outcome in ("unclear", "errored")
                 or (t.outcome != "none" and t.end > first_code))
            for t in tests):
        reproduce = UNCLEAR
    else:
        reproduce = SKIPPED

    reference = {t.argv for t in reproducing} or {
        t.argv for t in tests if t.end is not None and t.end < last_edit
        and t.outcome in ("failed", "passed", "errored")}
    after = [t for t in tests if t.start > last_edit and t.outcome != "none"]
    if any(t.argv in reference and t.outcome in ("failed", "passed", "errored") for t in after):
        rerun = FOLLOWED
    elif after or any(i > last_edit for i in doubtful):
        rerun = UNCLEAR
    else:
        rerun = SKIPPED
    return reproduce, rerun


def audit(records: Iterable[RunRecord]) -> Audit:
    """Tally both rules over the bug-fix runs that edited code; a run not
    marked as a bug fix, or one with no code edit, is counted in `runs`
    only."""
    runs = bug_fixes = 0
    counts = {rule: {FOLLOWED: 0, SKIPPED: 0, UNCLEAR: 0} for rule in ("reproduce", "rerun")}
    for record in records:
        runs += 1
        if not record["bug_fix"]:
            continue
        verdict = verdicts(record["lines"])
        if verdict is None:
            continue
        bug_fixes += 1
        counts["reproduce"][verdict[0]] += 1
        counts["rerun"][verdict[1]] += 1
    return Audit(runs, bug_fixes, RuleTally(**counts["reproduce"]), RuleTally(**counts["rerun"]))


def format_audit(score: Audit) -> str:
    """The sample, then each rule's counts and its own rate over the runs
    the evidence settles."""
    lines = [f"Bug-fix adherence across {score.runs} runs, "
             f"{score.bug_fixes} bug fixes that edited code"]
    for label, rule in (("Reproduce before editing", score.reproduce_first),
                        ("Rerun the same test after editing", score.same_test_rerun)):
        rate = rule.rate
        percentage = "n/a" if rate is None else f"{rate:.1%}"
        lines.append(f"- {label}: {rule.followed} followed, {rule.skipped} skipped, "
                     f"{rule.unclear} unclear; rate {rule.followed}/{rule.followed + rule.skipped} "
                     f"({percentage})")
    return "\n".join(lines)
