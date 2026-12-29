#!/usr/bin/env python3
"""Whether reviewers' comments on ghost pull requests were acted on
(ticket 3486; agentlib/commentaction.py):

    python3 scripts/reviewer_action_report.py --runs runs-2026-12.json [--runs runs-2026-11.json] \
        --reviews reviews-2026-12.json [--reviews reviews-2026-11.json] \
        [--days 30] [--now 2026-12-22T00:00:00Z] [--out docs/dossiers/reviewer-comment-action-rate.md] [--json]

Over the ghost pull requests merged in the last `--days` days (default 30),
every comment their reviewers gave is labelled acted on, ignored or unclear,
and the dossier page is written to `--out`: the counts, the acted-on rate by
reviewer and by finding heading, and one row per comment.

`--runs`: the Runs ledger's comments (its merged lines), `--reviews`: the
Reviews ledger's comments, each as GitHub lists them (a JSON list of comment
objects, or a list of such pages), one file per month's issue, e.g.
`gh api --paginate --slurp repos/<org>/<control repo>/issues/<n>/comments`.
Only lines written by github-actions[bot] count, read as the planner reads
them (markers.merged_entries; commentaction.review_entries, the fields of
markers.ledger_entries this report needs).

Read-only: it reads only the files it is given (no network, no token) and
writes only the page. Exit 2 when a file cannot be read or the page cannot
be written. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import commentaction, markers  # noqa: E402

# Who writes the ledgers (agentlib/github.py ACTIONS_BOT).
LEDGER_AUTHOR = "github-actions[bot]"
DEFAULT_OUT = os.path.join("docs", "dossiers", "reviewer-comment-action-rate.md")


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
    parser = argparse.ArgumentParser(
        prog="reviewer_action_report.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Labels each reviewer comment on recently merged ghost pull requests:\n"
                    "acted on, ignored or unclear; then writes a dossier page.\n"
                    "Reads only the ledger files it is given (no network, no token).")
    parser.add_argument("--runs", required=True, action="append", help="the Runs ledger's comments (JSON); repeat for each month")
    parser.add_argument("--reviews", required=True, action="append", help="the Reviews ledger's comments (JSON); repeat for each month")
    parser.add_argument("--days", type=int, default=commentaction.DAYS, help="the window, in days before --now (default 30)")
    parser.add_argument("--now", help="the end of the window, e.g. 2026-12-22T00:00:00Z (default: now)")
    parser.add_argument("--out", default=DEFAULT_OUT, help=f"where the dossier page is written (default {DEFAULT_OUT}); '-' prints it")
    parser.add_argument("--json", action="store_true", help="print the labelled comments and the counts as JSON")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be 1 or more")
    try:
        now = markers.parse_time(args.now) if args.now else datetime.now(timezone.utc)
        runs = [c for path in args.runs for c in comments_of(_load(path))]
        reviews = [c for path in args.reviews for c in comments_of(_load(path))]
    except (OSError, ValueError) as err:
        print(f"reviewer_action_report: {err}", file=sys.stderr)
        return 2
    merged = markers.merged_entries(runs, LEDGER_AUTHOR)
    rows = commentaction.comments(merged, commentaction.review_entries(reviews, LEDGER_AUTHOR), now, args.days)
    text = commentaction.page(rows, now, args.days, len(commentaction.in_window(merged, now, args.days)))
    if args.out == "-":
        print(text)
    else:
        try:
            folder = os.path.dirname(args.out)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(text)
        except OSError as err:
            print(f"reviewer_action_report: cannot write {args.out}: {err}", file=sys.stderr)
            return 2
    counts = commentaction.summary(rows)["counts"]
    if args.json:
        print(json.dumps({"counts": counts, "comments": rows}, indent=1, sort_keys=True))
    elif args.out != "-":
        print(f"{counts['total']} reviewer comment(s): {counts['acted_on']} acted on, {counts['ignored']} ignored, {counts['unclear']} unclear; "
              f"page written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
