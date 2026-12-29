"""Three kinds of channel message the lead answers by code, before or instead
of its two readings (docs/lead.md, "Messages in a channel").

1. **A structured proposal.** The coordinator seat's `propose_ticket`
   (bromigOS lib/bromigos_mcp.py) posts its fields as lines of a channel
   message: "Please file this as a proposal (from the coordinator).",
   then `Title:`, `Why:`, `Done when:` and, if given, `Size:`. The store
   carries only the text, so the fields come back here by their labels,
   never through a model: a complete proposal always becomes one, with its
   fields as they were sent. A proposal only ever proposes (provenance
   `channel_proposal`): an item in the tracker nothing starts from.

2. **A job's work.** "Find today's meeting and file one ticket per action
   item" is what the call wrap-up does. Filing each item by hand would
   file them twice, so the lead says which job does it, when it runs and
   who can run it now, instead of asking for one ticket's title.

3. **An order for tickets there are.** "ABC-12 and ABC-14 are filed.
   Please take them first": the tickets it names, and what is said of when
   they go (`order`). Never a new ticket. The session store reads it and
   says whose word counts, never this file.

Standard library only.
"""

from __future__ import annotations

import re

CHANNEL_PROPOSAL = "channel_proposal"
SIZES = ("small", "medium", "large")
PROPOSERS = ("owner", "carried", "seat")


def provenance(proposer: str) -> str:
    """A proposal's provenance with who sent it, as the store recorded it (agentlib/policy.py `CHANNEL_PROPOSALS`)."""
    return f"{CHANNEL_PROPOSAL}_{proposer}" if proposer in PROPOSERS else CHANNEL_PROPOSAL

# The line channel_context (scheduling.py) puts before a channel message.
_CONTEXT = re.compile(r"\A\(Sent in [^\n]*\)\n")
_PROPOSAL = re.compile(
    r"\APlease file this as a proposal(?: \(from [^)\n]{1,40}\))?\.[ \t]*\n"
    r"Title:[ \t]*(?P<title>[^\n]+)\n"
    r"Why:[ \t]*(?P<why>.+?)\n"
    r"Done when:[ \t]*(?P<done>.+?)"
    r"(?:\nSize:[ \t]*(?P<size>[a-z]+))?\s*\Z", re.DOTALL)


def own_words(text: str) -> str:
    """The message as its sender wrote it, without the channel's context line."""
    return _CONTEXT.sub("", text, count=1)


def proposal(text: str) -> dict | None:
    """The fields of a structured proposal ({title, why, done, size}), or
    None when the message is not one. A size that is not small, medium or
    large is left out, never the proposal."""
    found = _PROPOSAL.match(own_words(text).strip())
    if found is None:
        return None
    title, why, done = (" ".join(found.group(k).split()) for k in ("title", "why", "done"))
    if not (title and why and done):
        return None
    size = found.group("size") if found.group("size") in SIZES else ""
    return {"title": title, "why": found.group("why").strip(), "done": found.group("done").strip(), "size": size}


def body(fields: dict) -> str:
    """The item's text: the proposal's own fields, under their own labels."""
    parts = [f"Why: {fields['why']}", f"Done when: {fields['done']}"]
    if fields.get("size"):
        parts.append(f"Size: {fields['size']}")
    return "\n\n".join(parts)


# A job's work, by what the message asks for and the job that does it: the
# message's words, the job's id or name in the status feed, and what it does.
JOB_WORK = (
    {"asks": (re.compile(r"(?i)\b(meeting|call|transcript|minutes|meet notes)\b"),
              re.compile(r"(?i)\baction[- ]items?\b|\bwrap[- ]?up\b|\bone (ticket|item) (per|for each) (action|item)\b")),
     "job": re.compile(r"(?i)wrap[- ]?up"),
     "does": "it reads the call's notes and transcript and files one ticket per action item, with who it is for"},
)


def job_for(text: str, feed: dict | None) -> tuple[dict, str] | None:
    """(the job's feed entry, what it does) for a message that asks for a
    job's work, when the company has that job; else None."""
    words = own_words(text)
    schedules = [s for s in (feed or {}).get("schedules") or [] if isinstance(s, dict) and isinstance(s.get("id"), str)]
    for work in JOB_WORK:
        if not all(pattern.search(words) for pattern in work["asks"]):
            continue
        for entry in schedules:
            if work["job"].search(entry["id"]) or work["job"].search(str(entry.get("name") or "")):
                return entry, work["does"]
    return None


# A card named beside a decision on it ("ABC-12: accept", "decline ABC-12"); never a session (GS-12).
_CARD = r"(?!GS-)[A-Z][A-Z0-9]{1,11}-[1-9][0-9]{0,8}"
_DECIDES_RE = re.compile(rf"\b(?P<a>{_CARD})\b[^\n?!]{{0,120}}?\b(?i:accept|decline)(?i:ed)?\b|\b(?i:accept|decline)(?i:ed)?\b[^\n.?!]{{0,40}}?\b(?P<b>{_CARD})\b")


def how_to_decide(text: str) -> str:
    """What to say to a message that gives a decision on a card and was not
    read as work ('' when it gives none). A message never decides a card: the
    words are one person's in a chat, and a decision needs its own route,
    which checks who may and records it (docs/sessions.md, "Choices")."""
    refs = list(dict.fromkeys(found.group("a") or found.group("b") for found in _DECIDES_RE.finditer(own_words(text))))
    if not refs:
        return ""
    named = refs[0] if len(refs) == 1 else ", ".join(refs[:5]) + (f" and {len(refs) - 5} more" if len(refs) > 5 else "")
    return (f"Nothing is decided or filed: a message here never decides a card. To decide {named}, press Accept or Decline on the card, "
            "with your reason; VECTOR's seat uses `decide_proposal` with the card's number, the choice and the reason.")

MAX_ORDERED = 10
_ORDER_WORDS = ("this-first", "not-now")


def order(given) -> dict | None:
    """{order, refs, rest} of a message that says when tickets go, as the session store read it (sessions/seattracker.py `said_order`), or
    None. The lead reads none itself: the store carries an order out only as it reads it."""
    if (not isinstance(given, dict) or given.get("order") not in _ORDER_WORDS or not isinstance(given.get("refs"), list) or not given["refs"]
            or not all(isinstance(ref, str) and re.fullmatch(_CARD, ref) for ref in given["refs"]) or not isinstance(given.get("rest"), str)):
        return None
    return {"order": given["order"], "refs": given["refs"], "rest": given["rest"].strip(), "told": given.get("told") is True}
