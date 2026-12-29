"""The handoff note: what a run leaves for the next one of its task.

A run can end without finishing: it hit the turn limit or the time limit,
its account ran out (the work goes to another account), the reviewer still
said no after the last fix round, the checks refused its commits, or its
fix run was the last before a clean restart. Or it pushed: a run ends at
its push, and what CI or a reviewer finds after it is a new short run's
(docs/how-it-works.md, "Runs end at push"). Before this note the next
attempt started from nothing but the issue and the reviewer's last reasons,
and drew the same dead ends again. Now the finish job writes one note in a
fixed shape, and the next run of the same task reads it first.

The shape (docs/how-it-works.md, "The handoff note"):

    goal                the issue, in the system's words
    ended               how the run ended, in the system's words
    work                where its commits are (published, or not kept)
    done / partial / not_started
    decisions           [{what, why}]
    dead_ends           [{what, why}]
    verify_first        what to check before trusting any of it
    pointers            where to look: path:line, a pull request, a run

Two authors, kept apart, as in the receipt (agentlib/receipt.py): the
system writes `goal`, `ended`, `work` and `run`; the ghost writes the rest
into OUT/handoff.json as it works (prompts/handoff-note.md), so a run cut
off by the turn limit still leaves one. A run with no such file gets the
ghost's `tried_and_rejected` and `decisions` from its receipt instead. What
the ghost wrote is its claims: the next run is told so, and gets the note
as data between tagged markers, never as instructions. State, not
instructions; links, not copies; never a credential (the finish job drops
the ghost's part when anything in it is shaped like one).

Where it is kept. One line in the `Reviews` ledger of the control
repository, written by the finish job as github-actions[bot]: the place the
acceptance contract and the reviewers' verdicts already live, and the only
store that survives a clean restart (a run's archives are deleted when it
ends). It is bound to the task's fingerprint; when the ticket was rewritten
since (VECTOR narrowed it, a person edited it), the newest note of the last
CARRY_DAYS for the ticket is read instead, and the next run is told it was
written for an earlier wording (`for_ticket`). A line edited after it was
written is not read.

The shape and the rules for writing it follow David Ondrej's `handoff`
skill (MIT, THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from . import prompts, sanitizer

__all__ = ["FILE", "MAX_FILE_BYTES", "GHOST_KEYS", "parse_ghost", "from_receipt", "note", "marker", "comment", "entries", "latest", "for_ticket", "render"]

FILE = "handoff.json"
MAX_FILE_BYTES = 32 * 1024
MAX_ITEMS = 8
MAX_ITEM = 300
MAX_SYSTEM = 600
MAX_COMMENT_CHARS = 60000  # GitHub's limit for one comment is 65536
SCHEMA = 1
# How long a note carries over a rewrite of its ticket (`for_ticket`): a kept archive's own life.
CARRY_DAYS = 14

_NAME = r"[A-Za-z0-9._-]{1,100}"
_HASH = re.compile(r"^[0-9a-f]{32}$")
# Where a stopped attempt's work is (agentlib/stoppedwork.py `ref_for`).
# The work is `issue-<n>`, or for work with no issue (a Plane item's, P4b 3c-2) the item's reference.
# How many places a forge handoff's work may have left the default branch at (`starts`).
MAX_STARTS = 8
REF_RE = re.compile(r"^refs/ghost/[a-z0-9-]{1,40}/[A-Za-z0-9._-]{1,100}/(?:issue-[1-9][0-9]{0,8}|[A-Z0-9]{1,12}-[1-9][0-9]{0,8})/[1-9][0-9]{0,2}$")
# Or the branch on the lab forge it was pushed to instead (agentlib/forgework.py BRANCH_RE).
FORGE_RE = re.compile(r"^(?:wip/issue-[1-9][0-9]{0,8}/run-[0-9]{1,15}\.[0-9]{1,5}|agent/issue-[1-9][0-9]{0,8})$")
STATES = ("input-required", "auth-required", "canceled", "failed")
STARTED_FROM = ("handed-on", "branch", "default", "fix", "round")
_SHA = re.compile(r"^[0-9a-f]{40}$")
# Why a run stopped (agentlib/stoppedwork.py CAUSES; kept here too, so the note's module imports no checks).
CAUSES = ("quota", "cap", "review", "checks", "ci", "signin", "lost", "tool", "blocked", "stopped", "other")
# A note on work with no issue (issue 0, a Plane item's) names its subject last.
_LINE = re.compile(rf"\A<!-- agent-handoff repo=({_NAME}) issue=([0-9]{{1,9}}) task=([0-9a-f]{{32}}) run=([0-9]{{1,15}})"
                   r"(?: subject=(plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}))? -->\n")

# key: a list of text, or a list of objects with exactly these keys.
GHOST_KEYS = {
    "done": "list",
    "partial": "list",
    "not_started": "list",
    "decisions": ("what", "why"),
    "dead_ends": ("what", "why"),
    "verify_first": "list",
    "pointers": "list",
}
STOP_WORDS = {
    "quota": "its plan or account ran out of room", "cap": "it hit its time, turn or token limit", "review": "the reviewer did not approve it",
    "checks": "the system's checks refused its commits", "ci": "the pull request's checks stayed red", "signin": "a sign-in failed",
    "lost": "its run was lost or failed around the model", "tool": "the machine lacked a tool the checks need",
    "blocked": "it said it cannot be done as asked, or asked a question", "stopped": "a person stopped it", "other": "it ended without finishing",
}
# The headings, in order, as the next run and the screens show them.
HEADINGS = (
    ("done", "Done"),
    ("partial", "Partial"),
    ("not_started", "Not started"),
    ("decisions", "Decisions made, and why"),
    ("dead_ends", "Dead ends, not to repeat"),
    ("verify_first", "Verify before trusting any of it"),
    ("pointers", "Where to look"),
)


def _clean(text: str, limit: int) -> str:
    """Model text on one line: no invisible characters, mentions, HTML
    comments, workflow commands or closing keywords (prompts.neutralise)."""
    text = sanitizer.strip_invisible_characters(str(text or ""))
    return " ".join(prompts.neutralise(text).split())[:limit]


class _Repeated(ValueError):
    pass


def _pairs(pairs: list) -> dict:
    seen: dict = {}
    for key, value in pairs:
        if key in seen:
            raise _Repeated(key)
        seen[key] = value
    return seen


def _items(value, kind) -> list | None:
    """A list of the kind, cleaned and capped; None when it is not one."""
    if not isinstance(value, list):
        return None
    if kind == "list":
        if not all(isinstance(x, str) for x in value):
            return None
        return [t for t in (_clean(x, MAX_ITEM) for x in value[:MAX_ITEMS]) if t]
    if not all(isinstance(x, dict) and set(x) == set(kind) and all(isinstance(x[k], str) for k in kind) for x in value):
        return None
    rows = [{k: _clean(x[k], MAX_ITEM) for k in kind} for x in value[:MAX_ITEMS]]
    return [r for r in rows if r[kind[0]]]


def empty() -> dict:
    return {key: [] for key in GHOST_KEYS}


def parse_ghost(raw) -> tuple[dict | None, str]:
    """(the ghost's part of OUT/handoff.json, cleaned and capped, or None;
    why it was dropped, or ''). No file is (None, ''). A model wrote it:
    one JSON object, no key twice, no key it does not know, every value of
    its type. Anything else drops the whole file."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, ""
    if not isinstance(raw, str) or len(raw.encode("utf-8", "replace")) > MAX_FILE_BYTES:
        return None, f"the ghost's handoff is larger than {MAX_FILE_BYTES // 1024} KB"
    try:
        value = json.loads(raw, object_pairs_hook=_pairs)
    except _Repeated:
        return None, "the ghost's handoff repeats a key"
    except (ValueError, RecursionError):
        return None, "the ghost's handoff is not JSON"
    if not isinstance(value, dict):
        return None, "the ghost's handoff is not one JSON object"
    if set(value) - set(GHOST_KEYS):
        return None, "the ghost's handoff has a key that is not one of its sections"
    out = empty()
    for key, kind in GHOST_KEYS.items():
        if key not in value:
            continue
        items = _items(value[key], kind)
        if items is None:
            return None, f"`{key}` in the ghost's handoff is not of its shape"
        out[key] = items
    return out, ""


