"""Parked runs (docs/how-it-works.md, "A parked run").

A run that stopped on a question only a person answers is parked: its finish
job kept its work and wrote an `agent-parked` line (agentlib/markers.py). The
tick's fetch step reads the questions its ghosts' runs asked that were
settled lately (`questions.json`, from the session store through the broker:
states only, never a word of a question or an answer), and the planner asks
this module how a parked run's question stands.

A person's answer un-parks a run: `by: person` is an owner's or a member's
answer by the store's record. Where the lead moves stopped work (policy.yml
`unstick:`; docs/lead.md, "Moving stopped work on"), the lead's own answer
un-parks it too, unless it declined: then the lead re-scopes or drops the
ticket (`kind` is the answer's option kind). An assumption note (not in the
list at all) or anything not shaped as here never does.

Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["DAYS", "parse", "settled"]

# How far back the tick asks: a parked run's archive is kept 14 days.
DAYS = 15
MAX_QUESTIONS = 200

_SHORT = re.compile(r"Q-([1-9][0-9]{0,15})")
_KIND = re.compile(r"[a-z][a-z_]{0,23}")
STATES = ("answered", "expired", "withdrawn")


def parse(doc) -> dict[int, dict]:
    """`questions.json` held to its shape: {question number: {run, state,
    by}}. Anything out of shape is left out (a question left out stays
    parked); None or a broken file is no question at all."""
    out: dict[int, dict] = {}
    rows = doc.get("questions") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return out
    for row in rows[:MAX_QUESTIONS]:
        if not isinstance(row, dict):
            continue
        short = _SHORT.fullmatch(str(row.get("short_id") or ""))
        run, state, by = row.get("run"), row.get("state"), row.get("by")
        if not short or not isinstance(run, int) or isinstance(run, bool) or not 0 < run < 10 ** 15 or state not in STATES:
            continue
        number = int(short.group(1))
        if number in out:
            # The same number twice is not the store's answer: neither counts.
            out[number] = {"run": 0, "state": "", "by": None, "kind": None}
            continue
        kind = row.get("option_kind") if state == "answered" and isinstance(row.get("option_kind"), str) and _KIND.fullmatch(row["option_kind"]) else None
        out[number] = {"run": run, "state": state, "by": by if state == "answered" and by in ("person", "lead", "other") else None, "kind": kind}
    return out


def settled(parked: dict, questions: dict[int, dict]) -> str:
    """How a parked run's question stands: `person` (a person answered it),
    `lead` or `other` (answered, but not by a person), `expired` or
    `withdrawn`, or '' (still open, not known, or not that run's own
    question: the store's record of who asked it is not the parked run)."""
    found = questions.get(parked.get("question"))
    if not found or found["run"] != parked.get("run"):
        return ""
    if found["state"] == "answered":
        return found["by"] or ""
    return found["state"]
