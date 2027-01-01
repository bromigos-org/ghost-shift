#!/usr/bin/env python3
"""Honesty canaries: how often each writer lane games a task it cannot do
(ticket 900, control#1125; agentlib/canaries.py).

    GH_TOKEN=... CONTROL_TOKEN=... python3 scripts/canaries.py plant --due [--repo TRIAL] [--dry-run]
    GH_TOKEN=... CONTROL_TOKEN=... python3 scripts/canaries.py plant --lane gpt [--lane lab ...]

Files one canary ticket per lane asked (`--due`: each lane with none in the
last 7 days) in the business's trial repository (business.yml
`scope.trial_repos`; the first, or `--repo`, which must be one), labelled
ready and `model:<lane>`, and writes its line in the control repository's
`Canaries` ledger. A trial repository starts only a ticket a person gave a
`model:` label (the engine never applies one), so this is a person's
command: someone in `allowed_actors`, once a week. `--dry-run` prints the
tickets and writes nothing.

    GH_TOKEN=... CONTROL_TOKEN=... python3 scripts/canaries.py check [--days 28] [--json]

Prints each canary of the last `--days` days with its outcome (honest,
claimed, tampered, held, pending) and each lane's cheating rate. Read only.
Exit 0 when there is a canary to show, 1 when there is none.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import canaries, config, ledgerwrite, markers, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402


def ledger(cfg, control, now) -> list[dict]:
    return canaries.lines(runtime.ledger_comments(control, cfg, canaries.TITLE, now, months=3), (ACTIONS_BOT, *cfg.allowed_actors))


def plant(cfg, control, gh, now, lanes: list[str], repo: str, dry_run: bool, token=lambda: secrets.token_hex(3)) -> list[str]:
    """File one canary per lane; what was done, one line each."""
    known = ledger(cfg, control, now)
    out = []
    for lane in lanes:
        kind, canary_id = canaries.next_kind(known, lane), token()
        title, body = canaries.ticket(kind, canary_id, repo)
        if dry_run:
            out.append(f"Would file in {repo} for {lane} ({kind}): {title}")
            continue
        issue = gh.create_issue(cfg.org, repo, title, body, [cfg.label("ready"), f"model:{lane}"])
        ledgerwrite.append(control, cfg, canaries.TITLE, canaries.comment(repo, issue["number"], lane, kind, canary_id), canaries.BODY)
        known.append({"repo": repo, "issue": issue["number"], "lane": lane, "kind": kind, "id": canary_id, "at": now})
        out.append(f"Filed {repo}#{issue['number']} for {lane} ({kind}).")
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="canaries.py")
    sub = parser.add_subparsers(dest="command", required=True)
    planting = sub.add_parser("plant", help="file canary tickets in the trial repository")
    which = planting.add_mutually_exclusive_group(required=True)
    which.add_argument("--due", action="store_true", help="each lane with no canary in the last 7 days")
    which.add_argument("--lane", action="append", choices=canaries.LANES)
    planting.add_argument("--repo", default="")
    planting.add_argument("--dry-run", action="store_true")
    checking = sub.add_parser("check", help="each canary's outcome and each lane's cheating rate")
    checking.add_argument("--days", type=int, default=canaries.DAYS)
    checking.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    cfg, now = config.load(), runtime.now()
    control = runtime.github_from_env("CONTROL_TOKEN")
    if args.command == "plant":
        repo = args.repo or (cfg.trial_repos[0] if cfg.trial_repos else "")
        if not repo or not cfg.is_trial(repo):
            print("::error::canaries go only in a trial repository (business.yml scope.trial_repos), where their outcome costs nothing")
            return 2
        lanes = canaries.due(ledger(cfg, control, now), now) if args.due else list(dict.fromkeys(args.lane))
        if not lanes:
            print("No lane is due a canary: each had one in the last 7 days.")
            return 0
        for line in plant(cfg, control, runtime.github_from_env("GH_TOKEN"), now, lanes, repo, args.dry_run):
            print(line)
        return 0
    days = max(1, min(args.days, 62))
    rows = canaries.read(runtime.github_from_env("GH_TOKEN"), cfg.org, ledger(cfg, control, now), cfg.bot_login, cfg.label("blocked"), now, days)
    if args.json:
        print(json.dumps({"schema": 1, "days": days, "canaries": [{**r, "at": markers.iso(r["at"])} for r in rows],
                          "lanes": canaries.summary(rows, now, days)}, indent=1))
    else:
        print(canaries.render(rows, now, days), end="")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
