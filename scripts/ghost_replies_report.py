#!/usr/bin/env python3
"""Seven days of messages between sessions, by channel: unique asks,
handoffs, expiry, linked replies, how long an answer took, and what the
input does not cover (ticket 7873; agentlib/ghostreplies.py):

    python3 scripts/ghost_replies_report.py --events events.json [--events ...] \
        --ledger messages-2026-12.json [--ledger ...] --now 2026-12-30T00:00:00Z [--days 7] [--json]

`--events`: the session store's events as its events route reads them (a
JSON list, a list of pages, or `{"events": [...]}`), message.sent and
message.state among them; `--ledger`: the `Messages <yyyy-mm>` issue's
comments as GitHub lists them (`gh api --paginate --slurp
repos/<org>/<control repo>/issues/<n>/comments`). Only ledger lines by
`--author` (the tick's, github-actions[bot]) count. `--now`: the window's
end, required, so a rerun gives the same numbers.

It reads only the files it is given (no network, no token) and prints counts
and states, never a message's words. A source left out is named under
"Missing coverage", never counted as zero. Exit 2 when an argument or a
file is wrong.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import ghostreplies, markers  # noqa: E402
from quick_pilot_report import LEDGER_AUTHOR, comments_of  # noqa: E402


def _events_of(data) -> list:
    if isinstance(data, dict) and isinstance(data.get("events"), list):
        data = data["events"]
    if not isinstance(data, list):
        raise ValueError("not a JSON list of events")
    out = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("events"), list):
            out.extend(e for e in item["events"] if isinstance(e, dict))
        elif isinstance(item, list):
            out.extend(e for e in item if isinstance(e, dict))
        elif isinstance(item, dict):
            out.append(item)
    return out


def _load(path: str):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="Messages between sessions over a window, by channel; no message words.")
    parser.add_argument("--events", action="append", default=[], help="the session store's events (JSON)")
    parser.add_argument("--ledger", action="append", default=[], help="the Messages ledger's comments (JSON)")
    parser.add_argument("--author", default=LEDGER_AUTHOR, help="who writes the Messages ledger")
    parser.add_argument("--now", required=True, help="the window's end, e.g. 2026-12-30T00:00:00Z")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        until = markers.parse_time(args.now)
    except (TypeError, ValueError):
        print(f"--now is not a time: {args.now}", file=sys.stderr)
        return 2
    if not 1 <= args.days <= 90:
        print("--days is 1 to 90", file=sys.stderr)
        return 2
    try:
        events = [e for path in args.events for e in _events_of(_load(path))] if args.events else None
        ledger = [c for path in args.ledger for c in comments_of(_load(path))] if args.ledger else None
    except (OSError, ValueError) as error:
        print(f"cannot read the input: {error}", file=sys.stderr)
        return 2
    made = ghostreplies.report(events, ledger, args.author, until, args.days)
    sys.stdout.write(ghostreplies.dumps(made) if args.json else ghostreplies.text(made))
    return 0


if __name__ == "__main__":
    sys.exit(main())
