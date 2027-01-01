"""Which tickets' changes hold an engine file two approvals land, from the files themselves.

A change to a closed or gated file of the control repository merges on two
approvals of model families that did not write it (agentlib/approvals.py), so
one family has to write all of it (planner `one_family`). While only a ticket
that opened such a file could change one, the ticket's lines said which these
were. Since a run may change such a file its ticket doesn't name
(controlpaths.py `ticket_opens`), its commits say it: the verify job writes
one line in the `Reviews` ledger as soon as it has read a run's changed files,
before anything is pushed, reviewed or handed on, from the first run whose
commits hold one:

    <!-- agent-engine-change repo=<control repository> issue=<n> run=<run> -->

The line only ever keeps a ticket with the family that began it. It opens,
approves and holds nothing. Commits whose files could not be listed count as
such a change: too many rather than one too few.

Pure; standard library only."""

from __future__ import annotations

import re

from . import controlpaths, preflight

__all__ = ["changed", "comment", "tickets", "refused"]

_LINE = re.compile(r"\A<!-- agent-engine-change repo=([A-Za-z0-9._-]{1,100}) issue=([1-9][0-9]{0,8}) run=([0-9]{1,18}) -->")


def changed(check: dict) -> bool:
    """Do the commits a check read (work.py `check_bundle`) hold a closed or
    gated file? Its files, when it listed them; commits it read and could not
    list count as if they did."""
    if not check.get("head") or check.get("reason") == "no new commits":
        return False
    return any(controlpaths.guarded_entry(path) for path in check["paths"]) if check.get("paths") else True


def comment(repo: str, issue: int, run: int) -> str:
    text = f"<!-- agent-engine-change repo={repo} issue={int(issue)} run={int(run)} -->"
    if not _LINE.match(text):
        raise ValueError("bad engine change line")
    return text + f"\nThe commits of this run for #{int(issue)} hold an engine file that merges on two approvals: the family that began the ticket goes on writing it."


def tickets(comments, author: str) -> set:
    """{(repo, issue)} of the lines `author` wrote. An edited one counts
    too: it can only keep a ticket with its family."""
    out = set()
    for one in comments or ():
        found = _LINE.match(one.get("body") or "") if ((one.get("user") or {}).get("login") == author) else None
        if found:
            out.add((found[1], int(found[2])))
    return out


def refused(entries, repo: str, issue: int) -> bool:
    """Did the checks refuse this ticket's commits for a gated file it did
    not open, as they did until such a file stood open? Those commits may
    still be carried on, and no line of the above says what they hold."""
    return any(controlpaths.guarded_entry(path) for entry in entries or () if entry.repo == repo and entry.issue == issue and entry.error == "checks"
               for path in preflight.refused_paths(entry.reasons))
