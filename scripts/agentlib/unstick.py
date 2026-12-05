"""The lead takes the coordinator's seat on stopped tickets (docs/lead.md,
"Moving stopped work on"; policy.yml `unstick:`).

A ticket the system stopped (the reviewer turned it down, its review cap was
reached, its starts or fix rounds ran out) used to wait for "a person": the
coordinator, a session outside the system. Now the lead reads it and code
carries out exactly one move, never "a person decides":

    rule     the lead's ruling on the reviewer's last findings, written on
             the ticket as a decision, and the work started again. On a
             ticket stopped by its reviews this is the lead's one reset of
             the review count: once per ticket, ever, counted and logged.
    narrow   a narrower "Done when", and the work started again on it (with
             the same one reset when its reviews stopped it).
    writer   the other writer (Claude or GPT) takes it, started again (with
             the same one reset).
    drop     closed with the reason, and filed again narrower in the
             company's tracker, once: a re-filed ticket that is dropped is
             not filed again; it is closed and listed for the founders'
             brief under what VECTOR gave up on.

After the lead started a ticket again once, a second stop leaves only `drop`:
no second loop. Except a `blocked` ticket (the agent said it cannot be done
honestly as asked): it may be narrowed once more, re-shaped rather than only
dropped, and after that second restart only `drop` (3 Dec 2026, the related change).
A `narrow` that names a title files the rest as its own ticket: the split.

Every move is one line of the `Unstick <yyyy-mm>` ledger first, written by
the tick, then the change, with the same words on the ticket:

    <!-- agent-unstick card=app#12 class=review_cap move=rule reset=yes where=issue pr=0 request=<32 hex>|- run=<tick run> -->
    ```json
    {"why": "...", "done_when": "...", "title": "...", "refile": "unstick/app/12" | null}
    ```

The line also makes the bot's start label count for that issue (the planner's
`label_counts`), the way the Choices ledger does for an owner's "try again".

Standard library only.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

__all__ = ["TITLE", "BODY", "MONTHS", "KIND", "PROVENANCE", "CLASSES", "MOVES", "RESTARTS", "BLOCKED_RESTARTS", "RESTARTS_COUNT_FROM", "counts_as_restart", "classify", "key", "window", "KEY_RE", "parse_body",
           "comment", "lines", "allowed", "words", "refile_key", "REFILED_RE"]

TITLE = "Unstick"
BODY = ("The lead's moves on stopped tickets (docs/lead.md, \"Moving stopped work on\"): one comment per move, written by the tick before the "
        "ticket changes. Written by the tick only. Do not edit.")
# Read six months back: the lead's one reset is once per ticket, and a
# re-filed ticket is known as one for as long.
MONTHS = 6
KIND = "unstick"
PROVENANCE = "lead_unstick"
CLASSES = ("review_cap", "turned_down", "starts", "checks", "blocked", "declined", "too_large", "aged", "free_wait", "needs_file", "no_checks",
           "escalated")
# A ticket whose writers escalated a decision twice (work.py `finish`; docs/how-it-works.md,
# "Escalating a decision"): the engine's own line on its stop comment, read as the stop's words.
ESCALATED_WORDS = "<!-- agent-escalated-again -->"
# Waits only a person outside the system could clear (agentlib/groom.py `waits_on`):
# a builder's step named in words. With the lead moving stopped work, such a
# wait unchanged for `age_hours` is the lead's to lift, re-scope or drop.
FREE_WAITS = ("coordinator",)
# The agent's own stop (work.py): what it asked is read as the stop's words.
BLOCKED_WORDS = "The agent says this cannot be done honestly as asked"
# `open`: the lead opens the one gated engine path or existing test a held ticket needs (a grant of its
# own, agentlib/grants.py; decided 2026-12-02), offered for `needs_file` only.
MOVES = ("rule", "narrow", "writer", "drop", "open", "again", "builder")
# `again` and `builder`: the hand-off ladder's own rungs (agentlib/ladder.py), the tick's, never the lead's.
LADDER_MOVES = ("again", "builder")
RESTARTS = ("rule", "narrow", "writer", "again")
# A restart move made before this did not get its real try: until #788 (review
# rounds) and #793 (a restart on a pull request counts its starts from then)
# were live in the lab (the lead image of 2026-12-02 20:59 UTC), a restarted
# pull request stopped again within the hour on the starts and rounds its
# earlier attempts had used (nine of them that day). Such a line does not leave the card drop-only
# (`allowed`); it still counts for the one reset (`reset_at`) and for where a
# pull request's starts count from (`pr_restart`). With the hand-off ladder on
# (agentlib/ladder.py) the ladder's classes are VECTOR's to narrow
# or drop whatever was restarted; this decides the other classes (blocked,
# aged, too large, a free wait).
RESTARTS_COUNT_FROM = datetime(2026, 12, 2, 20, 59, tzinfo=timezone.utc)


def counts_as_restart(line: dict) -> bool:
    """Does this Unstick line leave its card drop-only: a restart move made
    at or after RESTARTS_COUNT_FROM (a line with no time counts, the safe
    side)."""
    at = line.get("at")
    return line.get("move") in RESTARTS and (at is None or at >= RESTARTS_COUNT_FROM)


# The stopping words the tick itself wrote on the ticket (planner.py `stuck`,
# `fix_or_stuck`, `capped_words`), the newest "Needs a person" comment.
_CLASS_RULES = (
    ("review_cap", re.compile(r"which is the cap \(`?max_reviews_per_ticket|[0-9]+ reviews, the (?:review )?cap", re.I)),
    ("turned_down", re.compile(r"turned (?:it )?down [0-9]+ (?:times|attempts)|turned down [0-9]+ attempts|narrowed once already and sent back", re.I)),
    ("starts", re.compile(r"started on (?:it|this issue) [0-9]+ times", re.I)),
    ("checks", re.compile(r"fix rounds and a clean restart did not make it green", re.I)),
    ("too_large", re.compile(r"too large: split the task \([0-9,]{1,12} changed lines", re.I)),
    ("no_checks", re.compile(r"no checks (?:have|ever) r[au]n on", re.I)),
    ("escalated", re.compile(r"escalated a decision on this ticket again", re.I)),
)
_CARD = r"([A-Za-z0-9._-]{1,100})#([0-9]{1,9})"
KEY_RE = re.compile(rf"unstick/{_CARD}/([0-9]{{8}}T[0-9]{{2}})")
_LINE = re.compile(rf"\A<!-- agent-unstick card={_CARD} class=({'|'.join(CLASSES)}) move=({'|'.join(MOVES)}) reset=(yes|no) where=(issue|pr) "
                   r"pr=([0-9]{1,9}) request=([0-9a-f]{32}|-) run=([0-9]{1,15}) -->\n```json\n(\{.*?\})\n```", re.S)
# What a re-filed item says of where it came from, so its own drop is known.
REFILED_RE = re.compile(r"Re-filed by VECTOR from ([A-Za-z0-9._-]{1,100})#([0-9]{1,9})")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_EDIT_SLACK_SECONDS = 2
WHY_CHARS, DONE_CHARS, TITLE_CHARS = 300, 400, 120


def classify(text) -> str:
    """The class of a stop from the tick's own words on the ticket, or ''
    when it is none the lead takes (a person's own stuck label, a hidden
    text, a run that is too large: those have their own ways)."""
    for name, pattern in _CLASS_RULES:
        if pattern.search(str(text or "")):
            return name
    return ""


def window(now: datetime, hours: int) -> str:
    """The reading window `now` falls in, `YYYYMMDDTHH` (as keeper.window)."""
    now = now.astimezone(timezone.utc)
    hours = max(1, min(int(hours), 24))
    return now.replace(minute=0, second=0, microsecond=0, hour=(now.hour // hours) * hours).strftime("%Y%m%dT%H")


def key(repo: str, issue: int, when: str) -> str:
    found = f"unstick/{repo}#{int(issue)}/{when}"
    if not KEY_RE.fullmatch(found):
        raise ValueError("bad unstick key")
    return found


def refile_key(repo: str, issue: int, follow: int = 0) -> str:
    """The tracker item's key a drop files again, or the `follow`th follow-up
    the lead names with another move (`True` is the first): one drop per
    ticket, and a follow-up per move that names one (a blocked ticket may be
    narrowed twice, each time with the rest filed on its own)."""
    follow = int(follow)
    return f"unstick/{repo}/{int(issue)}" + ("" if follow < 1 else "/follow" if follow == 1 else f"/follow{follow}")


def clean(text, most: int) -> str:
    """One line of plain text: no markup characters, at most `most`."""
    text = re.sub(r"[`<>@]", "", _CONTROL.sub(" ", str(text or "")))
    return " ".join(text.split())[:most]


# A blocked ticket's restarts before only `drop` is left: the first, and one more through `narrow`.
BLOCKED_RESTARTS = 2


def allowed(restarts: int, writer_free: bool, klass: str = "") -> tuple:
    """The moves the lead may make on a card, `restarts` the restart moves
    that count for it (`counts_as_restart`; `True` is one): after it started
    the ticket again once, only `drop`, except a blocked ticket, which may be
    narrowed once more (the doable part, the rest its own ticket) and then
    only dropped; `writer` only when the other writer can take it,
    and never for a blocked ticket (what it asked is the question, not who
    writes); after VECTOR declined what it asked, only a re-scope (`narrow`)
    or a `drop`, never the same ticket again as it was."""
    if klass == "needs_file":
        # A ticket held for a gated engine path or an existing test file: open that one file, or re-scope
        # it so it does not need it (decided 2026-12-02); never another writer, never a drop by itself.
        return ("open", "narrow")
    if restarts:
        # 3 Dec 2026 (the related change): 46 tickets blocked with "cannot be done honestly as asked", and a second
        # block left only a drop. One more restart, through `narrow` only; never a loop.
        return ("narrow", "drop") if klass == "blocked" and int(restarts) < BLOCKED_RESTARTS else ("drop",)
    if klass in ("declined", "too_large"):
        return ("narrow", "drop")
    return tuple(m for m in MOVES if m not in ("open", *LADDER_MOVES) and (m != "writer" or (writer_free and klass not in ("blocked", "aged", "free_wait"))))


TASK_FIELDS = ("task_card", "task_hash", "task_at")


def task_cutoff(fields: dict, card: str, at: datetime) -> datetime | None:
    """A snapshot belongs to one card and is at most a day old when used."""
    from . import markers
    if fields.get("task_card") != card or not re.fullmatch(r"[0-9a-f]{32}", str(fields.get("task_hash") or "")):
        return None
    text = fields.get("task_at")
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", text):
        return None
    try:
        cutoff = markers.parse_time(text)
    except ValueError:
        return None
    return cutoff if cutoff <= at <= cutoff + timedelta(days=1) else None


def parse_body(move: str, body, done_shape) -> tuple:
    """The lead's request body, strictly: one JSON object {why, done_when,
    title}. (fields, '') or (None, why it is refused). `done_shape` is
    groom.done_shape (a "Done when" anyone can check)."""
    try:
        data = json.loads(body) if isinstance(body, str) else None
    except ValueError:
        data = None
    keys = {"why", "done_when", "title"} | (set(TASK_FIELDS) if move == "narrow" else set())
    if not isinstance(data, dict) or set(data) != keys or not all(isinstance(data[k], str) for k in data):
        return None, "not the one object {why, done_when, title}"
    why, done, title = (" ".join(data[k].split()) for k in ("why", "done_when", "title"))
    if not 20 <= len(why) <= WHY_CHARS:
        return None, f"the why is not 20 to {WHY_CHARS} characters"
    if move in ("narrow", "drop") or done or title:
        problem = done_shape(done)
        if problem:
            return None, f"its \"Done when\" is refused: {problem}"
    if move == "drop" and not 8 <= len(title) <= TITLE_CHARS:
        return None, f"a drop names the narrower ticket's title, 8 to {TITLE_CHARS} characters"
    if move in ("rule", "writer", "open") and done and not title:
        return None, "a \"Done when\" with a rule or a writer is a follow-up's, and it names its title"
    if title and not 8 <= len(title) <= TITLE_CHARS:
        return None, f"a follow-up's title is 8 to {TITLE_CHARS} characters"
    return {"why": clean(why, WHY_CHARS), "done_when": clean(done, DONE_CHARS), "title": clean(title, TITLE_CHARS),
            **({k: data[k] for k in TASK_FIELDS} if move == "narrow" else {})}, ""


_GHOST = re.compile(r"[a-z][a-z0-9_]{0,47}")


def comment(card: tuple, klass: str, move: str, reset: bool, where: str, pr: int, request_id: str, run: int, fields: dict,
            refile: str | None) -> str:
    """One line of the Unstick ledger. `--` and back-ticks are escaped in
    the JSON so nothing in it can end the comment or the fence."""
    repo, issue = card
    if (not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo) or klass not in CLASSES or move not in MOVES or where not in ("issue", "pr")
            or (request_id and not re.fullmatch(r"[0-9a-f]{32}", request_id)) or (reset and move not in RESTARTS)):
        raise ValueError("bad Unstick ledger line")
    extra = {"writer": fields["writer"]} if fields.get("writer") in ("claude", "gpt", "lab") else {}
    extra.update({k: fields[k] for k in TASK_FIELDS if k in fields})
    if "reconcile" in fields:
        from .scopereconcile import Receipt
        extra["reconcile"] = Receipt.parse(fields["reconcile"]).document()
    # The ladder's hand-off to another family names the ghost that takes it and the one it leaves (docs/ghosts.md, "A hand-off").
    extra.update({k: fields[k] for k in ("ghost", "from") if isinstance(fields.get(k), str) and _GHOST.fullmatch(fields[k])})
    data = json.dumps({"why": fields.get("why") or "", "done_when": fields.get("done_when") or "", "title": fields.get("title") or "",
                       "refile": refile, **extra}, ensure_ascii=True, sort_keys=True).replace("--", "-\\u002d").replace("`", "\\u0060")
    return (f"<!-- agent-unstick card={repo}#{int(issue)} class={klass} move={move} reset={'yes' if reset else 'no'} where={where} pr={int(pr)} "
            f"request={request_id or '-'} run={int(run)} -->\n```json\n{data}\n```")


def lines(comments: list, author: str) -> list:
    """Every well-formed line `author` wrote and never edited, oldest first:
    {repo, issue, card, class, move, reset, where, pr, request, run, at, why,
    done_when, title, refile}. Whether its run checks out is the caller's."""
    from . import markers
    out = []
    for entry in comments or []:
        if (entry.get("user") or {}).get("login") != author:
            continue
        created, updated = entry.get("created_at"), entry.get("updated_at")
        try:
            if updated and updated != created and (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS:
                continue
            at = markers.parse_time(created)
            match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
            data = json.loads(match.group(10)) if match else None
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in ("why", "done_when", "title")):
            continue
        refile = data.get("refile") if isinstance(data.get("refile"), str) else None
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "card": f"{match.group(1)}#{match.group(2)}", "class": match.group(3),
                    "move": match.group(4), "reset": match.group(5) == "yes", "where": match.group(6), "pr": int(match.group(7)),
                    "request": "" if match.group(8) == "-" else match.group(8), "run": int(match.group(9)), "at": at,
                    "why": clean(data["why"], WHY_CHARS), "done_when": clean(data["done_when"], DONE_CHARS), "title": clean(data["title"], TITLE_CHARS),
                    "refile": refile, **{k: data.get(k) for k in TASK_FIELDS},
                    **({"reconcile": data["reconcile"]} if "reconcile" in data else {}),
                    "writer": data["writer"] if data.get("writer") in ("claude", "gpt", "lab") else "",
                    # The ladder's hand-off to another family (agentlib/ladder.py): the ghost that takes it, and the one it leaves.
                    "ghost": data["ghost"] if isinstance(data.get("ghost"), str) and _GHOST.fullmatch(data["ghost"]) else "",
                    "from_ghost": data["from"] if isinstance(data.get("from"), str) and _GHOST.fullmatch(data["from"]) else ""})
    out.sort(key=lambda line: line["at"])
    return out


