"""The labels that decide something: what starts, holds, merges or widens a
ticket's work, who writes it, whose turn it is.

On the lab forge any job can make a label in its own repository, or rename
one, with its own token, and the timeline shows only a label's name of today.
It can't touch a label of the organisation. So there a label of one of these
names counts only when it is the organisation's (agentlib/forgetickets.py),
and one of the repository's with such a name is a look-alike that decides
nothing. The broker never makes one in a repository (broker/forgewrites.py
holds the same two lists; a test there compares them).

Standard library only.
"""

from __future__ import annotations

__all__ = ["HOLDS", "NAMES", "PREFIXES", "decides", "holds", "of"]

# Whole names, in small letters.
NAMES = frozenset((
    "activation-gated", "already-done", "builder-review", "deep", "desk-call", "digest", "engine", "forge-shipped", "handoff", "important", "infra", "lab", "merge-queue", "money-alert", "moved",
    "needs-founder", "needs-owner", "not planned", "queued", "reask", "release-schedule", "security", "small",
))
# And every name that starts so.
PREFIXES = ("account:", "agent", "effort:", "for:", "hold", "model:", "needs:", "proof:", "schedule:", "stop:", "tier:", "trial:")

# Those of them that only keep a ticket or a pull request waiting, or say it is done with: kept when nobody can tell who put
# one on. Every other one is left out then.
HOLDS = ("activation-gated", "agent-blocked", "agent-gated-path", "agent-stuck", "already-done", "for:", "handoff", "hold", "needs-", "needs:", "not planned", "stop:")


def of(cfg) -> frozenset:
    """The names a business.yml gives a meaning besides, in small letters: its own words for the engine's labels, the one that
    asks for a builder's review and merge, and the ones that choose who writes a ticket or what may send it away."""
    lanes = [name for lane in cfg.writers_lanes for name in lane.labels] + [name for lane in cfg.writers_outside for name in (lane.label, *lane.send_labels) if name]
    review = [cfg.builders.label] if cfg.builders is not None else []
    return frozenset(str(name).lower() for name in (*cfg.labels.values(), *review, *cfg.work_gpt_claude_labels, *cfg.work_local_out_skip_labels, *lanes))


def decides(name: str, more=frozenset()) -> bool:
    """`more`: `of(cfg)`."""
    name = str(name).strip().lower()
    return name in NAMES or name in more or name.startswith(PREFIXES)


def holds(name: str) -> bool:
    return str(name).strip().lower().startswith(HOLDS)
