"""The engine's ledgers in the session store (docs/sessions.md, "The ledgers
in the store"; the related change): the `Runs` ledger (slice 1), then `Reviews` and
`Accounts` (slice 2).

Today every ledger is a month's issue in the control repository, one comment
per line, and every reader reads them through GitHub's API. The store keeps
the same lines in its own table (`ledger_line`, sessions migration 066), so
that readers can take them from there. While the issues stay as the readable
mirror, the store's copy is made by the session store's run
(scripts/session_tick.py): it already reads every line of the Runs ledger
each run, with the identity the broker takes for the store's routes, so it
sends each line the store does not hold yet, whole and once by its comment's
id (the copy, and the backfill of this month and the last, are the same
idempotent write), and then compares the two: the store's keys and digests
against the mirror's comments. Nothing else writes the lines there: the
jobs that write the comments hold GitHub tokens, and the jobs that may show
the broker an identity token hold none (docs/security.md).

The trust rule is the mirror's. A line goes to the store only if
github-actions[bot] wrote its comment, as every reader requires of a
comment; the broker stamps which run brought it (the store's
`writer_workflow`, `writer_run`); and a reader still holds each line to the
run check (the run the line names is one of our workflows on the default
branch, alive when the line was written). The store decides none of that.

A line the store refuses by its own check (its screen takes out a
credential-shaped string, or the line is over its limit) is refused on every
run, so it must not hold the copy back (the related change). The session store's run
notes each such line in the store's own `ledger_refused` ledger first
(`refused_line`: the ledger, the comment's id, issue, month and time, and
the store's word for why; never its text), and only then counts the copy
complete without it. The fetch step hands each ledger's notes to its readers
with its last complete copy (`complete.refused`), and a reader reads each
such line alone from GitHub by its id (agentlib/ledgerread.py
`resolve_refused`), never reading the store as if it held it.

Pure functions: no network, no GitHub. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from .github import ACTIONS_BOT

__all__ = ["REGISTRY", "BY_TITLE", "READ_WHOLE", "name_of", "months_of", "LEDGERS", "MAX_LINES_PER_POST", "MAX_POST_BYTES", "mirror_lines", "month_of_title", "compare", "batches", "check_record", "as_comments",
           "issue_number", "digest", "months_back", "MAX_REFUSED", "REFUSED_LEDGER", "REFUSED_MONTHS", "refused_entry", "too_long", "refused_line",
           "refused_entries", "is_stamp"]

# The ledgers the store keeps, by its name for each and the mirror's title.
# Every ledger the store keeps, by its name in the store (the title, lower
# case, `_` for a space), with the mirror's title and how many months back its
# readers read it. Slice 1 Runs, slice 2 Reviews and Accounts, slice 3 the
# rest. The titles and months are the modules' own (tests/test_ledger_store.py
# holds them equal), written out here so that this module imports none of them.
REGISTRY = {
    "runs": ("Runs", 2), "reviews": ("Reviews", 2), "accounts": ("Accounts", 2),
    "plan_cost": ("Plan cost", 2), "waits": ("Waits", 2), "schedule_events": ("Schedule events", 2),
    "lead": ("Lead", 6), "plane": ("Plane", 6), "linear": ("Linear", 6), "tracker": ("Tracker", 2),
    "choices": ("Choices", 2), "triage": ("Triage", 2), "lanes": ("Lanes", 2), "split": ("Split", 2),
    "keeper": ("Keeper", 2), "unstick": ("Unstick", 6), "grants": ("Grants", 2),
    "ghost_tickets": ("Ghost tickets", 6), "messages": ("Messages", 2), "admin_proposals": ("Admin proposals", 2),
    "acts": ("Acts", 2), "experiments": ("Experiments", 3),
}
LEDGERS = {name: title for name, (title, _months) in REGISTRY.items()}
BY_TITLE = {title: name for name, title in LEDGERS.items()}
# The Accounts ledger is read for its last days only (planner ACCOUNTS_DAYS): its
# copy and its comparison cover that window, or since the last complete copy.
WINDOWED = ("accounts",)
# The ledgers the session store's run reads whole anyway, for its events: copied
# and compared whole. Every other is copied since its last complete copy.
READ_WHOLE = ("runs", "reviews", "lead", "plane", "linear", "ghost_tickets")
WINDOW_DAYS = 8
WINDOW_SKEW = timedelta(minutes=10)
# What one post carries: the store's own limits are 500 lines and 4 MiB.
MAX_LINES_PER_POST = 400
MAX_POST_BYTES = 1024 * 1024
# The store's limit on one line's text (sessions.py MAX_LEDGER_LINE_BYTES).
MAX_LINE_BYTES = 65536
# The store's own ledger of the mirror lines it refuses (no mirror of its own:
# the session store's run writes it, the fetch step reads it), the months it is
# read for (the most any ledger is read for), and the most lines one run notes
# there for one ledger (any more count as failed: the copy is not complete).
REFUSED_LEDGER = "ledger_refused"
REFUSED_MONTHS = 6
MAX_REFUSED = 100
_WHY = re.compile(r"[a-z_]{1,30}")
_REFUSED_MARKER = re.compile(r"\A<!-- agent-ledger-refused ledger=([a-z][a-z0-9_]{0,39}) why=([a-z_]{1,30}) -->(?:\n|\Z)")
# The one comment of the bot's on a ledger issue that is no line: the note on an
# issue made twice while GitHub's list lagged (runtime.titled_issue).
_DUPLICATE_NOTE = re.compile(r"\AA duplicate of #[0-9]{1,9}, made while GitHub's issue list")
_ISSUE_URL = re.compile(r"/issues/([1-9][0-9]{0,8})\Z")
_TITLE_MONTH = re.compile(r" (20[0-9]{2}-(?:0[1-9]|1[0-2]))\Z")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def issue_number(comment: dict) -> int | None:
    """The mirror issue a comment is on, from its `issue_url`, or None."""
    found = _ISSUE_URL.search(str(comment.get("issue_url") or ""))
    return int(found.group(1)) if found else None


def month_of_title(title: str) -> str | None:
    """`Runs 2026-12` -> `2026-12`."""
    found = _TITLE_MONTH.search(str(title or ""))
    return found.group(1) if found else None


def mirror_lines(comments: list, titles: dict | None = None) -> list:
    """The ledger lines of the mirror's comments, as the store keeps them:
    {key, comment_id, mirror_issue, month, body, author, at}, oldest first.
    Every comment github-actions[bot] wrote, as every reader takes them
    (a hidden marker first, or an Accounts line's plain `account ...`), but
    its note on a duplicate issue; a person's comment is never a line. `month`: the month of the issue the comment is on (`titles`:
    {issue number: title}), else of when it was written."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != ACTIONS_BOT:
            continue
        body, at, cid = str(comment.get("body") or ""), str(comment.get("created_at") or ""), comment.get("id")
        if not isinstance(cid, int) or isinstance(cid, bool) or cid <= 0 or _DUPLICATE_NOTE.match(body) or not body.strip() or not _STAMP.fullmatch(at):
            continue
        number = issue_number(comment)
        month = month_of_title((titles or {}).get(number, "")) if number else None
        out.append({"key": f"gh-{cid}", "comment_id": cid, "mirror_issue": number, "month": month or at[:7], "body": body, "author": ACTIONS_BOT, "at": at})
    out.sort(key=lambda line: (line["at"], line["comment_id"]))
    return out


