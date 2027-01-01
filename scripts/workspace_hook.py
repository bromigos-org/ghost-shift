#!/usr/bin/env python3
"""The workspace hook of an agent run (docs/how-it-works.md, "The workspace
is kept every turn"): a Claude Code `PostToolUse` hook that work.py installs
when the run's media grant is bound to its ticket. After a tool call, at
most every agentlib/workspacekeep.py CHECKPOINT_SECONDS, it keeps the
workspace (the commits since the attempt's start and a WIP commit of what
is uncommitted) in company storage through the broker, so a run that dies
leaves its work for the next attempt. It never touches the working tree,
the index or the branch, prints nothing the model reads, and never fails a
tool call.

    python3 workspace_hook.py <checkout> <base sha> <media grant.json> <run> <attempt> <stamp file>
    python3 workspace_hook.py --final <the run's workspace-hook.json>

`--final`: the runner pod is stopping (its preStop hook, lab-infra
helm/business): keep it once more now, whatever the stamp says, with the
ignored files, from the arguments the run step wrote (work.py
`workspace_hook`); and, when the run has the lab forge, end its forge
token (agentlib/forgework.py `end`).

Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import forgework, workspacekeep  # noqa: E402


def main(argv: list[str]) -> int:
    try:
        sys.stdin.read()
    except (OSError, ValueError):
        pass
    final = len(argv) == 3 and argv[1] == "--final"
    if final:
        try:
            with open(argv[2], encoding="utf-8") as handle:
                args = json.load(handle)
        except (OSError, ValueError):
            return 0
        if not isinstance(args, list) or len(args) != 6 or not all(isinstance(a, str) for a in args):
            return 0
    elif len(argv) == 7:
        args = argv[1:]
    else:
        return 0
    checkout, base, grant, run, attempt, stamp = args
    if not final and not workspacekeep.due(stamp, time.time()):
        return 0
    try:
        try:
            workspacekeep.checkpoint(checkout, base, grant, run, attempt, final=final)
        finally:
            if final and forgework.to_end(os.path.dirname(os.path.dirname(os.path.abspath(grant)))):
                forgework.end(grant)
    except Exception:  # noqa: BLE001 - a hook never fails the model's tool call
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
