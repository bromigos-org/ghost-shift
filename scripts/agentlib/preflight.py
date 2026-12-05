"""Before a start: are the rules certain to refuse this? (decided 2026-12-01).

Our own checks were one business's largest single stopper per ticket: 25 of
56 unmerged tickets were refused by them (10 over the size limit, 8 on one test
line, 7 on other read-only or gated paths), each only after a model had run
for minutes, several times over. This answers before any run, from the same
lists the work run's checks use, so it cannot drift from the rule:

  - a workflow file (`.github/workflows/`): no line opens one;
  - in the control repository, a path on `controlpaths.CONTROL_CLOSED`
    (workflows, the files that instruct agents, the code that handles
    credentials): no line opens one; one on `CONTROL_GATED`: only a counted
    `agent-may-edit:` line;
  - an existing test file, test configuration or a file that steers agents
    (`protected.kind`): only a counted `agent-may-edit:` line (or, for a
    test file, its path in a trusted body, `protected.named_tests`).

Three moments (Planner.preflight_hold):
  1. before the FIRST start: a path the ticket's own text names, that exists
     on the default branch and falls in one of those sets, and that no
     counted line opens; or a ticket of the same kind (`shape` of its title)
     in the same repository already stopped on such a file;
  2. after a run the checks refused for such a path: no second start of the
     same thing;
  3. a new labelling of a ticket whose earlier run was too large, with its
     text and title unchanged since: the same attempt again.
Either way the ticket is not started. It gets one comment in plain words
(which file and why it is protected, or the lines per file, and the ways
on), and its card says "Needs a file opened" or "Too large to start again",
never "stuck". Standard library only.
"""

from __future__ import annotations

import re

from . import controlpaths, protected

__all__ = ["guarded", "named", "refused_paths", "comment_text", "marker", "shape", "stopped_on", "is_stop", "is_too_large", "size_line", "size_table", "size_comment", "overrides", "OVERRIDE", "WAIT_KIND", "PHRASE"]

WAIT_KIND = "needs-file"
PHRASE = "Needs a file opened"
_WORKFLOWS = ".github/workflows/"

# The work run's own refusals (scripts/work.py `check_bundle`), each naming
# the file it refused.
_REFUSALS = (
    re.compile(r"it changes workflow files \((?P<path>[^)\n]{1,300})\)"),
    re.compile(r"it changes (?P<path>[^\s,]{1,300}), which decides what a ghost may do or reach"),
    re.compile(r"it changes (?P<path>[^\s,]{1,300}) \(`[^`]{1,200}`\), code that decides what a ghost may do"),
    re.compile(r"it changes [^:\n]{1,120}: (?P<path>[^\s]{1,300})\. That is read-only"),
)


def guarded(path: str, repo: str, control_repo: str) -> tuple[str, bool]:
    """(why this existing file is protected in words, whether an
    `agent-may-edit:` line can open it), or ('', False) for a file a run may
    change freely. The caller checks that the file exists: a new test file is
    never protected."""
    lowered = str(path or "").lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/")
    if lowered.startswith(_WORKFLOWS) or lowered == _WORKFLOWS.rstrip("/"):
        return "it is a workflow file, and no ghost run ever changes one (they hold the repository's credentials)", False
    if repo.lower() == control_repo.lower():
        if controlpaths.control_closed(path):
            return ("it is on the control repository's closed list (a workflow, a file that instructs agents, or code that handles a "
                    "credential), which no line opens"), False
        if controlpaths.control_gated(path):
            return ("it is a gated engine path: a run may change it only when the ticket names it in a counted `agent-may-edit:` line, "
                    "and a person merges it after two reviews"), True
    kind = protected.kind(path, "M")
    if kind == "tests":
        return "it is an existing test file, read-only so that no ghost weakens the tests that judge it", True
    if kind == "test_config":
        return "it is test configuration, read-only for the same reason as the tests", True
    if kind == "steering":
        return "it instructs coding agents, and only a person opens one", True
    return "", False


def named(text: str, repo: str, control_repo: str, exists, opened=()) -> list[dict]:
    """The protected files a ticket's own text names, that exist on the
    default branch (`exists(path)`), and that no counted line opens
    (`opened`, the task's globs): [{path, why, openable}]."""
    from . import groom
    # Paths with a directory (groom.paths_named), and files at the root
    # (`pytest.ini`, `AGENTS.md`, `policy.yml`): only those that exist count.
    root = re.findall(r"(?<![\w/.-])([A-Za-z0-9_][A-Za-z0-9_.-]{0,80}\.[A-Za-z0-9]{1,8})(?![\w/-])", text or "")
    paths = groom.paths_named(text or "") + root + re.findall(r"\bCODEOWNERS\b", text or "")
    out = []
    for path in dict.fromkeys(paths):
        why, openable = guarded(path, repo, control_repo)
        if not why or not exists(path):
            continue
        if openable and protected.opted_in(list(opened), path):
            continue
        out.append({"path": path, "why": why, "openable": openable})
    return out