def is_stamp(at) -> bool:
    """A comment's time as GitHub writes it (`2026-12-03T08:08:06Z`)."""
    return isinstance(at, str) and bool(_STAMP.fullmatch(at))


def digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def compare(mirror: list, held: dict) -> dict:
    """The mirror's lines against the store's (`held`: {key: SHA-256 of its
    text}): `missing` (the mirror's lines the store lacks, to send), `extra`
    (keys the store holds that the mirror has not: a comment deleted since,
    or a line from a writer that is not the mirror's), `differs` (keys whose
    text is not the same: a comment edited since)."""
    keys = {line["key"]: line for line in mirror}
    return {"missing": [line for line in mirror if line["key"] not in held],
            "extra": sorted(k for k in held if k not in keys),
            "differs": sorted(k for k, line in keys.items() if k in held and held[k] != digest(line["body"]))}


def batches(lines: list, most_lines: int = MAX_LINES_PER_POST, most_bytes: int = MAX_POST_BYTES) -> list:
    """The lines in posts of at most `most_lines` and about `most_bytes`
    each (a line over the store's own limit is left out: the store would
    refuse it, and the comparison counts it as not sent)."""
    out, batch, size = [], [], 0
    for line in lines:
        weight = len(json.dumps(line, ensure_ascii=True)) + 1
        if len(line["body"].encode("utf-8")) > MAX_LINE_BYTES:
            continue
        if batch and (len(batch) >= most_lines or size + weight > most_bytes):
            out.append(batch)
            batch, size = [], 0
        batch.append(line)
        size += weight
    if batch:
        out.append(batch)
    return out


