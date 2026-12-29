#!/usr/bin/env python3
"""The weekly report of ticket requirements lost before a ghost starts work
(ticket 4235; agentlib/briefdrift.py; docs/how-it-works.md, "Requirements
lost between the ticket and the brief"):

    python3 scripts/brief_drift_report.py --runs runs.json [--runs ...] --reviews reviews.json [--reviews ...] \
        --issues issues.json [--issues ...] [--unstick unstick.json ...] [--until 2026-12-21T00:00:00Z] [--days 7] [--json]

`--runs`: the Runs ledger's comments as GitHub lists them, one file per
month's issue; `--reviews`: the Reviews ledger's; `--unstick`: the Unstick
ledger's (VECTOR's narrowings), e.g.
`gh api --paginate --slurp repos/<org>/<control repo>/issues/<n>/comments`.
Only lines written by github-actions[bot] count, read with the system's own
readers (markers.run_entries, markers.ledger_entries, unstick.lines).
`--issues`: the issues the runs worked on, as a JSON list of objects with
`number`, `title`, `body` and `repo` (or GitHub's `repository_url`). The
window is the `--days` (7) days before `--until` (now by default).

For each ghost run that started in the window it lists the ticket's
acceptance check and explicit constraints that the lead's brief dropped or
changed, and the share of reviewed runs a reviewer sent back, for runs with
such a drop and without. A run it cannot compare is named with why.

Read-only: it reads only the files it is given (no network, no token),
prints the report and changes nothing; no brief, ledger or lead behaviour
reads it. Exit 2 when a file cannot be read or the window is not a window.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import briefdrift, markers  # noqa: E402
from quick_pilot_report import LEDGER_AUTHOR, comments_of  # noqa: E402


def _load(paths: list) -> list:
    out = []
    for path in paths or []:
        with open(path, encoding="utf-8") as handle:
            out.extend(comments_of(json.load(handle)))
    return out


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(prog="brief_drift_report.py", description="Ticket requirements the lead's briefs lost, and review send-backs, read-only.")
    parser.add_argument("--runs", required=True, action="append", help="the Runs ledger's comments (JSON); repeat for each month")
    parser.add_argument("--reviews", required=True, action="append", help="the Reviews ledger's comments (JSON); repeat for each month")
    parser.add_argument("--issues", required=True, action="append", help="the issues the runs worked on (JSON list); repeat as needed")
    parser.add_argument("--unstick", action="append", help="the Unstick ledger's comments (JSON), for VECTOR's narrowings")
    parser.add_argument("--until", help="the window's end (not included), e.g. 2026-12-21T00:00:00Z; now by default")
    parser.add_argument("--days", type=int, default=briefdrift.DAYS, help="the window's length in days (7)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    try:
        until = markers.parse_time(args.until) if args.until is not None else datetime.now(timezone.utc).replace(microsecond=0)
    except ValueError:
        print(f"brief_drift_report: --until is not a time like 2026-12-21T00:00:00Z: {args.until!r}", file=sys.stderr)
        return 2
    if args.days < 1:
        print("brief_drift_report: --days is at least 1", file=sys.stderr)
        return 2
    try:
        runs, reviews, unstick = _load(args.runs), _load(args.reviews), _load(args.unstick)
        issues = _load(args.issues)
    except (OSError, ValueError) as error:
        print(f"brief_drift_report: cannot read a file: {error}", file=sys.stderr)
        return 2
    found = briefdrift.report(runs, reviews, issues, until, args.days, unstick, LEDGER_AUTHOR)
    print(json.dumps(found, indent=2, sort_keys=True) if args.json else briefdrift.text(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