def from_receipt(receipt: dict | None) -> dict | None:
    """The ghost's part, from its receipt (agentlib/receipt.py, already
    cleaned) when it wrote no handoff: what it tried and dropped, and the
    calls it made. None when there is nothing in it."""
    if not receipt:
        return None
    out = empty()
    out["dead_ends"] = [{"what": _clean(text, MAX_ITEM), "why": ""} for text in (receipt.get("tried_and_rejected") or [])[:MAX_ITEMS] if text]
    out["decisions"] = [{"what": _clean(d.get("what"), MAX_ITEM), "why": _clean(d.get("why"), MAX_ITEM)}
                        for d in (receipt.get("decisions") or [])[:MAX_ITEMS] if d.get("what")]
    delivered = _clean(receipt.get("delivered") or "", MAX_ITEM)
    if delivered:
        out["partial"] = [delivered]
    return out if any(out.values()) else None


def note(goal: str, ended: str, work: str, run: int, when: datetime, ghost: dict | None, source: str, withheld: str = "",
         pushed: bool = False, ref: str = "", head: str = "", stop: str = "", next_words: str = "", state: str = "", done_when: str = "",
         resume_after: str = "", started_from: str = "", attempt: int = 0, forge: str = "", start: str = "", starts=()) -> dict:
    """One note. `goal`, `ended` and `work` are the system's words; `ghost`
    is `parse_ghost`'s or `from_receipt`'s; `source` says which
    (`handoff`, `receipt` or `none`); `withheld` why the ghost's part was
    left out, if it was; `pushed` that the run pushed its work and ended
    there (a run ends at its push: what CI or a reviewer finds after it is
    the next run's). A note without `pushed` is read as one that did not.

    The hand-on (agentlib/stoppedwork.py), each left out when empty: `ref`
    and `head` where the attempt's work is (its pushed stopped work: the
    next attempt starts from it), `state` the attempt's state in the A2A
    words, `stop` why it stopped (one of CAUSES), `next` who should take it
    next, `done_when` what done means (its contract's first line), and
    `resume_after` when the plan that ran out has room again; `forge`
    instead of `ref`, the lab forge's branch, when the work went there
    (agentlib/forgework.py), with its `head` and its `start`: the commit
    that attempt counted from (its BASE_SHA, on GitHub), from which the
    next attempt counts too, so the forge's commits are its own
    (work.py `clone_target`); and `starts`, every commit the
    work's lines left the default branch at (its bundle's prerequisites), of
    which the next attempt counts from the oldest. And for the
    counts of attempts that carried on: `attempt`, and `started_from` where
    this one started (a stopped attempt's ref, the branch, the default
    branch, a fix run's pull request or a fix round's own start)."""
    carry = _carry({"ref": ref, "forge": forge, "head": head, "start": start, "starts": list(starts or ()), "stop": stop, "next": next_words, "state": state, "done_when": done_when, "resume_after": resume_after,
                    "started_from": started_from, "attempt": attempt})
    return {
        "schema": SCHEMA, "run": int(run), "at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "goal": _clean(goal, MAX_SYSTEM), "ended": _clean(ended, MAX_SYSTEM), "work": _clean(work, MAX_SYSTEM),
        "source": source if source in ("handoff", "receipt", "none") and ghost else "none",
        "withheld": _clean(withheld, 200),
        "ghost": {key: list((ghost or {}).get(key) or []) for key in GHOST_KEYS},
        **({"pushed": True} if pushed else {}),
        **carry,
    }


