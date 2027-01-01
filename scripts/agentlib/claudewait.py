"""A GPT-written change waiting for its Claude review (`work_gpt.merge:
after_claude`; docs/how-it-works.md, "Which model writes").

The review runs on one of the business's own Claude accounts, which cost
nothing more per review. When none has had room for
`work_gpt.claude_wait_minutes` since the gate passed the change, the Copilot
plan's Claude (`review.second_models`) gives the review instead, so GPT's work
never piles up behind full accounts (the coordinator's decision, 2026-12-16).

Pure: the planner asks it whether to start the review without an account, and
the review's fetch step asks it again from the same ledger before it lets the
gateway stand in. Standard library only."""

from __future__ import annotations

from datetime import timedelta

from .verdict import model_family

MARK = "<!-- agent-decided -->"   # opens the one comment on the ticket, edited in place (scripts/act.py `say_decided`)


def decided(model: str, verdict: str, first: str = "", waited: str = "") -> str:
    """What the pull request and the ticket say of the review that decides a GPT-written change:
    which model gave it and where it ran, and that the model before it (the
    gate, or the lab's when the gate's day is spent) only read it first.
    `waited`: the Copilot plan's Claude stood in, no account having had room
    for that long."""
    said = {"approve": "approved it", "request_changes": "asked for changes"}.get(verdict, "gave no verdict")
    where = "on the Copilot plan" if waited else "on one of our own Claude accounts"
    out = f"**{name(model)} decided this review**, {where}: it {said}."
    out += f" {name(first)} only read the change first; its word alone merges nothing." if first else " The model that read it first merges nothing on its word alone."
    if waited:
        out += f" It stood in because no Claude account had room for {waited}."
    return out


def decided_by(cfg, writer: str, entries) -> str:
    """`decided` from the Reviews ledger's lines for one commit, for the
    ticket when the change merges; "" when Claude's review does not decide
    this writer's work, or no line of it names its model."""
    if not cfg.second_after_publish(writer):
        return ""
    seconds = [e for e in entries if e.engine == "second" and e.mergeable and e.model]
    if not seconds:
        return ""
    first = next((e.model for e in reversed(entries) if e.engine == "gate" and e.mergeable and e.model), "") or seconds[-1].gate_model
    return decided(seconds[-1].model, "approve", first, words(cfg.work_gpt_claude_wait_minutes) if seconds[-1].model.startswith("copilot-") else "")


def since(entries):
    """When the change began to wait: its first approval by the gate, or the
    first line that says it waits for Claude. `entries`: the Reviews ledger's
    lines for one commit. None when it does not wait."""
    starts = [e.at for e in entries if e.at is not None and e.engine in ("gate", "") and (e.mergeable or e.error == "awaits_claude")]
    return min(starts, default=None)


def stand_ins(cfg) -> tuple:
    """The gateway's Claude routes that may stand in: `review.second_models`
    of Claude's family, so the review is still Claude's and the merge rule
    (a passing Claude review) holds as it is."""
    families = getattr(cfg, "review_model_families", {}) or {}
    return tuple(m for m in getattr(cfg, "review_second_models", ()) or () if model_family(m, families) == "claude")


def over(cfg, writer: str, entries, now) -> bool:
    """Has the change waited long enough for the stand-in? Only for GPT's
    work under `after_claude`, with a stand-in and a wait configured."""
    minutes = getattr(cfg, "work_gpt_claude_wait_minutes", 0)
    if writer != "gpt" or not cfg.second_after_publish(writer) or not stand_ins(cfg):
        return False
    began = since(entries)
    return began is not None and now - began >= timedelta(minutes=minutes)


PLAIN = {"hive": "The lab's model (hive)"}


def name(model: str) -> str:
    """A route's model in plain words: `copilot-claude-sonnet-5.5` is Claude
    Sonnet 5.5, and a route with its own budget (`-daily`, `-second`) is the model it serves."""
    if model in PLAIN:
        return PLAIN[model]
    return " ".join(part.capitalize() for part in model.removeprefix("copilot-").removesuffix("-daily").removesuffix("-second").split("-")) or "Claude"


def words(minutes: int) -> str:
    """The wait in words for the ticket: `2 hours`, `90 minutes`."""
    if minutes % 60:
        return f"{minutes} minutes"
    return "1 hour" if minutes == 60 else f"{minutes // 60} hours"
