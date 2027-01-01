"""Say what a run of every suite with the clock ahead found, as one note on
the job (a GitHub annotation titled `clock-ahead`), for the shift doctor's
`clock_ahead` check (docs/clock-ahead.md).

    python3 tests/clock_ahead/say.py FOUND.jsonl"""

import json
import os
import sys

# The suite directories a whole run reports (inside.sh).
SUITES = {"tests", "lead/tests", "mergequeue/tests", "broker/tests", "sessions/tests"}
MOST = 60


def note(found: list) -> dict:
    """{days, whole, tests, more}: `whole` is whether every suite ran and
    every failure was sorted, so that no test named means there is none."""
    tests = sorted({f"{entry['suite']}: {name}" for entry in found for name in entry.get("date") or []})
    return {"days": max((int(entry.get("days") or 0) for entry in found), default=0),
            "whole": {entry["suite"] for entry in found if entry.get("ran")} == SUITES and not any(entry.get("unsorted") for entry in found),
            "tests": tests[:MOST], "more": max(0, len(tests) - MOST)}


def main() -> int:
    path = sys.argv[1]
    found = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as lines:
            found = [json.loads(line) for line in lines if line.strip()]
    print("::notice title=clock-ahead::" + json.dumps(note(found), separators=(",", ":")).replace("%", "%25"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
