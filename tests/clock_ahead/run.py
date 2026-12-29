"""Run a test suite with the clock set forward, and name the tests that fail
for their date alone (docs/tests.md, "The clock ahead").

A test with a fixed date in it passes until the day the date is too old for
what it tests, and then fails on main and on every branch at once. On
2026-12-17 at 04:00 UTC the mail store's tests did: their mails were dated 3
December and the store offers a proposal for 14 days. Nothing had changed.

    python3 tests/clock_ahead/run.py --days 30 [--json OUT] -- COMMAND...

runs COMMAND (a suite, verbose or not) with the calendar DAYS ahead (ahead.c). Each
test it names as failed is then run again by itself: with the real clock, with
ahead.c at today's date, and ahead. One that fails only ahead fails for
its date alone. The others are named apart and are not a date's: it fails now
too, ahead.c itself breaks it, or it passes
by itself. Exit 0: no such test. 3: there are, each named. 2: the suite could
not be run at all.

Standard library only."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys

FAILED = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([\w.]+)\)", re.M)
RAN = re.compile(r"^Ran ([0-9]+) tests?\b", re.M)
LIBRARY = "/usr/local/lib/libahead.so"      # tests/clock_ahead/Dockerfile builds it from ahead.c
LIMIT = 1800         # seconds a whole suite may take ahead: past it something hangs, which the job says instead of hanging too
STARTED = re.compile(r"^(\S+) \(([\w.]+)\)(?:\n[^\n]*)? \.\.\. ?$", re.M)
MOST = 60            # past this many failures the suite itself is broken ahead: they are listed, not run again


def library() -> str:
    return next((path for path in (os.environ.get("CLOCK_AHEAD_LIB", ""), LIBRARY) if path and os.path.exists(path)), "")


def real(environ=os.environ) -> dict:
    """The environment with the real clock, even inside a run that is ahead."""
    return {key: value for key, value in environ.items() if key not in ("LD_PRELOAD", "CLOCK_AHEAD")}


def ahead(days: int, environ=os.environ) -> dict:
    """The environment that puts a process and its children `days` ahead:
    the time of day alone. What waits and sleeps are timed by stays real."""
    return {**environ, "LD_PRELOAD": library(), "CLOCK_AHEAD": str(int(days) * 86400)}


def failed(output: str) -> list[str]:
    """The tests a run named as failed, by their dotted name, each once. A
    class's or a module's own setup failing names the class or the module."""
    out = []
    for name, where in FAILED.findall(output):
        out.append(where if where.endswith("." + name) or name in ("setUpClass", "tearDownClass", "setUpModule", "tearDownModule") else f"{where}.{name}")
    return list(dict.fromkeys(out))


def one(name: str, directory: str, environ: dict, timeout: float = 900) -> bool:
    """Does this one test pass by itself? `directory` is where its suite is
    discovered from (first on the path, as there)."""
    code = ("import sys, unittest; sys.path.insert(0, sys.argv[1]); "
            "r = unittest.TextTestRunner(verbosity=0).run(unittest.defaultTestLoader.loadTestsFromName(sys.argv[2])); "
            "sys.exit(0 if r.wasSuccessful() and r.testsRun else 1)")
    try:
        return subprocess.run([sys.executable, "-c", code, os.path.abspath(directory), name], env=environ, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def run_whole(command: list[str], environ: dict, limit: float) -> tuple:
    """(exit, output, the test it hung in or ''): the command's own process
    group ended when it is not done in `limit` seconds."""
    started = subprocess.Popen(command, env=environ, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
    try:
        output, _ = started.communicate(timeout=limit)
        return started.returncode, output, ""
    except subprocess.TimeoutExpired:
        os.killpg(started.pid, signal.SIGKILL)
        output, _ = started.communicate()
        began = STARTED.findall(output)
        return 124, output, f"{began[-1][1]}" if began else "a test its output does not name"


def sweep(days: int, directory: str, command: list[str], limit: float = LIMIT) -> dict:
    """{days, ran, date, now, tool, flaky, output}: the tests that fail for
    their date alone, that fail with the real clock too, that ahead.c
    breaks at today's date too, and that passed ahead when run by themselves."""
    code, output, hung = run_whole(command, ahead(days), limit)
    ran = sum(int(n) for n in RAN.findall(output))
    names = failed(output)
    out = {"days": days, "suite": directory, "ran": ran, "exit": code, "hung": hung, "date": [], "now": [], "tool": [], "flaky": [], "unsorted": [], "output": output}
    if len(names) > MOST:
        out["unsorted"] = names
        return out
    for name in names:
        if not one(name, directory, real()):
            out["now"].append(name)
        elif not one(name, directory, ahead(0)):
            out["tool"].append(name)
        elif one(name, directory, ahead(days)):
            out["flaky"].append(name)
        else:
            out["date"].append(name)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--dir", required=True, help="the suite's directory")
    parser.add_argument("--json", default="", help="add the result to this file, one JSON object a line")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    asked = parser.parse_args(argv)
    command = [part for part in asked.command if part != "--"]
    if not library():
        print("ahead.c is not built here (tests/clock_ahead/Dockerfile)", file=sys.stderr)
        return 2
    found = sweep(asked.days, asked.dir, command)
    output = found.pop("output")
    if found["hung"]:
        print(f"{asked.dir}: stopped {asked.days} days ahead, not done after {LIMIT // 60} minutes; it hung in {found['hung']}", file=sys.stderr)
        return 2
    if not found["ran"]:
        print(output[-4000:], file=sys.stderr)
        print(f"{asked.dir}: no test ran {asked.days} days ahead", file=sys.stderr)
        return 2
    print(f"{asked.dir}, {asked.days} days ahead: {found['ran']} tests; {len(found['date'])} fail for their date alone, {len(found['now'])} fail now too, "
          f"{len(found['tool'])} fail under ahead.c at any date, {len(found['flaky'])} passed when run by themselves" + (f", {len(found['unsorted'])} failures not sorted" if found["unsorted"] else ""))
    for kind, words in (("date", "DATE"), ("now", "fails now too"), ("tool", "ahead.c breaks it"), ("flaky", "passes by itself"), ("unsorted", "not sorted")):
        for name in found[kind]:
            print(f"  {words}: {name}")
    if asked.json:
        with open(asked.json, "a", encoding="utf-8") as out:
            out.write(json.dumps(found) + "\n")
    return 3 if found["date"] or found["unsorted"] else 0


if __name__ == "__main__":
    sys.exit(main())
