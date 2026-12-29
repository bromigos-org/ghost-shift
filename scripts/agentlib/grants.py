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
(config.CONTROL_CLOSED; VECTOR's grant may, below) and never a workflow file in
any repository.

A builder or a helper job writing on a ticket with an account in
`allowed_actors` is held to the same "never" by hand (docs/security.md,
"Grants the tick makes"): its lines count as a person's, so it never writes
one for an existing test file, a file that instructs agents, the house rules
or a workflow.

VECTOR's grants (decided 2026-12-02, replacing "only a person opens a file";
docs/decisions/20261202-180000-vector-opens-gated-paths-and-tests.md): a
ticket held because a ghost needs a gated engine path or an existing test
file opened goes to the lead, who reads what the ticket needs and why and
either opens that one file or re-scopes the ticket. Its grant is a line of
the same ledger marked `by=lead` (`grantable(..., by="lead")`), written by
the tick after the lead's two readings agreed and code checked the move,
recorded with its reason in the Unstick ledger too. It opens a gated path
or an existing test as well and, since 2026-12-22, a closed one: that lets a
ghost write the change; who lands it is controlpaths.py's to say. Never
a workflow or its folder, the house rules or a file that instructs agents
(controlpaths.shut, person_opens). The change still needs two reviews of
different families, and the reviewer still refuses a weakened test.

