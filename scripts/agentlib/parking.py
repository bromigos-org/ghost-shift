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
ticket (`kind` is the answer's option kind). A question still open is here with whether it is the owner's alone (`owners`: the
store's own category of it, never its words): nothing but its answer moves such a ticket. An assumption note (not in the
list at all) or anything not shaped as here never does.

Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["DAYS", "parse", "settled", "owners", "asker"]

# How far back the tick asks: a parked run's archive is kept 14 days.
DAYS = 15
MAX_QUESTIONS = 400               # the store's 200 settled ones, then 200 open ones

_SHORT = re.compile(r"Q-([1-9][0-9]{0,15})")
# The id of the option that ends the ticket (ghosts_mcp.py tells the ghosts so); `close-pr` and the like mean something else.
CLOSE = "close"
# The ids of the option that has the ticket's text changed before anything goes on (ghosts are told the first).
RENARROW = ("renarrow", "re-narrow", "rescope", "re-scope")
_KIND = re.compile(r"[a-z][a-z_]{0,23}")
_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
STATES = ("answered", "expired", "withdrawn", "open")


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
            out[number] = {"run": 0, "state": "", "by": None, "kind": None, "at": None, "close": False, "renarrow": False, "owners": None}
            continue
        kind = row.get("option_kind") if state == "answered" and isinstance(row.get("option_kind"), str) and _KIND.fullmatch(row["option_kind"]) else None
        out[number] = {"run": run, "state": state, "by": by if state == "answered" and by in ("person", "lead", "other") else None, "kind": kind,
                       "at": row["at"] if state == "answered" and isinstance(row.get("at"), str) and _AT.fullmatch(row["at"]) else None,
                       "close": state == "answered" and row.get("choice") == CLOSE,
                       "renarrow": state == "answered" and row.get("choice") in RENARROW,
                       "owners": row["owners"] if isinstance(row.get("owners"), bool) else None}
    return out


def asker(parked: dict, lines: list, questions: dict[int, dict]) -> dict:
    """The parked line as its question's answer counts for it: the line
    itself when its own run asked; the same line under the asking run when an
    earlier parked run of the same ticket did (`lines`: the ticket's parked
    lines that check out), since a later run may stop on the same open
    question. Else the line itself. 2026-12-18, Q-308: asked at 12:38, its
    ticket parked on it again by a second run at 17:09, answered at 18:33,
    and the answer counted for no run."""
    found = questions.get(parked.get("question"))
    if not found or found["run"] == parked.get("run"):
        return parked
    if any(line.get("run") == found["run"] and line.get("question") == parked.get("question") for line in lines):
        return {**parked, "run": found["run"]}
    return parked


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
    return "" if owners(parked, questions) or found["state"] == "open" else found["state"]


def owners(parked: dict, questions: dict[int, dict]) -> bool | None:
    """Is this parked run's question, still unanswered, one only the owner
    answers (money, legal, a secret, sending as a person)? One that ran out
    is as unanswered as an open one. None: the store did not say."""
    found = questions.get(parked.get("question"))
    return found.get("owners") if found and found["run"] == parked.get("run") and found["state"] in ("open", "expired") else None
