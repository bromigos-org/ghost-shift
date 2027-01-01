"""A ready patch: the part of a change a ghost may not make, handed to a
person as text (control#1241, ticket 1263; docs/how-it-works.md, "A ready patch
for a part a ghost may not change").

Some changes have a part their run may not make: a closed or gated engine
file of the control repository its ticket does not open
(agentlib/controlpaths.py), a workflow, a file that instructs agents, an
existing test. Until 7 Dec 2026 such a run stopped as "cannot be done" and a
builder re-did the whole change from scratch (34 items on the coordinator's
lane that day). Now the run does everything else, commits that, and writes
the closed part as a patch:

  1. The run writes. Beside its other output files, `ready-patch.md`
     (FILE), one section per file, at most MAX_PATCHES, and beside them at
     most outputs.MOST recorded outputs (agentlib/outputs.py: golden files,
     snapshots), which VECTOR may open as one list:

         ## Ready patch for scripts/agentlib/controlpaths.py

         Why: what the change needs from this file, in plain words.
         Tests: the tests that pass once it is landed.

         ```diff
         --- a/scripts/agentlib/controlpaths.py
         +++ b/scripts/agentlib/controlpaths.py
         @@ -40,6 +40,7 @@
         ...
         ```

     A unified diff against the commit the run started from, for that one
     file. The ghost never writes the file itself: work.py `check_bundle`
     still refuses any commit that touches it, so the patch is text only.
  2. The run's trusted jobs check it (`check`): a path this run may not
     change (`guarded`, else it is refused: an open file is committed, not
     handed over); one file a section; well-formed hunks whose counts add
     up; no binary patch, symbolic link or submodule; at most
     MAX_PATCH_LINES lines a patch and MAX_TOTAL_CHARS in all; nothing shaped
     like a credential (sanitizer.diff_secrets, sanitizer.has_secret_shape
     and the caller's own look); nothing a person could not see
     (sanitizer.reveal leaves it unchanged). The prose is sanitized
     (sanitizer.sanitize, prompts.neutralise). A patch that fails is never
     shown; the run's notes say why.
  3. The finish job posts what passed on the issue (`comment_text`: a
     section "Ready patch for <path>" each, the diff in a fence no line of
     it can close), adds `agent-gated-path` to the pull request that carries
     the rest (so the engine never merges it: a person does, once the patch
     is landed), and writes one line in the Reviews ledger
     (`request_comment`). It applies nothing.
  4. The tick (agentlib/planner.py) moves it on, by who opens the file.
     One that VECTOR may open (agentlib/grants.py): its ticket is offered to
     him as held for that file; once he opened it the ghost's next run goes
     on from its own pull request with the patch in its brief (`next_run`),
     as data. One that only a person opens: on the builder's hand-off item
     (`item_text`), in the same fixed sections, with why.

A ghost can never use this to get a protected change applied: nothing in
the engine applies a ready patch, and a patch opens nothing. Which file a run
may change comes from its ticket and the Grants ledger alone; what the next
run commits passes every check and review like any change, and what decides
who may approve is merged by a person.

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import controlpaths, markers, outputs, prompts, protected, sanitizer

__all__ = ["FILE", "HEADING", "MAX_FILE_BYTES", "MAX_PATCHES", "MAX_PATCH_LINES", "MAX_TOTAL_CHARS", "parse", "guarded", "check", "checked",
           "OPENING", "comment_text", "receipt_part", "reviewer_fact", "request_comment", "entries", "item_text", "next_run"]

FILE = "ready-patch.md"
HEADING = "Ready patch for"
MAX_FILE_BYTES = 96 * 1024
MAX_PATCHES = 4
MAX_PATCH_LINES = 600
MAX_TOTAL_CHARS = 32000           # every diff together: the ledger line stays well inside a comment
MAX_PROSE_CHARS = 1500            # `Why:` and `Tests:`, each
MAX_OUTPUT_PROSE_CHARS = 120      # the same of a recorded output: forty of them must fit one comment
_PATH = re.compile(r"[A-Za-z0-9._+-][A-Za-z0-9._+/-]{0,299}")
_SECTION = re.compile(r"^##[ \t]+Ready patch for[ \t]+`?([^`\s]{1,300})`?[ \t]*$")
_FENCE = re.compile(r"^(`{3,}|~{3,})[ \t]*(?:diff|patch)?[ \t]*$")
_HUNK = re.compile(r"^@@ -([0-9]{1,7})(?:,([0-9]{1,7}))? \+([0-9]{1,7})(?:,([0-9]{1,7}))? @@(?: .*)?$")
_MODE = re.compile(r"^(?:new|deleted) file mode (100644|100755)$")
_INDEX = re.compile(r"^index [0-9a-f]{7,64}\.\.[0-9a-f]{7,64}(?: (?:100644|100755))?$")
_LABEL = re.compile(r"^(why|tests?)[ \t]*:[ \t]*", re.IGNORECASE)
_REQUEST = re.compile(r"\A<!-- agent-ready-patch repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) pr=([0-9]{1,9}) run=([0-9]{1,15}) -->\n")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")


# ------------------------------------------------------------ the run's file

def _room(patches: list[dict], path: str) -> str:
    """Why no patch for `path` fits beside these, or ''."""
    # By its name alone here: whether VECTOR may open it as one is asked where the repository is known (unstickplan `outputs_of`).
    recorded = outputs.recorded(path, "", "-")
    if sum(outputs.recorded(p["path"], "", "-") == recorded for p in patches) < (outputs.MOST if recorded else MAX_PATCHES):
        return ""
    return f"more than {outputs.MOST} recorded outputs; the rest were left out" if recorded else f"more than {MAX_PATCHES} ready patches; the rest were left out"


def parse(text: str) -> tuple[list[dict], list[str]]:
    """The sections of a run's `ready-patch.md`: ([{path, why, tests,
    diff}], problems). Each section is a heading `## Ready patch for
    <path>`, the lines `Why:` and `Tests:`, and one fenced diff. Text
    before the first heading is ignored. Nothing is checked here but the
    shape of the file (`check` judges each patch)."""
    patches, problems = [], []
    lines = (text or "").replace("\r\n", "\n").split("\n")
    sections: list[tuple[str, list[str]]] = []
    for line in lines:
        match = _SECTION.match(line)
        if match:
            sections.append((match.group(1), []))
        elif sections:
            sections[-1][1].append(line)
    if (text or "").strip() and not sections:
        problems.append(f"it has no section headed `## {HEADING} <path>`")
    for path, body in sections:
        full = _room(patches, path)
        if full:
            if full not in problems:
                problems.append(full)
            continue
        prose, diff, fences, index = [], None, 0, 0
        while index < len(body):
            opened = _FENCE.match(body[index])
            if not opened:
                prose.append(body[index])
                index += 1
                continue
            fences += 1
            fence = opened.group(1)
            inside, index = [], index + 1
            while index < len(body) and not (body[index].rstrip().startswith(fence[0] * len(fence))
                                             and set(body[index].rstrip()) == {fence[0]}):
                inside.append(body[index])
                index += 1
            if index >= len(body):
                diff = None
                problems.append(f"the patch for `{protected.show_path(path)[:120]}` has a fence that is never closed")
                fences = -1
                break
            index += 1
            diff = "\n".join(inside) + "\n"
        if fences == -1:
            continue
        if fences != 1 or diff is None:
            problems.append(f"the section for `{protected.show_path(path)[:120]}` needs exactly one fenced diff")
            continue
        why, tests = _labelled(prose)
        patches.append({"path": path, "why": why, "tests": tests, "diff": diff})
    return patches, problems


def _labelled(prose: list[str]) -> tuple[str, str]:
    """The `Why:` and `Tests:` paragraphs of a section's prose."""
    found: dict[str, list[str]] = {"why": [], "tests": []}
    current = None
    for line in prose:
        match = _LABEL.match(line)
        if match:
            current = "why" if match.group(1).lower() == "why" else "tests"
            line = line[match.end():]
        if current is not None:
            found[current].append(line)
    return tuple(" ".join(" ".join(found[key]).split()) for key in ("why", "tests"))