How long VECTOR's grant holds (decided 2026-12-18;
docs/decisions/20261218-204500-vectors-permission-survives-the-systems-own-restart.md).
It is bound to one ticket, one exact file and the ticket's title and text as
they were (`task`). A new labelling ends it, with one exception: the system
started the ticket again by itself on the same ask, one more try, another
writer or, since 2026-12-26, VECTOR's ruling on it (`SAME_ASK`;
docs/decisions/20261226-080000-a-ruling-leaves-the-files-open.md). Then the tick, about to start it, looks at everything
since the grant (`carry`) and writes the line again for the new labelling,
with the first grant's time (`since`) and text. It is over (`over`, asked by
the tick and by the run itself) after KEEP_DAYS days, when the text changed,
and when VECTOR narrowed the ticket, whatever the narrowing says of the file:
"which does not require editing scripts/work.py" names it too (control#4075).
What a narrower ticket needs changed VECTOR says apart from its words, in the
same answer (since 2026-12-24): each such file is opened again after the
narrowing, a grant like any other of VECTOR's, for the start the narrowing
makes (`narrowed_with`).
A person's start, a close or a taken-back path ends it as well.

A list of recorded outputs (since 2026-12-26; agentlib/outputs.py): the golden
files and snapshots a ticket's kept patch changes are one opening of
VECTOR's, one line that names each of them (`outputs`) and counts as one of
the three. `lines` gives one entry a file, all with the same `list`; every
rule here is asked of each file as before, and a file that is no recorded
output by code is not opened by such a line.

Undo: a person in `allowed_actors` writes `agent-may-not-edit: <path>` on the
issue; the work run drops that grant.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta

from . import config, controlpaths, markers, outputs, protected, runtime, starts
from .github import ACTIONS_BOT

__all__ = ["may", "count", "openings", "flat", "as_lines", "narrowed_with", "TITLE", "BODY", "MONTHS", "MAX_PER_ISSUE", "line", "lines", "refused_path", "grantable", "names", "undone", "note", "opened", "trusted", "KEEP_DAYS", "SAME_ASK", "over", "carry", "since_line", "never_edited", "NEW_TEST", "with_new_test", "own_new_test"]

TITLE = "Grants"
BODY = ("The paths the tick opened for one ticket's next attempt (docs/security.md, \"Grants the tick makes\"): one line each, written by the tick "
        "before the start it is for. Written by the tick only. Do not edit.")
MONTHS = 2
# What a broker module VECTOR opened brings with it, in the task's list of what is open: a test file of its own that the
# default branch lacks (`own_new_test`). Written so that as a glob it opens no file anyone runs.
# From 22 to 26 December 2026 twelve tickets came back for a second opening because the change's new test was shut.
NEW_TEST = "broker/tests/test_*.py/new"
_MODULE = re.compile(r"broker/[A-Za-z0-9_]+\.py")
_NEW_TEST = re.compile(r"broker/tests/(test_[a-z0-9_]{1,80})\.py")
MAX_PER_ISSUE = 3
# VECTOR's grant: its longest life, the Unstick moves that start a ticket again on the same ask
# (agentlib/unstick.py), and the ones that end it whatever the labelling.
KEEP_DAYS = 7
SAME_ASK = ("again", "writer", "freed", "rule")
# The Unstick moves that start the issue again (agentlib/unstick.py RESTARTS), the ones a start label stands for.
MOVES_ON_ISSUE = ("rule", "narrow", "writer", "again", "look", "open", "same", "freed")
# Not `rule` (2026-12-26, amending 2026-12-18): it says what the next attempt follows on the same ticket, whose text it leaves
# as it is; to shut a file VECTOR narrows. One that was edited or cannot be read in full still ends it (`over`): WATCHED are
# the moves `unstick.marks` is asked for. `unreadable`: a move whose first line does not say what it was (unstick.marks).
# `look`: the run it starts reads a log of the lab's, so it starts with no file open (docs/lab-reads.md).
# `same`: what the text said when the permission was given is just what nobody was told of.
ENDING_MOVES = ("narrow", "drop", "done", "builder", "look", "same", "changed", "unreadable")
WATCHED = (*ENDING_MOVES, "rule")
_PATH = r"[A-Za-z0-9._/+@-]{1,255}"
# A grant for work with no issue (a Plane item's, P4b 3c-2) is `issue=0` and
# names its subject last; every other line is as it always was.
_LINE = re.compile(rf"\A<!-- agent-grant repo=([A-Za-z0-9._-]{{1,100}}) issue=(0|[1-9][0-9]{{0,8}}) epoch=(\S{{1,40}}) path=({_PATH}) run=([0-9]{{1,15}})( by=lead)?"
                   r"(?: task=([0-9a-f]{32}))?(?: since=([0-9]{8}T[0-9]{6}Z))?(?: narrowing=([0-9a-f]{32}))?(?: subject=(plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}))?(?: outputs=([1-9][0-9]?):([0-9a-f]{32}))? -->")
BY = ("tick", "lead")
# How check_bundle words a refusal of test configuration (scripts/work.py).
_REFUSED = re.compile(r"it changes test configuration, a snapshot, or the test scripts, sections or targets of a build file: (" + _PATH + r")\. That is read-only")
_UNDO = re.compile(r"^ {0,3}agent-may-not-edit:[ \t]*`?([^`\n]*?)`?[ \t]*$", re.M)


def line(repo: str, issue: int, epoch: str, path: str, run: int, why: str, by: str = "tick", subject: str = "", task: str = "",
         since: str = "", narrowing: str = "", listed=()) -> str:
    """A grant line; `subject` (`plane:<REF>`) for work with no issue (`issue`
    0). VECTOR's: `task`, the ticket's text it is for (markers.task_hash of
    title and body), and on a line written again for a new labelling
    `since`, when the first one was written (its epoch). `narrowing`: the
    request of the narrowing that opened it (`narrowed_with`). `listed`:
    the recorded outputs one opening of VECTOR's is for, `path` the first:
    each is named on the line below, which the first one's hash is of."""
    if listed and (by != "lead" or not task or narrowing or subject or listed[0] != path or not _list_ok(list(listed))):
        raise ValueError("not a grant line for recorded outputs")
    if by not in BY or bool(subject) == bool(int(issue)) or (by != "lead" and (task or since)) or ((since or narrowing) and not task):
        raise ValueError("not a grant line")
    text = (f"<!-- agent-grant repo={repo} issue={int(issue)} epoch={epoch} path={path} run={int(run)}{' by=lead' if by == 'lead' else ''}"
            f"{f' task={task}' if task else ''}{f' since={since}' if since else ''}{f' narrowing={narrowing}' if narrowing else ''}{f' subject={subject}' if subject else ''}"
            f"{f' outputs={len(listed)}:{_list_id(list(listed))}' if listed else ''} -->")
    if not _LINE.match(text):
        raise ValueError("not a grant line")
    return text + (f"\n{json.dumps(list(listed))}" if listed else "") + "\n" + " ".join(str(why).split())[:300]


def _list_ok(paths) -> bool:
    return (isinstance(paths, list) and 1 <= len(paths) <= outputs.MOST and all(isinstance(p, str) and re.fullmatch(_PATH, p) for p in paths)
            and len(set(paths)) == len(paths))


def _list_id(paths: list) -> str:
    return hashlib.sha256(json.dumps(paths).encode("ascii")).hexdigest()[:32]


def _listed(found, body: str) -> list | None:
    """The files a line for recorded outputs names, None when they are not the ones it was written with."""
    try:
        paths = json.loads(body.replace("\r\n", "\n").split("\n")[1])
    except (IndexError, ValueError, RecursionError):
        return None
    whole = (_list_ok(paths) and (len(paths), _list_id(paths), paths[0]) == (int(found.group(11)), found.group(12), found.group(4))
             and found.group(6) and found.group(7) and not found.group(9))
    return paths if whole else None


def may(g: dict, repo: str, control_repo: str) -> bool:
    """May this line open its file at all, by who wrote it and what it is? One of a list only as a recorded output."""
    return not grantable(g["path"], repo, control_repo, g["by"]) and (not g.get("list") or outputs.recorded(g["path"], repo, control_repo))


def count(granted) -> int:
    """How many openings these lines' files are: a list of recorded outputs is one."""
    return len({g.get("list") or g["path"] for g in granted})


def lines(comments: list, author: str) -> list[dict]:
    """Every well-formed grant line `author` wrote and nobody edited:
    {repo, issue, epoch, path, run, by, at, subject, task, since, id, node}
    (the comment's, for `never_edited`; `subject`
    '' but for work with no issue, whose `issue` is 0; `since` the time of the
    first line when this one was written again, else None; `narrowing` the
    request of the narrowing it came with, or ''; `list` '' but for a line
    that names several recorded outputs: then one entry for each of them,
    all with the same `list`)."""
    out = []
    for comment in comments or []:
        if (comment.get("user") or {}).get("login") != author:
            continue
        if comment.get("updated_at") and comment.get("created_at") and comment["updated_at"] != comment["created_at"]:
            continue
        found = _LINE.match(str(comment.get("body") or ""))
        try:
            at = markers.parse_time(comment.get("created_at"))
            since = markers.parse_epoch(found.group(8)) if found and found.group(8) else None
        except (TypeError, ValueError):
            continue
        if found and (((found.group(7) or found.group(8)) and not found.group(6)) or (found.group(8) and (since is None or not found.group(7)))):
            continue
        if found and found.group(9) and not (found.group(6) and found.group(7)):
            continue
        paths = [found.group(4)] if found and not found.group(11) else _listed(found, str(comment.get("body") or "")) if found else None
        if paths and (found.group(2) == "0") == bool(found.group(10)):
            out += [{"repo": found.group(1), "issue": int(found.group(2)), "epoch": found.group(3), "path": path, "run": int(found.group(5)),
                     "by": "lead" if found.group(6) else "tick", "at": at, "subject": found.group(10) or "", "narrowing": found.group(9) or "",
                     "task": found.group(7) or "", "since": since, "id": comment.get("id"), "node": comment.get("node_id"), "list": found.group(12) or ""} for path in paths]
    return out


def never_edited(gh, cfg, granted: list, comments: list | None = None) -> list:
    """Those of these lines that nobody ever edited. `lines` can only compare
    times in whole seconds, and whoever may write in the control repository
    could change a line in the second it was written, so GitHub is asked
    before a line opens a file. The store's copy of a comment says nothing of
    an edit: GitHub's own comment is read for it, and must be the same line.
    A line the engine wrote to the store itself is no comment, and nobody can
    edit it there. Raises GitHubError when GitHub does not say.

    A run on the lab's forge has no GitHub to ask: there a comment's line
    counts by the answer the tick at GitHub wrote about it while it could
    (grantcheck.py), read from `comments`, the ledger these lines are of.
    Without an answer it does not count."""
    from . import brokerclient, ledgerread   # here: it reads GitHub, and this module's rules are read by jobs that do not
    if brokerclient.on_forge():
        from . import grantcheck   # here: it imports this module
        own = {id(g) for g in granted if type(g.get("id")) is int and g["id"] >= ledgerread.DIRECT_ID_BASE}
        ids = {g["id"] for g in granted if type(g.get("id")) is int and id(g) not in own}
        said = grantcheck.checked(gh, cfg, comments or [], ids) if ids else {}
        return sorted((g for g in granted if id(g) in own or said.get(g.get("id")) is True), key=lambda g: (g["at"], g["id"]))
    out, asked = [], []
    for g in granted:
        if not g.get("node"):
            if type(g.get("id")) is int and g["id"] >= ledgerread.DIRECT_ID_BASE:
                out.append(g)
                continue
            now = lines([ledgerread.one_comment(gh, cfg, g["id"]) or {}], ACTIONS_BOT) if type(g.get("id")) is int else []
            now = next((n for n in now if n["node"] and {**n, "node": None} == {**g, "node": None}), None)
            if now is None:
                continue
            g = now
        asked.append(g)
    edited = gh.edited_comments([g["node"] for g in asked]) if asked else set()
    kept = {id(g) for g in out} | {id(g) for g in asked if g["node"] not in edited}
    return [g for g in sorted(out + asked, key=lambda g: (g["at"], g["id"] or 0)) if id(g) in kept]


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
    `lead` for VECTOR's grant, which may also open a closed or gated engine
    path or an existing test file; never a workflow's folder, the house rules
    or steering."""
    lowered = path.lower()
    if not path or any(c in path for c in "*?[") or path.endswith("/") or ".." in path.split("/"):
        return "not one exact file"
    if controlpaths.workflow_file(path):
        return "a workflow file"
    control = repo.lower() == control_repo.lower()
    if control and controlpaths.shut(path):
        return "in a folder workflows live in"
    if control and controlpaths.person_opens(path):
        return "what tells agents how to work: only a person opens it"
    if control and config.control_closed(path) and by != "lead":
        return "on the control repository's closed list: only the ticket's own line or VECTOR opens it"
    if control and config.control_gated(path) and by != "lead":
        return "a gated engine path: only the ticket's own line opens it"
    kind = protected.kind(path, "M")
    if kind == "steering":
        return "a file that instructs agents: only a person opens it"
    if kind == "tests" and by != "lead":
        return "an existing test file: code never loosens a test"
    return ""  # test configuration, a snapshot, or ordinary source and docs


def narrow_opens(path: str, repo: str, control_repo: str) -> str:
    """Why VECTOR's narrowing may not open `path` with it, or '' when it may:
    what `grantable` gives VECTOR, less every file a person lands (who may
    approve, money, the settings, what scores the work: controlpaths
    `person_only`). Such a file VECTOR opens as a decision of its own, once it
    is asked for that one."""
    shut = controlpaths.person_only(path) or (controlpaths.merge_guarded(path) if controlpaths.control_closed(path) else "")
    return grantable(path, repo, control_repo, "lead") or (shut if repo.lower() == control_repo.lower() else "")


def names(text: str, path: str) -> bool:
    """Does the text name this exact path (as a word of its own)?"""
    return re.search(rf"(?<![A-Za-z0-9._/-]){re.escape(path)}(?![A-Za-z0-9_/-])", str(text or "")) is not None


def undone(texts) -> set:
    """The paths a person's `agent-may-not-edit:` lines take back."""
    return {found.strip() for text in texts or () for found in _UNDO.findall(str(text or "")) if found.strip()}


def note(path: str, by: str = "tick", why: str = "", since: str = "", listed=()) -> str:
    """The tick's note on the issue: what it opened, why, and the undo.
    `since`: VECTOR's permission, kept over a start the system made itself.
    `listed`: the recorded outputs of one opening."""
    if listed:
        names = ", ".join(f"`{name}`" for name in listed)
        return ((f"These {len(listed)} recorded output(s) stay open for this ticket (VECTOR opened them on {since[:4]}-{since[4:6]}-{since[6:8]}): {names}." if since else
                 f"VECTOR opened {len(listed)} recorded output(s) for this ticket's next attempt, as one list: {' '.join(str(why).split())[:300]} They are {names}.")
                + f" Only those, for this ticket as it reads now, for at most {KEEP_DAYS} days. The reviewer says of each whether its change follows from the code change. "
                "To take one back, a maintainer writes a line `agent-may-not-edit: <path>` on this issue before the run starts.")
    if since:
        return (f"`{path}` stays open for this ticket: VECTOR opened it on {since[:4]}-{since[4:6]}-{since[6:8]}, and the system started the same "
                f"ticket again by itself. It ends {KEEP_DAYS} days after it was given, when the ticket's text changes, when VECTOR narrows it, when a "
                "person starts it again, or when it closes. The change still needs two approvals of different families before it "
                f"merges, and one of a file that decides who may approve waits for a person's merge. To take it back, a maintainer writes a line `agent-may-not-edit: {path}` on this issue.")
    if by == "lead":
        return (f"VECTOR opened `{path}` for this ticket's next attempt: {' '.join(str(why).split())[:300]} Only that file, for this ticket as it reads now, for at most "
                f"{KEEP_DAYS} days. The change still needs two approvals of different families before it merges (one of a file that decides who may approve waits for a person's merge), and the reviewer still "
                f"refuses a weakened test. To take it back, a maintainer writes a line `agent-may-not-edit: {path}` on this issue before the run starts.")
    return (f"The tick opened `{path}` for this ticket's next attempt: a check refused the last attempt because it changed that file, "
            "and the ticket's own text, written by a member, names it. Only that file, only for this labelling. "
            f"To take it back, a maintainer writes a line `agent-may-not-edit: {path}` on this issue before the run starts.")


def _mine(g: dict, repo: str, issue: int, subject: str) -> bool:
    """A grant line for exactly this work: its repository and issue, and
    for work with no issue (0) its subject too."""
    return g["repo"] == repo and g["issue"] == int(issue) and (bool(int(issue)) or (g.get("subject") or "") == subject != "")


def over(g: dict, now: datetime, text: str, moves) -> str:
    """Why this line of VECTOR's no longer opens its file, or '' (the tick's
    own grants hold for their labelling alone). `text`: the ticket's title
    and body now (markers.task_hash), '' when the caller cannot say.
    `moves`: the ticket's Unstick lines, and its marks (unstick.marks: an
    edited or unreadable line too); any of them may end a grant, and one
    with no readable time always does. A ruling of VECTOR's ends none, but a
    mark of one with no line that counts beside it does: it was edited, or
    is not VECTOR's."""
    if g["by"] != "lead":
        return ""
    # In whole seconds, as `since` keeps it: a narrowing that opened this file itself was written just before (`narrowed_with`).
    given = g.get("since") or g["at"]
    if now - given >= timedelta(days=KEEP_DAYS):
        return f"it was given more than {KEEP_DAYS} days ago"
    if g.get("task") and text and g["task"] != text:
        return "the ticket's text changed after it was given"
    if g.get("narrowing") and not any(m["move"] == "narrow" and m.get("request") == g["narrowing"] and g["path"] in (m.get("files") or ()) for m in moves or ()):
        # Its line was edited or is gone: the ticket goes by its words from before, and those did not open the file.
        return "the narrowing that opened it no longer counts"
    ruled = {m["at"] for m in moves or () if m["move"] == "rule" and m.get("request")}
    ended = next((m["move"] for m in moves or () if (m["move"] in ENDING_MOVES or (m["move"] == "rule" and m["at"] not in ruled))
                  and (m["at"] is None or m["at"].replace(microsecond=0) > given)), "")
    return {"": "", "narrow": "VECTOR narrowed the ticket after it was given", "rule": "a ruling on the ticket since cannot be read",
            "unreadable": "a move on the ticket since cannot be read"}.get(ended, "VECTOR moved the ticket on after it was given")


def narrowed_with(g: dict, move: dict) -> bool:
    """Did this narrowing of VECTOR's open this file itself (act.py `unstick`: the move's line first, then its grants, in one
    run)? The label right after it is then the start the grant is for."""
    return (move["move"] == "narrow" and bool(g.get("narrowing")) and move.get("request") == g["narrowing"]
            and g["path"] in (move.get("files") or ()) and move.get("run") == g["run"])


def carry(granted: list, moves: list, events: list, epoch: str, text: str, now: datetime, bot: str, ready: str, taken: set,
          stops=()) -> tuple[dict, dict]:
    """What becomes of VECTOR's earlier grants for a ticket about to start
    with a new labelling: ({path: the first grant's line} to write again,
    {path: why it ended}). `granted`: the ticket's lines by VECTOR that
    count; `moves`: its Unstick lines that count; `events`: its GitHub
    events, every one since the grant; `taken`: the paths a person took
    back; `stops`: the labels of a stopped ticket, which a person takes off
    to start it again. Written again only when the ticket never closed, every start label
    since the grant was put on by `bot`, and each right after a SAME_ASK move
    of its own: a label with none (an owner's "try again", a ticket handed
    over again) is a start for another reason. A file a narrowing opened with
    it (`narrowed_with`) is for the start that narrowing makes."""
    def is_bot(event: dict) -> bool:
        # Exactly the App's login, "[bot]" and all, as label_counts compares: a person's account named like the App is a person.
        return (event.get("actor") or {}).get("login") == bot

    def why_not(g: dict) -> str:
        if g["path"] in taken:
            return "a person took it back"
        ended = over(g, now, text, moves)
        if ended:
            return ended
        here = g["epoch"] == epoch            # no new start since: only a close ends it
        if not here and not g.get("task"):
            return "it was given for one start only"
        last = g["at"]
        # The moves that restart the issue itself, by when: a move on its pull request starts nothing here. A ruling's mark does
        # not say where it was: its line does.
        on_issue = sorted((m for m in moves if m.get("where", "issue" if m["move"] != "rule" else "") == "issue" and m.get("at") is not None and m["move"] in MOVES_ON_ISSUE),
                          key=lambda m: m["at"])
        labelled = 0
        for event in sorted(events, key=lambda e: str(e.get("created_at") or "")):
            kind, name = event.get("event"), (event.get("label") or {}).get("name")
            if kind != "closed" and (here or kind not in ("labeled", "unlabeled") or name not in (ready, *stops)):
                continue
            try:
                at = markers.parse_time(event["created_at"])
            except (KeyError, TypeError, ValueError):
                return "what happened to the ticket since could not be read"
            # The tick that narrows a ticket and opens a file with it labels it in the same moment (`narrowed_with`).
            if at <= g["at"] - (timedelta(seconds=2) if any(narrowed_with(g, m) for m in on_issue) else timedelta()):
                continue
            if kind == "closed":
                return "the ticket was closed since"
            if name != ready:
                if kind == "unlabeled" and not is_bot(event):
                    return "a person started the ticket again"      # they took its stop off
                continue
            if not is_bot(event):
                return "a person started the ticket again" if kind == "labeled" else "a person took the start label off"
            if kind == "labeled":
                # The newest move on the issue before this label is what the label is for, and it must be one more try, another
                # writer or a ruling, made since the last start: an older one never stands for a later restart.
                before = [m for m in on_issue if m["at"] <= at + timedelta(seconds=2)]
                # The same move is in `moves` twice, by its line and by its mark (unstick.marks), and the mark names no file.
                newest = [m for m in before if m["at"] == before[-1]["at"]]
                if not labelled and any(narrowed_with(g, m) for m in newest) and all(m["move"] == "narrow" for m in newest):
                    labelled, last = 1, at
                    continue
                if not before or before[-1]["move"] not in SAME_ASK or before[-1]["at"] <= last:
                    return "the ticket was started again for another reason than one more try, another writer or a ruling"
                labelled, last = labelled + 1, at
        if here:
            return ""
        # The newest start label must be the one this start is for: a list of events cut short proves nothing.
        return "" if labelled and last.strftime("%Y%m%dT%H%M%SZ") == epoch else "the ticket's new start could not be read"

    first: dict = {}
    for g in granted:
        if g.get("since") is None and (g["path"] not in first or g["at"] > first[g["path"]]["at"]):
            first[g["path"]] = g
    again, ended = {}, {}
    for path, g in first.items():
        why = why_not(g)
        if why:
            ended[path] = why
        elif g["epoch"] != epoch and not any(h["path"] == path and h["epoch"] == epoch for h in granted):
            again[path] = g
    kept = list(dict.fromkeys(g.get("list") or path for path, g in again.items()))[:MAX_PER_ISSUE]
    return {path: g for path, g in again.items() if (g.get("list") or path) in kept}, ended


def since_line(g: dict, events: list, cfg) -> str:
    """For the run's prepare job: why VECTOR's line no longer holds by what
    happened to the issue after the tick wrote it, or ''. A close (opened
    again or not), or a person's hand on its start or stop labels, means the
    tick's decision is old."""
    watched = (cfg.label("ready"), cfg.label("stuck"), cfg.label("blocked"))
    for event in events:
        kind = event.get("event")
        if kind not in ("closed", "reopened", "labeled", "unlabeled"):
            continue
        try:
            at = markers.parse_time(event["created_at"])
        except (KeyError, TypeError, ValueError):
            return "what happened to the ticket since could not be read"
        if at <= g["at"]:
            continue
        if kind in ("closed", "reopened"):
            return "the ticket was closed since"
        # Exactly the App's login (planner label_counts): a person's account named like the App, without "[bot]", is a person.
        if (event.get("label") or {}).get("name") in watched and (event.get("actor") or {}).get("login") != cfg.bot_login:
            return "a person started the ticket again or took its label off since"
    return ""


def opened(granted: list, repo: str, issue: int, epoch: str, undo: set, subject: str = "") -> tuple:
    """The paths a work run adds to what the task opens: the grant lines
    for exactly this issue (or, with issue 0, this subject) and labelling
    (already checked to come from the tick), each one exact and still
    grantable, none a person took back, at most MAX_PER_ISSUE openings."""
    return tuple(flat(openings(granted, repo, issue, epoch, undo, subject)))


def openings(granted: list, repo: str, issue: int, epoch: str, undo: set, subject: str = "") -> list:
    """The same, one entry an opening: a path, or the list of paths of one for recorded outputs."""
    out, seen = {}, set()
    for g in granted:
        if not _mine(g, repo, issue, subject) or g["epoch"] != epoch or g["path"] in undo or g["path"] in seen:
            continue
        seen.add(g["path"])
        if g.get("list"):
            out.setdefault(("list", g["list"]), []).append(g["path"])
        else:
            out[("path", g["path"])] = g["path"]
    return list(out.values())[:MAX_PER_ISSUE]


def flat(given) -> list[str]:
    """Every path of `openings`."""
    return [path for entry in given for path in ([entry] if isinstance(entry, str) else entry)]


def as_lines(given, repo: str, issue: int, epoch: str, subject: str = "") -> list[dict]:
    """`openings` as the lines `opened` reads."""
    return [{"repo": repo, "issue": int(issue), "epoch": epoch, "path": path, "subject": subject, "list": "" if isinstance(entry, str) else f"list {number}"}
            for number, entry in enumerate(given or []) for path in ([entry] if isinstance(entry, str) else entry)]


def with_new_test(paths, repo: str, control_repo: str, undo=()) -> tuple:
    """These opened paths, and NEW_TEST when one of them is a module of the
    broker. `paths` are those the engine opened for this start: of a closed or
    gated file only VECTOR's (`grantable`). Not when a person took back
    anything in the broker's tests."""
    if (repo.lower() != control_repo.lower() or not any(_MODULE.fullmatch(path) for path in paths)
            or any(path.startswith("broker/tests") for path in undo)):
        return tuple(paths)
    return (*paths, NEW_TEST)


def own_new_test(opened, path: str, here, imported) -> bool:
    """May a run write this file as the test of the broker module VECTOR
    opened for it? Only a `test_*.py` directly in broker/tests/ that the
    default branch lacks (`here(path)`: it has one, or that can't be told),
    never a helper, `conftest.py` or data. Nor one with the name of a module
    the tests there import (`imported(name)`): it would run in that module's
    place. Writing only: who lands it is asked as of any file there."""
    found = _NEW_TEST.fullmatch(path) if NEW_TEST in tuple(opened or ()) else None
    return bool(found) and not controlpaths.person_only(path) and not here(path) and not imported(found.group(1))


def trusted(gh, cfg, repo: str, issue: int, epoch: str, now=None, subject: str = "", text: str = "", history=None) -> list:
    """For the work run's prepare job: the grant lines for exactly this
    issue and labelling that count, oldest first: written by
    github-actions[bot] and never edited (`never_edited`), from a tick.yml run of the control
    repository on its default branch, started by the schedule or a
    dispatch, alive when the line was written, each for a path code may
    grant, and none of VECTOR's that is `over` (asked here again, from the
    ticket's `text` as the run reads it and the Unstick ledger, whatever the
    tick decided), and none since which the ticket closed or a person
    started it again or took its label off (`history`: the issue's events,
    read now; without them none of VECTOR's lines bound to the text counts).
    Raises GitHubError when the ledger or a run cannot be read: the
    caller refuses then, it does not guess."""
    comments = runtime.ledger_comments(gh, cfg, TITLE, now, MONTHS)
    found = [g for g in lines(comments, ACTIONS_BOT)
             if _mine(g, repo, issue, subject) and g["epoch"] == epoch and may(g, repo, cfg.control_repo)
             and not (g["narrowing"] and narrow_opens(g["path"], repo, cfg.control_repo))]
    found = never_edited(gh, cfg, found, comments)
    branch = starts.own_branch(gh, cfg.org, cfg.control_repo) if found else ""

    def ticks(line: dict) -> bool:
        return bool(starts.checked_run(gh, cfg.org, cfg.control_repo, line["run"], gh.workflow_run(cfg.org, cfg.control_repo, line["run"]),
                                       (starts.TICK,), branch, at=line["at"]))
    if any(g["by"] == "lead" for g in found):
        from . import unstick   # here: it imports nothing of this module's
        when = now or runtime.now()
        ledger = runtime.ledger_comments(gh, cfg, unstick.TITLE, now, MONTHS)
        moves = [m for m in unstick.lines(ledger, ACTIONS_BOT) + unstick.marks(ledger, ACTIONS_BOT) if m["repo"] == repo and m["issue"] == int(issue)]
        # A ruling keeps a file open only when a tick wrote it: without its line, its mark ends the permission (`over`).
        moves = [m for m in moves if m["move"] != "rule" or not m.get("request") or ticks(m)]
        found = [g for g in found if not over(g, when, text, moves)]
        # The narrowing's own line must be a tick's too: without it the ticket goes by its words from before.
        narrow = {m["request"]: m for m in moves if m["move"] == "narrow" and m.get("request")}
        bound = [g for g in found if g["by"] == "lead" and g.get("task")]
        if bound:
            try:
                events = list(history()) if history is not None and int(issue) else None
            except Exception:  # noqa: BLE001 - unreadable: nothing bound to it is trusted
                events = None
            gone = {id(g) for g in bound if events is None or since_line(g, events, cfg)}
            found = [g for g in found if id(g) not in gone]
    if not found:
        return []
    return [g for g in found if ticks(g) and (not g["narrowing"] or ticks(narrow[g["narrowing"]]))]
