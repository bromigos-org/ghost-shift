"""Where each stretch of a ledger's history is kept (ticket 4555; docs/sessions.md,
"The store as the ledgers' record").

The store becomes the record of the machine ledgers (`ledgerstore.MACHINE`):
their writers write each line to the store first, and in the end write no
comment at all. A ledger moves there in steps, and can move back, so its
history is a list of **intervals**, each with the source its lines were
written to:

  * `github`: written as comments; the store holds the session store's
    run's copies (`gh-<comment id>` lines). Today every ledger, all its
    history.
  * `dual`: written as comments and to the store: the writer posts the
    comment first, then the direct line keyed from that comment's id
    (agentlib/ledgerdirect.py `direct_key`, as the tick's shadow lines are),
    so the two are one line and the comment is never changed; a direct line
    whose comment could not be posted has a key of its own.
  * `store`: written to the store alone. No comment.

The fetch step hands a ledger's intervals with its lines (`sources`: a list of
`{"source", "from", "to"}`, oldest first, each `to` the next one's `from`, the
first `from` and the last `to` null). A part without `sources` is all
`github`, as every part is until a ledger first moves.

A reader takes (`union`):

  * a copied comment written in a `github` or `dual` interval;
  * a direct line written in a `dual` or `store` interval;
  * one line once: a direct line of a `dual` interval keyed from a comment
    the reader holds (the copy, or GitHub's tail) is that comment, which
    stands; in a `store` interval a line so keyed is a line of its own (no
    comment is written there);
  * and once too when GitHub made a `dual` comment but its answer was lost:
    the writer then kept the line under a key of its own, with the comment's
    very text (`unanswered`). A start is never counted twice (starts.py's
    nonces). No comment's text carries anything for this: every reader of a
    comment from GitHub reads it as before.

A direct line written in a `github` interval is never taken: the tick's
shadow lines (agentlib/ledgerdirect.py, keys derived from comment ids) were
all written so, and their comments are the lines. A rollback is a new
`github` interval and a second cutover a new `store` one: each line is judged
by the interval it was written in, so neither loses or doubles a line.

Only machine ledgers may leave `github` (`intervals` refuses any other): an
edit-sensitive ledger's readers decide on whether a person edited a comment,
which only GitHub says.

Pure; standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime

from . import ledgerdirect, ledgerstore, markers
from .github import ACTIONS_BOT

__all__ = ["SOURCES", "GITHUB", "DUAL", "STORE", "ALL_GITHUB", "intervals", "source_at", "current", "needed", "folded", "unfold", "with_more", "left", "union", "is_twin", "shadow_twins", "unanswered", "seconds", "STORE_READY"]

GITHUB, DUAL, STORE = "github", "dual", "store"
SOURCES = (GITHUB, DUAL, STORE)
# The ledgers whose every writer can reach the store, so that they may be written there alone: `store` in
# `ledger_sources` is refused for any other (config.py), which would lose the lines of a job that can't.
STORE_READY = frozenset(ledgerstore.REGISTRY) - {"reviews"}
# And those of a control repository on the lab's forge (projects.yml `home`): work.yml's `verify` and `review` on GitHub write
# their verdicts themselves, with no pass; on the forge the run's last step does.
STORE_READY_ON_THE_FORGE = frozenset({"reviews"})
ALL_GITHUB = ({"source": GITHUB, "from": None, "to": None},)
# The most intervals a part may carry: a ledger moves a few times at most.
MAX_INTERVALS = 50
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def intervals(part, ledger: str | None = None) -> tuple | None:
    """A part's intervals, checked: each a known source; times GitHub's
    stamps, the first `from` and the last `to` null, each `to` the next
    one's `from` and later than its own `from`. ALL_GITHUB for a part with
    none. None when they are out of shape, or when a ledger nobody knows has
    any interval not `github`. The store opens one only for a ledger that
    may leave GitHub (`ledgerstore.MOVABLE`), and says `store` of every
    ledger of a control repository on the forge that isn't the company's
    own: nobody could have written its lines anywhere else."""
    if not isinstance(part, dict):
        return None
    if "sources" not in part:
        return ALL_GITHUB
    spans = part["sources"]
    if not isinstance(spans, list) or not 1 <= len(spans) <= MAX_INTERVALS:
        return None
    out = []
    for i, span in enumerate(spans):
        if not isinstance(span, dict) or set(span) != {"source", "from", "to"} or span["source"] not in SOURCES:
            return None
        start, end = span["from"], span["to"]
        if (start is None) != (i == 0) or (end is None) != (i == len(spans) - 1):
            return None
        if any(t is not None and not _real(t) for t in (start, end)):
            return None
        if start is not None and end is not None and not start < end:
            return None
        if out and out[-1]["to"] != start:
            return None
        out.append({"source": span["source"], "from": start, "to": end})
    name = ledger if ledger is not None else part.get("ledger")
    if any(span["source"] != GITHUB for span in out) and name not in ledgerstore.REGISTRY:
        return None
    return tuple(out)


def _real(stamp) -> bool:
    """A stamp of a real moment (`2026-02-30T...` is none)."""
    if not (isinstance(stamp, str) and _STAMP.fullmatch(stamp)):
        return False
    try:
        datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def source_at(spans, at: str) -> str | None:
    """The source of the interval a line written at `at` (a stamp) falls in:
    from its `from`, up to and not including its `to`. None for no stamp."""
    if not _real(at):
        return None
    for span in spans:
        if (span["from"] is None or at >= span["from"]) and (span["to"] is None or at < span["to"]):
            return span["source"]
    return None


def current(spans) -> str:
    """Where this ledger's lines are written now: the last interval's source."""
    return spans[-1]["source"]


# How near a `github` interval's end a direct line of it still matters: `unanswered` asks whether a comment there has one.
NEAR_SECONDS = 86400


def needed(lines: list, spans) -> list:
    """The lines worth handing to a reader: all but the direct lines written in a `github` interval more than NEAR_SECONDS
    from its ends, which no reader takes (`union`) and `unanswered` never asks for. One a run on the lab's forge wrote
    stays: it proves that run (`ledgerread.learn_forge_runs`). The tick's shadow lines go: on
    December 23, 2026 weeks of them came with the Runs ledger once it moved, and pushed the Reviews ledger out of the file."""
    ends = [seconds(span["from"]) for span in spans if span["from"] is not None]

    def idle(line) -> bool:
        if not isinstance(line, dict) or not (line.get("direct") is True or str(line.get("key") or "").startswith("st-")):
            return False
        if isinstance(line.get("writer"), dict) and line["writer"].get("place") == "forge":
            return False
        at = re.sub(r"\.[0-9]{1,6}Z\Z", "Z", str(line.get("at") or ""))       # to its whole second, as the readers take it
        return _real(at) and source_at(spans, at) == GITHUB and all(abs(seconds(at) - end) > NEAR_SECONDS for end in ends)
    return [line for line in lines if not idle(line)]


def union(lines: list, spans) -> list:
    """The store's lines (`POST /v1/sessions/ledger/read` with direct lines
    included) a reader takes, by the interval each was written in (above),
    in the order given. A line with no stamp is left out."""
    copies, direct = [], []
    for line in lines:
        if not isinstance(line, dict):
            continue
        source = source_at(spans, line.get("at"))
        if line.get("direct") is True or str(line.get("key") or "").startswith("st-"):
            if source in (DUAL, STORE):
                direct.append(line)
        elif source in (GITHUB, DUAL):
            copies.append(line)
    twins = shadow_twins(line.get("comment_id") for line in copies)
    direct = [line for line in direct if not is_twin(line, spans, twins)]
    lost = unanswered(direct, copies, spans, {str(line.get("key")) for line in lines if isinstance(line, dict)})
    keep = {id(line) for line in copies} | {id(line) for line in direct if str(line.get("key")) not in lost}
    return [line for line in lines if id(line) in keep]


def folded(part: dict) -> dict:
    """A ledger's part for the file, the text of a comment and of the line kept beside it (`dual`) written once: that line names the
    comment (`same_as`) in place of its `body`."""
    texts = {line["comment_id"]: line.get("body") for line in part.get("lines") or () if isinstance(line, dict) and str(line.get("key") or "") == f"gh-{line.get('comment_id')}"}
    of = {ledgerdirect.direct_key(cid): cid for cid in texts if isinstance(cid, int) and cid > 0}
    out = []
    for line in part.get("lines") or ():
        cid = of.get(line.get("key")) if isinstance(line, dict) else None
        same = cid is not None and isinstance(line.get("body"), str) and line["body"] == texts[cid]
        out.append({**{name: value for name, value in line.items() if name != "body"}, "same_as": cid} if same else line)
    return {**part, "lines": out}


def unfold(part: dict) -> dict:
    """The part as it was before `folded`, its own lines filled in. One whose comment is not there stays without a text, and
    every reader refuses the part (ledgerread.py `_bad_line`)."""
    lines = part.get("lines")
    if not isinstance(lines, list):
        return part
    texts = {line.get("comment_id"): line["body"] for line in lines if isinstance(line, dict) and isinstance(line.get("comment_id"), int) and isinstance(line.get("body"), str)
             and line.get("key") == f"gh-{line['comment_id']}"}
    for line in lines:
        if isinstance(line, dict) and "body" not in line and type(line.get("same_as")) is int and line["same_as"] in texts:
            line["body"] = texts[line.pop("same_as")]
    return part


def well_kept(lines) -> bool:
    """Lines a later fetch of the same run can go on from: each with its number and key."""
    return isinstance(lines, list) and bool(lines) and all(isinstance(line, dict) and type(line.get("seq")) is int and isinstance(line.get("key"), str) for line in lines)


def joined(base, part: dict, after: int) -> dict | None:
    """The ledger's part as a whole fetch would have left it: `base`, an earlier fetch of the same run, and `part`, the lines numbered
    above `after` read since. The store never changes or removes a kept line, and says what is no line's own (the last complete copy,
    the intervals, the lines taken back) with every answer. None when they are not of one ledger: other months, other intervals, or a
    line of the base above `after` that is not in the part."""
    if not isinstance(base, dict) or not well_kept(base.get("lines")) or not isinstance(part.get("lines"), list):
        return None
    if base.get("months") != part.get("months") or (base.get("sources") or []) != (part.get("sources") or []) or bool(base.get("since")) != bool(part.get("since")):
        return None
    lines = base["lines"]
    if part.get("since"):           # those the window has passed since are in no whole fetch now
        begins = markers.iso(markers.parse_time(part["since"]) - ledgerstore.WINDOW_EDGE)
        lines = [line for line in lines if str(line.get("at") or "")[:19] >= begins[:19]]
    new = {line.get("key") for line in part["lines"] if isinstance(line, dict)}
    if any(line["seq"] > after and line["key"] not in new for line in lines):
        return None
    # (What the base left out stays named: a line of such a ticket among the new ones is not all of them.)
    return {**part, "lines": [line for line in lines if line["seq"] <= after] + part["lines"], **({"left": base["left"]} if isinstance(base.get("left"), dict) else {})}


def with_more(parts: dict, added) -> dict:
    """The parts with the lines of tickets they had left out (`left`), read from the store since (scripts/ledgers_fetch.py `bring`):
    {ledger: {"tickets", "lines", "revokes"}}. Changed in place."""
    for name, more in (added.items() if isinstance(added, dict) else ()):
        part = parts.get(name)
        if not isinstance(part, dict) or not isinstance(part.get("left"), dict) or not isinstance(part.get("lines"), list):
            continue
        have = {line.get("key") for line in part["lines"] if isinstance(line, dict)}
        part["lines"] += [line for line in more["lines"] if line.get("key") not in have]
        part["left"] = {ticket: pulls for ticket, pulls in part["left"].items() if ticket not in more["tickets"]}
        if isinstance(more.get("revokes"), list):
            part["revokes"] = more["revokes"]
    return parts


def left(part, repo: str, issue) -> bool:
    """Whether a part leaves this ticket's lines out: that it holds none says nothing then."""
    return isinstance(part, dict) and any(ticket.lower() == f"{repo}#{issue}".lower() for ticket in part.get("left") or ())