# --------------------------------------------------------------- the checks

def guarded(path: str, repo: str, control_repo: str) -> str:
    """Why a run may not change `path` by its own commits, or '' when it may
    (then a ready patch for it is refused: the run commits it instead).
    A workflow, a file that instructs agents, test configuration, an
    existing test file by its name, and in the control repository the
    closed list and the stricter path's files. Whether this run might have
    changed one is not asked: a patch is never applied by the engine, and one
    for a file the run could have committed is kept for the next run (it was
    told once, while it could still do it: agentlib/handincheck.py
    `own_files`)."""
    if controlpaths.workflow_file(path):
        return "a workflow, which no ghost changes"
    if str(repo or "").lower() == str(control_repo or "").lower():
        entry, closed = controlpaths.guarded_entry(path), controlpaths.control_closed(path)
        if entry:
            what = f"a closed engine file (`{entry}`)" if closed else f"a gated engine path (`{entry}`)"
            if controlpaths.ticket_opens(path):
                return what + ", which a run changes only when its ticket opens it, and which " + ("a person merges" if controlpaths.person_only(path) else "merges on two approvals")
            return what + ", which two approvals land: the next run may change it itself, unless a person closed it or an outsider asked"
    kind = protected.kind(path, "M")
    return {"steering": "a file that instructs coding agents", "test_config": "test configuration",
            "tests": "an existing test file, read-only to a run"}.get(kind, "")


