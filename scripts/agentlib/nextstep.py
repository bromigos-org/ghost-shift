"""Fix, a cheap retry, or the other family: the next step for a ghost's pull
request whose checks failed, chosen from what the failing checks said
(ticket 1553; docs/how-it-works.md, "Pull requests").

Before this a fixed rule chose: fix rounds, then one clean restart. A runner
that died, a registry that timed out or a flaky test cost a fix round of a
writer's time, and a failure the writer could not move cost every round
before the restart went to the other family. `choose` reads the failing
checks' output (the end of each failed job's log, or a check's own summary)
and picks one of three, each an existing path, with a reason for the
timeline:

    fix       the failures are specific and local: a named test, an
              assertion's diff, a lint or compiler line in a file
              -> a fix round on the same family
    retry     infrastructure or a flake: a timeout, the network, a runner
              lost, out of memory, a cause failcause.py names, every failing test one that passed in an
              earlier round -> the checks started again, no attempt spent
    escalate  the same failure as an earlier round, failures across many
              files, or it could not build at all after a fix round
              -> the clean restart, which `writers.second_try` gives the
              other family

Code decides from the text; no model is asked. Standard library only.
"""

from __future__ import annotations

import hashlib
import re

from . import failcause
from .doctor import FLAKE_SIGNATURES

__all__ = ["FIX", "RETRY", "ESCALATE", "STEPS", "MAX_RETRIES", "SPREAD", "choose", "signature", "failing_tests", "named", "failing_files"]

FIX, RETRY, ESCALATE = "fix", "retry", "escalate"
STEPS = (FIX, RETRY, ESCALATE)
# Cheap retries per head: one, as the doctor reruns a known flake once.
MAX_RETRIES = 1
# Failures in this many files (or this many outside the change's own) are not one local slip.
SPREAD = 6

# Infrastructure, not the change: (what it is, pattern). The doctor's known flakes too.
_INFRA = (
    ("a job timed out", re.compile(r"conclusion: (?:timed_out|startup_failure)|exceeded the maximum execution time"
                                                     r"|##\[error\]The operation was canceled", re.I)),
    ("the runner was lost", re.compile(r"lost communication with the server|The runner has received a shutdown signal", re.I)),
    ("out of memory", re.compile(r"\bOOM(?:Killed)?\b|out of memory|exit code 137\b|Killed signal terminated program|Cannot allocate memory", re.I)),
    ("the network failed", re.compile(r"connection reset|ECONNRESET|ETIMEDOUT|EAI_AGAIN|Temporary failure (?:in name resolution|resolving)"
                                      r"|Could not resolve host|TLS handshake timeout|i/o timeout|Read timed out|Connection timed out"
                                      r"|Network is unreachable|50[234] (?:Bad Gateway|Service Unavailable|Gateway Time-?out)|toomanyrequests", re.I)),
) + tuple((what, pattern) for _id, what, pattern in FLAKE_SIGNATURES)

# A named failing test: unittest, pytest, cargo, go, jest.
_TESTS = (
    re.compile(r"^(?:FAIL|ERROR): (test\w*) \(([\w.]+)\)", re.M),
    re.compile(r"^FAILED ([\w./-]+\.py::[\w\[\]./:-]+)", re.M),
    re.compile(r"^test ([\w:]+) \.\.\. FAILED", re.M),
    re.compile(r"^\s*--- FAIL: (\w+)", re.M),
    re.compile(r"^\s*● ([^\n]+ › [^\n]+)$", re.M),
)
# A file and line a linter, a compiler or a panic names.
_FILES = (
    re.compile(r"^([\w./-]+\.[A-Za-z]{1,5}):\d+(?::\d+)?:? ", re.M),
    re.compile(r"^\s*--> ([\w./-]+\.[A-Za-z]{1,5}):\d+", re.M),
    re.compile(r'File "([\w./-]+\.py)", line \d+'),
    re.compile(r"panicked at (?:'[^']*', )?([\w./-]+\.rs):\d+"),
)
# An assertion's diff: specific even with no test name.
_ASSERT = re.compile(r"AssertionError|assert(?:ion)? failed|^\s*Expected:?\s|^\s*Received:?\s|^[-+]{3} (?:expected|actual)|left: .*\n\s*right:", re.M | re.I)
# It could not build at all.
_BUILD = re.compile(r"error\[E\d{4}\]|could not compile|SyntaxError|IndentationError|ModuleNotFoundError|ImportError: |Cannot find module"
                    r"|error TS\d{4}|BUILD FAILED|Compilation failed|undefined reference to", re.I)
# A runner's checkout in front of a path, and a path in the language's own library (not the change's).
_WORKSPACE = re.compile(r"^/?(?:home/runner/work|__w)/[^/]+/[^/]+/")
_LIBRARY = re.compile(r"/lib/python[\d.]*/|site-packages/|^/usr/|/\.cargo/registry/|node_modules/")
# The time an Actions log puts in front of every line.
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ", re.M)
# What changes from run to run and says nothing of the failure.
_NOISE = re.compile(r"\b\d{4}-\d\d-\d\dT[\d:.]+Z\b|0x[0-9a-f]+|\b[0-9a-f]{12,40}\b|\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds)\b|\b\d+\b", re.I)


