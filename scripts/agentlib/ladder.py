"""Stuck is never the end: the hand-off ladder (decision 20261202-210000;
docs/lead.md "The hand-off ladder").

The owner, 2 Dec 2026: "instead of getting stuck, it should tag a different
agent with a different model to do the work." A ticket the system stops on
(its starts, its reviews, its fix rounds, its checks) no longer rests under
`agent-stuck` waiting for a person. Each stop climbs one rung, recorded in the
Unstick ledger and said on the card:

  1. `again`   the same writer once more, with the findings;
  2. `writer`  a writer of another model family takes the branch, with a
               hand-off note (the ticket, the findings, what was tried and why
               it failed); never a family that already tried it, in the order
               of the writers' shares and their accounts' room. With no such
               family, this rung is skipped;
  3. `vector`  VECTOR narrows, splits or re-scopes it (its `narrow` or `drop`);
  4. `builder` a builder's ticket with the whole trail, off the ghosts' queue.

Rungs 1, 2 and 4 are the tick's own moves (no model); rung 3 is VECTOR's,
checked by code like any of its moves. A founders' matter never climbs: it is
the owner's card, as before. Lines from before LADDER_FROM (the review-round
rules and the start count of #788 and #793) are not rungs.

Standard library only.
"""

from __future__ import annotations

from datetime import datetime, timezone

__all__ = ["LADDER_FROM", "RUNGS", "CLASSES", "rung_lines", "rung_of", "tried", "candidates", "next_rung", "words", "note"]

# After #788 (review rounds) and #793 (a restart's starts) merged, 2 Dec 2026: rungs and resets spent
# before then do not count.
LADDER_FROM = datetime(2026, 12, 2, 19, 0, tzinfo=timezone.utc)
RUNGS = ("again", "writer", "vector", "builder")
# The stops that climb: the tick's own (agentlib/unstick.py classes), and a pull request whose checks never ran.
CLASSES = ("review_cap", "turned_down", "starts", "checks", "no_checks", "escalated")
FAMILY_WORDS = {"claude": "Claude", "gpt": "GPT", "lab": "the lab's model"}
NOTE_CHARS = 300


def rung_lines(lines: list, repo: str, issue: int, since: datetime | None = None) -> list:
    """The ladder's rungs this ticket climbed: its Unstick lines since
    LADDER_FROM (and since `since`, a person's fresh count), oldest first.
    A `again` or `builder` line, the tick's `writer` (no request), and
    VECTOR's `narrow` or `drop`."""
    start = max([t for t in (LADDER_FROM, since) if t is not None])
    out = []
    for line in lines:
        if line.get("repo") != repo or line.get("issue") != issue or line.get("at") is None or line["at"] < start:
            continue
        if line["move"] in ("again", "builder") or (line["move"] == "writer" and not line.get("request")) or line["move"] in ("narrow", "drop"):
            out.append(line)
    return out


def rung_of(lines: list) -> int:
    """How many rungs it climbed (0 to 4), from `rung_lines`: VECTOR's move
    counts as rung 3 whatever came before it."""
    done = 0
    for line in lines:
        step = {"again": 1, "writer": 2, "narrow": 3, "drop": 3, "builder": 4}[line["move"]]
        done = max(done, step)
    return done


def tried(starts: list, lines: list) -> list:
    """The model families that already wrote this ticket: every start's
    family (no family on a line is Claude's), and each the ladder handed it
    to. Never handed it again (never a family that already
    failed the same finding)."""
    out = [str(s.get("family") or "claude") for s in starts]
    out += [str(line.get("writer") or "") for line in lines if line["move"] == "writer"]
    return list(dict.fromkeys(f for f in out if f in FAMILY_WORDS))


def candidates(weights: dict, gpt_possible: bool, gpt_ready: bool, claude_room: bool, lab: bool) -> list:
    """The families that may write, those with room first, then in the order
    of the writers' shares (`writers.weights`); GPT only where the company
    writes on it (business.yml `work_gpt`), the lab's model last and only
    where it has one (`work_local`)."""
    rows = [("claude", claude_room, int(weights.get("claude", 1)))] + ([("gpt", gpt_ready, int(weights.get("gpt", 0)))] if gpt_possible else [])
    order = [family for family, _room, _w in sorted(rows, key=lambda r: (not r[1], -r[2]))]
    return order + (["lab"] if lab else [])


def next_rung(done: int, families_tried: list, may_write: list) -> tuple[str, str]:
    """(the next rung, the family for `writer` or ''). After `again`, the
    first family in `may_write` none of `families_tried` is; with none,
    straight to VECTOR. After VECTOR, a builder."""
    if done <= 0:
        return "again", ""
    if done == 1:
        other = next((f for f in may_write if f not in families_tried), "")
        return ("writer", other) if other else ("vector", "")
    if done == 2:
        return "vector", ""
    return "builder", ""


def words(rung: str, why: str, family: str = "", ghost: str = "") -> str:
    """What the ticket says of the rung (the card shows the same)."""
    why = " ".join(str(why or "").split()).rstrip(".")
    if rung == "again":
        return (f"Stopped: {why}. Rung 1 of 4: the same writer tries once more, with the reviewer's findings. If it stops again, a writer of "
                "another model takes the branch.")
    if rung == "writer":
        who = f"{ghost} ({FAMILY_WORDS.get(family, family)})" if ghost else FAMILY_WORDS.get(family, family)
        return (f"Stopped again: {why}. Rung 2 of 4: {who} takes the branch, with a hand-off note of what was tried and "
                "why it stopped. If it stops again, VECTOR narrows, splits or re-scopes it.")
    if rung == "vector":
        return (f"Stopped again: {why}. Rung 3 of 4: VECTOR narrows, splits or re-scopes it. If it stops after that, a builder takes it "
                "with the whole trail.")
    return f"Stopped again: {why}. Rung 4 of 4: a builder takes it, with the whole trail; it is off the ghosts' queue."


def note(stop: str, findings: list, families_tried: list) -> str:
    """The hand-off note the next writer reads (the Unstick line's `why`, at
    most NOTE_CHARS): who tried, why it stopped, the first findings."""
    who = ", ".join(FAMILY_WORDS.get(f, f) for f in families_tried) or "the first writer"
    found = "; ".join(" ".join(str(f).split()) for f in findings[:2])
    text = f"{who} tried and stopped: {' '.join(str(stop).split())}." + (f" The reviewer's findings: {found}" if found else "")
    return text[:NOTE_CHARS]
