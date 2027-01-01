"""The words with which the Lead says that a ticket goes against a decision of the company's (lead/deciding.py; docs/lead.md, "A ticket
against a decision"), and how the engine finds them again. A decision is named by its number and date alone, never by its words: the
ticket may be public. Standard library only; carried in the lead's image too."""

from __future__ import annotations

import re

_NAMED = r"decision (CR-[1-9][0-9]{0,4}) of (20[0-9]{2}-[0-9]{2}-[0-9]{2})"
_AGAINST_RE = re.compile(rf"\bgoes against {_NAMED}\b")
_NOTE_RE = re.compile(rf"\b{_NAMED} may say otherwise\b", re.I)


def note(number: str, date: str) -> str:
    """One reading, or two that do not agree: it stops nothing."""
    return f"Decision {number} of {date} may say otherwise: a hint, no reason to stop."


def against(number: str, date: str) -> str:
    """Two readings of two model families agree, on something the owner decided: the ticket is dropped with these words."""
    return f"It goes against decision {number} of {date}, which still stands. To take this back, open the ticket: that decision does not close it twice."


def stays(number: str, date: str) -> str:
    """The two agree, on a ticket the tick never drops."""
    return f"It goes against decision {number} of {date}, but it is not one to close for that, so it goes on."


def find(text) -> dict | None:
    """{"id", "date", "both"} of the decision these words name, or None. `both`: it was `against` or `stays`."""
    text = str(text or "")
    found = _AGAINST_RE.search(text) or _NOTE_RE.search(text)
    return {"id": found.group(1), "date": found.group(2), "both": "goes against" in found.group(0)} if found else None


def update_ticket(repo: str, found: dict, card: str) -> dict:
    """The ticket for a decision that something asked for since goes against (company-rules.yml, in the control repository). The engine
    can't tell the owner's ask from another person's, so finding that out is its first step: only the owner's own word changes a rule."""
    rule = found["id"]
    return {"title": update_title(found), "repo": repo, "kind": "docs", "size": 40, "paths": ["company-rules.yml"],
            "why": f"{card} asks for something decision {rule} of {found['date']} rules out, as two models of two families found. Somebody asked for {card}, so it goes on. "
                   f"First find out who asked, from the ticket's origin, and name them with that source in the change. "
                   f"Only the owner's own later word changes what {rule} says. If somebody else asked, or it can't be told, its rule stays word for word, "
                   f"and only its `why` notes that {card} asks otherwise and that the owner hasn't decided it. No question to the owner is made from this.",
            "acceptance": f"The change names who asked for {card}, with the source. Either that is the owner's own word, later than {found['date']}, and {rule} in "
                          f"company-rules.yml says what they said; or the rule of {rule} is word for word as before, and its `why` notes that {card} asks otherwise "
                          "and that the owner hasn't decided it. No question to the owner was made.",
            "evidence": [card]}


def update_title(found: dict) -> str:
    return f"Bring decision {found['id']} up to date with what was asked since"
