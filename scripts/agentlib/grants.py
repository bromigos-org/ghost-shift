"""Grants the tick makes (docs/security.md, "Grants the tick makes"; rule 4 of
the stopped tickets decided by hand on 1 December 2026).

A run's commits were refused because they change a file that is read-only to
agents (agentlib/protected.py). When the ticket's own text, as a member wrote
it, names that exact file, code may open it for the next attempt: one path,
for that issue and that labelling (`epoch`), written first as a line of the
`Grants <yyyy-mm>` ledger by the tick, read back by the work run only from a
tick run on the default branch, and never from a line anyone edited.

What may be granted: test configuration, snapshots, and ordinary source or
docs. Ordinary source and docs are not read-only to begin with, so in practice
a grant opens test configuration or a snapshot (`protected.kind` `test_config`
by the file's own name); a declared scope (a ticket the lead or a ghost
started) is never widened by code, since a ghost's text is never a member's.
Never a file that
instructs agents (only a person opens those: an agent rewriting its own
instructions is the one edit that must have a human behind it), never an
existing test file (a member's text opens one by naming it already, and code
never loosens a test), never a file on the control repository's closed list
(config.CONTROL_CLOSED) and never a workflow file in any repository.

A builder or a helper job writing on a ticket with an account in
`allowed_actors` is held to the same "never" by hand (docs/security.md,
"Grants the tick makes"): its lines count as a person's, so it never writes
one for an existing test file, a file that instructs agents, a closed path
or a workflow.

VECTOR's grants (decided 2026-12-02, replacing "only a person opens a file";
docs/decisions/20261202-180000-vector-opens-gated-paths-and-tests.md): a
ticket held because a ghost needs a gated engine path or an existing test
file opened goes to the lead, who reads what the ticket needs and why and
either opens that one file or re-scopes the ticket. Its grant is a line of
the same ledger marked `by=lead` (`grantable(..., by="lead")`), written by
the tick after the lead's two readings agreed and code checked the move,
recorded with its reason in the Unstick ledger too. It opens a gated path
or an existing test as well; never a workflow, a closed path or a file
that instructs agents. The change still needs two reviews of different
families and a person's merge on a gated path, and the reviewer still
refuses a weakened test.

Undo: a person in `allowed_actors` writes `agent-may-not-edit: <path>` on the
issue; the work run drops that grant.

Standard library only.
"""

from __future__ import annotations

import re

from . import config, markers, protected, runtime, starts
from .github import ACTIONS_BOT

__all__ = ["TITLE", "BODY", "MONTHS", "MAX_PER_ISSUE", "line", "lines", "refused_path", "grantable", "names", "undone", "note", "opened", "trusted"]

TITLE = "Grants"
BODY = ("The paths the tick opened for one ticket's next attempt (docs/security.md, \"Grants the tick makes\"): one line each, written by the tick "
        "before the start it is for. Written by the tick only. Do not edit.")
MONTHS = 2
MAX_PER_ISSUE = 3
_PATH = r"[A-Za-z0-9._/+@-]{1,255}"
_LINE = re.compile(rf"\A<!-- agent-grant repo=([A-Za-z0-9._-]{{1,100}}) issue=([1-9][0-9]{{0,8}}) epoch=(\S{{1,40}}) path=({_PATH}) run=([0-9]{{1,15}})( by=lead)? -->")
BY = ("tick", "lead")
# How check_bundle words a refusal of test configuration (scripts/work.py).
_REFUSED = re.compile(r"it changes test configuration, a snapshot, or the test scripts, sections or targets of a build file: (" + _PATH + r")\. That is read-only")
_UNDO = re.compile(r"^ {0,3}agent-may-not-edit:[ \t]*`?([^`\n]*?)`?[ \t]*$", re.M)


def line(repo: str, issue: int, epoch: str, path: str, run: int, why: str, by: str = "tick") -> str:
    if by not in BY:
        raise ValueError("not a grant line")
    text = f"<!-- agent-grant repo={repo} issue={int(issue)} epoch={epoch} path={path} run={int(run)}{' by=lead' if by == 'lead' else ''} -->"
    if not _LINE.match(text):
        raise ValueError("not a grant line")
    return text + "\n" + " ".join(str(why).split())[:300]


def lines(comments: list, author: str) -> list[dict]:
    """Every well-formed grant line `author` wrote and nobody edited:
    {repo, issue, epoch, path, run, by, at}."""
    out = []
    for comment in comments or []:
        if (comment.get("user") or {}).get("login") != author:
            continue
        if comment.get("updated_at") and comment.get("created_at") and comment["updated_at"] != comment["created_at"]:
            continue
        found = _LINE.match(str(comment.get("body") or ""))
        try:
            at = markers.parse_time(comment.get("created_at"))
        except (TypeError, ValueError):
            continue
        if found:
            out.append({"repo": found.group(1), "issue": int(found.group(2)), "epoch": found.group(3), "path": found.group(4), "run": int(found.group(5)),
                        "by": "lead" if found.group(6) else "tick", "at": at})
    return out


