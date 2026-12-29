"""The card keeper (docs/lead.md, "Keeping the cards true"; policy.yml `keep:`).

A card under the owner's "Needs you" or "Proposed" says that only he can move
it. It goes stale when that stops being true: the work was done by another
change, an agent could simply take it, or it waits on something that has not
happened yet. The keeper re-reads every such card, and code decides what
comes of the reading:

    done      a merged pull request already settled it. The card's issue is
              closed (its tracker item finished) with "Settled by repo#n".
    agent     it is not the owner's under policy.yml, and the coordinator or
              the lead can take it. It moves to their lane, with why.
    owner     it is truly his. Its words become the exact action and where to
              do it (the screen and the clicks, or the one command), and what
              waits on it.
    not_yet   it waits for something else first. It says what, and sits
              under "Not yet" instead of Needs you.

Who decides, for each line of the `Keeper <yyyy-mm>` ledger (`by=`):

    lead      the lead's two readings (a local model and the frontier) agreed
              and code checked the claim (lead/keeping.py, Planner.keep_requests).
    fact      a fact the tick reads every time with no model: the card's
              tracker item was closed, or a person took it.
    settles   a ghost's merged pull request said "Also settles: repo#n" and
              code checked the claim (`settles_check`).

The `never` kinds of policy.yml (money, secrets, sign-ins, live arming,
another company, the kill switch, policy, budget and outward switches) and a
card whose words name money, a secret, legal terms, an outward send or a
purchase are never taken from the owner, parked or resolved by a model's
reading: only a fact moves them (a closed ticket is closed).

Every move is one ledger line first, written by the tick, then the change,
with the same words on the card or the item. Nothing leaves silently.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

__all__ = ["TITLE", "BODY", "MONTHS", "VERDICTS", "BY", "LANES", "KIND", "PROVENANCE", "card_ok", "key", "window", "words_read", "comment", "read_comment", "lines", "reads", "latest",
           "owner_reason", "never_reason", "line_shape", "evidence_ref", "words_of", "overlap", "evidence_for", "settled_words", "agent_words",
           "intake_words", "INTAKE_UNDO",
           "card_line", "settles_refs", "settles_check"]

TITLE = "Keeper"
BODY = ("The card keeper's verdicts (docs/lead.md, \"Keeping the cards true\"): one comment per card it resolved, handed on, rewrote or parked, "
        "written by the tick before the card or the item changes. Written by the tick only. Do not edit.")
MONTHS = 2
VERDICTS = ("done", "agent", "owner", "not_yet")
# `intake`: a member's intake proposal VECTOR accepted by code (keepplan `accept_intake`).
BY = ("lead", "fact", "settles", "rule", "intake")
# Whose lane a card the owner needn't hold goes to: the coordinator's, the
# lead's (a proposal only: the lead accepts or declines routine proposals),
# or a person who took it already (a fact).
LANES = ("coordinator", "lead", "person", "queue")
# The lead's request (broker.py `parse_lead_request`, policy.py `parse_request`).
KIND = "keep"
PROVENANCE = "lead_keep"
MAX_LINE = 300

# A card: a GitHub issue (`repo#12`) or a tracker item (`ACME-12`).
_GITHUB_CARD = r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}"
_TRACKER_CARD = r"[A-Z0-9]{1,12}-[0-9]{1,9}"
CARD_RE = re.compile(rf"(?:{_GITHUB_CARD}|{_TRACKER_CARD})")
KEY_RE = re.compile(rf"keep/({_GITHUB_CARD}|{_TRACKER_CARD})/([0-9]{{8}}T[0-9]{{2}})")
_EVIDENCE = re.compile(rf"(?:{_GITHUB_CARD}|{_TRACKER_CARD})")
_LINE = re.compile(rf"\A<!-- agent-keep card=({_GITHUB_CARD}|{_TRACKER_CARD}) verdict=(done|agent|owner|not_yet) by=(lead|fact|settles|rule|intake) "
                   rf"evidence=({_GITHUB_CARD}|{_TRACKER_CARD}|-) lane=(coordinator|lead|person|queue|-) request=([0-9a-f]{{32}}|-) run=([0-9]{{1,15}}) -->"
                   r"\n([^\n]{0,400})")
# A reading that changed nothing (2026-12-22), in the same ledger: `split`, the two models differ; `unread`, one of them gave
# no answer that can be used; `same`, it says what the card's last line says; `refused`, code did not take it. `read` is
# what was read (`words_read`), "-" when the card changed after it. Until then such a reading was only in the lead's own log,
# so the card came back an hour later as one never read: one was read 47 times in a week, 735 of 1,059 readings were
# of a card read in the last 24 hours.
READ_OUTCOMES = ("split", "unread", "same", "refused")
_READ = re.compile(rf"\A<!-- agent-keep-read card=({_GITHUB_CARD}|{_TRACKER_CARD}) outcome=(split|unread|same|refused) read=([0-9a-f]{{16}}|-) request=([0-9a-f]{{32}}|-) run=([0-9]{{1,15}}) -->"
                   r"\n([^\n]{0,400})")
# How the keeper says that one fact would settle a card (lead/keeping.py): the question on the ticket.
ONE_FACT = "Waits for one fact:"
# A verdict the lead's best model gave after the two readings differed twice on the same words: under the ledger's line.
_SETTLED = re.compile(r"\n<!-- agent-keep-settled read=([0-9a-f]{16})(?: sided=(own|other|neither))? -->")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_EDIT_SLACK_SECONDS = 2


def card_ok(card) -> bool:
    return isinstance(card, str) and bool(CARD_RE.fullmatch(card))


def window(now: datetime, hours: int) -> str:
    """The re-reading window `now` falls in, as `YYYYMMDDTHH` (its start, in
    UTC, on a multiple of `hours` since midnight): the lead reads a card once
    per window, so it is read again every `hours`."""
    now = now.astimezone(timezone.utc)
    hours = max(1, min(int(hours), 24))
    start = now.replace(minute=0, second=0, microsecond=0, hour=(now.hour // hours) * hours)
    return start.strftime("%Y%m%dT%H")


def key(card: str, when: str) -> str:
    if not card_ok(card) or not re.fullmatch(r"[0-9]{8}T[0-9]{2}", when or ""):
        raise ValueError("bad keeper key")
    return f"keep/{card}/{when}"


def clean_line(text, most: int = MAX_LINE) -> str:
    """A line as it may be written down and shown: one line of plain text,
    no markup characters, at most `most`."""
    text = _CONTROL.sub(" ", str(text or ""))
    text = re.sub(r"[`<>@]", "", text)
    return " ".join(text.split())[:most]


def words_read(card: dict) -> str:
    """What a reading reads of a card, as 16 hex: the same while its title,
    its text and its lane are the same."""
    import hashlib
    parts = (str(card.get("title") or ""), str(card.get("text") or ""), str(card.get("lane_now") or ""))
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:16]


def comment(card: str, verdict: str, by: str, evidence: str, lane: str, request_id: str, run: int, line: str, settled: str = "", sided: str = "") -> str:
    """One line of the Keeper ledger; `settled` (`words_read`), when the
    lead's best model decided after two readings differed twice; `sided`,
    which of the two it took, when one was its own."""
    if (settled and not re.fullmatch(r"[0-9a-f]{16}", settled)) or sided not in ("", "own", "other", "neither") or (sided and not settled):
        raise ValueError("bad Keeper ledger line")
    if (not card_ok(card) or verdict not in VERDICTS or by not in BY or (evidence and not _EVIDENCE.fullmatch(evidence))
            or (lane and lane not in LANES) or (request_id and not re.fullmatch(r"[0-9a-f]{32}", request_id))
            or (verdict == "agent") != bool(lane) or (verdict == "done" and not evidence)):
        raise ValueError("bad Keeper ledger line")
    return (f"<!-- agent-keep card={card} verdict={verdict} by={by} evidence={evidence or '-'} lane={lane or '-'} request={request_id or '-'} "
            f"run={int(run)} -->\n{clean_line(line)}"
            + (f"\n<!-- agent-keep-settled read={settled}{f' sided={sided}' if sided else ''} -->\nThe two readings differed twice; the lead's best model read both answers and decided." if settled else ""))


def read_comment(card: str, outcome: str, read: str, request_id: str, run: int, line: str) -> str:
    """The ledger's line of a reading that changed nothing."""
    if not card_ok(card) or outcome not in READ_OUTCOMES or (read and not re.fullmatch(r"[0-9a-f]{16}", read)) or (request_id and not re.fullmatch(r"[0-9a-f]{32}", request_id)):
        raise ValueError("bad Keeper ledger line")
    return f"<!-- agent-keep-read card={card} outcome={outcome} read={read or '-'} request={request_id or '-'} run={int(run)} -->\n{clean_line(line)}"