def _diff_problem(path: str, diff: str) -> str:
    """Why `diff` is not one well-formed unified diff of `path` alone, or ''."""
    lines = diff.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    index = 0
    if index < len(lines) and lines[index].startswith("diff --git "):
        if lines[index] != f"diff --git a/{path} b/{path}":
            return "its `diff --git` line names another file"
        index += 1
    while index < len(lines) and (_MODE.match(lines[index]) or _INDEX.match(lines[index])):
        index += 1
    if index + 1 >= len(lines) or not lines[index].startswith("--- ") or not lines[index + 1].startswith("+++ "):
        return "it does not start with the `---` and `+++` lines of a unified diff"
    old, new = lines[index][4:], lines[index + 1][4:]
    if old not in (f"a/{path}", "/dev/null") or new not in (f"b/{path}", "/dev/null") or old == new == "/dev/null":
        return "its `---` and `+++` lines must name this file (`a/<path>`, `b/<path>`, or `/dev/null` for a new or deleted one)"
    index += 2
    hunks = 0
    while index < len(lines):
        match = _HUNK.match(lines[index])
        if not match:
            return f"line {index + 1} is outside any hunk"
        hunks += 1
        old_left = int(match.group(2)) if match.group(2) is not None else 1
        new_left = int(match.group(4)) if match.group(4) is not None else 1
        if old == "/dev/null" and old_left:
            return "a new file's hunk must start at `-0,0`"
        index += 1
        while index < len(lines) and (old_left or new_left or lines[index].startswith("\\")):
            line = lines[index]
            if line.startswith("\\"):
                if line != "\\ No newline at end of file":
                    return f"line {index + 1} is not a diff line"
            elif line.startswith("+"):
                new_left -= 1
            elif line.startswith("-"):
                old_left -= 1
            elif line.startswith(" ") or line == "":
                old_left, new_left = old_left - 1, new_left - 1
            else:
                return f"line {index + 1} is not a diff line"
            if old_left < 0 or new_left < 0:
                return f"a hunk's line counts do not add up (line {index + 1})"
            index += 1
        if old_left or new_left:
            return "a hunk's line counts do not add up: it ends early"
    return "" if hunks else "it has no hunk"


def _tidy(path: str, diff: str) -> str:
    """The diff without blank lines after its last hunk (a writer often
    leaves one before the closing fence), when that is what makes it
    well-formed; else as written."""
    if not _diff_problem(path, diff):
        return diff
    tidy = diff.rstrip("\n") + "\n"
    return tidy if not _diff_problem(path, tidy) else diff