def words(move: str, fields: dict, writer: str = "", refiled: str = "", gave_up: bool = False, follow: str = "", path: str = "") -> str:
    """What the ticket says of the lead's move (the card shows the same)."""
    why = fields.get("why") or ""
    also = f" The rest is filed as its own ticket, \"{follow}\"." if follow else ""
    if move == "open":
        return (f"VECTOR opened {path or 'the file it needs'} for this ticket: {why} It starts with that file open; the change still needs two "
                f"reviews of different families, and a person merges a gated engine path.{also}")
    if move == "rule":
        return f"VECTOR ruled: {why} It starts again with that ruling.{also}"
    if move == "narrow" and fields.get("reconcile"):
        return f"VECTOR narrowed acceptance for review of the existing head: {why} Done when: {fields.get('done_when')}.{also}"
    if move == "narrow":
        return f"VECTOR narrowed this: {why} Done when: {fields.get('done_when')} It starts again on that.{also}"
    if move == "writer":
        return f"VECTOR handed this to {writer or 'the other writer'}: {why} It starts again.{also}"
    if gave_up:
        return f"VECTOR gave up on this: {why} It was filed again once already, so it is not filed again; it is listed in the founders' brief."
    if refiled:
        return f"VECTOR dropped this: {why} It is filed again, narrower, as \"{fields.get('title')}\"."
    return f"VECTOR dropped this: {why}"