def refused_paths(reasons) -> list[str]:
    """The files a check refusal names (any of the work run's read-only,
    workflow, closed or gated refusals), in order, each once."""
    found = []
    for reason in reasons or ():
        for pattern in _REFUSALS:
            for match in pattern.finditer(str(reason)):
                path = match.group("path").strip().strip("`")
                if path and path not in found:
                    found.append(path)
    return found


_NAME_WORD = re.compile(r"(?<!^)\b[A-Z\u00C0-\u00DE][\w\u00C0-\u024F'-]*")


def shape(title: str) -> str:
    """A ticket title with its proper names taken out ("Add a * colour theme
    to the desktop"): tickets of one kind that differ only in what they name
    share a shape. Words with a capital letter after the first word are
    names; a run of them is one "*"; the trailing tracker number goes."""
    text = re.sub(r"\s*\([A-Z][A-Z0-9]{0,11}-[0-9]+\)\s*$", "", str(title or "").strip())
    text = _NAME_WORD.sub("*", text)
    return re.sub(r"\*(?:\s+\*)+", "*", text).strip().lower()


_ASKED = re.compile(r"agent-may-edit:[ \t]*`?(?P<path>[^\s`<>]{1,300})`?")
# "needs a builder" and "... : a builder's" since 3 Dec 2026 (the related change, #1286).
_CLOSED_WORDS = re.compile(r"CONTROL_CLOSED|closed to ghosts|closed engine (?:file|path)|(?:route|routes|routed|hand|goes)\b[^.]{0,80}\bto a builder|"
                           r"builder[- ]owned|a builder (?:authori[sz]ed|allowed) to (?:edit|change)|\bneeds? a builder\b|\ba builder'?s\b(?!\s*\))", re.I)
_SAID_PATH = re.compile(r"(?<![\w./-])((?:[\w.-]+/)+[\w.-]+\.[A-Za-z0-9]{1,8})(?::[0-9]{1,7})?(?![\w/-])")
# A closed file by its name alone ("sizecheck.py is closed"): the closed
# list's one entry of that name, never a name two entries share.
_SAID_NAME = re.compile(r"(?<![\w./-])([A-Za-z0-9_-]{1,80}\.py)(?::[0-9]{1,7})?(?![\w/-])")


def _closed_by_name(name: str) -> str:
    """The CONTROL_CLOSED path a bare file name stands for, or ''."""
    found = [e for e in controlpaths.CONTROL_CLOSED if "*" not in e and e.lower().rsplit("/", 1)[-1] == name.lower()]
    return found[0] if len(found) == 1 else ""
_THE_LIST = "scripts/agentlib/controlpaths.py"


def said_closed(text: str) -> list[str]:
    """The closed files a blocked handoff names when it says it was stopped
    by a closed file or asks for a builder (`requires changing
    broker/broker.py:10779 ... marks the file CONTROL_CLOSED`), each one the
    control repository's closed list really holds, in order. The list itself
    (controlpaths.py), cited as the reason, counts only when nothing else
    does. On 2 Dec 2026 ghosts' stops named the closed file in their own
    words (the related change, #892, #934, #1026), and each waited as "blocked on a
    question" for VECTOR when only a builder could move it. Since 3 Dec
    2026 also "needs a builder" and "...: a builder's", and a closed file
    by its name alone when the closed list has one file of that name
    ("sizecheck.py is closed", the related change)."""
    if not _CLOSED_WORDS.search(str(text or "")):
        return []
    found = []
    for path in _SAID_PATH.findall(str(text or "")):
        if controlpaths.control_closed(path) and path not in found:
            found.append(path)
    for name in _SAID_NAME.findall(str(text or "")):
        path = _closed_by_name(name)
        if path and not any(p.lower() == path.lower() for p in found):
            found.append(path)
    return [p for p in found if p != _THE_LIST] or found


def stopped_on(text: str, repo: str, control_repo: str, exists) -> list[dict]:
    """The protected files a stopped ticket was stopped BY: [{path, why,
    openable}]. A sibling of the same shape will need them too. Only the
    files the stop itself names as the obstacle: what a check refusal
    refused (`refused_paths`), and what a blocked handoff asks a person to
    open (its `agent-may-edit: <path>` line). Never every path the handoff
    mentions: a handoff names files for context too (the workflow that runs
    a test, other tests that "don't fail"), and holding a sibling on those
    held the colour themes on 1 Dec 2026 after the one real obstacle had
    changed."""
    found = []
    asked = [m.group("path").rstrip(".,;:") for m in _ASKED.finditer(text or "")]
    for path in dict.fromkeys(refused_paths([text]) + asked + said_closed(text)):
        why, openable = guarded(path, repo, control_repo)
        if why and exists(path):
            found.append({"path": path, "why": why, "openable": openable})
    return found


