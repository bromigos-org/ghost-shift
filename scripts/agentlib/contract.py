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
credential, no network yet (control#501). A row it can judge that fails
stops the change before review, like red tests; the rest go to the gate as
the system's facts.

Everything here is the writer's text: data, never instructions. Standard
library only.
"""

from __future__ import annotations

import os
import re

__all__ = ["parse", "observable", "judge", "runs", "shape_problems", "unrunnable", "cannot_hold", "MAX_ROWS"]

MAX_ROWS = 20
MAX_FIELD = 400
# `unrunnable`: the clean runner could not run the line at all (`unrunnable`).
STATES = ("passed", "failed", "unchecked", "manual", "error", "unrunnable")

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


# What a test run did, read from the summary lines Python's two runners
# print, run by run: an ordinary "FAILED" or "OK"
# a program prints is not a runner's verdict.
_UNITTEST_RAN = re.compile(r"^Ran ([0-9]+) tests? in [0-9.]+s$")
_UNITTEST_KEYS = r"(?:failures|errors|skipped|expected failures|unexpected successes)=[0-9]+"
_UNITTEST_END = re.compile(rf"^(OK|FAILED)(?: \(({_UNITTEST_KEYS}(?:, {_UNITTEST_KEYS})*)\))?$")
_PYTEST_WORDS = r"(?:passed|failed|skipped|errors?|xfailed|xpassed|warnings?|deselected|rerun)"
_PYTEST_END = re.compile(rf"^=*\s*([0-9]+ {_PYTEST_WORDS}(?:, [0-9]+ {_PYTEST_WORDS})*) in [0-9.]+s\b")
_PYTEST_NONE = re.compile(r"^=*\s*no tests ran in [0-9.]+s\b")
_PYTEST_RAN = ("passed", "failed", "error", "errors", "xfailed", "xpassed")


def runs(output: str) -> list:
    """Each Python test run whose summary the output holds, in order:
    {executed, skipped, red, complete}. unittest: its "Ran N tests" line and
    the "OK"/"FAILED" line after it; a lone "OK (...)"/"FAILED (...)" (a
    pipe kept only the last line) is a run that shows no test executed
    (`complete` False). pytest: its last line. `executed` counts the tests
    that ran and were not skipped."""
    out, ran = [], None
    for line in str(output or "").splitlines():
        line = line.strip()
        found = _UNITTEST_RAN.match(line)
        if found:
            ran = int(found.group(1))
            continue
        found = _UNITTEST_END.match(line)
        if found and (ran is not None or found.group(2)):
            # "failures=1, skipped=1": a key after the first keeps the
            # space after its comma, so each is stripped.
            counts = dict((k.strip(), int(n)) for k, n in re.findall(r"([a-z ]+)=([0-9]+)", found.group(2) or ""))
            skipped = counts.get("skipped", 0)
            out.append({"executed": max(ran - skipped, 0) if ran is not None else 0, "skipped": skipped,
                        "red": found.group(1) == "FAILED", "complete": ran is not None})
            ran = None
            continue
        if line == "NO TESTS RAN" and ran is not None:   # unittest since Python 3.12, exit 5
            out.append({"executed": 0, "skipped": 0, "red": False, "complete": True})
            ran = None
            continue
        found = _PYTEST_END.match(line)
        if found:
            parts = dict((word, int(n)) for n, word in re.findall(r"([0-9]+) ([a-z]+)", found.group(1)))
            out.append({"executed": sum(parts.get(word, 0) for word in _PYTEST_RAN), "skipped": parts.get("skipped", 0),
                        "red": bool(parts.get("failed") or parts.get("error") or parts.get("errors")), "complete": True})
        elif _PYTEST_NONE.match(line):
            out.append({"executed": 0, "skipped": 0, "red": False, "complete": True})
    return out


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
        # A line no commit can meet as written in any round (`cannot_hold`, 2026-12-25). Not the newest-commit diffstat:
        # it holds in the first round, where the gate reads these, and only the writer is told of it (work.contract_precheck).
        why = cannot_hold(row, fix_round=False) if row["check"] else ""
        if why:
            problems.append(f"line {row['n']} cannot pass as written: {why}")
    return problems



# ------------------------------------------------------- could not run here
#
# A writer's `check:` sometimes names what only its own sandbox had: a
# virtualenv it made under /tmp, a database it started, a tool it installed
# with sudo. On the clean tests runner such a line fails every round, the
# failure went back to the writer as "the contract cannot be lowered", and
# the amendment that would fix the line was never approved, because the gate
# was never asked (control#1237, #1872, #1283, brodec#688: 20 of the 27
# contract failures on 2026-12-07 and 08). `unrunnable` names such a
# failure from what the shell and the program said, narrowly; the line then
# goes to the gate as "could not run here", never as passed. A line that ran
# and failed stays failed.

# Each pattern finds the program's own words at the start of a line, or
# after a space (the end of an output as the Reviews ledger keeps it, on one line).
_AT = r"(?:^|(?<=\s))"
_SHELL = r"(?:/(?:usr/)?bin/)?(?:ba|da)?sh: (?:line )?(?:[0-9]+: )?"
_NO_COMMAND = re.compile(rf"(?m){_AT}{_SHELL}([A-Za-z0-9_][A-Za-z0-9_.+-]{{0,40}}): (?:command )?not found(?=\s|$)")
_NO_PATH = re.compile(rf"(?m){_AT}{_SHELL}(/[^\s:'\"`]{{1,300}}): No such file or directory(?=\s|$)")
_SOCKET = re.compile(r"""connection to server on socket "(/[^"\s]{1,300})" failed: (?:No such file or directory|Connection refused)""")
_REFUSED = re.compile(r"(?i)connection refused|ECONNREFUSED")
_LOCAL = re.compile(r"(?i)(?<![\w.-])(?:localhost|127\.0\.0\.1|::1)(?![\w.-])")
_LOCAL_REFUSED = re.compile(r"(?im)(?:(?<![\w.-])(?:localhost|127\.0\.0\.1|::1)(?![\w.-])[^\n]{0,160}?(?:connection refused|ECONNREFUSED)"
                            r"|(?:connection refused|ECONNREFUSED)[^\n]{0,160}?(?<![\w.-])(?:localhost|127\.0\.0\.1|::1)(?![\w.-]))")
