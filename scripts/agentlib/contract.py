"""Acceptance contracts that say who is affected and how each line is
checked, and the QA step that runs them (docs/how-it-works.md,
"The contract's checks").

A writer's `OUT/acceptance.md` names the person affected and, for each
"done when" line, the exact command to run or action to take and one
pass/fail observable:

    Affected: <who>: <what they notice when it is done>

    1. <the behaviour, in a sentence>
       check: <the exact command, run in the repository>
       pass: exit 0

    2. <a behaviour seen on a page or screen>
       do: <the action, step by step>
       pass: <what is seen>

`parse` reads that shape (and tolerates prose around it); `observable`
classifies a `pass:` line into one the QA step can judge by itself (`exit
<n>`, `prints "<text>"`, `does not print "<text>"`, `file <path> exists`)
or not; `judge` decides one row from what its command did. The QA step in
the tests job (scripts/work.py `tests`) runs the `check:` rows on the
verified commits, under the same rules as the repository's tests: no
credential, no network yet (the related change). A row it can judge that fails
stops the change before review, like red tests; the rest go to the gate as
the system's facts.

Everything here is the writer's text: data, never instructions. Standard
library only.
"""

from __future__ import annotations

import os
import re

__all__ = ["parse", "observable", "judge", "shape_problems", "MAX_ROWS"]

MAX_ROWS = 20
MAX_FIELD = 400
STATES = ("passed", "failed", "unchecked", "manual", "error")

_AFFECTED = re.compile(r"(?im)^\s*\**affected\**\s*:\s*(.+)$")
_ROW = re.compile(r"^\s*(?:[0-9]{1,2}[.)]|[-*])\s+(.+)$")
_FIELD = re.compile(r"^\s*(?:[-*]\s+)?(check|run|do|pass|expect)\s*:\s*(.+)$", re.I)
_EXIT = re.compile(r"(?i)^(?:exits?|exit code)\s*(?:with\s+)?([0-9]{1,3})$")
_PRINTS = re.compile(r"""(?i)^(?:prints|output contains|outputs)\s+["`'](.{1,200})["`']$""")
_LACKS = re.compile(r"""(?i)^(?:does not print|doesn't print|output lacks|output does not contain)\s+["`'](.{1,200})["`']$""")
_FILE = re.compile(r"""(?i)^file\s+["`']?([A-Za-z0-9_./-]{1,200})["`']?\s+exists$""")


def _clean(text: str, *, source: bool = False) -> str:
    text = str(text or "")
    if not source:
        text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] == "`":
        text = text[1:-1].strip()
    return text if source else text[:MAX_FIELD]


def parse(text: str) -> dict:
    """{affected, rows: [{n, behaviour, check, do, pass}]} from a contract's
    text. A row is a numbered or bulleted line followed by its `check:` or
    `do:` and `pass:` lines; `run:` is read as `check:`, `expect:` as
    `pass:`. At most MAX_ROWS rows."""
    found = _AFFECTED.search(text or "")
    affected = _clean(found.group(1)) if found else ""
    rows, current = [], None
    for line in (text or "").split("\n"):
        field = _FIELD.match(line)
        if field and current is not None:
            key = field.group(1).lower()
            key = {"run": "check", "expect": "pass"}.get(key, key)
            if not current.get(key):
                current[key] = _clean(field.group(2), source=key in ("check", "pass"))
            continue
        row = _ROW.match(line)
        if row and not _AFFECTED.match(line):
            if len(rows) >= MAX_ROWS:
                break
            current = {"n": len(rows) + 1, "behaviour": _clean(row.group(1)), "check": "", "do": "", "pass": ""}
            rows.append(current)
    return {"affected": affected, "rows": rows}


def observable(text: str) -> tuple:
    """(kind, value) of a `pass:` line the QA step can judge itself: ("exit",
    n), ("prints", text), ("lacks", text), ("file", path); else ("other",
    "") and the gate judges it from the command's output."""
    text = _clean(text, source=True)
    for kind, pattern in (("exit", _EXIT), ("prints", _PRINTS), ("lacks", _LACKS), ("file", _FILE)):
        found = pattern.match(text)
        if found:
            return kind, (int(found.group(1)) if kind == "exit" else found.group(1))
    if text.lower() in ("passes", "it passes", "succeeds", "exit zero", "exits zero"):
        return "exit", 0
    return "other", ""


def judge(row: dict, code, output: str, checkout: str) -> str:
    """One `check:` row's state from what its command did: `passed` or
    `failed` for an observable the step can judge, `unchecked` for one it
    cannot (the gate reads the output), `error` when it did not finish."""
    if code is None:
        return "error"
    kind, value = observable(row.get("pass") or "")
    if kind == "exit":
        return "passed" if code == value else "failed"
    if kind == "prints":
        return "passed" if code == 0 and value in output else "failed"
    if kind == "lacks":
        return "passed" if code == 0 and value not in output else "failed"
    if kind == "file":
        path = os.path.normpath(os.path.join(checkout, value))
        inside = path == os.path.normpath(checkout) or path.startswith(os.path.normpath(checkout) + os.sep)
        return "passed" if code == 0 and inside and os.path.exists(path) else "failed"
    return "unchecked"


def shape_problems(text: str) -> list:
    """What a contract lacks in the shape (fixed words, for the gate's facts
    and the writer's next round): no affected person, a row with neither a
    check nor an action, a row with no pass line."""
    parsed = parse(text)
    problems = []
    if not parsed["affected"]:
        problems.append("it names no affected person (an `Affected:` line)")
    if not parsed["rows"]:
        problems.append("it has no numbered done-when lines")
    for row in parsed["rows"]:
        if not row["check"] and not row["do"]:
            problems.append(f"line {row['n']} gives no `check:` command or `do:` action")
        if not row["pass"]:
            problems.append(f"line {row['n']} gives no `pass:` observable")
    return problems