def check_record(months: list, mirror: int, held: int, missing: int, sent: int, extra: int, differs: int, watermark: int = 0,
                 refused: int = 0) -> dict:
    """The comparison the store keeps (`ledger_check`): how many lines the
    mirror has, how many the store held before this run, how many it lacked,
    how many of those it kept now, how many it did not, and how many are in
    the store without the mirror or with other text; and the watermark, the
    newest comment id the mirror had (with none failed, the store holds
    every line up to it but those noted in REFUSED_LEDGER).

    `refused`: how many of the missing lines the store refuses by its own
    check and the run noted in REFUSED_LEDGER: those are not failed (they
    will never be kept, and every reader reads them from GitHub)."""
    return {"months": sorted(months), "mirror": mirror, "held": held, "missing": missing, "sent": sent, "failed": max(0, missing - sent - refused),
            "extra": extra, "differs": differs, "watermark": watermark}


def refused_entry(line: dict, why: str) -> dict:
    """A mirror line the store refused: its comment id, issue, month and
    time (so a reader can read it alone from GitHub, and tell whether it is
    of the months and window it reads), and why (the store's word)."""
    word = str(why or "")[:30]
    return {"id": line["comment_id"], "issue": line.get("mirror_issue"), "month": line["month"], "at": line["at"],
            "why": word if _WHY.fullmatch(word) else "refused"}


def too_long(lines: list) -> list:
    """The lines `batches` leaves out: over the store's limit on one line,
    which it would refuse (`bad_body`) on every run."""
    return [line for line in lines if len(line["body"].encode("utf-8")) > MAX_LINE_BYTES]


def refused_line(entry: dict, ledger: str) -> dict:
    """The note in REFUSED_LEDGER of a line of `ledger` the store refuses,
    as a line the store keeps: keyed by the refused comment's id (each noted
    once), in its month, at its time, on its issue. Its text is a marker and
    a sentence: never the refused line's text."""
    body = (f"<!-- agent-ledger-refused ledger={ledger} why={entry['why']} -->\n"
            f"A line of this ledger the session store refuses ({entry['why']}): every reader reads comment {entry['id']} from GitHub.")
    return {"key": f"gh-{entry['id']}", "comment_id": entry["id"], "mirror_issue": entry.get("issue"), "month": entry["month"], "body": body,
            "author": ACTIONS_BOT, "at": entry["at"]}


def refused_entries(lines: list) -> dict:
    """REFUSED_LEDGER's lines as the store gives them back (whole), by the
    ledger each notes a line of: {ledger: [{id, issue, month, at, why}]}.
    A line not of this shape is left out."""
    out: dict = {}
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("body"), str):
            continue
        found = _REFUSED_MARKER.match(line["body"])
        cid, issue, at = line.get("comment_id"), line.get("mirror_issue"), line.get("at")
        if (not found or not isinstance(cid, int) or isinstance(cid, bool) or cid <= 0 or not isinstance(line.get("month"), str)
                or not is_stamp(at)):
            continue
        out.setdefault(found.group(1), []).append({"id": cid, "issue": issue if isinstance(issue, int) and not isinstance(issue, bool) else None,
                                                   "month": line["month"], "at": at, "why": found.group(2)})
    return out


def as_comments(lines: list) -> list:
    """The store's lines (POST /v1/sessions/ledger/read, whole) as the
    mirror's comments: what every reader of today's ledger lines
    (agentlib/markers.py `run_entries` and its kin) takes, so a line reads
    the same from either. A line without its fields is left out."""
    out = []
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("body"), str) or not isinstance(line.get("comment_id"), int):
            continue
        at = str(line.get("at") or "")
        if not _STAMP.fullmatch(at):
            continue
        comment = {"id": line["comment_id"], "body": line["body"], "user": {"login": str(line.get("author") or "")}, "created_at": at}
        if isinstance(line.get("mirror_issue"), int):
            comment["issue_url"] = f"/issues/{line['mirror_issue']}"
        out.append(comment)
    return out


def name_of(title: str) -> str:
    """A ledger's name in the store from its mirror's title: `Plan cost` -> `plan_cost`."""
    return BY_TITLE.get(title) or re.sub(r"[^a-z0-9]+", "_", str(title).lower()).strip("_")[:40]


def months_of(name: str) -> int:
    """How many months back a ledger's readers read it (2 for one not listed)."""
    if name == REFUSED_LEDGER:
        return REFUSED_MONTHS
    return REGISTRY.get(name, ("", 2))[1]


def months_back(now: datetime, count: int = 2) -> list:
    """This month and the ones before, as `YYYY-MM` (runtime.ledger_months)."""
    out, moment = [], now.astimezone(timezone.utc)
    year, month = moment.year, moment.month
    for _ in range(max(1, count)):
        out.append(f"{year:04d}-{month:02d}")
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return out
