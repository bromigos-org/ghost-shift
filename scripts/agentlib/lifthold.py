"""When the engine takes its own hold off a pull request (docs/security.md,
"Two approvals"; the owner, 2026-12-21 and 2026-12-24, decisions
20261222-070000 and 20261225-010600).

Until the first day the engine put `agent-gated-path` on every change to a
gated path, and until the second on every change to a closed one, for a person
to merge. Two model families may approve both now, so a hold whose only reason
was the path is taken off again. The change
is then judged like any other: two approvals of exactly its head, asked for
again where one is missing. Taking the hold off approves nothing.

The hold stays when anything else may be behind it:
  - a person put it on, now or at any time before, or the issue carries it;
  - it was put on after the rule began (`BEFORE`; `CLOSED_BEFORE` for a change
    with a closed file): since then the engine puts it on for other reasons
    only (scripts/work.py, `merges_on_two`);
  - a part of the change is a ready patch (agentlib/readypatch.py) and the
    pull request does not hold every file of it yet;
  - the change touches a file two approvals do not open (controlpaths
    `person_only`), or its files cannot be read whole.
A hold put on for a ready patch comes off once the change holds every file of
it: the ghost's next run made that part itself, with the file opened for its
ticket, so the change is whole and is judged like any other.
What cannot be read keeps it. The planner asks from what its tick read, and
Act asks again from GitHub just before it takes the label off.

Standard library and agentlib only.
"""

from __future__ import annotations

import re

from . import controlpaths, readypatch

__all__ = ["why_kept", "comment_text"]


BEFORE = "2026-12-24T00:00:00Z"                      # GitHub's time of the label; a day for the rule to reach every run
CLOSED_BEFORE = "2026-12-27T00:00:00Z"               # the same for a change with a closed file, which two approvals merge since 2026-12-24
RECEIPT = "**Ready patches for a person**"           # readypatch.receipt_part, on the pull request or in its text
_ROW = re.compile(r"^- `([^`\n]{1,300})` \([0-9]{1,6} lines\)", re.M)             # its rows
_SECTION = re.compile(rf"^### {readypatch.HEADING} `([^`\n]{{1,300}})`$", re.M)     # readypatch.comment_text, on the issue
_CARRIES = re.compile(r"^Pull request #([0-9]{1,9}) carries the ", re.M)            # and whose rest it is


def handed_over(number: int, on_issue, elsewhere) -> tuple[set, set, bool]:
    """(the files whose part a run of this pull request left as a ready
    patch, by any of these texts; those of them the engine's own comment
    names; does a text speak of one it does not name?).

    `on_issue`: the engine's comments on the issue. Only one of these that
    begins with `readypatch.OPENING` is such a comment (`posted`), and only
    it may be passed over, as another pull request's. `elsewhere`: the pull
    request's text, which begins with the ghost's own words, and the comments
    on it. Whatever they say, or begin with, they can only add a file."""
    paths, posted, unclear = set(), set(), False
    for text, engines in [*((text, text.startswith(readypatch.OPENING)) for text in on_issue), *((text, False) for text in elsewhere)]:
        found = set(_SECTION.findall(text))
        if engines:
            other = _CARRIES.search(text)
            if other and number and int(other.group(1)) != number:
                continue                                 # an earlier pull request's, closed since
            posted |= found
        if RECEIPT in text:
            rows = set(_ROW.findall(text.split(RECEIPT, 1)[1]))
            unclear |= not rows
            found |= rows
        elif f"### {readypatch.HEADING} `" in text and not found:
            unclear = True
        paths |= found
    return paths, posted, unclear


def why_kept(pull: dict, events, issue_labels, on_pull, on_issue, files, unread: str, bot: str, patched=()) -> str:
    """Why the hold on this control-repository pull request stays, or ''
    when the engine put it there for a gated path alone. `events`: the pull
    request's label events; `on_pull`, `on_issue`: the comments of the pull
    request and of the issue it answers; `patched`: the files the Reviews
    ledger's ready patches for this change name. A hold put on after the rule
    began counts as one for a ready patch only when the engine's comment on
    the issue and the ledger both name a file of it: a text that merely
    begins like that comment takes nothing off."""
    if (pull.get("user") or {}).get("login") != bot:
        return "it is not the ghosts' own pull request"
    holds = [e for e in events or () if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == controlpaths.GATED_LABEL]
    put_on = [(e.get("actor") or {}).get("login") or "" for e in holds]
    if not put_on:
        return "nothing says who put the hold on"
    if any(who != bot for who in put_on):
        return "a person put the hold on"
    if issue_labels is None or on_pull is None or on_issue is None:
        return "it and its issue could not be read"
    if controlpaths.GATED_LABEL in issue_labels:
        return "its issue is held"
    ours = [[str(c.get("body") or "") for c in comments if (c.get("user") or {}).get("login") == bot] for comments in (on_issue, on_pull)]
    parts, posted, unclear = handed_over(int(pull.get("number") or 0), ours[0], [str(pull.get("body") or ""), *ours[1]])
    parts |= set(patched)
    if unclear or parts and (files is None or parts - set(files)):
        return "a part of it is a ready patch, and it is not in the change yet"
    began = CLOSED_BEFORE if any(map(controlpaths.control_closed, files or ())) else BEFORE
    if not posted & set(patched) and not all("2026" <= str(e.get("created_at") or "") < began for e in holds):
        return "it was held after two approvals began to open such a path, so for another reason"
    if not controlpaths.needs_two(files) or controlpaths.github_refuses(files):
        return unread or "it touches a file that two approvals do not open"
    return ""


def comment_text() -> str:
    return (f"The system took its own `{controlpaths.GATED_LABEL}` label off. It was there only because this change touches a closed or gated engine file, and since "
            "2026-12-24 such a change merges once two models of different families, neither the writer's, approved exactly this commit and every check is "
            "green (docs/security.md, \"Two approvals\"). A missing approval is asked for now. To have a person merge it instead, put the label back.")