def refused_path(reasons) -> str:
    """The test configuration path a check refused, from a Reviews ledger
    entry's reasons, or ''."""
    for reason in reasons or ():
        found = _REFUSED.search(str(reason))
        if found:
            return found.group(1)
    return ""


def grantable(path: str, repo: str, control_repo: str, by: str = "tick") -> str:
    """Why `path` may never be granted by code, or '' when it may. `by`:
    `lead` for VECTOR's grant, which may also open a gated engine path or an
    existing test file; never a workflow, a closed path or steering."""
    lowered = path.lower()
    if not path or any(c in path for c in "*?[") or path.endswith("/") or ".." in path.split("/"):
        return "not one exact file"
    if lowered.startswith(".github/workflows/") or lowered == ".github/workflows":
        return "a workflow file"
    if repo.lower() == control_repo.lower() and config.control_closed(path):
        return "on the control repository's closed list"
    if repo.lower() == control_repo.lower() and config.control_gated(path) and by != "lead":
        return "a gated engine path: only the ticket's own line opens it"
    kind = protected.kind(path, "M")
    if kind == "steering":
        return "a file that instructs agents: only a person opens it"
    if kind == "tests" and by != "lead":
        return "an existing test file: code never loosens a test"
    return ""  # test configuration, a snapshot, or ordinary source and docs


def names(text: str, path: str) -> bool:
    """Does the text name this exact path (as a word of its own)?"""
    return re.search(rf"(?<![A-Za-z0-9._/-]){re.escape(path)}(?![A-Za-z0-9_/-])", str(text or "")) is not None


def undone(texts) -> set:
    """The paths a person's `agent-may-not-edit:` lines take back."""
    return {found.strip() for text in texts or () for found in _UNDO.findall(str(text or "")) if found.strip()}


def note(path: str, by: str = "tick", why: str = "") -> str:
    """The tick's note on the issue: what it opened, why, and the undo."""
    if by == "lead":
        return (f"VECTOR opened `{path}` for this ticket's next attempt: {' '.join(str(why).split())[:300]} Only that file, only for this labelling. "
                "The change still needs two reviews of different families (and a person's merge for a gated engine path), and the reviewer still "
                f"refuses a weakened test. To take it back, a maintainer writes a line `agent-may-not-edit: {path}` on this issue before the run starts.")
    return (f"The tick opened `{path}` for this ticket's next attempt: a check refused the last attempt because it changed that file, "
            "and the ticket's own text, written by a member, names it. Only that file, only for this labelling. "
            f"To take it back, a maintainer writes a line `agent-may-not-edit: {path}` on this issue before the run starts.")


def opened(granted: list, repo: str, issue: int, epoch: str, undo: set) -> tuple:
    """The paths a work run adds to what the task opens: the grant lines
    for exactly this issue and labelling (already checked to come from the
    tick), each one exact and still grantable, none a person took back,
    at most MAX_PER_ISSUE."""
    out = []
    for g in granted:
        if g["repo"] != repo or g["issue"] != int(issue) or g["epoch"] != epoch or g["path"] in undo or g["path"] in out:
            continue
        out.append(g["path"])
    return tuple(out[:MAX_PER_ISSUE])


def trusted(gh, cfg, repo: str, issue: int, epoch: str, now=None) -> list:
    """For the work run's prepare job: the grant lines for exactly this
    issue and labelling that count, oldest first: written by
    github-actions[bot] and never edited, from a tick.yml run of the control
    repository on its default branch, started by the schedule or a
    dispatch, alive when the line was written, each for a path code may
    grant. Raises GitHubError when the ledger or a run cannot be read: the
    caller refuses then, it does not guess."""
    found = [g for g in lines(runtime.ledger_comments(gh, cfg, TITLE, now, MONTHS), ACTIONS_BOT)
             if g["repo"] == repo and g["issue"] == int(issue) and g["epoch"] == epoch and not grantable(g["path"], repo, cfg.control_repo, g["by"])]
    if not found:
        return []
    branch = gh.repo(cfg.org, cfg.control_repo).get("default_branch") or "main"
    return [g for g in found if starts.checked_run(gh, cfg.org, cfg.control_repo, g["run"],
                                                 gh.workflow_run(cfg.org, cfg.control_repo, g["run"]), (starts.TICK,), branch, at=g["at"])]
