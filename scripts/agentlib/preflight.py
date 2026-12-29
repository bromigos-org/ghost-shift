"""Before a start: are the rules certain to refuse this? (decided 2026-12-01).

Our own checks were one business's largest single stopper per ticket: 25 of
56 unmerged tickets were refused by them (10 over the size limit, 8 on one test
line, 7 on other read-only or gated paths), each only after a model had run
for minutes, several times over. This answers before any run, from the same
lists the work run's checks use, so it cannot drift from the rule:

  - a workflow file (`.github/workflows/`): no line opens one;
  - in the control repository, a path on `controlpaths.CONTROL_CLOSED` or
    `CONTROL_GATED`: only a counted `agent-may-edit:` line (a closed one by
    its exact name; one that tells agents how to work by a person's own line
    alone), and never one in a folder workflows live in (`controlpaths.shut`);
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
never "stuck".

Since 9 Dec 2026, also what a ghost would call impossible (`cannot_pass`).
In the week to 9 Dec, 238 of 655 runs that ended without a pull request
ended with the ghost saying the ticket cannot be done honestly as asked; the
code could have seen many before a start. Before the FIRST start, from the
ticket's own text and the repository's file list (no model, no new read):

  - `missing`: every file path the ticket names is absent from the default
    branch, and no line that names one asks to create, add, move or rename
    it (a path in another repository's shape says so);
  - `repository`: its `Repository:` line names another repository, or one
    ghosts may not work in;
  - `command`: its "Done when" runs another repository's command
    (groom.other_repo_commands) with no script here;
  - `check`: every command its "Done when" or check lines run is one the
    clean test runner cannot run: a path on one machine only (a venv under
    /tmp, a home directory), or a toolchain this repository has no file of
    (`cargo` with no Cargo.toml, `flutter` with no pubspec.yaml).

Such a ticket waits as `cannot-pass` ("Cannot pass as written") with one
comment, and goes to the lead (VECTOR's unstick class `cannot_pass`, moves
`narrow` or `drop`), never to a writer. And a default branch whose own
checks are red (`about_red` aside: a ticket about that red) holds a first
start as `base-red` until it is green again: a change on it could not pass.
Standard library only.
"""

from __future__ import annotations

import re

from . import controlpaths, orgrule, protected

__all__ = ["cannot_pass", "missing", "wrong_repository", "check_commands", "unrunnable", "about_red", "cannot_comment", "CANNOT_KIND",
           "CANNOT_PHRASE", "BASE_KIND", "TOOLCHAINS", "guarded", "resolve", "named", "refused_paths", "comment_text", "marker", "shape", "stopped_on", "is_stop", "is_too_large", "size_line", "size_table", "size_comment", "overrides", "OVERRIDE", "WAIT_KIND", "PHRASE"]

WAIT_KIND = "needs-file"
PHRASE = "Needs a file opened"

# The work run's own refusals (scripts/work.py `check_bundle`), each naming
# the file it refused.
_REFUSALS = (
    re.compile(r"it changes workflow files \((?P<path>[^)\n]{1,300})\)"),
    re.compile(r"it changes (?P<path>[^\s,]{1,300}), which decides what a ghost may do or reach"),
    re.compile(r"it changes (?P<path>[^\s,]{1,300}) \(`[^`]{1,200}`\), (?:code that decides what a ghost may do|which a person closed for this ticket)"),
    re.compile(r"it changes [^:\n]{1,120}: (?P<path>[^\s]{1,300})\. That is read-only"),
    # The organisation's own rule (agentlib/orgrule.py `refusal`).
    re.compile(r"it changes (?P<path>[^\s,]{1,300}), which [^\n]{1,200}? protects \(`[^`]{1,200}`\): no agent pull request may touch it"),
)


