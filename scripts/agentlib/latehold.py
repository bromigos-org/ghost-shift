"""A hold put on a ticket between the plan and the start it planned
(docs/how-it-works.md, "A hold that came after the plan").

The tick decides on starts from one reading of the tickets, and carries them
out up to three quarters of an hour later. On 2026-12-26 a label that keeps
ghosts off two tickets went on at 08:23 PT, ten minutes after the plan, and
both were started at 08:25 all the same. So the run looks once more, in its
prepare job, which reads the ticket anyway: no model starts, the start is
taken back like one that only waited, and the next plan heeds the label.

Only what keeps the planner from a new start counts, and only at the start of
an attempt. A round that goes on with an attempt, a fix of a pull request, and
a run a person started by hand go on whatever the labels say. Of 1,420 starts
in 48 hours (24 to 26 December 2026) it would have stopped those two and no
other. Standard library only.
"""

from __future__ import annotations

from . import outsidelane

__all__ = ["found"]

# Why a run was started that carries on a round of its own attempt (work.py REASONS).
GOES_ON = ("checks", "review", "conflict", "rebase")


def found(cfg, inputs: dict, issue: dict, actor: str = "") -> str:
    """The hold, in words, or ''. `issue` as the run just read it; `actor`:
    who started the run."""
    if inputs["mode"] != "new" or inputs.get("reason") in GOES_ON or not inputs["issue"] or actor in cfg.allowed_actors:
        return ""
    lane = outsidelane.labelled(cfg.writers_outside, issue)
    on = {str((label or {}).get("name") or "") for label in issue.get("labels") or []}
    held = [lane.label] if lane is not None else [name for name in (cfg.label("stuck"), cfg.label("blocked")) if name in on]
    if held:
        return f"it carries `{held[0]}`"
    ready = cfg.label("ready")
    return "" if ready in on else f"it no longer carries `{ready}`"