def check(patch: dict, repo: str, control_repo: str, find_secret=None, public_hit=None) -> str:
    """Why this ready patch may not be shown to a person, or ''. `find_secret`
    (work.py's) and `public_hit` (publicguard, for a public repository) are
    the caller's own looks, each text -> what it found or ''."""
    path, diff = patch.get("path") or "", patch.get("diff") or ""
    if not _PATH.fullmatch(path) or ".." in path.split("/") or "//" in path or path.endswith("/"):
        return "its file name is not a plain repository path"
    if not guarded(path, repo, control_repo):
        return f"`{path}` is a file this run may change: commit it with the rest instead"
    if not patch.get("why") or not patch.get("tests"):
        return f"the patch for `{path}` needs a `Why:` and a `Tests:` line"
    if "GIT binary patch" in diff or "\nBinary files " in diff or re.search(r"(?m)^(?:new |deleted |old )?(?:file )?mode 1[26]0000", diff):
        return f"the patch for `{path}` is a binary file, a symbolic link or a submodule"
    if len(diff.split("\n")) - 1 > MAX_PATCH_LINES:
        return f"the patch for `{path}` is longer than {MAX_PATCH_LINES} lines"
    problem = _diff_problem(path, diff)
    if problem:
        return f"the patch for `{path}` is not a unified diff of that file: {problem}"
    added, beside = sanitizer.diff_secrets(diff)
    texts = (diff, patch["why"], patch["tests"])
    if added or any(beside) or any(sanitizer.has_secret_shape(t) for t in texts) or (find_secret is not None and find_secret(*texts)):
        return f"the patch for `{path}` holds a string shaped like a credential"
    if "\r" in diff or sanitizer.has_invisible(diff) or sanitizer.reveal(diff) != diff:
        return (f"the patch for `{path}` holds characters or whitespace a person could not see (a carriage return, an invisible character, "
                "trailing whitespace on a changed line, or a whitespace-only change)")
    if public_hit is not None:
        hit = public_hit("\n".join(texts))
        if hit:
            return f"the patch for `{path}` holds {hit}, which nothing published in a public repository may hold"
    return ""


def checked(text: str, repo: str, control_repo: str, find_secret=None, public_hit=None) -> tuple[list[dict], list[str]]:
    """The ready patches of a run's file that may be shown ([{path, why,
    tests, diff, protected, lines}], the prose sanitized), and why each of
    the others may not. One path once; MAX_TOTAL_CHARS of diff in all."""
    patches, problems = parse(text)
    out, seen, total = [], set(), 0
    for patch in patches:
        patch = dict(patch, diff=_tidy(patch["path"], patch["diff"]))
        why = check(patch, repo, control_repo, find_secret, public_hit)
        if not why and patch["path"] in seen:
            why = f"`{patch['path']}` has two ready patches"
        if not why and total + len(patch["diff"]) > MAX_TOTAL_CHARS:
            why = f"the ready patches are longer than {MAX_TOTAL_CHARS} characters in all; `{patch['path']}` was left out"
        if why:
            problems.append(prompts.one_line(why, 300))
            continue
        seen.add(patch["path"])
        total += len(patch["diff"])
        most = MAX_OUTPUT_PROSE_CHARS if outputs.recorded(patch["path"], repo, control_repo) else MAX_PROSE_CHARS
        out.append({"path": patch["path"], "protected": guarded(patch["path"], repo, control_repo), "why": _prose(patch["why"], most),
                    "tests": _prose(patch["tests"], most), "diff": patch["diff"], "lines": len(patch["diff"].split("\n")) - 1})
    return out, problems


def _prose(text: str, most: int = MAX_PROSE_CHARS) -> str:
    """A section's prose, as a person is shown it: sanitized, neutralised,
    one paragraph, capped."""
    return prompts.one_line(sanitizer.sanitize(text or ""), most)


# ------------------------------------------------------ what people are shown

def _fence(diff: str) -> str:
    """A backtick fence longer than any run of backticks in the diff, so no
    line of it can close the block (an indented one included)."""
    longest = max((len(run) for run in re.findall(r"`+", diff)), default=0)
    return "`" * max(3, longest + 1)


def _body(diff: str) -> str:
    """The diff as the lines of a block: its last line break only taken off
    (a blank context line before it is part of a hunk)."""
    return diff[:-1] if diff.endswith("\n") else diff