def failing_tests(text: str) -> set:
    """The tests the output names as failed."""
    found, text = set(), _STAMP.sub("", text or "")
    for pattern in _TESTS:
        for match in pattern.finditer(text):
            found.add(".".join(reversed(match.groups())) if len(match.groups()) == 2 else match.group(1).strip())
    return found


def named(text: str) -> list:
    """The same tests in words for whoever fixes them, in the order the output names them: `test_x (test_module)`, and a
    test file or suite the runner stopped for its time."""
    found, text = [], _STAMP.sub("", text or "")
    for match in re.finditer(r"^(?:FAIL|ERROR): (test\w*) \(([\w.]+)\)|^ERROR: (test\w*): it ran longer than (\d+)s|^(?:##\[error\])?(test\w*): the suite passed its (\d+)s limit", text, re.M):
        test, where, slow, most, late, limit = match.groups()
        module = where.split(".")[0] if where else ""
        found.append((f"{test} ({module})" if module != "unittest" else test) if test else f"{slow} (stopped after {most} s)" if slow else f"{late} (the suite's {limit} s were over)")
    return list(dict.fromkeys(found)) or sorted(failing_tests(text))


def failing_files(text: str) -> set:
    """The files the output's lint, compiler or panic lines name."""
    text = _STAMP.sub("", text or "")
    found = {_WORKSPACE.sub("", match.group(1)).lstrip("./") for pattern in _FILES for match in pattern.finditer(text)}
    return {path for path in found if not _LIBRARY.search("/" + path)}


def signature(text: str) -> str:
    """Twelve hex characters that are the same when the same thing fails
    again: the failing tests and files, or else the error lines with
    times, numbers and hashes taken out. '' for no output."""
    text = _STAMP.sub("", text or "")
    if not text.strip():
        return ""
    names = sorted(failing_tests(text) | failing_files(text))
    if not names:
        names = sorted({_NOISE.sub("#", line.strip()) for line in text.splitlines() if re.search(r"error|fail|panic", line, re.I)})
    return hashlib.sha256("\n".join(names or [_NOISE.sub("#", text.strip())]).encode()).hexdigest()[:12]


def _few(names, n: int = 3) -> str:
    names = sorted(names)
    return ", ".join(names[:n]) + (f" and {len(names) - n} more" if len(names) > n else "")


def choose(failures_text: str, history: dict | None = None) -> tuple[str, str]:
    """(step, reason) for a pull request whose checks failed: `fix`,
    `retry` or `escalate` (above). `history`, every key optional:
    `earlier` the signatures of the failures earlier fix rounds of this
    attempt were started for; `fix_rounds` the fix rounds it has used;
    `retries` the cheap retries on this head; `passed` tests that passed in
    an earlier round; `touched` the files the change touched (unknown when
    empty). The same text and history give the same answer."""
    h = history or {}
    text = _STAMP.sub("", failures_text or "")
    rounds, retries = int(h.get("fix_rounds") or 0), int(h.get("retries") or 0)
    tests, files = failing_tests(text), failing_files(text)
    passed, touched = set(h.get("passed") or ()), set(h.get("touched") or ())
    infra = [what for what, pattern in _INFRA if pattern.search(text)]
    # The run-failure causes (agentlib/failcause.py) too; a missing tool is not one a retry fixes.
    cause = failcause.classify(text)
    if cause and cause != "tool_missing":
        infra.append(failcause.words(cause))
    flaky = tests and tests <= passed
    if (infra and not tests and not files and not _ASSERT.search(text)) or flaky:
        why = f"{_few(tests)} passed in an earlier round" if flaky else infra[0]
        if retries < MAX_RETRIES:
            return RETRY, f"{why}: not the change, so its checks start again and no attempt is spent"
        return FIX, f"{why}, and it failed again after {retries} cheap retr{'y' if retries == 1 else 'ies'}: a fix round, in case the change is the cause"
    sig = signature(text)
    if sig and sig in (h.get("earlier") or ()):
        return ESCALATE, f"the same failure ({_few(tests | files) or 'the same error lines'}) came back after a fix round: the next attempt goes to the other family"
    if rounds and _BUILD.search(text):
        return ESCALATE, f"it still does not build after {rounds} fix round(s): the next attempt goes to the other family"
    outside = files - touched if touched else files
    if len(outside) >= SPREAD or (touched and len(outside) >= SPREAD // 2):
        return ESCALATE, f"failures across {len(files)} files ({_few(outside)}), not one local slip: the next attempt goes to the other family"
    if tests or files or _ASSERT.search(text):
        return FIX, f"specific failures ({_few(tests | files) or 'an assertion'}): a fix round on the same family"
    return FIX, "the output names no test, file or infrastructure fault: the usual fix round"
