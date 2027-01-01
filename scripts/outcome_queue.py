#!/usr/bin/env python3
"""The outcome candidates' queue (ticket 2665; agentlib/outcomequeue.py).

    python3 scripts/outcome_queue.py list [--repo-dir .] [--repo agents] [--days 90] [--json]

Lists the merged changes on a checkout's default branch that a later revert
or fix-forward undid in the last 90 days, each with the pull request that
introduced it, the one that undid it, and (with --json) its original diff;
those already in data/outcome-cases.json are left out. Exit 0.

    GH_TOKEN=... python3 scripts/outcome_queue.py --all-repos list [--json]

The same across every in-scope repository of the company, read
through GitHub with the token in GH_TOKEN: each default branch, and each
candidate checked against the pull requests it names before it is listed.
A repository GitHub would not give is named, with why. `admit` takes
--all-repos too, for a candidate from another repository.

    python3 scripts/outcome_queue.py admit <repo#pr> [--undone-by <pr>] --by <login> --attribution --visible-before-merge --why "<what broke>" [--write]

Prints the row for data/outcome-cases.json once a person confirmed the case:
exit 0. Without --write it writes nothing. With --write it also
adds that row to the cases file (--cases, default data/outcome-cases.json),
and nothing else: never another row, key or file, never a file that is not
there or names no organisation, never a case already in it
(outcomequeue.add_case). That file is closed to ghosts, so a builder or the
person who confirmed runs it. A confirmation that lacks either check, a
candidate that is not in the queue, or a write the file refuses prints why
and exits 1. When more than
one change undid the same pull request, --undone-by names the one the person
confirmed; without it the command refuses and lists them.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, outcomequeue, replaycases  # noqa: E402


def _outcome_data(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}


def _discover(data, now: datetime, days: int, registry=None) -> dict:
    """The queue across the company's in-scope repositories (the ones the
    scheduled jobs read: config `excluded_reason`), through GitHub, each by
    its home (agentlib/homes.py): a repository that moved to the lab forge is
    never read from its copy on GitHub, which could be old. With no account
    broker to ask the forge through (a hand run), such a repository is named
    unread with why. `registry`: a test's own projects.yml."""
    from agentlib import homes, runtime

    cfg = config.load()
    gh = homes.by_home(runtime.github_from_env("GH_TOKEN"), cfg, registry=registry)
    repos = sorted((r for r in gh.org_repos(cfg.org) if cfg.excluded_reason(r) is None), key=lambda r: r["name"].lower())
    return outcomequeue.discover(gh, cfg.org, repos, data, now, days)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo-dir", default=config.repo_root(), help="the checkout to read (default: this repository)")
    parser.add_argument("--repo", default="agents", help="the repository's name in the cases (default: agents)")
    parser.add_argument("--days", type=int, default=outcomequeue.DAYS)
    parser.add_argument("--all-repos", action="store_true",
                        help="read every in-scope repository of the company through GitHub (GH_TOKEN), not the checkout")
    parser.add_argument("--cases", default="", help=f"the replay set's file (default: {replaycases.OUTCOME_FILE} under --repo-dir)")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="the pending candidates")
    listing.add_argument("--json", action="store_true", help="the whole queue, diffs included, as JSON")
    admitting = sub.add_parser("admit", help="the row for data/outcome-cases.json, once a person confirmed it")
    admitting.add_argument("id", help="the candidate, as repo#pr")
    admitting.add_argument("--undone-by", type=int, default=None, help="the pull request that undid it, when several did")
    admitting.add_argument("--by", required=True, help="who confirmed it (a person's login)")
    admitting.add_argument("--attribution", action="store_true", help="confirmed: this pull request introduced the defect")
    admitting.add_argument("--visible-before-merge", action="store_true", help="confirmed: the defect was visible in the change before it merged")
    admitting.add_argument("--why", required=True, help="what broke, in a sentence")
    admitting.add_argument("--at", default="", help="the day it was confirmed (default: today, UTC)")
    admitting.add_argument("--write", action="store_true", help="also add the row to the cases file (nothing else is written)")
    args = parser.parse_args(argv)

    cases_path = args.cases or os.path.join(args.repo_dir, replaycases.OUTCOME_FILE)
    data = _outcome_data(cases_path)
    now = datetime.now(timezone.utc)
    if args.all_repos:
        prepared = _discover(data, now, args.days)
    else:
        prepared = outcomequeue.prepare(args.repo_dir, args.repo, data, now, args.days)
    if args.command == "list":
        if args.json:
            print(json.dumps(prepared, indent=1))
        else:
            print(outcomequeue.section(prepared) or f"No merged change was undone by a revert or fix-forward in the last {args.days} days "
                                                       "that is not already a replay case.")
        return 0
    matches = [c for c in prepared["candidates"] if c["id"] == args.id and (args.undone_by is None or c["undone_by"] == args.undone_by)]
    if not matches:
        undone = f" undone by #{args.undone_by}" if args.undone_by is not None else ""
        print(f"{args.id}{undone} is not waiting in the queue (not found, or already in {replaycases.OUTCOME_FILE}).")
        return 1
    if len(matches) > 1:
        # Several changes undid it: the person names the one they confirmed, never the first found.
        undoings = ", ".join(f"#{c['undone_by']}" for c in matches)
        print(f"{args.id} was undone by more than one change ({undoings}): say which with --undone-by.")
        return 1
    (candidate,) = matches
    org = str(data.get("org") or "") if isinstance(data, dict) else ""
    try:
        row = outcomequeue.admit(candidate, {"by": args.by, "at": args.at or now.strftime("%Y-%m-%d"), "attribution": args.attribution,
                                             "visible_before_merge": args.visible_before_merge, "why": args.why}, org)
    except ValueError as problem:
        print(f"Not admitted: {problem}.")
        return 1
    print(json.dumps(row, indent=1))
    if args.write:
        try:
            outcomequeue.add_case(cases_path, row, org)
        except ValueError as problem:
            print(f"Not written: {problem}.")
            return 1
        print(f"Added {args.id} to {cases_path}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