def is_twin(line: dict, spans, twins) -> bool:
    """A direct line of a `dual` interval keyed from a comment in `twins` (`shadow_twins`): that comment's line."""
    return source_at(spans, line.get("at")) == DUAL and str(line.get("key")) in twins


def shadow_twins(comment_ids) -> set:
    """The keys a `dual` writer (or the tick's shadow) gives the direct lines of these comments: one per comment, from
    its id (`ledgerdirect.direct_key`)."""
    return {ledgerdirect.direct_key(cid) for cid in comment_ids if isinstance(cid, int) and not isinstance(cid, bool) and cid > 0}


# How far apart a comment and the line its writer kept instead may be stamped: the writer tries GitHub, then waits for
# the store (ledgerwrite.py `patience`, half an hour at most).
UNANSWERED_SECONDS = 2400


def _text(body) -> str:
    return "\n".join(line.rstrip() for line in str(body or "").strip().splitlines())


def unanswered(direct: list, comments: list, spans, keys) -> dict:
    """{the key of a direct line that is a comment's all the same: that comment's id}:
    GitHub made the comment and its answer never reached the writer
    (ledgerwrite.py), who kept the line under a key of its own. The ledger may
    have moved between the two. The bot's comments only: another's with the
    same text is nobody's line. `comments`: copies or GitHub's own, `keys`:
    every direct line's key the reader was given. A pair has the same text and
    is written close in time; the comment is one no line is keyed from; each is
    in one pair at most, so two lines that say the same stay two."""
    def when(entry) -> str:
        return str(entry.get("at") or entry.get("created_at") or "")

    def author(entry) -> str:
        return str(entry.get("author") or (entry.get("user") or {}).get("login") or "")

    def number(entry):
        return entry.get("comment_id", entry.get("id"))

    direct = [line for line in direct if source_at(spans, when(line)) in (DUAL, STORE)]
    if not direct:
        return {}
    first, last = min(seconds(when(line)) for line in direct) - UNANSWERED_SECONDS, max(seconds(when(line)) for line in direct) + UNANSWERED_SECONDS
    free: dict = {}
    for comment in sorted(comments, key=when):
        cid = number(comment)
        if (source_at(spans, when(comment)) in (GITHUB, DUAL) and first <= seconds(when(comment)) <= last and author(comment) == ACTIONS_BOT
                and isinstance(cid, int) and not isinstance(cid, bool) and cid > 0 and ledgerdirect.direct_key(cid) not in keys):
            free.setdefault(_text(comment.get("body")), []).append((when(comment), cid))
    found = {}
    for line in sorted(direct, key=when) if free else ():
        near = free.get(_text(line.get("body"))) or []
        mine = next((one for one in near if abs(seconds(one[0]) - seconds(when(line))) <= UNANSWERED_SECONDS), None)
        if mine is not None:
            near.remove(mine)
            found[str(line.get("key"))] = mine[1]
    return found


def seconds(stamp: str) -> float:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").timestamp()
