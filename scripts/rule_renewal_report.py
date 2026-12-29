#!/usr/bin/env python3
"""The weekly overdue-rule report for the owner:

    python3 scripts/rule_renewal_report.py --issue shift-doctor.md [--date 2026-03-01] [--json]

The shift doctor keeps, for each check added since renewal tracking began,
when it was added, the date 30 days later by which it is to be renewed, and
how many snapshots it fired in (`check_renewals` in the `Shift doctor`
issue's state; agentlib/doctor.py `check_renewals`, docs/shift-doctor.md
"Where findings go"). This lists the ones past that date (`renew_by` before
`--date`), oldest first, each with its fire count, so the owner can decide
which to keep, change or drop.

`--issue`: the `Shift doctor` issue's body, as plain text or as
`gh issue view <n> --json body` prints it. `--date`: the report's day (UTC,
YYYY-MM-DD), today by default; a weekly job passes its own. A rule due on
that very day is not yet overdue. An empty `--date` is refused, not read as
today.

Report-only: it reads only the file it is given (no network, no token),
prints the report and changes nothing: the stored entries are left as they
are. An entry it cannot read is named, never dropped quietly, and the
report then says it is incomplete rather than "No rule is past its renewal
date". Exit 2 when the file cannot be read, holds no readable doctor
state, its state has no `check_renewals` map or one that is not a map, or
the date is not a date. An empty map is read: no rule is overdue.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import doctor  # noqa: E402
from agentlib.rulerenewals import deadline as _day  # noqa: E402  (the whole string)


def overdue(state: dict, day: date) -> dict:
    """{date, overdue: [{check, added_on, renew_by, fire_count, days_overdue}],
    unreadable: [check]} from the doctor's state. Reads only; `state` is not changed.
    ValueError when `check_renewals` is missing or not a map: an unreadable
    map is never reported as "none overdue". An empty map is read as none."""
    rows, unreadable = [], []
    renewals = state.get("check_renewals")
    if not isinstance(renewals, dict):
        raise ValueError(f"the doctor's state has no readable check_renewals map (found {type(renewals).__name__})")
    for name, entry in renewals.items():
        entry = entry if isinstance(entry, dict) else {}
        renew_by, count = _day(entry.get("renew_by")), entry.get("fire_count")
        if renew_by is None or not isinstance(count, int) or isinstance(count, bool) or count < 0:
            unreadable.append(str(name))
            continue
        if renew_by < day:
            rows.append({"check": str(name), "added_on": entry.get("added_on"), "renew_by": renew_by.isoformat(),
                         "fire_count": count, "days_overdue": (day - renew_by).days})
    rows.sort(key=lambda row: (row["renew_by"], row["check"]))
    return {"date": day.isoformat(), "overdue": rows, "unreadable": sorted(unreadable)}


def words(report: dict) -> str:
    """The report as the owner reads it (Markdown)."""
    lines = [f"## Rules past their renewal date, {report['date']}", ""]
    if report["overdue"]:
        lines.append("Each shift doctor rule below was due for renewal and has not been renewed: keep it, change it or drop it.")
        lines.append("")
        for row in report["overdue"]:
            times = "time" if row["fire_count"] == 1 else "times"
            lines.append(f"- `{row['check']}`: fired {row['fire_count']} {times} since {row['added_on']}; "
                         f"renew by {row['renew_by']} ({row['days_overdue']} days overdue)")
    elif not report["unreadable"]:
        lines.append("No rule is past its renewal date.")
    else:
        lines.append("No readable rule is past its renewal date.")
    if report["unreadable"]:
        count = len(report["unreadable"])
        lines += ["", f"This report is incomplete: {count} renewal {'entry' if count == 1 else 'entries'} could not be read, "
                      "so any of them may be overdue too: " + ", ".join(f"`{name}`" for name in report["unreadable"])]
    return "\n".join(lines)


def _body(text: str) -> str:
    """The issue's body from the file: plain text, or `gh issue view --json body`."""
    try:
        data = json.loads(text)
    except ValueError:
        return text
    return data["body"] if isinstance(data, dict) and isinstance(data.get("body"), str) else text


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rule_renewal_report.py", description="The shift doctor's rules past their renewal date, report-only.")
    parser.add_argument("--issue", required=True, help="the Shift doctor issue's body (text, or gh issue view --json body)")
    parser.add_argument("--date", help="the report's day, YYYY-MM-DD (UTC); today by default")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    day = _day(args.date) if args.date is not None else datetime.now(timezone.utc).date()
    if day is None:
        print(f"rule_renewal_report: --date must be YYYY-MM-DD, not {args.date!r}", file=sys.stderr)
        return 2
    try:
        with open(args.issue, encoding="utf-8") as handle:
            text = handle.read()
    except (OSError, UnicodeDecodeError) as err:
        print(f"rule_renewal_report: {err}", file=sys.stderr)
        return 2
    state = doctor.read_state(_body(text))
    if not state:
        print(f"rule_renewal_report: {args.issue} holds no readable shift doctor state; nothing is reported", file=sys.stderr)
        return 2
    try:
        report = overdue(state, day)
    except ValueError as err:
        print(f"rule_renewal_report: {args.issue}: {err}; nothing is reported", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=1, sort_keys=True) if args.json else words(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
