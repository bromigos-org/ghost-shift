"""Which scheduled jobs the lab forge can run, and what becomes of the rest
(docs/schedules.md, "Held on the lab forge").

A tick on the forge (AGENT_RUN_PLACE is `forge`) starts only the jobs named in
business.yml `forge_schedules`: the others have no version there yet, and
starting one would be refused every tick. Such a job is held: nothing is
written down or started, and its line says why. When its name is added it runs
once for its latest missed time, however many it missed.

What was started is read from the Runs ledger's start lines, which both sides'
ticks write, and not from a workflow's runs: the forge has none of GitHub's.

Standard library only.
"""

from __future__ import annotations

import os
from datetime import timedelta

from . import starts

__all__ = ["HELD", "TRIALS_HELD", "TRIAL", "SLOTS_BACK", "EVENTS_BACK", "OTHER_SIDE", "on_forge", "held", "started_at"]

HELD = "held: it has no version for the lab's forge yet"
# A job forge-trials.yml names, or named until a moment ago (docs/schedules.md, "A job tried on the lab forge").
OTHER_SIDE = "its run for this time was started {where}, and one time runs on one side only"
TRIALS_HELD = "held: model trials have no version for the lab's forge yet"
# How far back a missed time still gets its one late run, and an event still
# starts its job, once a held job is let go. A monthly job's last time is at
# most a month ago; the planner reads this month's and last month's ledger.
SLOTS_BACK = timedelta(days=32)
EVENTS_BACK = timedelta(days=14)


# The end of a model trial's start line (act.py `schedule`): a trial takes no time of its job's.
TRIAL = ", a model trial"


def on_forge() -> bool:
    return os.environ.get("AGENT_RUN_PLACE", "").strip() == "forge"


def held(cfg, job: str) -> bool:
    return on_forge() and job not in cfg.forge_schedules


def started_at(comments: list, author: str, github_only: bool = False) -> dict:
    """{job: [when it was started]}, from the Runs ledger; a start that was taken back is left out, and a model trial's.
    `github_only`: and one on the forge."""
    lines = [line for line in starts.records([c for c in comments if not str(c.get("body") or "").rstrip().endswith(TRIAL)], author) if line["workflow"] == "schedule" and line["at"] is not None]
    back = {line["nonce"] for line in lines if line["kind"] == "cancel" and line["nonce"]}
    out: dict = {}
    for line in lines:
        if line["kind"] == "start" and not (github_only and line["forge"]) and (not line["nonce"] or line["nonce"] not in back):
            out.setdefault(line["fields"]["id"], []).append(line["at"])
    return out
