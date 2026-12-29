#!/usr/bin/env python3
"""What the tick's Plan step cost, written down and read back
(docs/how-it-works.md, "What Plan cost").

    CONTROL_TOKEN=... python3 scripts/plan_cost.py write plan-cost.json   # tick.yml only
    GH_TOKEN=... python3 scripts/plan_cost.py summary [--days 1]          # the last day's ticks

`write`: the step after Plan, after a failed Plan too. It turns the file
scripts/plan.py left beside the plan (agentlib/plancost.py `snapshot`) into
one line of this month's `Plan cost` ledger, in the control repository
wherever it lives, as Act writes the Waits ledger. The next tick's pace
reads it (agentlib/pace.py): without it two full Plans run back to back.
Whatever goes wrong is a warning, never a failed tick. The file is removed
either way.

`summary`: the median and the worst of every field over this month's and
last month's lines (or the last `--days`), so the next measurement is one
command, not six run logs; for the allowance left when Plan ended, the
median and the lowest.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import statistics
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, forgewrite, homes, ledgerread, ledgerwrite, plancost, prompts, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, api as github_api  # noqa: E402

# plan.py's file is a few kilobytes; anything much larger is not its.
MAX_FILE_BYTES = 64 * 1024


def warn(message: str) -> None:
    print(f"::warning::{prompts.one_line(message, 400)}", flush=True)


def _mint(broker: str) -> str:
    return brokerclient.identity_token(broker)


def write(path: str) -> int:
    try:
        try:
            with open(path, "rb") as handle:
                raw = handle.read(MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            print("Plan left no cost this tick (it did not get as far as reading GitHub); nothing to write down.")
            return 0
        cost = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_FILE_BYTES else None
        line = plancost.ledger_line(cost)
        cfg = config.load()
        runtime.require_control_repo(cfg)
        control = homes.by_home(runtime.github_from_env("CONTROL_TOKEN"), cfg, _mint, writer=lambda broker: forgewrite.ForgeWrite(broker, _mint))
        ledgerwrite.identify(_mint)
        ledgerwrite.append(control, cfg, plancost.PLAN_COST_TITLE, line, plancost.PLAN_COST_BODY)
        print(f"Written down in {runtime.ledger_title(plancost.PLAN_COST_TITLE, runtime.now())}: {line}")
    except runtime.Stop:
        warn("what Plan cost was not written down: the step could not run (see above)")
    except ledgerwrite.NotWritten as error:
        warn(f"what Plan cost was not written down: {error}")
    except GitHubError as error:
        warn(f"what Plan cost was not written down: GitHub answered {error.status} {error.message}")
    except Exception as error:  # noqa: BLE001 - a measurement never fails the tick
        warn(f"what Plan cost was not written down: {type(error).__name__}")
    finally:
        with contextlib.suppress(OSError):
            os.remove(path)
    return 0


FIELDS = ("seconds", "calls", "rest", "graphql", "github_s")


def summary_text(entries: list[dict]) -> list[str]:
    """Count, median and worst of each field, each group and each phase."""
    if not entries:
        return ["No Plan cost lines in this time."]
    outcomes = {}
    for entry in entries:
        outcomes[entry["outcome"]] = outcomes.get(entry["outcome"], 0) + 1
    lines = [f"{len(entries)} ticks ({', '.join(f'{n} {o}' for o, n in sorted(outcomes.items()))}), "
             f"{entries[0]['at']:%Y-%m-%d %H:%M} to {entries[-1]['at']:%Y-%m-%d %H:%M} UTC. Median, worst:"]

    def row(name: str, values: list) -> str:
        return f"  {name:<24} {statistics.median(values):>8.1f} {max(values):>8.1f}"
    for field in FIELDS:
        lines.append(row(field, [e[field] for e in entries]))
    # Requests answered 304 from a kept ETag: sent, not counted by the rate limit.
    lines.append(row("not_modified", [e.get("not_modified", 0) for e in entries]))
    lines.append(row("kept_runs", [e.get("kept_runs", 0) for e in entries]))
    for name in ("kept_pages", "kept_issues", "kept_compares"):
        lines.append(row(name, [e.get(name, 0) for e in entries]))
    lines.append(row("counted calls", [e["calls"] - e.get("not_modified", 0) for e in entries]))
    # What was left of the token's allowance when Plan ended: the worst is the lowest.
    for name, words in (("core", "remaining REST"), ("graphql", "remaining GraphQL")):
        rates = [e["rate"][name] for e in entries if name in (e.get("rate") or {})]
        if rates:
            values = [r["remaining"] for r in rates]
            lines.append(f"  {words:<24} {statistics.median(values):>8.1f} {min(values):>8.1f}   of {max(r['limit'] for r in rates)}, "
                         f"on {len(rates)} of {len(entries)} ticks")
    for group in (*plancost.GROUP_WORDS, "other"):
        lines.append(row(f"{group} s", [e[group][0] for e in entries]) + f"   calls {statistics.median([e[group][1] for e in entries]):.0f}")
    # The calls by kind of request, on the lines that name them.
    named = [e for e in entries if e.get("endpoints")]
    kinds = sorted({k for e in named for k in e["endpoints"]}, key=lambda k: -statistics.median([e["endpoints"].get(k, 0) for e in named]))
    if named:
        lines.append(f"  calls by request (median, worst; {len(named)} of {len(entries)} ticks):")
        for kind in kinds:
            values = [e["endpoints"].get(kind, 0) for e in named]
            lines.append(f"    {kind[:40]:<40} {statistics.median(values):>8.1f} {max(values):>8.1f}")
    names = sorted({name for e in entries for name in e["phases"]})
    for name in sorted(names, key=lambda n: -statistics.median([e["phases"].get(n, (0.0, 0))[0] for e in entries])):
        values = [e["phases"].get(name, (0.0, 0)) for e in entries]
        lines.append(row(f"  {name} s", [v[0] for v in values]) + f"   calls {statistics.median([v[1] for v in values]):.0f}")
    return lines


def summary(days: float | None) -> int:
    cfg = config.load()
    token = os.environ.get("GH_TOKEN") or os.environ.get("CONTROL_TOKEN") or ""
    if not token:
        print("::error::GH_TOKEN is not set")
        return 1
    gh = GitHub(token, api=github_api())
    now = runtime.now()
    try:
        # By hand, from a computer: GitHub's comments alone, so nothing once some of the lines are the store's alone.
        entries = [e for e in plancost.entries(ledgerread.comments(gh, cfg, plancost.PLAN_COST_TITLE, now, None)[0], ACTIONS_BOT) if e["at"]]
    except ledgerread.NoCopy as error:
        print(f"::error::{error.message}")
        return 1
    if days is not None:
        entries = [e for e in entries if now - e["at"] <= timedelta(days=days)]
    entries.sort(key=lambda e: e["at"])
    for line in summary_text(entries):
        print(line)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    write_parser = commands.add_parser("write", help="tick.yml: write the file plan.py left into the Plan cost ledger")
    write_parser.add_argument("file")
    summary_parser = commands.add_parser("summary", help="the median and the worst of the ledger's lines")
    summary_parser.add_argument("--days", type=float, help="only the lines of the last DAYS days")
    args = parser.parse_args(argv)
    if args.command == "write":
        return write(args.file)
    return summary(args.days)


if __name__ == "__main__":
    sys.exit(main())
