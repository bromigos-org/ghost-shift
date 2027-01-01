"""The engine's ledgers in the session store (docs/sessions.md, "The ledgers
in the store"): the `Runs` ledger (slice 1), then `Reviews` and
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
run, so it must not hold the copy back. The session store's run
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

from . import scrub
from .github import ACTIONS_BOT

__all__ = ["REGISTRY", "EDIT_SENSITIVE", "MACHINE", "BY_TITLE", "READ_WHOLE", "NOT_FETCHED", "QUIET_DAYS", "QUIET_KEEP", "LONG_QUIET", "DAYS_KEPT", "WINDOW_EDGE", "name_of", "months_of", "LEDGERS", "MAX_LINES_PER_POST", "MAX_POST_BYTES", "mirror_lines", "month_of_title", "compare", "batches", "check_record", "as_comments",
           "issue_number", "digest", "months_back", "MAX_REFUSED", "REFUSED_LEDGER", "CUT_LEDGER", "cut_line", "cuts", "CHECKED_LEDGER", "checked_line", "checked", "REFUSED_MONTHS", "refused_entry", "too_long", "refused_line",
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
    "acts": ("Acts", 2), "experiments": ("Experiments", 3), "github_spend": ("GitHub spend", 2),
    # Since the engine works with GitHub away. A declined finding is declined for good, so its ledger is read far back.
    "quick_trial": ("Quick trial", 12), "stalls": ("Stalls", 2), "security_accepted": ("Security accepted", 120),
    "planted_defects": ("Planted defects", 4), "findings": ("Findings", 2), "model_trials": ("Model trials", 2),
    # What ghosts asked to have tried. Not here: Canaries, which a person's own command writes and no run (docs/sessions.md).
    "trials": ("Trials", 2),
}
LEDGERS = {name: title for name, (title, _months) in REGISTRY.items()}
# The ledgers some reader decides on whether a person edited a line (an edited
# line counts for nothing: a grant ends, a verdict stops counting), which only
# GitHub says: they stay GitHub's record. Every other ledger is a
# machine ledger, which may become the store's alone (agentlib/ledgersource.py).
# tests/test_ledger_classes.py holds this equal to the readers' own code.
EDIT_SENSITIVE = frozenset(("reviews", "lead", "plane", "linear", "tracker", "choices", "triage", "lanes", "split", "keeper", "unstick",
                            "grants", "ghost_tickets", "messages", "experiments", "stalls", "security_accepted", "findings"))
MACHINE = frozenset(name for name in REGISTRY if name not in EDIT_SENSITIVE)
# The ledgers that may leave GitHub: every one, since each writer writes by agentlib/ledgerwrite.py. There a line of an
# edit-sensitive one ends by a revocation (`revokes`), never by an edit. The store holds the same set (sessions.py MOVABLE_LEDGERS).
MOVABLE = frozenset(REGISTRY)
# An edit up to EDIT_SLACK_SECONDS after its comment is none to a ledger's readers, but for these, which take any.
EDIT_EXACT = frozenset(("choices", "grants"))
EDIT_SLACK_SECONDS = 2
BY_TITLE = {title: name for name, title in LEDGERS.items()}
# The Accounts ledger is read for its last days only (planner ACCOUNTS_DAYS): its
# copy and its comparison cover that window, or since the last complete copy.
WINDOWED = ("accounts",)
# The ledgers the session store's run reads whole anyway, for its events: copied
# and compared whole. Every other is copied since its last complete copy.
READ_WHOLE = ("runs", "reviews", "lead", "plane", "linear", "ghost_tickets")
# The ledgers a fetch leaves out unless it names them (scripts/ledgers_fetch.py
# --only): no Plan and no run reads them, and the GitHub spend ledger gets a
# line every run (about 1,200 a day), so the tick's and the runs' fetches would
# only carry it (agentlib/ghspend.py; the shift doctor reads its last hour).
# Each with how many days back a fetch that does bring it goes.
NOT_FETCHED = {"github_spend": 1}
WINDOW_DAYS = 8
# Most of the two largest ledgers is the lines of tickets closed long ago (on December 25, 2026, 27.8 of Reviews' 34.8 MiB and 12 of
# Runs' 17). A fetch leaves out every line of a ticket that has had none in that ledger for this many days, and the part names those tickets
# (`left`). It is never age alone: a line stays while its ticket is worked on, and Plan has the store's lines of an open ticket or pull
# request that is named there, back to the month before, before it decides anything (planner.py `open_left`). Runs 31: which routes the lab's model may
# write is learned from 30 days of starts and merges (agentlib/labroute.py), and the quick lane's trial from 30 as well.
QUIET_DAYS = {"runs": 31, "reviews": 14}
# Never left out: what the ghosts asked to be filed, which the planner looks at for 30 days (planner.LEDGER_WINDOW_DAYS).
QUIET_KEEP = {"reviews": ["agent-ghost-tickets"]}
# A scheduled job's fetch (the doctor and the retros count a month's closed tickets): `ledgers_fetch.py fetch FILE --quiet LONG_QUIET`.
LONG_QUIET = 31
# The Tracker ledger's lines name no ticket: its last 31 days, not this month and the one before, which are 29 to 62. Its readers need
# to know what was filed before, so not less: on the first of every month they had the month before and nothing else.
DAYS_KEPT = {"tracker": 31}
# How much before that it asks for, which no reader is given (ledgerread.py `read`): a comment and the line its writer kept
# instead may be 40 minutes apart (ledgersource.UNANSWERED_SECONDS), and what ended the one ends the other.
WINDOW_EDGE = timedelta(hours=1)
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
# And what stands for each on the lab's forge, which has no GitHub to read it from: its text with every credential-shaped
# value cut out (`cut_line`), written by the same run at GitHub. Only a run on the forge reads it.
CUT_LEDGER = "ledger_refused_cut"
_GONE = "<!-- agent-ledger-gone -->"
# Which approvals of the Reviews ledger GitHub says nobody ever edited (its own record, `edited_comments`), asked at the last whole
# copy before the engine moves to the lab's forge, where nobody can ask it: written by the session store's run at GitHub alone,
# read by the forge's merge check (reviewguard.py). In the store only: as comments, who can edit the approval could edit the answer.
CHECKED_LEDGER, CHECKED_WRITER = "reviews_checked", "sessions-tick.yml"
_CHECKED = re.compile(r"\A<!-- agent-review-checked comment=([1-9][0-9]{0,14}) text=([0-9a-f]{64}) edited=(no|yes) run=([1-9][0-9]{0,14}) -->\Z")
# The store's own widest shape (sessions.py `_SECRETS`), which takes more of a value than agentlib/scrub.py does.
_SETTING = re.compile(r"(?i)((?:[A-Za-z0-9]{1,40}[_-]){0,6}(?:token|oauth|secret|api[_-]?key|password|passwd)(?:[_-](?:key|token|value))?[\"']?\s*[=:]\s*[\"']?)"
                      r"[^\s\"']{8,}")


def _without_values(text: str) -> str:
    """The text, each credential-shaped value cut out. (A mark under eight letters and a blank: the store takes a longer
    one, or one with a line of JSON's `\\n` after it, for a value.)"""
    return _SETTING.sub(r"\1[CUT] ", scrub.scrub(text))


def _json_without_values(row: str) -> str:
    """The same for a row that is JSON, inside each of its texts: cut as plain text it would lose the backslash of a quote."""
    def each(value):
        if isinstance(value, dict):
            return {key: each(inner) for key, inner in value.items()}
        return [each(inner) for inner in value] if isinstance(value, list) else _without_values(value) if isinstance(value, str) else value
    try:
        return json.dumps(each(json.loads(row)), separators=(",", ":"), ensure_ascii=True) if row[:1] in ("{", "[") else row
    except (ValueError, RecursionError):
        return row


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


def edited(comment: dict, ledger: str) -> bool:
    """Whether this ledger's readers take a comment for edited (each one's own `_edited`)."""
    created, updated = comment.get("created_at"), comment.get("updated_at")
    if not updated or updated == created:
        return False
    # (A review of a narrowed scope is one of those too: markers.ledger_entries.)
    if ledger in EDIT_EXACT or (ledger == "reviews" and " scope=" in str(comment.get("body") or "").split("\n", 1)[0]):
        return True
    try:
        return (datetime.strptime(updated, "%Y-%m-%dT%H:%M:%SZ") - datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")).total_seconds() > EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


def month_of_title(title: str) -> str | None:
    """`Runs 2026-12` -> `2026-12`."""
    found = _TITLE_MONTH.search(str(title or ""))
    return found.group(1) if found else None


# A direct line's id as the store gives it (sessions/sessions.py DIRECT_ID_BASE): its seq above every comment's id.
DIRECT_ID_BASE = 10 ** 15


def mirror_lines(comments: list, titles: dict | None = None) -> list:
    """The ledger lines of the mirror's comments, as the store keeps them:
    {key, comment_id, mirror_issue, month, body, author, at}, oldest first.
    Every comment github-actions[bot] wrote, as every reader takes them
    (a hidden marker first, or an Accounts line's plain `account ...`), but
    its note on a duplicate issue; a person's comment is never a line, and a
    line the store alone has (read store-first) is no comment. `month`: the month of the issue the comment is on (`titles`:
    {issue number: title}), else of when it was written."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != ACTIONS_BOT:
            continue
        body, at, cid = str(comment.get("body") or ""), str(comment.get("created_at") or ""), comment.get("id")
        if not isinstance(cid, int) or isinstance(cid, bool) or not 0 < cid < DIRECT_ID_BASE or _DUPLICATE_NOTE.match(body) or not body.strip() or not _STAMP.fullmatch(at):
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
                 refused: int = 0, edits: list | None = None) -> dict:
    """The comparison the store keeps (`ledger_check`): how many lines the
    mirror has, how many the store held before this run, how many it lacked,
    how many of those it kept now, how many it did not, and how many are in
    the store without the mirror or with other text; and the watermark, the
    newest comment id the mirror had (with none failed, the store holds
    every line up to it but those noted in REFUSED_LEDGER).

    `refused`: how many of the missing lines the store refuses by its own
    check and the run noted in REFUSED_LEDGER: those are not failed (they
    will never be kept, and every reader reads them from GitHub).
    `edits`: the months whose every comment was read with its edit time, each edited one taken back in the store."""
    return {"months": sorted(months), "mirror": mirror, "held": held, "missing": missing, "sent": sent, "failed": max(0, missing - sent - refused),
            "extra": extra, "differs": differs, "watermark": watermark, **({"edits": sorted(edits)} if edits is not None else {})}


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


def cut_line(entry: dict, comment: dict | None, ledger: str) -> dict:
    """What stands in CUT_LEDGER for the refused line `entry` notes: the comment's text without its credential-shaped
    values, or a mark for one deleted or edited since (that line has ended). The store screens it like any line."""
    gone = comment is None or edited(comment, ledger)
    body = _GONE if gone else _without_values("\n".join(_json_without_values(row) for row in str(comment.get("body") or "").split("\n")))
    return {"key": f"gh-{entry['id']}", "comment_id": entry["id"], "mirror_issue": entry.get("issue"), "month": entry["month"], "body": body,
            "author": ACTIONS_BOT if gone else str((comment.get("user") or {}).get("login") or ""), "at": entry["at"]}


def cuts(lines: list) -> dict:
    """CUT_LEDGER's lines by the refused comment's id: {id: {body, author}}, or {id: {}} for one that has ended."""
    return {line["comment_id"]: {} if line["body"] == _GONE else {"body": line["body"], "author": str(line.get("author") or "")}
            for line in lines if isinstance(line, dict) and isinstance(line.get("comment_id"), int) and isinstance(line.get("body"), str)}


def checked_line(line: dict, edited: bool, run: int) -> dict:
    """GitHub's answer for one approval, in CHECKED_LEDGER, keyed by the approval's comment. `line`: the approval's as `mirror_lines`
    has it; the answer is for that very text."""
    body = f"<!-- agent-review-checked comment={line['comment_id']} text={digest(line['body'])} edited={'yes' if edited else 'no'} run={int(run)} -->"
    if not _CHECKED.match(body):
        raise ValueError("not a checked approval's line")
    return {**line, "body": body, "author": ACTIONS_BOT}


def checked(lines: list) -> dict:
    """{a comment's id, as text: the SHA-256 of the text that was never edited}, from CHECKED_LEDGER's lines. The store says who
    wrote each, from the identity token the account broker proved: only the session store's run at GitHub, and the run it names."""
    out = {}
    for line in lines:
        found = _CHECKED.match(str(line.get("body") or "")) if isinstance(line, dict) else None
        writer = line.get("writer") if found else None
        if (found and found.group(3) == "no" and line.get("key") == f"gh-{found.group(1)}" and isinstance(writer, dict)
                and (writer.get("workflow"), writer.get("place", "github"), writer.get("run")) == (CHECKED_WRITER, "github", int(found.group(4)))
                and not writer.get("repository")):
            out[found.group(1)] = found.group(2)
    return out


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
        if str(line.get("key") or "").startswith("st-"):
            comment["key"] = line["key"]        # a line of the store's own: no comment id gives its key
        if isinstance(line.get("mirror_issue"), int):
            comment["issue_url"] = f"/issues/{line['mirror_issue']}"
        out.append(comment)
    return out


def name_of(title: str) -> str:
    """A ledger's name in the store from its mirror's title: `Plan cost` -> `plan_cost`."""
    return BY_TITLE.get(title) or re.sub(r"[^a-z0-9]+", "_", str(title).lower()).strip("_")[:40]


def months_of(name: str) -> int:
    """How many months back a ledger's readers read it (2 for one not listed)."""
    if name in (REFUSED_LEDGER, CUT_LEDGER, CHECKED_LEDGER):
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