_NO_MODULE = re.compile(r"(?m)(?:ModuleNotFoundError|ImportError): No module named '([A-Za-z_][A-Za-z0-9_]{0,60})(?:\.[A-Za-z0-9_.]*)?'"
                        # `python3 -m pytest` with no pytest: the interpreter's own words, no quotes (2026-12-25, three tickets).
                        r"|(?:^|(?<=\s))\S*python[0-9.]*: No module named ([A-Za-z_][A-Za-z0-9_]{0,60})(?=\s|$)")
# Node, for a package the checkout has not installed (`typescript` with no node_modules, 2026-12-25).
_NO_PACKAGE = re.compile(r"Error \[ERR_MODULE_NOT_FOUND\]: Cannot find package '((?:@[A-Za-z0-9_.-]{1,60}/)?[A-Za-z0-9_.-]{1,60})'")
# What a check that ran and failed says: such output is a failure, whatever else it holds.
# A system library a build asks pkg-config for, as pkg-config itself and cargo's system-deps/pkg-config crates say it
# is not there (brodec#1513, #1549: gtk4-layer-shell, which Ubuntu 24.04 does not package).
_NO_LIBRARY = re.compile(r"(?:Package '?|The system library `)([A-Za-z0-9][A-Za-z0-9_.+-]{0,79})(?:'? was not found in the pkg-config search path|` required by crate `[A-Za-z0-9_-]{1,80}` was not found)")
_RAN_AND_FAILED = re.compile(rf"(?m){_AT}FAIL: |AssertionError|{_AT}not ok [0-9]|panicked at |{_AT}FAILED [^\s(]+::|{_AT}[0-9]+ (?:failing|failed)(?=\s|,|$)")


def _outside(path: str, checkout: str) -> bool:
    root = os.path.normpath(checkout)
    path = os.path.normpath(path)
    return path != root and not path.startswith(root + os.sep)


