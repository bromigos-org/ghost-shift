#!/usr/bin/env python3
"""What the lead's pile pass would do with the control repository's open
issues, all at once, without its per-tick batches (agentlib/pile.py
`decide`; docs/lead.md, "The pile"). Read only: it writes nothing anywhere.
The tick does the moves themselves, PER_TICK a tick.

    GH_TOKEN=<a read token> python3 scripts/pile_dry_run.py [--json]

Counts each move: `file` (a tracker ticket), `merge` (into the same one),
`page` (a digest closed into its job's rolling page), `supersede`,
`outdated` and `fixed` (closed), and what stays.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, pile, planner, runtime, schedroute, schedules  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, api as github_api  # noqa: E402


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = config.load()
    gh = GitHub(os.environ["GH_TOKEN"], api=github_api())
    schedule_list = schedules.load_all(os.path.join(config.repo_root(), "schedules"))
    issues = {int(i["number"]): i for i in runtime.labelled_issues(gh, cfg.org, cfg.control_repo, None, "open") if "pull_request" not in i}
    context = planner.pile_context_of(cfg, gh, schedule_list) if schedroute.tracker(cfg) else None
    moves = pile.decide(issues, runtime.now(), (ACTIONS_BOT, cfg.bot_login), per_tick=None, context=context)
    counts: dict = {}
    for move in moves:
        counts[move["move"]] = counts.get(move["move"], 0) + 1
    out = {"open": len(issues), "moves": counts, "stays": len(issues) - len(moves),
           "tickets": counts.get("file", 0), "pages": counts.get("page", 0),
           "closed": sum(counts.get(k, 0) for k in ("merge", "supersede", "outdated", "fixed")),
           "ticks": -(-len(moves) // pile.PER_TICK)}
    print(json.dumps(out, indent=None if "--json" in argv else 1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
