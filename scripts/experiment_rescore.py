#!/usr/bin/env python3
"""Re-score kept experiments under the paired test (ticket 4236; agentlib/pairedtest.py).

    CONTROL_TOKEN=... python3 scripts/experiment_rescore.py [--days 31] [--json]
    python3 scripts/experiment_rescore.py --comments FILE [--now 2026-12-24T00:00:00Z] [--days 31] [--json]

Reads this repository's Experiments ledger (read only: live with
CONTROL_TOKEN, or from FILE, a JSON list of the ledger issues' comments as
GitHub's API returns them) through the ledger's own reader
(agentlib/experiments.py `lines`), takes each experiment kept in the last
`--days` days, and prints for each its differing cases, the sign test's
p-value and whether the stricter rule would still keep it. It writes
nothing and changes no outcome. Exit 0 when there was a kept experiment to
re-score, 1 when there was none.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import experiments, markers, pairedtest  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402


def rows(ledger: list[dict], now, days: int) -> list[dict]:
    """Each experiment kept in the last `days` days, newest first, with
    what the paired test says of its numbers."""
    since = now - timedelta(days=days)
    out = []
    for line in ledger:
        if line["outcome"] != "kept" or line["at"] < since:
            continue
        found = pairedtest.rescore(line["numbers"])
        out.append({"repo": line["repo"], "issue": line["issue"], "version": line["version"], "run": line["run"],
                    "at": line["at"].strftime("%Y-%m-%dT%H:%M:%SZ"), "set": line["numbers"].get("set", ""), **found})
    out.sort(key=lambda row: row["at"], reverse=True)
    return out


def render(found: list[dict], days: int) -> str:
    if not found:
        return f"No experiment was kept in the last {days} days.\n"
    still = [r for r in found if r["outcome"] == "keep"]
    gone = [r for r in found if r["outcome"] == "drop"]
    unsure = [r for r in found if r["outcome"] == "can't tell"]
    text = [f"Kept experiments in the last {days} days, re-scored under the paired test "
            f"(at least {pairedtest.MIN_DIFFERING} differing cases, sign test p < {pairedtest.ALPHA}, no significant loss on the rest):",
            f"{len(still)} would still be kept, {len(gone)} would be dropped, {len(unsure)} can't tell.", ""]
    words = {"keep": "still kept", "drop": "would be dropped", "can't tell": "can't tell"}
    for r in found:
        numbers = (f"{r['differing']} differing, p = {r['p']:.4f}" if r["differing"] is not None else "no numbers")
        text.append(f"- {r['repo']}#{r['issue']} (version {r['version']}, kept {r['at'][:10]}, set {r['set'] or '?'}): "
                    f"{words[r['outcome']]}: {numbers}, on {r['basis']}. {r['why']}.")
    return "\n".join(text) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="experiment_rescore.py")
    parser.add_argument("--days", type=int, default=31)
    parser.add_argument("--comments", help="the Experiments ledger's comments, a JSON list as GitHub returns them (no network)")
    parser.add_argument("--now", help="the time to count back from (default: now)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    days = max(1, min(args.days, 92))
    from agentlib import runtime
    now = markers.parse_time(args.now) if args.now else runtime.now()
    if args.comments:
        with open(args.comments, encoding="utf-8") as handle:
            comments = json.load(handle)
        if not isinstance(comments, list):
            print("The comments file is not a JSON list.", file=sys.stderr)
            return 2
    else:
        from agentlib import config, homes
        cfg = config.load()
        # By the control repository's home (agentlib/homes.py): once it lives on the lab forge, GitHub holds only a copy.
        gh = homes.by_pass(runtime.github_from_env("CONTROL_TOKEN"), cfg)
        comments = runtime.ledger_comments(gh, cfg, experiments.TITLE, now, months=2)
    found = rows(experiments.lines(comments, ACTIONS_BOT), now, days)
    if args.json:
        print(json.dumps({"schema": 1, "days": days, "experiments": found}, indent=1))
    else:
        print(render(found, days), end="")
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