_STOP_WORDS = re.compile(r"\AThe agent says this cannot be done honestly as asked|That is read-only|which no ghost run ever changes|"
                         r"closed to ghosts in the control repository|only when its ticket names it|<!-- agent-preflight ")


def is_stop(text: str) -> bool:
    """Is this bot comment a stop for a file (a blocked handoff, a check
    refusal, or this module's own comment), not a run record or a receipt?"""
    return bool(_STOP_WORDS.search(str(text or "")))


_TOO_LARGE = re.compile(r"too large: split the task \((?P<lines>[0-9,]{1,12}) changed lines; the limit is (?P<limit>[0-9,]{1,12})")


def is_too_large(text: str) -> bool:
    """Is this bot comment a run's "too large" record (scripts/work.py)?"""
    return bool(_TOO_LARGE.search(str(text or ""))) and "<!-- agent-preflight " not in str(text or "")


def size_line(record: str) -> str:
    """The card's reason for a ticket held after a too-large run."""
    match = _TOO_LARGE.search(record or "")
    said = f"{match.group('lines')} changed lines against a limit of {match.group('limit')}" if match else "over the size limit"
    return f"its last run was too large ({said}) and its text is unchanged since"


def size_table(record: str) -> str:
    """The "Lines per file" table of a too-large record, as written there."""
    lines = (record or "").split("\n")
    start = next((i for i, line in enumerate(lines) if line.startswith("**Lines per file")), None)
    if start is None:
        return ""
    out = [lines[start]]
    for line in lines[start + 1:]:
        if line.strip() and not line.startswith("|"):
            break
        out.append(line)
    return "\n".join(out).strip()


def size_comment(record: str, epoch: str, ready: str) -> str:
    """The one comment a ticket held after a too-large run gets."""
    table = size_table(record)
    return "\n".join([marker(epoch, "size"), f"Not started: its last run was {size_line(record).removeprefix('its last run was ')}, "
                      "so the same attempt would be refused again and no run is spent on it.", ""]
                     + ([table, ""] if table else [])
                     + ["Ways on:", "1. Narrow the text to one part (what the table shows is largest is usually the part to move out), or split it into "
                        "tickets with `waits-on: issue <repo>#<n> closed` lines so they run in order.",
                        f"2. A person makes part of the change. Then take `{ready}` off and put it on again."] + _wrong_hold())


OVERRIDE = "agent-preflight: start"
_OVERRIDE = re.compile(r"^\s*agent-preflight:\s*start\s*$", re.IGNORECASE | re.MULTILINE)


def overrides(text: str) -> bool:
    """Does this comment carry the line `agent-preflight: start`?"""
    return bool(_OVERRIDE.search(str(text or "")))


def _wrong_hold(sibling: int = 0) -> list[str]:
    lapse = ("This hold lapses by itself when a commit on the default branch changes that file, or a ticket of the same kind is closed as done; "
             "the next tick then starts this one. " if sibling else "")
    return ["", f"{lapse}If this hold is wrong for any other reason, a person on the allowed list comments a line `{OVERRIDE}` here: "
            "the next tick starts it as it is (no relabelling), and the checks still judge the change."]


def marker(epoch: str, path: str) -> str:
    return f"<!-- agent-preflight epoch={epoch} path={path} -->"


def comment_text(blocked: list[dict], after_run: bool, epoch: str, sibling: int = 0, vector: bool = False) -> str:
    """The one comment a held ticket gets: which file, why it is protected,
    and the ways on. `vector`: the lead moves held tickets (decided
    2026-12-02): it opens that one file or re-scopes the ticket."""
    first = blocked[0]
    head = ("A run was refused by the checks for changing this file, so the same attempt is not started again"
            if after_run else f"Not started: #{sibling}, a ticket of the same kind, was stopped by this file, so no run is spent on this one"
            if sibling else "Not started: the rules are certain to refuse it, so no run is spent on it")
    lines = [marker(epoch, first["path"]), f"{head}.", ""]
    for b in blocked[:5]:
        lines.append(f"- `{b['path']}`: {b['why']}.")
    lines.append("")
    if vector:
        lines.append("VECTOR, who leads the shift, reads what this ticket needs and why, and either opens that one file for it (the change then "
                     "still has two reviews of different families, and a person merges a gated engine path) or re-scopes the ticket so it does "
                     "not need it. Nothing here waits for a founder.")
    elif any(b["openable"] for b in blocked):
        lines.append("Two ways on:")
        lines.append("1. A person on the allowed list adds a comment here with the line `agent-may-edit: <that path>` (exactly that file), "
                     "then takes `agent-ready` off and puts it on again, so the start comes after the comment.")
        lines.append("2. A person makes that part of the change themselves; the ticket then starts as it is.")
    else:
        lines.append("No line opens this file. A person makes that part of the change, or the ticket is narrowed so it does not need it.")
    return "\n".join(lines + _wrong_hold(sibling))
