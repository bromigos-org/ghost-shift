#!/usr/bin/env python3
"""One ticket's writer work split into its first attempt and its corrections,
offline, from exported records (agentlib/correctionsplit.py; the Dossier
docs/dossiers/fleet-tokens-and-waste.md, "First attempt and corrections").

    python3 scripts/correction_split.py --runs runs.json --accounts accounts.json \\
        --records issue-comments.json --repo agents --issue 6357 --bot <business.yml bot_login>

Each file is a JSON list of comments (or of pages of them), GitHub's shape:
{user: {login}, body, created_at}. Prints the Dossier's table, or the split
as JSON with --json. Exits 1 when the split does not agree with the
Accounts ledger, 2 on unreadable input.
"""

from __future__ import annotations

import argparse
import json
import sys

from agentlib import cascadebaseline, correctionsplit
from agentlib.github import ACTIONS_BOT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--runs", action="append", required=True, help="Runs ledger comments JSON (repeat for more files)")
    parser.add_argument("--accounts", action="append", required=True, help="Accounts ledger comments JSON (repeat for more files)")
    parser.add_argument("--records", action="append", required=True, help="the ticket's issue and pull request comments JSON")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--bot", required=True, help="who writes the run records (business.yml bot_login)")
    parser.add_argument("--json", action="store_true", help="print the split as JSON")
    args = parser.parse_args(argv)
    try:
        runs, accounts, records = (cascadebaseline.comments(paths) for paths in (args.runs, args.accounts, args.records))
        result = correctionsplit.split(args.repo, args.issue, runs, accounts, records, ledger_author=ACTIONS_BOT, record_author=args.bot)
        reconciled = correctionsplit.reconcile(result, args.repo, args.issue)
    except (OSError, ValueError) as error:
        print(f"correction_split: {error}", file=sys.stderr)
        return 2
    if args.json:
        shown = {key: value for key, value in result.items() if not key.startswith("_")}
        print(json.dumps({**shown, "reconciled": reconciled}, indent=2))
    else:
        print(correctionsplit.render(result, reconciled))
    return 0 if reconciled["agrees"] else 1


if __name__ == "__main__":
    sys.exit(main())
