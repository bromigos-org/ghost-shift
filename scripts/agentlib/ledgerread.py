"""The engine's ledgers read from the session store (Runs, Reviews and
Accounts), with only the mirror's tail from GitHub (docs/sessions.md, "The
ledgers in the store"; the related change, slices 1b and 2).

The tick's step before Plan (scripts/ledgers_fetch.py) leaves, for each
ledger, the store's lines of this month and last month (the Accounts
ledger's last days only) and its last complete copy of the mirror (the
newest comparison with no line failed: when, and the newest comment id the
mirror had, the watermark), in one file. Plan then reads each ledger as:

  * the store's lines up to the watermark, as the mirror's comments
    (agentlib/ledgerstore.py `as_comments`: every reader reads the same
    fields from either), and
  * the mirror's tail after the watermark from GitHub: each of the months'
    issues read `since` the watermark line was written (a few minutes
    before, for clocks), only the comments after the watermark kept,

merged, one line per comment id. That covers the lag of the copy (the
session store's run follows the tick, so the newest lines are not there yet).

A line the store refuses by its own check (its screen, or its limit) is never
in the store, and a copy is complete without it once the store has noted it
(agentlib/ledgerstore.py REFUSED_LEDGER); the fetch step hands each part's
noted lines with its copy (`complete.refused`: each one's comment id, issue,
month and time). `resolve_refused` reads each such line alone from GitHub,
by its id, into the part's lines (once a process), and `read` takes the copy
only when every noted line of its months and window was read so: one it
could not read (`refused_line`), or a list the fetch step could not read
(`refused_unknown`), is the whole ledger from GitHub, never a copy read as
if it held that line (the related change).

It reads the whole ledger from GitHub instead, with a warning naming its
reason (FALLBACKS), when the store could not be read, when the file is out
of shape or not of these months, when the store has no complete copy yet,
or when that copy is older than four ticks. Every line is held to the
planner's checks either way (the run check, the author): the store is never
trusted more than the mirror's comments.

Pure: the GitHub read is the caller's (`read_tail`). Standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
from datetime import datetime, timedelta, timezone

from . import ledgerstore, markers

__all__ = ["CURRENT_TICKS", "TAIL_SKEW", "PAGE", "FALLBACKS", "REREAD_SKEW", "read", "full_calls", "remember", "forget", "issue_comments"]

# How many ticks old the last complete copy may be. 4 (40 minutes at 10-minute ticks) since
# 3 Dec 2026, 2 before: the session step cannot copy while the workflow token is out of
# allowance, and every copy went stale with it. Lines added or edited since the copy are
# read from GitHub (the tail) either way; what an older copy cannot show is a comment
# deleted since, and nothing in the engine deletes a ledger comment or undoes anything by
# deleting one (an undo is a line of its own: a refund, a cancel), the coordinator's check.
CURRENT_TICKS = 4
# How long before the watermark line was written the tail is read from (GitHub's
# `since` is an update time; a comment written in the same moment is still read).
TAIL_SKEW = timedelta(minutes=10)
# GitHub's comments per page (agentlib/github.py `paginate`).
PAGE = 100
# The most refused lines one part reads from GitHub by id (one call each);
# any more and the reader reads that ledger whole (`refused_line`).
MAX_REFUSED_READS = 20
# Why Plan read the whole ledger from GitHub, one code each: in its warning,
# and on the Plan cost line (`runs_why`), so the line says which one fired.
FALLBACKS = {
    "not_fetched": "the store's lines were not fetched",
    "bad_file": "the store's file is not one this planner reads",
    "other_months": "the store's file is not of this month and the last",
    "no_copy": "the store has no complete copy of the mirror yet",
    "bad_copy": "the store's last complete copy is out of shape",
    "stale_copy": "the store's last complete copy is more than four ticks old",
    "no_watermark": "the store's lines do not include its own watermark",
    "refused_line": "a line the store refuses was not read from GitHub",
    "refused_unknown": "the store's list of the lines it refuses was not fetched",
}
# A ledger issue a process read once is read again only from this long before
# its last read (GitHub's `since` is an update time; its clock and the
# runner's differ by seconds).
REREAD_SKEW = timedelta(minutes=10)
# The ledger issues this process read from GitHub (`remember`): None, every
# read is GitHub's whole read, as before. {(org, repo, number): {"from": the
# `since` of its first read or None for the whole issue, "at": when the last
# read was sent, "comments": {id: comment}}}.
_MEMO: dict | None = None
# A read-only step's list of the ledger issues (`remember(list_once=True)`):
# None, every ledger read lists them, as before. {"issues": the list, "at":
# when it was listed, "titles": the titles asked for}. A read from it is the
# read it would have been at that moment for an issue the list says nothing
# was written on since (its `updated_at`), so it is listed again once it is
# LIST_FRESH old.
_LISTED: dict | None = None
LIST_FRESH = timedelta(minutes=2)


def full_calls(counts: dict) -> int:
    """The calls a read of the whole ledger from GitHub costs: each issue's
    comments, a page of PAGE at a time (one for an empty issue)."""
    return sum(max(1, math.ceil(n / PAGE)) for n in counts.values())


def _github(code: str, detail: str = "", warn: bool = True) -> tuple:
    return None, {"source": "github", "why_code": code, "why": FALLBACKS[code] + (f" ({detail})" if detail else ""), "warn": warn}


def read(document, issues: list, read_tail, now: datetime, tick_minutes: int, ledger: str = "runs", since: datetime | None = None, months: int = 2) -> tuple:
    """(comments or None, what happened). `document`: the fetch step's part
    for this ledger (None when there was none); `issues`: the months'
    issues of the ledger ({number, title}) the planner found; `since`: only
    lines written since then (the Accounts ledger's window: the store's
    lines and the tail alike); `read_tail(number, since)`: one issue's
    comments from GitHub written or edited since then. None: read the whole
    ledger from GitHub, for the reason said (`why_code`, one of FALLBACKS,
    and `why` in words; `warn` when it is worth a warning). Otherwise the merged comments, and {source: "store", lines
    (from the store), tail (from GitHub), tail_calls, saved (the calls a
    whole read would have cost, less the tail's)}."""
    if document is None:
        return _github("not_fetched", warn=False)
    if not isinstance(document, dict) or document.get("schema") != 1 or document.get("ledger") != ledger or not isinstance(document.get("lines"), list):
        return _github("bad_file")
    months = ledgerstore.months_back(now, months)
    if sorted(document.get("months") or []) != sorted(months):
        return _github("other_months")
    complete = document.get("complete")
    if not isinstance(complete, dict):
        return _github("no_copy")
    watermark, at = complete.get("watermark"), complete.get("at")
    if not isinstance(watermark, int) or isinstance(watermark, bool) or watermark < 0 or not isinstance(at, str):
        return _github("bad_copy")
    try:
        copied = markers.parse_time(at)
    except ValueError:
        return _github("bad_copy")
    age = now - copied
    if age > timedelta(minutes=CURRENT_TICKS * max(1, int(tick_minutes))):
        return _github("stale_copy", f"{int(age.total_seconds() // 60)} minutes old, more than {CURRENT_TICKS} ticks")
    lines = [line for line in document["lines"] if isinstance(line, dict) and line.get("month") in months]
    held = [line for line in lines if isinstance(line.get("comment_id"), int) and line["comment_id"] <= watermark]
    # Each line the store refuses, of these months (and window), read from GitHub by `resolve_refused`, or none of the copy.
    if not isinstance(complete.get("refused", []), list):
        return _github("refused_unknown")
    have = {line["comment_id"] for line in held}
    refused = _refused(complete, months, watermark, since)
    unread = [entry["id"] for entry in refused if entry["id"] not in have and entry.get("read") != "absent"]
    if unread:
        return _github("refused_line", f"comment {', '.join(str(n) for n in unread[:5])}" + (f" and {len(unread) - 5} more" if len(unread) > 5 else ""))
    stored = ledgerstore.as_comments(held)
    mark = next((c for c in stored if c["id"] == watermark), None)
    if watermark and mark is None and since is None:
        return _github("no_watermark")
    # A window's watermark line may be older than the window (no line since):
    # the tail is then read from the copy, which held every line up to it.
    after = markers.parse_time(mark["created_at"]) - TAIL_SKEW if mark else copied - TAIL_SKEW
    if since is not None:
        stored = [c for c in stored if c["created_at"] >= markers.iso(since)]
        after = max(after, since)
    tail_since = markers.iso(after)
    tail, calls, per_issue = [], 0, {}
    for issue in issues:
        number = issue.get("number")
        if not isinstance(number, int):
            continue
        # An issue GitHub says nothing was written on since then (its list's `updated_at`) costs no call.
        if str(issue.get("updated_at") or "9999") < tail_since:
            continue
        found = read_tail(number, tail_since)
        calls += max(1, math.ceil(len(found) / PAGE))
        tail += [c for c in found if isinstance(c.get("id"), int) and c["id"] > watermark
                 and (since is None or str(c.get("created_at") or "") >= markers.iso(since))]
    for comment in stored:
        number = ledgerstore.issue_number(comment)
        per_issue[number] = per_issue.get(number, 0) + 1
    for issue in issues:
        per_issue.setdefault(issue.get("number"), 0)
    merged = {c["id"]: c for c in stored}
    merged.update({c["id"]: c for c in tail})
    out = sorted(merged.values(), key=lambda c: (str(c.get("created_at") or ""), c["id"]))
    return out, {"source": "store", "lines": len(stored), "tail": len([c for c in tail]), "tail_calls": calls,
                 "saved": max(0, full_calls({k: v for k, v in per_issue.items() if k is not None}) - calls), "copied_at": at, "watermark": watermark,
                 **({"refused": len(refused)} if refused else {})}


def _refused(complete: dict, months: list, watermark: int, since: datetime | None) -> list:
    """The last complete copy's refused lines a read of these months (and
    window) needs: each an entry of `complete.refused`, its id at most the
    watermark (a newer line is in the tail anyway)."""
    out = []
    for entry in complete.get("refused") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), int) or isinstance(entry.get("id"), bool) or not 0 < entry["id"] <= watermark:
            continue
        if entry.get("month") not in months or (since is not None and str(entry.get("at") or "") < markers.iso(since)):
            continue
        out.append(entry)
    return out