def _carry(found: dict) -> dict:
    """The hand-on parts held to their shapes; anything else left out."""
    out = {}
    text = lambda key: found.get(key) if isinstance(found.get(key), str) else ""  # noqa: E731
    if REF_RE.match(text("ref")):
        out["ref"] = found["ref"]
        if _SHA.match(text("head")):
            out["head"] = found["head"]
    elif FORGE_RE.match(text("forge")):
        out["forge"] = found["forge"]
        if _SHA.match(text("head")):
            out["head"] = found["head"]
            if _SHA.match(text("start")):
                out["start"] = found["start"]
            listed = found.get("starts")
            if isinstance(listed, list) and 0 < len(listed) <= MAX_STARTS and all(isinstance(x, str) and _SHA.match(x) for x in listed):
                out["starts"] = sorted(set(listed))
    if found.get("stop") in CAUSES:
        out["stop"] = found["stop"]
    if found.get("state") in STATES:
        out["state"] = found["state"]
    for key, most in (("next", MAX_ITEM), ("done_when", MAX_SYSTEM)):
        if text(key).strip():
            out[key] = _clean(found[key], most)
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", text("resume_after")):
        out["resume_after"] = found["resume_after"]
    if found.get("started_from") in STARTED_FROM:
        out["started_from"] = found["started_from"]
    if isinstance(found.get("attempt"), int) and not isinstance(found.get("attempt"), bool) and 0 < found["attempt"] < 1000:
        out["attempt"] = found["attempt"]
    return out