def guarded(path: str, repo: str, control_repo: str, org_rule=None, engine=None) -> tuple[str, bool]:
    """(why this existing file is protected in words, whether an
    `agent-may-edit:` line can open it), or ('', False) for a file a run may
    change freely. The caller checks that the file exists: a new test file is
    never protected. `org_rule`: the company's own rule for agents' pull
    requests (business.yml `org_pr_rule`, agentlib/orgrule.py), whose
    protected paths no line opens. `engine`: whether an engine file
    that no person merges needs no line in this ticket (agentlib/task.py `engine`)."""
    lowered = str(path or "").lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/")
    if controlpaths.workflow_file(lowered):
        return "it is a workflow file, and no ghost run ever changes one (they hold the repository's credentials)", False
    org_hit = orgrule.protected(org_rule, path)
    if org_hit:
        return orgrule.held_why(org_rule, org_hit), False
    if repo.lower() == control_repo.lower():
        if controlpaths.shut(path):
            return "it is in a folder workflows live in, which no line opens (they hold the repository's credentials)", False
        if controlpaths.person_opens(path):
            return "it tells agents how to work: only a person's own `agent-may-edit:` line naming it opens it, and a person merges the change", True
        if controlpaths.guarded_entry(path) and controlpaths.person_closed(path, engine):
            return "a person closed it for this ticket with an `agent-may-not-edit:` line", True
        shut_here = engine is None or bool(controlpaths.ticket_opens(path))
        if controlpaths.control_closed(path) and shut_here:
            return ("it is a closed engine file (it decides who may approve, handles a credential or scores the work): a run may change it only "
                    "when the ticket names that exact file in a counted `agent-may-edit:` line, and it needs two approvals of different model families; "
                    "one that decides who may approve, a person merges after them"), True
        if controlpaths.control_gated(path) and shut_here:
            return ("it is a gated engine path: here a run may change it only when the ticket names it in a counted `agent-may-edit:` line, "
                    "and it merges on two approvals by models of different families"), True
    kind = protected.kind(path, "M")
    if kind == "tests":
        return "it is an existing test file, read-only so that no ghost weakens the tests that judge it", True
    if kind == "test_config":
        return "it is test configuration, read-only for the same reason as the tests", True
    if kind == "steering":
        return "it instructs coding agents, and only a person opens one", True
    return "", False


def resolve(path: str, tree) -> str:
    """The one file on the default branch (`tree`, its paths) that a path a
    ticket names stands for: the path itself, or else the only file whose
    path ends with it (`crates/brodec-warden/tests/media_e2e.rs` for
    `engine/crates/brodec-warden/tests/media_e2e.rs`). '' when there is
    none, or more than one. Added 2026-12-09 after brodec#745: its ticket
    named an existing test file below a folder it left out, the pre-flight
    saw no such file and started it, and the checks refused the run for
    that very file after 46 minutes."""
    path = str(path or "").strip().lstrip("./").lstrip("/")
    if not path or not tree:
        return ""
    if path in tree:
        return path
    found = [p for p in tree if str(p).endswith("/" + path)]
    return found[0] if len(found) == 1 else ""


