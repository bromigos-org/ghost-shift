#!/usr/bin/env python3
"""Main-model switches a keep-unless-task-changed rule would have prevented in
a baseline window, and the cache they re-billed (ticket 2523; agentlib/modelswitch.py):

    python3 scripts/model_switch_report.py --runs runs-2026-12.json [--runs ...] --accounts accounts.json [--accounts ...] \
        --since 2026-12-01T00:00:00Z --until 2026-12-08T00:00:00Z [--json]

`--runs`: the Runs ledger's comments as GitHub lists them, one file per
month's issue; `--accounts`: the Accounts issue's comments (its `spent`
lines), e.g. `gh api --paginate --slurp repos/<org>/<control repo>/issues/<n>/comments`.
Only lines written by github-actions[bot] count, read with the planner's own
readers (markers.run_entries, markers.spent_entries). `--since`/`--until`:
the baseline window (ticket 2096's), required: the report never picks one.

Log-only: it reads only the files it is given (no network, no token), prints
the counts and changes nothing; routing and review never read it. Exit 2
when the window is missing or a file cannot be read.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import markers, modelswitch  # noqa: E402
from quick_pilot_report import LEDGER_AUTHOR, comments_of  # noqa: E402


def _load(path: str):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(prog="model_switch_report.py", description="Avoidable main-model switches and their cache writes, log-only.")
    parser.add_argument("--runs", required=True, action="append", help="the Runs ledger's comments (JSON); repeat for each month")
    parser.add_argument("--accounts", required=True, action="append", help="the Accounts issue's comments (JSON); repeat as needed")
    parser.add_argument("--since", help="the window's start, e.g. 2026-12-01T00:00:00Z")
    parser.add_argument("--until", help="the window's end (not included)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    if not args.since or not args.until:
        print("model_switch_report: give the baseline window with --since and --until; no window is assumed", file=sys.stderr)
        return 2
    try:
        since, until = markers.parse_time(args.since), markers.parse_time(args.until)
        runs = [c for path in args.runs for c in comments_of(_load(path))]
        accounts = [c for path in args.accounts for c in comments_of(_load(path))]
        result = modelswitch.report(markers.run_entries(runs, LEDGER_AUTHOR), markers.spent_entries(accounts, LEDGER_AUTHOR), since, until)
    except (OSError, ValueError) as err:
        print(f"model_switch_report: {err}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=1, sort_keys=True) if args.json else modelswitch.words(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
