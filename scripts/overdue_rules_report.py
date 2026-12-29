#!/usr/bin/env python3
"""The overdue-rules report, for the lead's triage (control#4432, ticket 3697;
agentlib/overduerules.py; docs/shift-doctor.md "Overdue rules"):

    python3 scripts/overdue_rules_report.py --doctor doctor.md --learning learning.json [--today 2026-12-22] [--control-repo agents] [--json]

`--doctor`: the shift doctor's saved state, either the `Shift doctor`
issue's body (its state block, read as the doctor reads it) or that state as
JSON. `--learning`: the owners' learning view as the session store answers
`GET /v1/t/{t}/learning` (JSON). Either may be left out; its rules are then
not in the report. `--today`: the report's day in UTC (default today).

It reads only the files it is given (no network, no token) and changes
nothing: it prints the shift-doctor checks and lessons past their renewal
date with their fire counts, in words, or with `--json` the report and the
one `for:lead` tracker entry it asks for (`lead_entries`), for a job to file.
It never routes anything to the owner. Exit 2 when a file cannot be read.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import doctor, overduerules  # noqa: E402


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _doctor_state(path: str) -> dict:
    text = _read(path)
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        return data
    state = doctor.read_state(text)
    if not state:
        raise ValueError(f"{path}: neither a JSON state nor a Shift doctor issue body with a state block")
    return state


def _learning(path: str) -> dict:
    data = json.loads(_read(path))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a learning view (a JSON object with `kinds`)")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shift-doctor checks and lessons past their renewal date, for the lead's triage.")
    parser.add_argument("--doctor", help="the Shift doctor issue's body, or its state as JSON")
    parser.add_argument("--learning", help="the owners' learning view (JSON)")
    parser.add_argument("--today", help="the report's day, YYYY-MM-DD (default: today in UTC)")
    parser.add_argument("--control-repo", default="agents", help="the control repository's name (default: agents)")
    parser.add_argument("--json", action="store_true", help="print the report and its lead entry as JSON")
    args = parser.parse_args(argv)
    try:
        today = date.fromisoformat(args.today) if args.today else datetime.now(timezone.utc).date()
        state = _doctor_state(args.doctor) if args.doctor else None
        learning = _learning(args.learning) if args.learning else None
    except (OSError, ValueError) as error:
        print(f"overdue_rules_report: {error}", file=sys.stderr)
        return 2
    result = overduerules.report(state, learning, today)
    if args.json:
        print(json.dumps({"report": result, "lead_entries": overduerules.lead_entries(result, args.control_repo)}, indent=2))
    else:
        print(overduerules.markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
