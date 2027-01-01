#!/usr/bin/env python3
"""High-value tickets: plan two or three attempts across Claude and GPT,
prune them and pick the best by tests and rubric (ticket 994, control#5432;
agentlib/highvalue.py, docs/how-it-works.md, "High-value tickets: several
first attempts").

    python3 scripts/process_tickets.py --high-value
    python3 scripts/process_tickets.py --high-value --tickets tickets.json

Alone, `--high-value` prints the plan for a high-value ticket, e.g.
"attempts=2 providers=claude,codex: a1 claude (Claude Code), a2 gpt
(Codex)"; `--attempts 3` asks for three. With `--tickets`,
`tickets.json` is a JSON list of tickets: `repo`, `issue`, `labels`,
`body`, optionally `room` (free attempt slots per family, {"claude": 2,
"gpt": 1} by default), `wanted` (2 or 3 attempts), `paths` (the paths the ticket names) and
`attempts` (each finished attempt's result by its planned id: `diff`, a
fingerprint of its change; `changed_lines`, `paths`, `regressions`,
`tests`, `contract_passed`, `contract_total`, `review`,
`protected_changed`, `finished`). It reads only that file and calls
nothing: a dry run. The tick does not dispatch parallel attempts yet.
Every step is logged to standard output. Exit 0, or 2 on a bad call.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import highvalue  # noqa: E402

DRY_RUN = ("dry run: the tick does not dispatch parallel attempts yet (work.yml runs one work run per issue at a time); "
           "this shows the plan, the pruning and the pick for the attempts' results given")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--high-value", action="store_true", help="plan and pick for tickets labelled tier:high-value")
    parser.add_argument("--tickets", help="a JSON file: a list of tickets with their attempts' results; "
                        "without it, print the plan for a high-value ticket")
    parser.add_argument("--attempts", type=int, choices=range(highvalue.MIN_ATTEMPTS, highvalue.MAX_ATTEMPTS + 1),
                        default=highvalue.DEFAULT_ATTEMPTS, help="attempts per ticket (default %(default)s)")
    parser.add_argument("--json", action="store_true", help="print the results as JSON after the log")
    args = parser.parse_args(argv)
    if not args.high_value:
        parser.error("only --high-value is supported")
    if args.tickets is None:
        attempts, waits = highvalue.plan(None, args.attempts)
        print(DRY_RUN)
        print(f"high-value plan: {waits}" if waits else f"high-value plan: {highvalue.summary(attempts)}")
        if args.json:
            print(json.dumps({"attempts": attempts, "waits": waits}, indent=2, sort_keys=True))
        return 0
    try:
        with open(args.tickets, encoding="utf-8") as handle:
            tickets = json.load(handle)
    except (OSError, ValueError) as err:
        print(f"cannot read {args.tickets}: {err}", file=sys.stderr)
        return 2
    if not isinstance(tickets, list) or not all(isinstance(t, dict) for t in tickets):
        print(f"{args.tickets}: expected a JSON list of ticket objects", file=sys.stderr)
        return 2
    print(DRY_RUN)
    results = highvalue.process(tickets, print, args.attempts)
    if args.json:
        print(json.dumps(results, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
