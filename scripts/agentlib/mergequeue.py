"""The coordinator's merge queue, as the engine sees it (docs/how-it-works.md,
"The merge queue").

The business's GitHub plan may give private repositories no merge
queue (GitHub Free gives none), so the coordinator runs one (its gate's merge_queue.py): a pull request
is queued with the label `merge-queue` and an `enqueue` record (a hidden line in
a comment) naming the head commit it was queued at; the queue tests it merged
onto the default branch with the entries ahead of it, on a
`merge-queue/<base>/pr-<N>` branch, and squash-merges it, pinned to that commit,
only when every check there is green. An entry that fails, conflicts or whose
head moves is taken out with a `dequeued` record that says why.

For a repository whose projects.yml entry says `merge_queue: true`, the
engine's merge is an enqueue (scripts/act.py), a queued pull request is merging
(the planner waits on it), and one the queue took out at its current head goes
back to its writer like a red check.

The record is JSON inside an HTML comment, with < and > escaped, so no value
can end the comment early. Standard library only.
"""

from __future__ import annotations

import json
import re

__all__ = ["LABEL", "PERSON_REASONS", "record", "records", "enqueue_comment", "queued_at", "dequeued_reason", "for_a_person"]

LABEL = "merge-queue"
_MARK = re.compile(r"<!-- merge-queue (\{.*?\}) -->")
OPS = ("enqueue", "dequeued")


# The queue's refusals that no fix run can answer, as the start of a `dequeued`
# record's reason: the coordinator's merge_queue.py writes them (`Queue.refusal`,
# its engine entries' rules; `dequeue` puts the reason in the record). Keep these
# in step with its wording. A red check or a conflict there is not one of them:
# that goes back to the writer.
PERSON_REASONS = (
    "the engine may not merge it in the control repository:",   # a workflow, a file that instructs agents, a closed or gated path, or files it could not read whole (the related change)
    "the engine queued a gated-path pull request",               # "..., which a person merges"
    "it was labelled stuck",
)


def for_a_person(reason: str) -> bool:
    """Is this dequeue reason one of the queue's refusals a person answers
    (PERSON_REASONS, by its start), not a red check or a conflict?"""
    lowered = str(reason or "").strip().lower()
    return any(lowered.startswith(prefix.lower()) for prefix in PERSON_REASONS)


def record(op: str, **fields) -> str:
    """The hidden line for one record."""
    if op not in OPS:
        raise ValueError(f"unknown merge queue record: {op}")
    text = json.dumps({"op": op, **fields}, sort_keys=True, separators=(",", ":"))
    return "<!-- merge-queue " + text.replace("<", "\\u003c").replace(">", "\\u003e") + " -->"


def records(body: str) -> list[dict]:
    """Every well-formed record in a comment's body, in order."""
    found = []
    for match in _MARK.finditer(body or ""):
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("op") in OPS and isinstance(data.get("sha"), str):
            found.append(data)
    return found


def enqueue_comment(sha: str, issue: int, number: int, title: str, message: str, work: int = 0, *,
                    task_hash: str = "", epoch: str = "0", scope_digest: str = "") -> str:
    """The engine's enqueue: the record, with the squash commit's title and
    message (the engine's own words, never the agent's commits), and a line
    for people."""
    binding = {}
    if scope_digest:
        if (not re.fullmatch(r"[0-9a-f]{32}", task_hash) or not re.fullmatch(r"0|[0-9]{8}T[0-9]{6}Z", epoch)
                or not re.fullmatch(r"none|[0-9a-f]{64}", scope_digest)):
            raise ValueError("invalid queued approval scope")
        binding = {"task": task_hash, "epoch": epoch, "scope": scope_digest}
    line = record("enqueue", sha=sha, by="tick", issue=int(issue), work=int(work or 0), title=title, message=message, **binding)
    return (f"{line}\nAdded to the merge queue at `{sha[:12]}`, approved with low risk and green. The queue tests it on top of the default "
            f"branch and the pull requests ahead of it, and squash-merges it when every check there is green. A new push takes it out.")


def _ordered(comments: list[dict], trusted: frozenset[str]) -> list[tuple[str, dict]]:
    """Authenticated records, ordered by GitHub's comment metadata."""
    logins = {login.casefold() for login in trusted if login}
    out = []
    for comment in sorted(comments or [], key=lambda c: (c.get("created_at") or "", c.get("id") or 0)):
        author = ((comment.get("user") or {}).get("login") or "").casefold()
        if author not in logins:
            continue
        for rec in records(comment.get("body") or ""):
            out.append((author, rec))
    return out


def queued_at(comments: list[dict], sha: str, bot_login: str, allowed_actors: frozenset[str] = frozenset()) -> dict | None:
    """The bot's enqueue for `sha`, unless a trusted record superseded it.
    Configured people may operate the coordinator; other commenters cannot clear it."""
    latest = None
    for author, rec in _ordered(comments, frozenset({bot_login, *allowed_actors})):
        if rec.get("sha") != sha:
            continue
        latest = rec if rec["op"] == "enqueue" and author == bot_login.casefold() else None
    return latest


def dequeued_reason(comments: list[dict], sha: str, trusted: frozenset[str]) -> str:
    """The latest authenticated queue failure after a trusted enqueue of `sha`."""
    reason, enqueued = "", False
    for _, rec in _ordered(comments, trusted):
        if rec.get("sha") != sha:
            continue
        if rec["op"] == "enqueue":
            enqueued, reason = True, ""
        elif enqueued:
            reason = str(rec.get("reason") or "no reason given")
    return reason