def named(text: str, repo: str, control_repo: str, exists, opened=(), tree=(), org_rule=None, engine=None) -> list[dict]:
    """The protected files a ticket's own text names, that exist on the
    default branch (`exists(path)`), and that no counted line opens
    (`opened`, the task's globs): [{path, why, openable}]. A named path
    that is not there as written counts as the one file `tree` holds that
    ends with it (`resolve`): the checks judge the real path, and a line
    naming the shorter one opens nothing. A path the company's own rule
    protects (`org_rule`) counts even when it is not there yet: a new file
    in a protected folder (a migration) fails the organisation's check too."""
    from . import groom
    # Paths with a directory (groom.paths_named), and files at the root
    # (`pytest.ini`, `AGENTS.md`, `policy.yml`): only those that exist count.
    root = re.findall(r"(?<![\w/.-])([A-Za-z0-9_][A-Za-z0-9_.-]{0,80}\.[A-Za-z0-9]{1,8})(?![\w/-])", text or "")
    # A workflow file with a space in its name, in backticks (doctorclose.ci_workflow_file reads it too).
    root += re.findall(r"`(\.(?:github|forgejo|gitea)/workflows/[^`\n]+\.ya?ml)`", text or "")
    paths = groom.paths_named(text or "") + root + re.findall(r"\bCODEOWNERS\b", text or "")
    out = []
    for path in dict.fromkeys(paths):
        written = path
        if not exists(path):
            path = resolve(path, tree)
            if not path or not exists(path):
                org_hit = orgrule.protected(org_rule, written) if "/" in written else ""
                if org_hit:
                    out.append({"path": written, "why": orgrule.held_why(org_rule, org_hit), "openable": False})
                continue
        why, openable = guarded(path, repo, control_repo, org_rule, engine)
        if not why:
            continue
        if openable and not controlpaths.person_closed(path, engine) and protected.opens(list(opened), path, repo.lower() == control_repo.lower()):
            continue
        if path != written:
            why = f"{why}; the ticket names it as `{written}`, which is not on the default branch"
        out.append({"path": path, "why": why, "openable": openable})
    return out


# Words that say a file is not to be edited; never a "must not" about what the code does.
# From these on, the clause is about a file left alone; what stands before them still counts.
_LEFT_FROM = re.compile(r"\b(?:without|not|never|no|instead of|rather than)\s+(?:\w+\s+){0,2}?(?:chang|edit|touch|modif|alter)\w*"
                        r"|\bleav(?:e|es|ing)\b(?=.*\b(?:alone|as (?:it|they))\b)", re.I)
_LEFT_WHOLE = re.compile(r"\bun(?:changed|touched|edited|modified)\b"             # "keep it unchanged", "it must not be changed": all of its own part
                         r"|\b(?:not|never)\s+(?:(?:to\s+)?be\s+|get\s+)?(?:changed|touched|edited|modified|altered)\b", re.I)
_NEXT_PART = re.compile(r"\b(?:but|while|then)\b|\band\s+(?=(?:also\s+)?(?:update|change|edit|add|make|let|fix|move|extend|teach|write|have)\b)", re.I)