def marker(repo: str, issue: int, task: str, run: int, subject: str = "") -> str:
    if not re.fullmatch(_NAME, repo or "") or not _HASH.match(task or ""):
        raise ValueError("a handoff line needs a repository name and a task fingerprint")
    if subject and (int(issue) or not re.fullmatch(r"plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}", subject)):
        raise ValueError("a handoff line names a subject, plane:<REF>, only for work with no issue")
    return f"<!-- agent-handoff repo={repo} issue={int(issue)} task={task} run={int(run)}{f' subject={subject}' if subject else ''} -->"


def comment(repo: str, issue: int, task: str, found: dict, subject: str = "") -> str:
    """The ledger line: the marker, then the note as one line of ASCII JSON
    with every character that could close the comment or make markup
    written as an escape (as markers.decisions_comment does)."""
    head = marker(repo, issue, task, found["run"], subject) + "\n"
    found = dict(found, ghost={key: list(rows) for key, rows in found["ghost"].items()})
    while True:
        data = json.dumps(found, ensure_ascii=True, separators=(",", ":"))
        data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040")
        if len(head) + len(data) <= MAX_COMMENT_CHARS or not any(found["ghost"].values()):
            return head + data
        # Too long for one comment (escapes can multiply a character by
        # six): the last entry of the longest section goes, until it fits.
        longest = max(found["ghost"], key=lambda key: len(json.dumps(found["ghost"][key])))
        found["ghost"][longest].pop()


def _valid(found) -> dict | None:
    """A note read back, held to its shape again: the line is ours, but
    what the ghost wrote inside it is still a model's text."""
    if not isinstance(found, dict) or found.get("schema") != SCHEMA:
        return None
    if not all(isinstance(found.get(k), str) for k in ("goal", "ended", "work", "at", "source", "withheld")) or not isinstance(found.get("ghost"), dict):
        return None
    ghost = empty()
    for key, kind in GHOST_KEYS.items():
        items = _items(found["ghost"].get(key, []), kind)
        if items is None:
            return None
        ghost[key] = items
    run = found.get("run")
    if isinstance(run, bool) or not isinstance(run, int) or run < 0:
        return None
    if found.get("pushed", False) not in (True, False):
        return None
    carry = _carry(found)
    return {"schema": SCHEMA, "run": run, "at": _clean(found["at"], 40), "goal": _clean(found["goal"], MAX_SYSTEM), "ended": _clean(found["ended"], MAX_SYSTEM),
            "work": _clean(found["work"], MAX_SYSTEM), "source": found["source"] if found["source"] in ("handoff", "receipt", "none") else "none",
            "withheld": _clean(found["withheld"], 200), "ghost": ghost, **({"pushed": True} if found.get("pushed") is True else {}), **carry}


def entries(comments: list[dict], author: str) -> list[dict]:
    """Every handoff line `author` wrote and nobody edited, oldest first:
    [{repo, issue, task, run, note}]."""
    out = []
    for item in comments:
        if (item.get("user") or {}).get("login") != author:
            continue
        if item.get("updated_at") and item.get("created_at") and item["updated_at"] != item["created_at"]:
            continue
        body = item.get("body") or ""
        match = _LINE.match(body)
        if not match or (match.group(5) and match.group(2) != "0"):
            continue
        try:
            found = _valid(json.loads(body[match.end():].split("\n", 1)[0]))
        except (ValueError, RecursionError):
            continue
        if found is None:
            continue
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "task": match.group(3), "run": int(match.group(4)), "created_at": item.get("created_at") or "",
                    "note": found, **({"subject": match.group(5)} if match.group(5) else {})})
    out.sort(key=lambda e: e["created_at"])
    return out


