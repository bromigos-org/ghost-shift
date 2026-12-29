#!/usr/bin/env python3
"""The scout's plan of a ticket, for a lead (ticket 1881; docs/how-it-works.md,
"The scout's brief").

    python3 scripts/scout.py plan --ticket ticket 1881 [--snapshot FILE | --text-file FILE] [--checkout DIR] [--repo NAME]

The same call a new attempt makes before its writer starts
(agentlib/scout.py): the lab's model (business.yml `work_scout.model`,
through `review.gateway_url`) reads the ticket, an index of the checkout and
grep hits for its key words, and answers where the work is. It prints the
file:line ranges to change, and the repositories and areas the ticket
touches. A pointer for the writer: it stops nothing.

The ticket is read from the tracker snapshot (`tracker-snapshot.txt`, or
`--snapshot`), by its reference; or from `--text-file` (the title on its
first line, the text after it). The gateway key is the environment's
SCOUT_GATEWAY_KEY, else WORK_GATEWAY_KEY: a key to the lab's own models;
it is never printed.

Exit 0 with a plan, 1 with none (no key, no model, no answer), 2 when the
ticket cannot be found.

Standard library only.
"""

from __future__ import annotations

import argparse
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, projects as projects_mod, scout, trackerread  # noqa: E402

KEY_NAMES = ("SCOUT_GATEWAY_KEY", "WORK_GATEWAY_KEY")
MAX_TEXT_FILE = 64 * 1024


def ticket_from_snapshot(path: str, ref: str) -> tuple[str, str] | None:
    """(title, text) of the item `ref` in a tracker snapshot file, or None."""
    try:
        with open(path, encoding="ascii") as handle:
            data = trackerread.unpack(handle.read(trackerread.MAX_FILE_CHARS + 1).strip())
    except (OSError, UnicodeDecodeError):
        return None
    for tracker in (data or {}).get("trackers") or []:
        for project in tracker.get("projects") or []:
            for item in (project.get("items") or []) + (project.get("closed") or []):
                if isinstance(item, dict) and str(item.get("ref") or "").upper() == ref.upper():
                    return str(item.get("title") or ""), str(item.get("text") or "")
    return None


def ticket_from_file(path: str) -> tuple[str, str] | None:
    """(title, text) from a text file: the first line, and the rest."""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = handle.read(MAX_TEXT_FILE)
    except (OSError, UnicodeDecodeError):
        return None
    title, _, text = raw.strip().partition("\n")
    return (title.strip(), text.strip()) if title.strip() else None


def known_repos() -> list[str]:
    try:
        registry = projects_mod.load()
    except (OSError, ValueError):
        return []
    return registry.names() if registry is not None else []


def plan(args, cfg, key: str, opener=urllib.request.urlopen) -> int:
    ticket = (ticket_from_file(args.text_file) if args.text_file
              else ticket_from_snapshot(args.snapshot or os.path.join(config.repo_root(), trackerread.FILE_NAME), args.ticket))
    if ticket is None:
        print(f"{args.ticket}: not found ({'the text file could not be read' if args.text_file else 'not in the tracker snapshot'}).", file=sys.stderr)
        return 2
    if not (cfg.work_scout_model and cfg.review_gateway_url):
        print("No scout: business.yml names no `work_scout.model` or no `review.gateway_url`.", file=sys.stderr)
        return 1
    if not key:
        print(f"No scout: none of {', '.join(KEY_NAMES)} is set.", file=sys.stderr)
        return 1
    found = scout.brief(cfg.review_gateway_url, cfg.work_scout_model, key, args.checkout, ticket[0], ticket[1], opener=opener,
                        repo=args.repo or cfg.control_repo, repos=known_repos())
    sys.stdout.write(scout.plan_text(args.ticket, found))
    return 0 if found else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="scout", description="The scout's plan of a ticket: file:line ranges, repositories and areas.")
    commands = parser.add_subparsers(dest="command", required=True)
    planning = commands.add_parser("plan", help="plan one ticket")
    planning.add_argument("--ticket", required=True, help="the ticket's reference, e.g. ticket 1881")
    planning.add_argument("--snapshot", default="", help="a tracker snapshot file (default: tracker-snapshot.txt at the repository's root)")
    planning.add_argument("--text-file", default="", help="read the ticket from this file instead: its title, then its text")
    planning.add_argument("--checkout", default=".", help="the checkout to plan in (default: the current folder)")
    planning.add_argument("--repo", default="", help="the checkout's repository name (default: the control repository)")
    args = parser.parse_args(argv)
    cfg = config.load(need_timezone=False)
    key = next((os.environ[name] for name in KEY_NAMES if os.environ.get(name)), "")
    return plan(args, cfg, key)


if __name__ == "__main__":
    sys.exit(main())