def _written(comments: list, author: str, shape) -> list:
    """[(the match, when)] of the ledger's comments of this shape by
    `author`, never edited."""
    from . import markers
    out = []
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author:
            continue
        created, updated = entry.get("created_at"), entry.get("updated_at")
        try:
            if updated and updated != created and (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS:
                continue
            at = markers.parse_time(created)
        except (TypeError, ValueError):
            continue
        match = shape.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if match:
            out.append((match, at))
    return out


def reads(comments: list, author: str) -> list:
    """The readings that changed nothing, oldest first: {card, outcome,
    read, request, run, at, line}."""
    out = [{"card": match.group(1), "outcome": match.group(2), "read": "" if match.group(3) == "-" else match.group(3),
            "request": "" if match.group(4) == "-" else match.group(4), "run": int(match.group(5)), "at": at, "line": clean_line(match.group(6))} for match, at in _written(comments, author, _READ)]
    out.sort(key=lambda line: line["at"])
    return out


def lines(comments: list, author: str) -> list:
    """Every well-formed line written by `author` and never edited, oldest
    first: {card, verdict, by, evidence, lane, request, run, at, line,
    settled, sided}. A
    card may have several (one per reading that changed something); the
    newest is what holds (`latest`). Whether the run that wrote a line
    checks out is the caller's to ask."""
    out = []
    for match, at in _written(comments, author, _LINE):
        verdict, evidence, lane = match.group(2), "" if match.group(4) == "-" else match.group(4), "" if match.group(5) == "-" else match.group(5)
        if (verdict == "agent") != bool(lane) or (verdict == "done" and not evidence):
            continue
        out.append({"card": match.group(1), "verdict": verdict, "by": match.group(3), "evidence": evidence, "lane": lane,
                    "request": "" if match.group(6) == "-" else match.group(6), "run": int(match.group(7)), "at": at, "line": clean_line(match.group(8)),
                    "settled": settled.group(1) if (settled := _SETTLED.match(match.string, match.end())) else "",
                    "sided": (settled.group(2) or "") if settled else ""})
    out.sort(key=lambda line: line["at"])
    return out


def latest(found: list) -> dict:
    """{card: its newest line}."""
    out = {}
    for line in found:
        out[line["card"]] = line
    return out


# ------------------------------------------------------------ whose it is

def _card_item(card: dict) -> dict:
    return {"kind": str(card.get("kind") or ""), "title": str(card.get("title") or ""), "what": str(card.get("text") or "")[:4000],
            "repo": str(card.get("repo") or ""), "paths": list(card.get("paths") or ())}


def never_reason(policy, card: dict) -> str:
    """Why no model's reading may move this card, '' when one may: a kind
    in policy.yml's `never` list, or words that name money, a secret, legal
    terms, an outward send or a purchase (agentlib/triage.py `reserved`).
    Only a fact moves such a card."""
    from . import triage
    kind = str(card.get("kind") or "")
    if policy is not None and kind and kind in policy.never_kinds:
        return f"it is a kind only the owner ever decides ({kind})"
    for label in card.get("labels") or ():
        if isinstance(label, str) and label in getattr(policy, "never_kinds", ()):
            return f"it is a kind only the owner ever decides ({label})"
    what = triage.reserved(card.get("title"), card.get("text"))
    return f"it is about {what}" if what else ""


def owner_reason(policy, card: dict) -> str:
    """Why this card is the owner's under policy.yml, '' when it is not:
    a never kind or reserved words (`never_reason`), a kind only he decides
    (agentlib/triage.py), a path only he decides on. Such a card is never
    handed to anyone else by a model's reading."""
    from . import triage
    why = never_reason(policy, card)
    if why:
        return why
    if policy is None or policy.triage is None:
        return "no one else is set up to decide (policy.yml has no triage)"
    return triage._owner_why(policy, _card_item(card))


# ------------------------------------------------------------ what a model wrote

_PLACE = re.compile(r"\b(?:open|click|tap|press|choose|select|sign in|log in|run|type|paste|set|turn|go to|visit|approve|merge|reply|answer|say|"
                    r"pick|enter|add|remove|upload|pay|sign|call|email|send|decide|review|read|check|accept|decline|label|assign)\b", re.I)
_WHERE = re.compile(r"\b(?:screen|page|tab|settings?|button|menu|app|console|dashboard|card|issue|item|pull request|terminal|command|phone|"
                    r"watch|desktop|board|plane|github|vault|store|account|chat|vector|brodec|link|form|field|on |in |at |from )", re.I)
_WAITS = re.compile(r"\b(?:waits?|waiting|until|after|once|when|first|blocked|depends|before)\b", re.I)


def line_shape(verdict: str, text) -> str:
    """Why a line a model wrote for a verdict is refused ('' when it is
    not): one line of 12 to 300 characters, nothing private (an address, a
    workstation path, a credential), and for `owner` an action and where to
    do it, for `not_yet` what it waits for."""
    raw = str(text or "")
    line = " ".join(raw.split())
    if not 12 <= len(line) <= MAX_LINE or "\n" in raw.strip():
        return "not one line of 12 to 300 characters"
    if re.search(r"https?://|/(?:mnt|home|srv|tmp|etc)/|\b(?:token|password|secret)s?\b\s*[:=]|\b(?:10|192\.168|172\.(?:1[6-9]|2[0-9]|3[01]))\.[0-9]+\.",
                 line, re.I):
        return "an address, a workstation path or a credential"
    if verdict == "owner" and not (_PLACE.search(line) and _WHERE.search(line)):
        return "no action and no place to do it"
    if verdict == "not_yet" and not _WAITS.search(line):
        return "it does not say what it waits for"
    return ""


def evidence_ref(text) -> tuple | None:
    """`repo#n` as (repo, n), or None."""
    match = re.fullmatch(r"([A-Za-z0-9._-]{1,100})#([0-9]{1,9})", str(text or ""))
    return (match.group(1), int(match.group(2))) if match else None


# ------------------------------------------------------------ evidence

_STOP = frozenset("""a an and are as at be but by can do does for from has have how if in into is it its make makes of on or so that the their them
then there these this those to up was we what when where which who why will with without you your our not no yes add adds added fix fixes fixed
change changes changed update updates updated new show shows use uses using one two all any every more less after before only also each own""".split())


def words_of(text) -> set:
    """The words a title or a text is about: lower case, four letters or
    more, without the everyday ones."""
    return {w for w in re.findall(r"[a-z][a-z0-9-]{3,}", str(text or "").lower()) if w not in _STOP}


def overlap(card: dict, pull: dict) -> int:
    """How many of the card's words the pull request's title and body
    share (its title's count twice)."""
    mine = words_of(f"{card.get('title') or ''} {card.get('text') or ''}"[:2000])
    title = words_of(pull.get("title"))
    body = words_of(str(pull.get("body") or "")[:2000])
    return 2 * len(mine & title) + len(mine & (body - title))


def evidence_for(card: dict, pulls: list, most: int = 6) -> list:
    """The merged pull requests most likely to have settled `card`: merged
    after it was made, sharing at least two of its words, best first."""
    made = _time(card.get("created_at"))
    scored = []
    for pull in pulls:
        merged = _time(pull.get("merged_at"))
        if merged is None or (made is not None and merged < made):
            continue
        score = overlap(card, pull)
        if score >= 2:
            scored.append((score, str(pull.get("merged_at")), pull))
    scored.sort(key=lambda found: (-found[0], found[1]))
    return [found[2] for found in scored[:most]]


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------ words for people

_LANE_WORDS = {"coordinator": "the coordinator", "lead": "the lead", "person": "the person who took it",
               "queue": "the ghosts' queue, where the lead's grooming takes it like any item"}


def settled_words(evidence: str, line: str, by: str) -> str:
    """The comment a settled card's issue or item gets."""
    why = clean_line(line).rstrip(".")
    if by == "fact":
        return f"Settled: {why}. Nothing waits on anyone."
    if by == "settles":
        return f"Settled by {evidence}: the ghost's merged change says it settles this too ({why}). Nothing waits on anyone; reopen it if not."
    return f"Settled by {evidence}: {why}. The keeper re-read this card and checked that {evidence} is merged. Reopen it if not."


def agent_words(lane: str, line: str, was: str = "") -> str:
    """The comment a card handed on gets. `was`: the lane it left, when
    that was not the owner's list."""
    whence = f"{_LANE_WORDS.get(was, was)}'s lane" if was else "the owner's list"
    return f"Moved off {whence} to {_LANE_WORDS.get(lane, lane)}: {clean_line(line).rstrip('.')}."


INTAKE_UNDO = ("A founder undoes it in one click: move this item to Cancelled, and it is closed as declined (with any issue a ghost "
               "was given for it).")


def intake_words(line: str) -> str:
    """The note on an intake proposal VECTOR accepted by code."""
    return f"VECTOR accepted (by code): {clean_line(line).rstrip('.')}. {INTAKE_UNDO}"


def item_key(verdict: str, at: datetime) -> str:
    """The key of the comment a verdict leaves on a tracker item."""
    return f"keep/{verdict}/{window(at, 1)}"


def asks_a_fact(verdict: str, line) -> bool:
    """Is this the one question that settles a card (ONE_FACT)? It is
    asked on the ticket itself."""
    return verdict == "not_yet" and str(line or "").startswith(ONE_FACT) and str(line).rstrip().endswith("?")


def card_line(verdict: str, line: str, most: int = 160) -> str:
    """The card's own words after a verdict that keeps it (`owner`,
    `not_yet`), at most 160 characters: what a screen shows first. On the
    ticket itself a question is whole."""
    text = clean_line(line, most)
    if verdict == "not_yet":
        text = text if text.lower().startswith("not yet") else f"Not yet: {text[0].lower() + text[1:] if text[1:2].islower() else text}"
    return clean_line(text, most)


# ------------------------------------------------------------ "Also settles"

_SETTLES = re.compile(r"(?im)^\s*\**also settles\**\s*:?\**\s*(.+)$")


def settles_refs(text) -> list:
    """The cards a ghost's receipt says it also settles ("Also settles:
    repo#n, ACME-12"), each once, at most three."""
    out = []
    for match in _SETTLES.finditer(str(text or "")):
        for ref in re.findall(rf"{_GITHUB_CARD}|{_TRACKER_CARD}", match.group(1)):
            if ref not in out:
                out.append(ref)
    return out[:3]


def settles_check(card: dict, pull: dict, files: list) -> str:
    """Does a merged pull request plausibly cover a card it says it also
    settles? '' when it does, else why not. What "plausibly" means here, in
    code: the pull request was merged after the card was made, and either
    it changed a file the card's text names, or its title and receipt share
    at least two of the card's words (its title's count twice: one shared
    title word is enough with one more anywhere). A claim that fails stays a
    claim: the card stays where it is."""
    made, merged = _time(card.get("created_at")), _time(pull.get("merged_at"))
    if merged is None:
        return "its pull request is not merged"
    if made is not None and merged < made:
        return "its pull request was merged before the card was made"
    named = set(re.findall(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8}\b", f"{card.get('title') or ''} {card.get('text') or ''}"))
    if named and any(path in named or any(path.endswith("/" + name) for name in named) for path in files or ()):
        return ""
    if overlap(card, pull) >= 3:
        return ""
    return "the change shares too little with the card (no file it names, fewer than three of its words)"


def since(line: dict | None, now: datetime) -> timedelta | None:
    return now - line["at"] if line else None