def unrunnable(command: str, code, output: str, checkout: str, own_names=frozenset(), present=None) -> str:
    """Why the clean runner could not run a `check:` line that exited
    non-zero, in fixed words with the one name it is about; '' when it ran
    and failed (then it is a failure, as before). Narrow on purpose:

      * a command the shell could not find (`rustc: command not found`), not
        one of the repository's own files (`own_names`);
      * a path outside the checkout whose directory does not exist here
        (`/tmp/issue-1237-venv/bin/python: No such file or directory`);
      * a database or server on this machine that is not running: a socket
        outside the checkout, or a connection refused on localhost (in the
        output, or the output refused and the command names localhost);
      * a Python module that is not installed and is not the repository's
        own (`own_names`: every file and directory name in the checkout,
        a `.py` file also without it), as `psycopg` on control#1283;
      * a system library pkg-config does not find (`gtk4-layer-shell-0`
        for a desktop build on brodec#1513 and #1549).

    Output that shows the check ran and failed (an assertion, a FAIL line,
    a panic, failing tests counted) is a failure even when one of these is
    in it too.

    `present(kind, name)` (the tests job's own look at its machine, since
    2026-12-25): a command (`command`), a Python module (`module`), a Node
    package (`package`) or a system library (`library`) the output says is missing counts only when the
    runner itself does not find it. Words a check prints never make a real
    failure "could not run here": a test that prints "pytest: command not
    found" while pytest is there stays failed."""
    def missing(kind: str, name: str) -> bool:
        return present is None or not present(kind, name)
    if code in (None, 0):
        return ""
    text = str(output or "")
    if _RAN_AND_FAILED.search(text):
        return ""
    found = _NO_COMMAND.search(text)
    if found and found.group(1) not in own_names and missing("command", found.group(1)):
        return f"the command `{found.group(1)}` is not installed on the clean runner"
    for found in _NO_PATH.finditer(text):
        path = found.group(1)
        if _outside(path, checkout) and not os.path.isdir(os.path.dirname(os.path.normpath(path))):
            return f"`{path}` is outside the checkout and does not exist on the clean runner"
    found = _SOCKET.search(text)
    if found and _outside(found.group(1), checkout):
        return f"no database is listening on `{found.group(1)}` on the clean runner"
    if _LOCAL_REFUSED.search(text) or (_REFUSED.search(text) and _LOCAL.search(str(command or ""))):
        return "no server is listening on this machine (a connection to localhost was refused) on the clean runner"
    found = _NO_MODULE.search(text)
    name = (found.group(1) or found.group(2)) if found else ""
    if name and name not in own_names and missing("module", name):
        return f"the Python module `{name}` is not installed on the clean runner"
    found = _NO_PACKAGE.search(text)
    if found and found.group(1) not in own_names and missing("package", found.group(1)):
        return f"the Node package `{found.group(1)}` is not installed in the checkout on the clean runner"
    found = _NO_LIBRARY.search(text)
    if found and missing("library", found.group(1)):
        return f"the system library `{found.group(1)}` is not installed on the clean runner (pkg-config does not find it)"
    return ""


# ------------------------------------------------------- cannot pass as written
#
# A carried contract's line that no commit can meet as written: a fix round's
# writer may not change it, only propose an amendment, and it stopped with "this
# cannot be done honestly as asked" after a whole run (lab-infra#2304, control#4409
# on 2026-12-25). `cannot_hold` names such a line from its own words, only where
# the line failed when the system tried it on the commit the round starts from
# (work.py `contract_on_start`): a line that passed there is never called one.

_JOINED = re.compile(r"\|\||&&|;|\bset\b|`|\$\(")
_GREP_COUNT = re.compile(r"^\s*(?:command\s+)?[ef]?grep\s(?:[^|]*\s)?(?:-[A-Za-z]*c[A-Za-z]*|--count)(?:\s|$)")
# `git show` of HEAD or of nothing named, or `git log` of one commit; a range (`..`), another commit or HEAD~n is not newest-only.
_NEWEST_ONLY = re.compile(r"^\s*git\s+(?:-C\s+\S+\s+)?(?:show\s|show$|log\s(?:.*\s)?(?:-1|-n\s?1|--max-count=1)(?:\s|$))")
_OTHER_COMMIT = re.compile(r"\.\.|HEAD[~^@]|(?<![\w-])(?!HEAD\b)[0-9a-f]{7,40}\b|(?<![\w-])(?:main|master|origin/\S+)(?![\w/-])")
_DIFFSTAT = re.compile(r"\b[0-9]+ files? changed\b")


def cannot_hold(row: dict, fix_round: bool = False) -> str:
    """Why a `check:` row can pass on no commit as it is written, in fixed
    words; '' when it may. Narrow on purpose:

      * a command that ends in `grep -c` (nothing joined after it) whose pass
        line asks it to print "0": `prints` also asks for exit 0, and grep
        exits 1 whenever it counts no line, so the line passes only when grep
        counts some (lab-infra#2304);
      * in a fix round, a command that reads only the newest commit (`git
        show` with no range or other commit, `git log -1`) whose pass line
        asks for a diffstat ("1 file changed, ..."): a fix round adds a commit
        and may not rewrite one, so the line holds only by padding the new
        commit to that shape (control#4409)."""
    check = str(row.get("check") or "")
    kind, value = observable(row.get("pass") or "")
    if not check or kind != "prints" or _JOINED.search(check):
        return ""
    last = check.split("|")[-1]
    if value.strip() == "0" and _GREP_COUNT.match(last):
        return ("it can never print a count of 0 and pass: `prints` also asks for exit 0, and grep exits 1 whenever it counts no line. "
                "Adding `|| true` after the grep, or a pass line of exit 1, says what it means")
    if fix_round and "|" not in check and _DIFFSTAT.search(value) and _NEWEST_ONLY.match(check) and not _OTHER_COMMIT.search(check):
        return ("it reads only the newest commit's diffstat, and a fix round adds a commit and may not rewrite one, so it holds only "
                "if the new commit is padded to that shape. A range from the round's base (`git diff --stat BASE HEAD`) says what it means")
    return ""