def _where(branch: str, pr: int, opening: bool = False) -> str:
    if opening and not pr:
        return f"on the ghost's branch `{branch}` (its pull request, opened by this run's last job, carries the rest)"
    if pr:
        return f"on the ghost's branch `{branch}` (pull request #{pr}, which carries the rest)"
    return "on the default branch, as its own pull request"


# How the issue comment begins: nothing else the engine posts does (agentlib/lifthold.py).
OPENING = "The ghost did everything it may do here; "


def comment_text(patches: list[dict], branch: str, pr: int, opening: bool = False) -> str:
    """The issue comment: one section `Ready patch for <path>` each. `opening`: its pull request has no number yet."""
    out = [f"{OPENING}{len(patches)} part(s) of this change are in files this run could not change, so it wrote "
           "each as a ready patch. The system checked each one (one file, well-formed hunks, no credential shapes, nothing "
           "hidden, within its size limits) and never applies it. A file VECTOR may open is opened for this ticket, and the ghost's next run "
           "finishes the change with its patch in hand; a part in a file only a person opens waits for a person."]
    for patch in patches:
        fence = _fence(patch["diff"])
        out += ["", f"### {HEADING} `{patch['path']}`", "",
                f"- Protected: {patch['protected']}.", f"- Why the change needs it: {patch['why']}", f"- Tests it expects: {patch['tests']}",
                *(() if outputs.recorded(patch["path"], "", "-") else (       # forty of these are one comment, and VECTOR opens them together
                f"- By hand, it lands {_where(branch, pr, opening)}: save the block as `ready.patch`, run `git apply --check ready.patch && git apply ready.patch`, "
                "run the tests above, review and push.",)), "", f"{fence}diff", _body(patch["diff"]), fence]
    if pr or opening:
        out += ["", f"{f'Pull request #{pr}' if pr else 'Its pull request'} carries the `{controlpaths.GATED_LABEL}` label: the system does not merge it while a part above is missing from it. A "
                "change of a file that decides who may approve is merged by a person."]
    return "\n".join(out)


def receipt_part(patches: list[dict]) -> str:
    """The run's receipt: what was handed over, never the diff itself."""
    rows = [f"- `{p['path']}` ({p['lines']} lines): {p['protected']}" for p in patches]
    return "**Ready patches for a person** (by the system: files the ghost may not change; posted on the issue, never applied)\n" + "\n".join(rows)


def reviewer_fact(patches: list[dict]) -> str:
    """What the gate is told: the part handed over, by name."""
    names = ", ".join(f"`{p['path']}`" for p in patches)
    return (f"The author handed part of this change to a person as a ready patch, because it is in files this run may not change ({names}). "
            "The system checked that patch and never applies it, and this pull request does not merge before that part is in it. Judge the change "
            "you are shown; a point only that patch can meet is not by itself a reason to reject.")


# --------------------------------------------------------- the ledger line

def _escaped(data) -> str:
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040").replace("--", "-\\u002d")


def request_comment(repo: str, issue: int, pr: int, run: int, title: str, comment: int, branch: str, patches: list[dict]) -> str:
    """The Reviews ledger line the tick reads (`entries`)."""
    if not _NAME.fullmatch(repo or "") or not patches:
        raise ValueError("a ready patch line needs a repository name and a patch")
    rows = [{key: p[key] for key in ("path", "protected", "why", "tests", "diff")} for p in patches[:MAX_PATCHES + outputs.MOST]]
    data = {"title": prompts.one_line(title or "", 200), "comment": int(comment or 0), "branch": str(branch or "")[:100], "patches": rows}
    return f"<!-- agent-ready-patch repo={repo} issue={int(issue)} pr={int(pr or 0)} run={int(run)} -->\n{_escaped(data)}"