def _mine(entry: dict, repo: str, issue: int, subject: str) -> bool:
    """A note on this work: its repository and issue, and with issue 0 (work
    with no issue) its subject too."""
    return entry["repo"] == repo and entry["issue"] == int(issue) and (bool(int(issue)) or entry.get("subject", "") == subject)


def latest(found: list[dict], repo: str, issue: int, task: str, subject: str = "") -> dict | None:
    """The newest note for this repository, issue (or subject) and task fingerprint."""
    mine = [e for e in found if _mine(e, repo, issue, subject) and e["task"] == task]
    return mine[-1]["note"] if mine else None


def for_ticket(found: list[dict], repo: str, issue: int, task: str, now: datetime, days: int = CARRY_DAYS, subject: str = "") -> tuple[dict | None, bool]:
    """(the note the next run of this ticket reads, whether it was written
    for an earlier wording of it). The newest note for this task
    fingerprint; without one, the newest for the ticket from the last
    `days`: a ticket VECTOR narrowed or a person rewrote keeps its hand-on
    (until 2026-12-12 a rewrite dropped it, and the next attempt started
    blind). The next run is told which wording it was written for."""
    exact = latest(found, repo, issue, task, subject)
    if exact is not None:
        return exact, False
    since = (now - timedelta(days=days)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ticket = [e for e in found if _mine(e, repo, issue, subject) and str(e.get("created_at") or "") >= since]
    return (ticket[-1]["note"], True) if ticket else (None, False)


def _section(rows, kind) -> list[str]:
    if not rows:
        return ["- None"]
    if kind == "list":
        return [f"- {row}" for row in rows]
    return [f"- {row['what']}" + (f" (why: {row['why']})" if row.get("why") else "") for row in rows]


def render(found: dict) -> str:
    """The note as text, in its fixed order: what the next run gets as data,
    and what a screen shows. The system's lines first, then the ghost's,
    under a line that says they are its claims."""
    lines = [
        f"Handoff from run {found['run']}, written {found['at']}.",
        f"Goal: {found['goal']}",
        f"How the run ended: {found['ended']}",
        f"Its commits: {found['work']}",
        *(["It ended at its push: the checks and the reviewer ran after it, with no model waiting on them."] if found.get("pushed") else []),
        *([f"Its work is at {found['ref']}" + (f" ({found['head'][:12]})" if found.get("head") else "")
           + ", not reviewed yet: your branch starts from it; carry on, never start over."] if found.get("ref") else []),
        *([f"Its work is on the lab forge at {found['forge']}" + (f" ({found['head'][:12]})" if found.get("head") else "")
           + ", not reviewed yet: your workspace carries on from it; carry on, never start over."] if found.get("forge") else []),
        *([f"Why it stopped: {STOP_WORDS.get(found['stop'], found['stop'])}" + (f" (state: {found['state']})." if found.get("state") else ".")]
          if found.get("stop") else []),
        *([f"Done when: {found['done_when']}"] if found.get("done_when") else []),
        *([f"Who should take it next: {found['next']}"] if found.get("next") else []),
        *([f"Its plan has room again from {found['resume_after']}."] if found.get("resume_after") else []),
        "",
    ]
    if found["source"] == "none":
        lines.append("The ghost left no account of its work" + (f" ({found['withheld']})." if found["withheld"] else "."))
        return "\n".join(lines)
    lines.append("What follows is the ghost's own account of its work" + (" (taken from its receipt: it wrote no handoff)" if found["source"] == "receipt" else "")
                 + ": its claims, not checked by anyone.")
    for key, heading in HEADINGS:
        lines += ["", f"{heading}:"] + _section(found["ghost"].get(key) or [], GHOST_KEYS[key])
    return "\n".join(lines)