def wanted(done_when: str) -> str:
    """A "Done when" without its clauses that say a file is left alone
    ("without changing scripts/work.py", "keep it unchanged"): the files the
    rest names are ones it needs."""
    kept = (clause if _LEFT_WHOLE.search(clause) else _LEFT_FROM.split(clause, maxsplit=1)[0] for part in re.split(r"[;,]|[.!?](?=\s|$)", str(done_when or "")) for clause in _NEXT_PART.split(part))
    return "; ".join(part for clause in kept for part in ([clause] if not _LEFT_WHOLE.search(clause) else
                     [p for p in re.split(r"\b(?:and|but|while)\b", clause) if not _LEFT_WHOLE.search(p)]))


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
# "needs a builder" and "... : a builder's" since 3 Dec 2026 (control#1234, #1286).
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
    words (control#886, #892, #934, #1026), and each waited as "blocked on a
    question" for VECTOR when only a builder could move it. Since 3 Dec
    2026 also "needs a builder" and "...: a builder's", and a closed file
    by its name alone when the closed list has one file of that name
    ("sizecheck.py is closed", control#1234)."""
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


def stopped_on(text: str, repo: str, control_repo: str, exists, org_rule=None, engine=None) -> list[dict]:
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
        why, openable = guarded(path, repo, control_repo, org_rule, engine)
        if why and exists(path):
            found.append({"path": path, "why": why, "openable": openable})
    return found


# The first two are work.py's headings over a run's own words; the second since 2026-12-24 (envfit.STOP_HEADING): a run that
# committed nothing and asked for a file got `narrow` or `drop`, never `open`.
_STOP_WORDS = re.compile(r"\A(?:The agent says this cannot be done honestly as asked|The agent stopped without a pull request\. Its reason:)|That is read-only|which no ghost run ever changes|"
                         r"closed to ghosts in the control repository|only when its ticket names it|no agent pull request may touch it|<!-- agent-preflight ")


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
    if first.get("ended"):
        head = "Not started: a file this ticket's work was allowed to change is not open any more, so no run is spent on it"
    lines = [marker(epoch, first["path"]), f"{head}.", ""]
    for b in blocked[:5]:
        lines.append(f"- `{b['path']}`: {b['why']}.")
    lines.append("")
    if vector:
        lines.append("VECTOR, who leads the shift, reads what this ticket needs and why, and either opens that one file for it (the change then "
                     "still needs two approvals of different families to merge, and a person merges one of a file that decides who may approve) or, when the ticket is "
                     "not about that file, re-scopes it so it does "
                     "not need it. Nothing here waits for a founder.")
    elif any(b["openable"] for b in blocked):
        lines.append("Two ways on:")
        lines.append("1. A person on the allowed list adds a comment here with the line `agent-may-edit: <that path>` (exactly that file), "
                     "then takes `agent-ready` off and puts it on again, so the start comes after the comment.")
        lines.append("2. A person makes that part of the change themselves; the ticket then starts as it is.")
    else:
        lines.append("No line opens this file. A person makes that part of the change, or the ticket is narrowed so it does not need it.")
    return "\n".join(lines + _wrong_hold(sibling))


# ------------------------------------------------- cannot pass as written (2026-12-09)

CANNOT_KIND = "cannot-pass"
CANNOT_PHRASE = "Cannot pass as written"
BASE_KIND = "base-red"

# A line that names a path and asks for it to be made: the file is new, not missing.
_CREATES = re.compile(r"\b(?:adds?|adding|added|creat(?:e|es|ed|ing)|new|writes?|writing|introduc(?:e|es|ing)|mak(?:e|es|ing)|generat(?:e|es|ing)|"
                      r"scaffold(?:s|ing)?|mov(?:e|es|ed|ing)|renam(?:e|es|ed|ing)|split(?:s|ting)?|cop(?:y|ies|ying)|extract(?:s|ing)?|"
                      r"port(?:s|ing)?|becomes?|was|were|deleted|removed)\b", re.I)
# Paths that are never a repository's own files (a stack trace's, a build's), and web addresses.
_NOT_OURS = re.compile(r"(?:^|/)(?:site-packages|dist-packages|node_modules|\.venv|venv|target|build|dist|__pycache__|\.git)/")
_DOMAIN = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|ai|dev|app|co|gov|edu|me|so|sh|xyz|cloud|run|tv)$", re.I)


def missing(text: str, exists, others=(), tree=()) -> list[dict]:
    """The files a ticket names, when EVERY one is absent from the default
    branch (`exists(path)`: True, False, or None when the file list was not
    read) and no line naming one asks to make it (`_CREATES`): [{path,
    why}]. [] when any named file exists (the ticket is about this
    repository), when the list was not read, or when it names none: only a
    ticket that is certainly aimed at files that are not there. `others`:
    the other repositories' names, to say a path looks like one of theirs."""
    paths = [p for p in _paths(text) if not _NOT_OURS.search(p) and not _DOMAIN.match(p.split("/", 1)[0])]
    if not paths:
        return []
    lines = str(text or "").split("\n")
    out = []
    for path in paths:
        there = exists(path)
        if there is None or there or resolve(path, tree):
            return []                                    # there, under a folder the ticket left out (`resolve`)
        if any(_CREATES.search(line) for line in lines if path in line):
            return []
        first = path.split("/", 1)[0].casefold()
        other = next((o for o in others if str(o).casefold() == first), "")
        out.append({"path": path, "why": "it is not on the default branch" + (f", and it looks like a file of {other}, another repository" if other else "")})
    return out


def _paths(text: str) -> list:
    from . import groom
    return groom.paths_named(text)


_REPO_LINE = re.compile(r"(?im)^[ \t>*_-]*Repository:\s*`?(?:[A-Za-z0-9._-]{1,100}/)?([A-Za-z0-9._-]{0,99}[A-Za-z0-9_-])`?\s*\.?\s*$")


def wrong_repository(text: str, repo: str, workable, org: str = "") -> str:
    """Why the ticket's own `Repository:` line puts it outside this
    repository, or '': another repository ghosts work in (a run here works
    in `repo` only), or one they may not work in at all."""
    found = _REPO_LINE.search(str(text or ""))
    if not found:
        return ""
    named = found.group(1)
    if named.casefold() in (repo.casefold(), str(org or "").casefold()):
        return ""
    if named.casefold() in {str(w).casefold() for w in workable}:
        return f"its `Repository:` line names {named}, another repository, and a run here works in {repo} only"
    return f"its `Repository:` line names {named}, which is not a repository ghosts may work in"


# The programs a "Done when" check may run that need a toolchain, and the
# file a repository has when it uses that toolchain. The clean test runner
# (work.yml's tests job) sets up only what the checkout's files ask for
# (control#2118: Go with go.mod, Node with package.json); a check whose
# toolchain this repository has no file of cannot run there, or anywhere a
# change to this repository is judged. Keep in step with the tests job.
TOOLCHAINS = {
    "cargo": ("Cargo.toml",), "rustc": ("Cargo.toml",), "rustup": ("Cargo.toml", "rust-toolchain.toml", "rust-toolchain"),
    "flutter": ("pubspec.yaml",), "dart": ("pubspec.yaml",),
    "go": ("go.mod",), "gofmt": ("go.mod",),
    "node": ("package.json",), "npm": ("package.json",), "npx": ("package.json",), "pnpm": ("package.json", "pnpm-lock.yaml"),
    "yarn": ("package.json",), "corepack": ("package.json",),
    "helm": ("Chart.yaml",), "uv": ("pyproject.toml", "uv.lock"), "poetry": ("pyproject.toml",),
    "gradle": ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"), "./gradlew": ("gradlew",),
    "mvn": ("pom.xml",), "swift": ("Package.swift",), "terraform": (".tf",), "tofu": (".tf",),
}
# Programs every runner has: enough to know a backticked span is a command.
_PLAIN = {"python3", "python", "bash", "sh", "git", "jq", "make", "test", "grep", "pytest", "diff", "cmp", "ls", "cat", "curl"}
_ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
_ONE_MACHINE = re.compile(r"(?:^|[\s=:'\"(])((?:/tmp|/home|/Users|/root|/mnt|~|\$HOME|\$\{HOME\})/[^\s'\"`;|&)]*)")
_TICKED = re.compile(r"`([^`\n]{2,300})`")
_SEGMENTS = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")


def _programs(command: str) -> list[str]:
    """The program each part of a shell line runs (`a && b | c`), after its
    environment words, `cd <dir>`, `env`, `sudo` and `time`."""
    out = []
    for part in _SEGMENTS.split(command.strip()):
        words = part.split()
        while words and (_ENV.match(words[0]) or words[0] in ("env", "sudo", "time", "exec", "command")):
            words = words[1:]
        if not words or words[0] == "cd":
            continue
        out.append(words[0])
    return out


def check_commands(text: str) -> list[str]:
    """The shell lines a ticket's "Done when" and its check lines run: each
    backticked span there (and a check line's own words when it has none)
    whose program is one this module knows, or that names a path on one
    machine. The words a person wrote; nothing here runs them."""
    from . import groom
    fields = groom.parse_text("", str(text or ""))
    said = groom.acceptance(fields)
    spans = _TICKED.findall(said) or [m.group(1) for m in groom._CHECK_LINE.finditer(fields.get("plain") or "")]
    out = []
    for span in spans:
        span = span.strip().strip("`").strip()
        programs = _programs(span)
        if not programs:
            continue
        if any(p in TOOLCHAINS or p in _PLAIN for p in programs) or (_ONE_MACHINE.search(span) and len(span.split()) > 1):
            if span not in out:
                out.append(span)
    return out


def unrunnable(command: str, tree) -> str:
    """Why the clean test runner cannot run this line, or '' when it can
    (or this module cannot tell: an unknown program is given the benefit
    of the doubt). `tree`: the repository's file paths on its default
    branch."""
    machine = _ONE_MACHINE.search(command)
    if machine:
        return f"`{command}` runs `{machine.group(1)}`, a path on one machine only, which the clean test runner does not have"
    names = {str(p).rsplit("/", 1)[-1] for p in tree}
    for program in _programs(command):
        markers_ = TOOLCHAINS.get(program)
        if markers_ and not any(m in names or (m.startswith(".") and any(n.endswith(m) for n in names)) for m in markers_):
            return f"`{command}` needs `{program}`, and this repository has no {' or '.join(markers_)}, so the test runner sets none up"
    return ""


def cannot_pass(text: str, repo: str, exists, tree, workable=(), org: str = "", control: str = "") -> list[dict]:
    """Every reason, in code, a ticket cannot pass as written, before its
    first start: [{kind, path, why}] (`kind` missing, repository, command,
    check). `exists(path)`: the default branch holds it (None: not read);
    `tree`: its file paths ([] when not read: no check is judged on it)."""
    from . import groom
    text = str(text or "")
    out = []
    wrong = wrong_repository(text, repo, workable, org)
    if wrong:
        out.append({"kind": "repository", "path": "", "why": wrong})
    others = [w for w in workable if str(w).casefold() != repo.casefold()]
    for found in missing(text, exists, others, tree)[:5]:
        out.append({"kind": "missing", **found})
    foreign = [f for f in groom.other_repo_commands(groom.parse_text("", text), repo, control) if not f["run"]]
    if foreign:
        out.append({"kind": "command", "path": "", "why": groom.other_repo_words(foreign, repo).split(";", 1)[0]})
    commands = check_commands(text)
    if commands and tree:
        why = [unrunnable(c, tree) for c in commands]
        if all(why):
            out += [{"kind": "check", "path": "", "why": w} for w in why[:3]]
    return out


_RED_WORDS = re.compile(r"\b(?:red|failing|fails|failed|broken|flaky|CI|checks?|workflow|build)\b", re.I)


def about_red(text: str, failed) -> bool:
    """Is this ticket about the red default branch itself (it names a
    failed check, or speaks of failing checks or CI)? Then it starts: it
    may be the fix."""
    text = str(text or "")
    if any(str(name).casefold() in text.casefold() for name in failed or () if len(str(name)) >= 3):
        return True
    return bool(_RED_WORDS.search(text))


_WHAT = {"missing": "a file it names", "repository": "where it is filed", "command": "its Done-when", "check": "its check"}


def cannot_comment(found: list[dict], epoch: str, vector: bool = False) -> str:
    """The one comment a ticket held as `cannot-pass` gets: each reason in
    plain words, and the ways on."""
    lines = [marker(epoch, "cannot-pass"), "Not started: as written, a ghost could not pass it, so no run is spent on it.", ""]
    for f in found[:6]:
        lines.append(f"- {_WHAT.get(f['kind'], f['kind'])}: " + (f"`{f['path']}`: " if f.get("path") else "") + f"{f['why']}.")
    lines.append("")
    if vector:
        lines.append("VECTOR, who leads the shift, narrows it to what can pass here (the right file, repository or check) or closes it "
                     "with the reason. It is not handed to a writer until then.")
    else:
        lines.append("A person narrows the text to what can pass here (the right file, repository or check), then takes `agent-ready` off and "
                     "puts it on again; or closes it.")
    return "\n".join(lines + _wrong_hold())
