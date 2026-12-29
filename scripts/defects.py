#!/usr/bin/env python3
"""Planted defects: each reviewer's miss rate (ticket 998; agentlib/defects.py).

    CONTROL_TOKEN=... python3 scripts/defects.py check [--days 28] [--json]

The work of the business's `defects check` command (docs/cli.md). Reads this repository's
Planted defects ledger (read only) and prints each defect the experiments
job planted in the last `--days` days, where it was planted and what each
reviewer did with it (caught, asked for changes for something else, missed,
no verdict), then each reviewer's miss rate. Exit 0 when there is at least
one planted defect to show, 1 when there is none yet.

    python3 scripts/defects.py plant --diff FILE [--seed TEXT]

Plants one defect in a diff by hand, as the job does, and prints what it
planted and the planted diff: to see what a reviewer is shown. No network.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, defects, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="defects.py")
    sub = parser.add_subparsers(dest="command", required=True)
    checking = sub.add_parser("check", help="the planted defects and whether each reviewer found them")
    checking.add_argument("--days", type=int, default=defects.DAYS)
    checking.add_argument("--json", action="store_true")
    planting = sub.add_parser("plant", help="plant one defect in a diff, by hand")
    planting.add_argument("--diff", required=True, help="a unified diff (git diff's output)")
    planting.add_argument("--seed", default="by-hand")
    args = parser.parse_args(argv)
    if args.command == "plant":
        with open(args.diff, encoding="utf-8") as handle:
            found = defects.plant(handle.read(), defects.seed(args.seed))
        if found is None:
            print("No added line of that diff takes any kind of defect.")
            return 1
        diff, planted = found
        print(json.dumps(planted, indent=1))
        print(diff)
        return 0
    days = max(1, min(args.days, 62))
    cfg, now = config.load(), runtime.now()
    control = runtime.github_from_env("CONTROL_TOKEN")
    ledger = defects.lines(runtime.ledger_comments(control, cfg, defects.TITLE, now, months=3), ACTIONS_BOT)
    if args.json:
        recent = [{**line, "at": line["at"].strftime("%Y-%m-%dT%H:%M:%SZ")} for line in ledger
                  if (now - line["at"]).days < days]
        print(json.dumps({"schema": 1, "days": days, "defects": recent, "reviewers": defects.summary(ledger, now, days)}, indent=1))
    else:
        print(defects.render(ledger, now, days), end="")
    return 0 if any((now - line["at"]).days < days for line in ledger) else 1


if __name__ == "__main__":
    sys.exit(main())