def resolve_refused(part, read_one) -> int:
    """Read each line the store refuses (the part's `complete.refused`)
    alone from GitHub, by its comment id (`read_one(id)`: the comment, or
    None when there is none), into the part's lines, as the mirror has it:
    its text, author and time are GitHub's, its month the list's, and every
    reader holds it to the same checks as any line. Each entry is read once
    a process (it is marked `read`: `github`; `absent` for a comment deleted
    since; `failed` for GitHub's error or an answer not that comment's); one
    not read so (failed, or past MAX_REFUSED_READS) is not among the lines,
    and `read` then reads that ledger whole from GitHub. The calls made."""
    complete = part.get("complete") if isinstance(part, dict) else None
    if not isinstance(complete, dict) or not isinstance(complete.get("refused"), list) or not isinstance(part.get("lines"), list):
        return 0
    calls, watermark = 0, complete.get("watermark")
    for entry in complete["refused"]:
        if not isinstance(entry, dict) or entry.get("read") or not isinstance(entry.get("id"), int) or isinstance(entry.get("id"), bool) or entry["id"] <= 0:
            continue
        # Not of the part's months, or newer than its copy (the mirror's tail has it): no reader needs it from here.
        if entry.get("month") not in (part.get("months") or []) or (isinstance(watermark, int) and entry["id"] > watermark):
            continue
        if calls >= MAX_REFUSED_READS:
            break
        calls += 1
        try:
            comment = read_one(entry["id"])
        except Exception:  # noqa: BLE001 - GitHub's error: the line stays unread, and the reader reads the ledger whole
            entry["read"] = "failed"
            continue
        if comment is None:
            entry["read"] = "absent"
            continue
        at = str(comment.get("created_at") or "") if isinstance(comment, dict) else ""
        issue = ledgerstore.issue_number(comment) if isinstance(comment, dict) else None
        if (not isinstance(comment, dict) or comment.get("id") != entry["id"] or not isinstance(comment.get("body"), str)
                or (entry.get("issue") is not None and issue != entry.get("issue")) or not ledgerstore.is_stamp(at)):
            entry["read"] = "failed"
            continue
        part["lines"].append({"key": f"gh-{entry['id']}", "comment_id": entry["id"], "body": comment["body"],
                              "author": str((comment.get("user") or {}).get("login") or ""), "at": at, "mirror_issue": issue, "month": entry["month"],
                              "from": "github"})
        entry["read"] = "github"
    return calls


