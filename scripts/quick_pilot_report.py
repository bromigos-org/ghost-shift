#!/usr/bin/env python3
"""The cost report for a supplied pilot cohort of quick tickets on the lab
first (ticket 1657; agentlib/quickpilot.py; docs/how-it-works.md "Quick
tickets on the lab first"):

    python3 scripts/quick_pilot_report.py --cohort cohort.json --runs runs-2026-12.json [--runs runs-2026-11.json] [--baseline baseline.json] [--json]

`--cohort`: the pilot's tickets, a JSON list of "repo#7" or {"repo", "issue"}.
`--runs`: the Runs ledger's comments as GitHub lists them (a JSON list of
comment objects, or a list of such pages), one file per month's issue, e.g.
`gh api --paginate --slurp repos/<org>/<control repo>/issues/<n>/comments`.
Only lines written by github-actions[bot] count, read as the planner reads
them (markers.run_entries, markers.merged_entries). `--baseline`: the
baseline's tickets in the cohort's form; without it, the quick tickets first
started in the 30 days before the cohort's first start.

It reads only the files it is given (no network, no token) and prints lab
starts, fallback starts, merges and starts per merge for the pilot and the
baseline, counted the same way. It decides nothing. Exit 2 when a file
cannot be read.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import markers, quickpilot  # noqa: E402

# Who writes the Runs ledger (agentlib/github.py ACTIONS_BOT).
LEDGER_AUTHOR = "github-actions[bot]"


def _load(path: str):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def comments_of(data) -> list:
    """A file's comments: a list of comment objects, or a list of pages of them."""
    if not isinstance(data, list):
        raise ValueError("not a JSON list of comments")
    out = []
    for item in data:
        if isinstance(item, list):
            out.extend(c for c in item if isinstance(c, dict))
        elif isinstance(item, dict):
            out.append(item)
    return out


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quick_pilot_report.py", description="Lab and fallback starts per merge for a supplied pilot cohort.")
    parser.add_argument("--cohort", required=True, help="the pilot's tickets (JSON)")
    parser.add_argument("--runs", required=True, action="append", help="the Runs ledger's comments (JSON); repeat for each month")
    parser.add_argument("--baseline", help="the baseline's tickets (JSON); default: the quick tickets of the 30 days before")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    try:
        cohort = quickpilot.parse_cohort(_load(args.cohort))
        baseline = quickpilot.parse_cohort(_load(args.baseline)) if args.baseline else None
        comments = [c for path in args.runs for c in comments_of(_load(path))]
    except (OSError, ValueError) as err:
        print(f"quick_pilot_report: {err}", file=sys.stderr)
        return 2
    result = quickpilot.report(cohort, markers.run_entries(comments, LEDGER_AUTHOR), markers.merged_entries(comments, LEDGER_AUTHOR), baseline)
    if len(cohort) != quickpilot.PILOT_TICKETS:
        print(f"quick_pilot_report: the cohort has {len(cohort)} tickets, not {quickpilot.PILOT_TICKETS}", file=sys.stderr)
    print(json.dumps(result, indent=1, sort_keys=True) if args.json else quickpilot.words(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