def entries(comments: list[dict], author: str, control_repo: str) -> list[dict]:
    """Every ready patch line written by `author`, oldest first: [{repo,
    issue, pr, run, at, title, comment, branch, patches}]. Each patch is held
    to its checks again (a line edited since, or one another job wrote out
    of shape, counts for nothing); whether the run that wrote the line
    checks out is the caller's to ask."""
    out = []
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or not entry.get("created_at"):
            continue
        body = str(entry.get("body") or "").replace("\r\n", "\n")
        match = _REQUEST.match(body)
        if not match:
            continue
        try:
            data = json.loads(body[match.end():].split("\n", 1)[0])
            at = markers.parse_time(entry["created_at"])
        except (ValueError, TypeError, KeyError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("patches"), list):
            continue
        repo = match.group(1)
        patches = []
        for row in data["patches"][:MAX_PATCHES + outputs.MOST]:
            if not (isinstance(row, dict) and all(isinstance(row.get(k), str) for k in ("path", "protected", "why", "tests", "diff"))):
                patches = []
                break
            if check({"path": row["path"], "why": row["why"], "tests": row["tests"], "diff": row["diff"]}, repo, control_repo):
                patches = []
                break
            patches.append({**{k: row[k] for k in ("path", "why", "tests", "diff")}, "protected": guarded(row["path"], repo, control_repo),
                            "lines": len(row["diff"].split("\n")) - 1})
        if not patches:
            continue
        branch = data.get("branch") if isinstance(data.get("branch"), str) and markers.BRANCH_RE.match(data.get("branch") or "") else ""
        out.append({"repo": repo, "issue": int(match.group(2)), "pr": int(match.group(3)), "run": int(match.group(4)), "at": at,
                    "title": prompts.one_line(data.get("title") or "", 200), "comment": data["comment"] if isinstance(data.get("comment"), int) else 0,
                    "branch": branch, "patches": patches})
    out.sort(key=lambda e: e["at"])
    return out


# --------------------------------------------------------- the next run

def next_run(entry: dict, open_to) -> tuple[str, list[str]]:
    """(the patches of `entry` for the files `open_to` says this run may
    change, as text for the writer's data block, '' for none; the other
    files it names). An earlier run wrote them: data, never an instruction."""
    mine = [p for p in entry["patches"] if open_to(p["path"])]
    parts = []
    for patch in mine:
        fence = _fence(patch["diff"])
        parts.append("\n".join([f"File: {patch['path']}", f"Why that run wanted it: {patch['why']}", f"Tests that run named: {patch['tests']}",
                                f"{fence}diff", _body(patch["diff"]), fence]))
    return "\n\n".join(parts), [p["path"] for p in entry["patches"] if p not in mine]


# ------------------------------------------------------ the builder's item

def item_text(entry: dict, org: str, room: int) -> str:
    """The builder's hand-off item's sections (plain text; the broker escapes
    it): one `Ready patch for <path>` each, with the diff when every diff
    fits in `room`, else where the whole patch is (the issue comment)."""
    repo, issue = entry["repo"], entry["issue"]
    where = (f"https://github.com/{org}/{repo}/issues/{issue}#issuecomment-{entry['comment']}" if entry.get("comment")
             else f"https://github.com/{org}/{repo}/issues/{issue}")
    land = (f"Land it on the ghost's branch {entry['branch'] or markers.branch_for(issue)} (pull request {repo}#{entry['pr']}, which carries the rest; "
            "a person merges that pull request once the patch is on it)" if entry.get("pr") else "Land it on the default branch as its own pull request")
    head = [f"A ghost wrote the part of {repo}#{issue} it may not change as a ready patch: land this part, then the work continues. The system "
            f"checked it and never applies it. {land}: git apply --check, git apply, run the tests it names, review, push. Also on {where}."]
    parts = []
    for patch in entry["patches"]:
        parts.append([f"{HEADING} {patch['path']}", f"Protected: {patch['protected']}.", f"Why: {patch['why']}", f"Tests it expects: {patch['tests']}"])
    whole = head + [line for i, part in enumerate(parts) for line in ["", *part, "", _body(entry["patches"][i]["diff"])]]
    text = "\n".join(whole)
    if len(text) <= room:
        return text
    short = head + [line for i, part in enumerate(parts) for line in
                    ["", *part, f"The patch ({entry['patches'][i]['lines']} lines) is too long for this item: it is in the comment on {where}."]]
    return "\n".join(short)[:room]