def one_comment(gh, cfg, comment_id: int) -> dict | None:
    """One comment of the control repository's issues by its id, or None
    when there is none (deleted since): one call."""
    from .github import GitHubError

    try:
        return gh.get(f"repos/{cfg.org}/{cfg.control_repo}/issues/comments/{int(comment_id)}")
    except GitHubError as error:
        if error.status == 404:
            return None
        raise


def _resolved(gh, cfg, part):
    """The part, its refused lines read from GitHub by id (`resolve_refused`; once a process: the part keeps them)."""
    if isinstance(part, dict):
        resolve_refused(part, lambda comment_id: one_comment(gh, cfg, comment_id))
    return part


def load_file(path: str, most: int = 96 * 1024 * 1024, run: int = 0, job: str = "") -> dict | None:
    """The ledgers file (scripts/ledgers_fetch.py): {ledger: its part}, or
    None (no file, or not its shape: the readers read GitHub). With `run`
    and `job`, only a file that names that run and that job (the reading
    job's own run's `ledgers` job): another's is None."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read(most + 1)
        if len(text) > most:
            return None
        data = json.loads(text)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 2 or not isinstance(data.get("ledgers"), dict):
        return None
    if (run and data.get("run") != run) or (job and data.get("job") != job):
        return None
    return {name: part for name, part in data["ledgers"].items() if isinstance(name, str) and isinstance(part, dict)}


def comments(gh, cfg, title: str, now: datetime, ledgers: dict | None, months: int = 2, since: datetime | None = None, warn=print) -> tuple:
    """A ledger's comments for a reader outside the planner (the pace, the
    status feed): store-first by `read`, the mirror's tail from GitHub, and
    GitHub's whole read (runtime.ledger_comments) as the fallback, with a
    warning naming the reason when the store's part was there but not
    usable. (comments, what happened)."""
    from . import runtime  # here: runtime imports nothing of this module, and this module stays light

    name = ledgerstore.name_of(title)
    part = _resolved(gh, cfg, (ledgers or {}).get(name))
    found, info = None, {"source": "github", "why_code": "not_fetched", "why": FALLBACKS["not_fetched"], "warn": False}
    if part is not None:
        wanted = {runtime.ledger_title(title, month) for month in runtime.ledger_months(now, months)}
        issues = [i for i in state_issues(gh, cfg, runtime.ledger_title(title, now)) if i.get("title") in wanted]
        found, info = read(part, issues, lambda number, after: issue_comments(gh, cfg, number, since=after), now, cfg.limit("tick_minutes"),
                           ledger=name, since=since, months=months)
    if found is None:
        if info.get("warn"):
            warn(f"::warning::the {title} ledger was read from GitHub ({info['why_code']}): {info['why']}")
        if _MEMO is None:
            found = runtime.ledger_comments(gh, cfg, title, now, months=months, direct=True, **({"since": since} if since is not None else {}))
        else:
            found = _direct(gh, cfg, title, now, months, since)
        info = {**info, "lines": len(found)}
    return found, info


def _direct(gh, cfg, title: str, now: datetime, months: int, since: datetime | None) -> list:
    """runtime.ledger_comments' GitHub read (`direct`), each issue through
    `issue_comments`: the same issues, in the same order, the same comments."""
    from . import runtime

    titles = {runtime.ledger_title(title, month) for month in runtime.ledger_months(now, months)}
    out: list = []
    for issue in state_issues(gh, cfg, runtime.ledger_title(title, now)):
        if issue.get("title") in titles:
            out += issue_comments(gh, cfg, issue["number"], since=markers.iso(since) if since is not None else None, updated_at=issue.get("updated_at"))
    return out


def state_issues(gh, cfg, title: str) -> list:
    """The control repository's state issues (runtime.state_issues, asked for
    `title`). In a step that lists them once (`remember(list_once=True)`):
    listed again only for a title not asked for before and not in the list;
    and again once the list is LIST_FRESH old; otherwise the list from
    before."""
    from . import runtime

    if _LISTED is None:
        return runtime.state_issues(gh, cfg, titles=(title,))
    known = {i.get("title") for i in _LISTED["issues"]}
    started = datetime.now(timezone.utc)
    if (_LISTED["at"] is None or started - _LISTED["at"] >= LIST_FRESH
            or (title not in known and title not in _LISTED["titles"])):
        _LISTED["issues"] = [dict(i) for i in runtime.state_issues(gh, cfg, titles=(title,))]
        _LISTED["at"] = started
    _LISTED["titles"].add(title)
    return [dict(i) for i in _LISTED["issues"]]


def _fetch(gh, cfg, number: int, since: str | None) -> list:
    if since is None:
        return gh.comments(cfg.org, cfg.control_repo, number)
    return gh.comments(cfg.org, cfg.control_repo, number, since=since)


def _keyed(found) -> dict | None:
    """{id: comment}, or None when a comment has no id to key it by (then nothing is remembered)."""
    if not isinstance(found, list) or not all(isinstance(c, dict) and isinstance(c.get("id"), int) and not isinstance(c.get("id"), bool) for c in found):
        return None
    return {c["id"]: c for c in found}


def issue_comments(gh, cfg, number: int, since: str | None = None, updated_at: str | None = None) -> list:
    """One ledger issue's comments in the control repository (with `since`,
    only those written or edited since then, as GitHub's `since`).

    In a process that `remember`s (the related change), the issue is read whole once
    (or from its first `since`), and every later read asks GitHub only for
    the comments written or edited since the last read (REREAD_SKEW before
    it), merged by id: one call where the whole ledger cost a page per
    hundred lines, and none when the issue list says nothing was written on
    the issue since (`updated_at`, from the list this read was found in).
    The comments are GitHub's own, held as it gave them: a line edited since
    is taken in its new text, and every reader still holds each line to its
    author and its run check. What it cannot see is a comment deleted within
    the step (minutes; the store's copy, two ticks). Outside such a process,
    GitHub's read, as before."""
    number = int(number)
    if _MEMO is None:
        return _fetch(gh, cfg, number, since)
    key = (cfg.org, cfg.control_repo, number)
    held = _MEMO.get(key)
    if held is None or (held["from"] is not None and (since is None or since < held["from"])):
        started = datetime.now(timezone.utc)
        found = _fetch(gh, cfg, number, since)
        keyed = _keyed(found)
        if keyed is None:
            _MEMO.pop(key, None)
        else:
            _MEMO[key] = {"from": since, "at": started, "comments": keyed}
        return found
    mark = markers.iso(held["at"] - REREAD_SKEW)
    if updated_at is None or str(updated_at) >= mark:
        started = datetime.now(timezone.utc)
        keyed = _keyed(_fetch(gh, cfg, number, mark))
        if keyed is None:
            _MEMO.pop(key, None)
            return issue_comments(gh, cfg, number, since)
        held["comments"].update(keyed)
        held["at"] = started
    out = [held["comments"][n] for n in sorted(held["comments"])]
    if since is not None:
        out = [c for c in out if str(c.get("updated_at") or c.get("created_at") or "") >= since]
    return [dict(c) for c in out]


def remember(path: str, run: int, job: str = "ledgers", say=print, list_once: bool = False, sha256: str | None = None) -> str:
    """For a script that reads the same ledgers many times in one process
    (work.py's steps; the related change: work runs read the whole Reviews and Runs
    ledgers again for each question, about 1,230 calls an hour on the
    workflow's own token): the ledgers store-first from its
    run's own `ledgers` job's file, as `use_file` (its code is returned),
    and every ledger issue read from GitHub read whole once in the process,
    then only what changed (`issue_comments`). `forget` ends it.

    `list_once`: a step that writes nothing to this repository (work.py
    prepare, whose job may only read issues) lists the ledger issues once
    for all its ledgers, not once a ledger (`state_issues`): about ten
    calls a run on 3 Dec 2026, against one. Never in a step that writes:
    a line it wrote would not be read back while the list says nothing was
    written on its issue."""
    from . import runtime

    global _MEMO, _LISTED
    code = use_file(path, run, job, say, sha256=sha256) if path else "not_fetched"
    _MEMO = {}
    _LISTED = {"issues": [], "at": None, "titles": set()} if list_once else None
    if runtime.STORE_LEDGERS is None:
        # Every runtime.ledger_comments of this process through `comments`:
        # with no part of the store's for a ledger, GitHub's read, remembered.
        runtime.STORE_LEDGERS = {}
    return code


def forget() -> None:
    """The end of `remember`: every read is GitHub's whole read again."""
    from . import runtime

    global _MEMO, _LISTED
    _MEMO = None
    _LISTED = None
    runtime.STORE_LEDGERS = None


def use_file(path: str, run: int, job: str = "ledgers", say=print, sha256: str | None = None) -> str:
    """For a script in a job that holds a GitHub token (the start check, the
    doctor, the retro; slice 4): take the ledgers' lines its own run's
    `ledgers` job fetched and handed it (an artifact of this run, the file
    naming this run and that job), so that every runtime.ledger_comments of
    this process reads store-first. Its code: `fetched`; `not_fetched`, quietly,
    when there is no file (no broker, or the ledgers job left none);
    `bad_file`, with a warning, when the file is not its own run's ledgers
    job's or not its shape. Never fails the run: without the file every read
    is GitHub's, as before.

    `sha256` (a job that also holds a model's artifact, where no shell step
    hashes anything: work.py publish, the related change): the file is taken only if
    its bytes have this SHA-256, the one its fetching job announced; an empty
    one takes no file at all (`bad_file`)."""
    from . import runtime  # here: runtime imports this module lazily

    runtime.STORE_LEDGERS = None
    if not path:
        return "not_fetched"
    try:
        exists = os.path.exists(path)
    except (OSError, ValueError):
        exists = False
    if not exists:
        return "not_fetched"
    if sha256 is not None:
        try:
            with open(path, "rb") as handle:
                digest = hashlib.sha256(handle.read(96 * 1024 * 1024 + 1)).hexdigest()
        except OSError:
            digest = ""
        if not sha256 or not hmac.compare_digest(digest, sha256.strip().lower()):
            say(f"::warning::the ledgers file does not have the hash its `{job}` job announced: every ledger is read from GitHub (bad_file)")
            return "bad_file"
    found = load_file(path, run=run, job=job)
    if found is None:
        say(f"::warning::the ledgers file is not this run's own `{job}` job's, or not its shape: every ledger is read from GitHub (bad_file)")
        return "bad_file"
    runtime.STORE_LEDGERS = found
    runs = use_runs(path, run, job)
    say(f"The ledgers come from the session store first ({len(found)} of them), GitHub's newest lines on top; {runs} completed run(s) kept once.")
    return "fetched"


def runs_of(path: str, run: int = 0, job: str = "") -> tuple:
    """The runs part of a ledgers file (scripts/ledgers_fetch.py): ({(repo,
    run id): record}, {(repo, run id): jobs}), held to the same run and job as
    its ledgers when they are asked; ({}, {}) without it."""
    if not path:
        return {}, {}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.loads(handle.read(96 * 1024 * 1024 + 1))
    except (OSError, ValueError, RecursionError):
        return {}, {}
    if not isinstance(data, dict) or data.get("schema") != 2 or (run and data.get("run") != run) or (job and data.get("job") != job):
        return {}, {}
    part = data.get("runs") if isinstance(data.get("runs"), dict) else {}
    repo = str(part.get("repo") or "").lower()
    records, jobs = {}, {}
    if not repo:
        return records, jobs
    for record in part.get("records") or []:
        if (isinstance(record, dict) and isinstance(record.get("id"), int) and record.get("status") == "completed"
                and isinstance(record.get("path"), str) and isinstance(record.get("created_at"), str)):
            records[(repo, record["id"])] = record
    for run_id, found in (part.get("jobs") or {}).items():
        # Each with the attempt it is of: a reader takes them only for that attempt.
        if str(run_id).isdigit() and isinstance(found, dict) and isinstance(found.get("run_attempt"), int) and isinstance(found.get("jobs"), list):
            jobs[(repo, int(run_id))] = {"run_attempt": found["run_attempt"], "jobs": [j for j in found["jobs"] if isinstance(j, dict)]}
    return records, jobs


def use_runs(path: str, run: int = 0, job: str = "") -> int:
    """Seed this process's kept runs (agentlib/github.py KEPT_RUNS,
    KEPT_JOBS) from a ledgers file: every completed run the store keeps is
    answered from there, never asked of GitHub. How many runs."""
    from . import github

    records, jobs = runs_of(path, run, job)
    github.KEPT_RUNS.update(records)
    github.KEPT_JOBS.update(jobs)
    return len(records)
