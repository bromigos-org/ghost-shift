"""The work of the ticket this one continues (docs/how-it-works.md, "Work
from the ticket before").

A stopped ticket is given up and asked again in two ways: as a new, narrower
tracker item (the drop's `refile`), or as the same item with a new GitHub
issue. Its kept commits are found by the issue's number, so both ways lost
them: of 81 tickets stopped for their size from 8 to 21 December 2026, 62 had
commits kept that no later ticket was told of. A ticket cut into parts after
its run is a third way: each part continues it.

So the ledger line that ties an issue to its item also names the ticket it
continues (trackers.py `follows_line`), written by the tick from its own
records (`ticket_before`), never from an item's words. The start reads that
ticket's newest hand-on note, and the agent's job puts that work on today's
default branch as one commit. They are a help, never a must: gone, moved, in
conflict, or holding a file this ticket does not open, and the writer starts
fresh; the log says which.

Standard library only."""

from __future__ import annotations

import json
import os
import re

from . import forgework, handoffnote

__all__ = ["FILE", "REF", "ticket_before", "chain", "note", "carry", "write", "read", "WORDS", "BACK", "whose"]

FILE = "work-before.json"          # beside the clone, from the prepare job to the agent's
REF = "refs/workspace/before"      # the old commits in the writer's checkout, there to read whatever became of that
MAX_CHAIN = 5                      # a ticket that continues one that continues one
_SHA = re.compile(r"[0-9a-f]{40}")
PULL_REF = re.compile(r"refs/pull/[1-9][0-9]{0,8}/head")      # where a closed pull request's commits stay on GitHub
_REFILED = re.compile(r"unstick/([A-Za-z0-9._-]{1,100})/([1-9][0-9]{0,8})")

WORDS = ("\nThis ticket continues {repo}#{issue}, which was given up with commits kept. The run's first step puts them on today's "
         "default branch as one commit; `git log origin/{default}..HEAD` shows it when that worked. When it did not (they conflict, or change a "
         "file this ticket does not open), your branch starts fresh and they are at `" + REF + "`: read that change (`git diff "
         "origin/{default}..." + REF + "`) and take over by hand what still helps. No such ref: they are gone, and you start fresh. Whatever you carry on, "
         "this ticket is what is asked: take out what goes beyond it, and check that the default branch has not done it since. When this ticket "
         "is one part of that one, the commit has the other parts' work too, and they carry on from it by themselves: take over only the "
         "files and lines that are yours (`git checkout " + REF + " -- <file>` for a whole file), and leave out, or take out first, what this "
         "ticket's text gives to the other parts. With theirs in it your change is as large as the one that was cut, and comes back.\n")


# The same for a ticket's own approved change that the lab merge queue shipped and that came back (work.py `came_back`).
BACK = ("\nThis ticket's change was finished and approved. It went out as pull request #{pull}, which was closed without merging, for the reason "
        "below. Finish that change; don't write it again. The run's first step puts it on today's default branch as one commit, and "
        "`git log origin/{default}..HEAD` shows it when that worked. When it didn't, it conflicts with what the default branch gained since, and is at "
        "`" + REF + "`: run `git merge --squash " + REF + "`, resolve only the conflicts, so that both sides keep what they are for, and commit. "
        "Then fix what the reason names, and nothing else. When nothing in the change is wrong (a test that fails only at times, or one that ran "
        "out of time), hand it over as it is. The whole change is checked and reviewed again.\n")


def ticket_before(lines: list, item: str, repo: str, key: str, number: int = 0, parent: tuple | None = None) -> tuple | None:
    """(repo, issue) of the ticket this item's new issue continues, or None:
    the item's own last issue (`lines`: the source's ledger, checked, oldest
    first), else the ticket this one is a part of (`parent`: the size check cut
    it), else the ticket a drop filed the item again from (`key`: the
    item's creation key, once the Unstick ledger says a drop filed it). Another repository's
    commits are no help here, so only the same one. A follow-up's key
    (`unstick/<repo>/<n>/follow`) names other work and does not count."""
    own = [line for line in lines if line["item"] == item and line["repo"] == repo and line["issue"] != int(number or 0)]
    if own:
        return repo, own[-1]["issue"]
    if parent and parent[0] == repo and parent[1] != int(number or 0):
        return repo, int(parent[1])
    found = _REFILED.fullmatch(key or "")
    return (repo, int(found[2])) if found and found[1] == repo and int(found[2]) != int(number or 0) else None


def chain(follows, repo: str, issue: int) -> list:
    """The tickets this one continues, the nearest first. `follows(repo,
    issue)`: the ticket that one's trusted ledger line names, or None."""
    out, at = [], (repo, int(issue))
    while len(out) < MAX_CHAIN:
        at = follows(*at)
        if not at or at in out or at == (repo, int(issue)) or at[0] != repo:
            break
        out.append(at)
    return out


def note(entries: list, tickets: list) -> tuple | None:
    """(the ticket, its note): the newest note of the nearest of `tickets`
    that says where its commits are. `entries` are this month's and last
    month's, which is as far back as a start looks. A later note with no
    commits hides none: a ticket is often given up after an attempt that
    ended empty, and commits replaced since are not taken anyway (work.py
    `restore_before` wants the branch at exactly the noted commit)."""
    for repo, issue in tickets:
        mine = [e["note"] for e in entries if e["repo"] == repo and e["issue"] == issue and carry(e["note"])]
        if mine:
            return (repo, issue), mine[-1]
    return None


def carry(found: dict) -> dict | None:
    """Where a note's commits are: {head, forge | ref, starts}."""
    head = str(found.get("head") or "")
    if not _SHA.fullmatch(head):
        return None
    if found.get("forge"):
        starts = [s for s in (found.get("starts") or [found.get("start")]) if _SHA.fullmatch(str(s or ""))]
        return {"head": head, "forge": found["forge"], "starts": starts} if starts else None
    return {"head": head, "ref": found["ref"], "starts": []} if found.get("ref") else None


def write(area: str, ticket: tuple, found: dict) -> None:
    with open(os.path.join(area, FILE), "w", encoding="utf-8") as handle:
        json.dump({"repo": ticket[0], "issue": ticket[1], **found}, handle)


def read(area: str) -> dict | None:
    """What `write` left, held to its shape; None when there is nothing."""
    try:
        with open(os.path.join(area, FILE), encoding="utf-8") as handle:
            found = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(found, dict) or not _SHA.fullmatch(str(found.get("head") or "")):
        return None
    if not (forgework.BRANCH_RE.fullmatch(str(found.get("forge") or "")) or handoffnote.REF_RE.match(str(found.get("ref") or ""))
            or found.get("back") and PULL_REF.fullmatch(str(found.get("ref") or ""))):
        return None
    return found


def whose(found: dict) -> str:
    """Whose work `read` gave, in words for the log."""
    if found.get("back"):
        return f"this ticket's approved change, which came back from pull request #{int(found['back'])}"
    return f"the work of {found['repo']}#{found['issue']}, which this ticket continues"
