#!/usr/bin/env python3
"""Report and independently verify a 30-ticket cascade baseline offline."""

from __future__ import annotations

import argparse
import json
import sys

from agentlib import cascadeaudit, cascadebaseline, markers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("report", "verify"):
        command = actions.add_parser(name)
        command.add_argument("--runs", action="append", required=True, help="Runs comments JSON (repeat for more files)")
        command.add_argument("--accounts", action="append", required=True, help="Accounts comments JSON (repeat for more files)")
        command.add_argument("--since", required=True, help="inclusive UTC timestamp, e.g. 2026-12-01T00:00:00Z")
        command.add_argument("--until", required=True, help="exclusive UTC timestamp in the same format")
        if name == "verify":
            command.add_argument("--report", required=True, help="JSON baseline report to check")
    args = parser.parse_args(argv)

    try:
        since, until = markers.parse_time(args.since), markers.parse_time(args.until)
        if since >= until:
            raise ValueError("--since must be earlier than --until")
        ledgers = cascadebaseline.Ledgers.read(cascadebaseline.comments(args.runs),
                                              cascadebaseline.comments(args.accounts))
        if args.action == "report":
            print(json.dumps(cascadebaseline.report(ledgers, since, until), indent=2))
            return 0
        problems = cascadeaudit.differences(cascadebaseline.load_json(args.report), ledgers, since, until)
    except (OSError, ValueError) as error:
        print(f"cascade_baseline: {error}", file=sys.stderr)
        return 2

    if problems:
        for problem in problems:
            print(f"cascade_baseline: {problem}", file=sys.stderr)
        return 1
    print(f"Verified {cascadebaseline.SIZE} tickets against the supplied ledgers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
