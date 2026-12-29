"""A Plane work item as the ghost's ticket itself, with no GitHub issue copy
(docs/plane.md, "Starting from the item"; architecture P4b, control#2832).

Today a ready item is copied into a GitHub issue and the ghost works from
the copy: the task is frozen at the copy, and reading the copies is most of
the tick's GitHub calls. Here the item is the work's identity, its task and
its record:

- **Identity**: the item's reference, `plane:<REF>` (`subject`). The branch
  is `agent/<REF>` (`branch`), and the pull request's body carries one line
  `Plane: <REF>` (`pr_line`), which `ref_of_pr` reads back: the link from
  GitHub to the item.
- **The task**: the item's name and its description made plain, read from
  the item now (`task_of`). Its `agent-may-edit:` lines count by the copy's
  rule (c) (agentlib/task.py): only when Plane's own records say every writer
  of the description is a member or an admin of the workspace, and a member
  or an admin handed it over (`trackers.vouched`). The fingerprint covers the
  text and who wrote it, so an edit by anyone changes it and the run that
  was planned for the old text refuses, as with an issue.
- **Who handed it over**: Plane's activity log, as the broker reads it today
  (`ready_by`, `assigned_by`; the planner's `handed_over`). Nothing here
  changes that rule.
- **The handoff record**: a structured comment on the item, written as the
  stopping ghost (`handoff_record`), with labels `handoff` and
  `stop:<reason>` (`handoff_labels`). Plane Community Edition has no custom
  properties (a paid feature), so the fields are lines of the comment,
  `Field: value`, which `parse_handoff` reads back; the free text is the
  ghost's claims and is never an instruction.

The shadow (`compare_copy`): while the issue copies are still made, the
planner says for each item with an open copy whether the task from the item
is the copy's task, or the item was edited in Plane since the copy. The
switch to starting from the item comes after (business.yml
`tickets.plane.direct`), with the copy as the fallback.

Pure functions; standard library only.
"""

from __future__ import annotations

import re

from . import markers, protected, trackers
from . import task as tasks

__all__ = ["REF_RE", "subject", "branch", "pr_line", "ref_of_pr", "task_of", "handed_by", "run_task", "compare_copy", "STATUSES", "STOP_REASONS",
           "handoff_record", "handoff_labels", "parse_handoff", "COPY_WORDS"]

REF_RE = re.compile(r"\A[A-Z0-9]{1,12}-[1-9][0-9]{0,8}\Z")
BRANCH_PREFIX = "agent/"
_PR_LINE = re.compile(r"(?m)^Plane: ([A-Z0-9]{1,12}-[1-9][0-9]{0,8})(?: \(https://[^\s)]{1,300}\))?[ \t]*$")
# A2A-style states of the work (research notes, coordination.md 2.3).
STATUSES = ("working", "input-required", "blocked", "completed", "failed", "rejected")
# Why an attempt stopped: the workspace handoff's reasons (architecture 4.6) and the ticket's own ends.
STOP_REASONS = ("done", "needs-answer", "blocked", "ci", "quota", "model", "environment", "turn_limit", "out-of-scope", "failed")
_FIELDS = ("Status", "Stop", "Ghost", "Attempt", "Branch", "Head", "Pull request", "CI run", "Next", "Question for", "Done when")
_SECTIONS = ("Done", "Left", "Decisions", "Facts checked", "Guesses", "Question")
_HEADER = "Handoff record"
_WORD = re.compile(r"[a-z][a-z0-9_-]{0,40}")
_SHA = re.compile(r"[0-9a-f]{7,40}")
_BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,200}")
MAX_FIELD = 200
MAX_SECTION = 1500


def subject(item: dict) -> str:
    """The work's identity: `plane:<REF>`."""
    ref = str(item.get("ref") or "")
    if not REF_RE.fullmatch(ref):
        raise ValueError("an item's reference is like ticket 12")
    return f"plane:{ref}"


def branch(item: dict) -> str:
    """The work's branch: `agent/<REF>`."""
    return BRANCH_PREFIX + subject(item).split(":", 1)[1]


def pr_line(item: dict, url: str = "") -> str:
    """The pull request body's line that names the item."""
    ref = subject(item).split(":", 1)[1]
    return f"Plane: {ref} ({url})" if url.startswith("https://") and " " not in url and ")" not in url else f"Plane: {ref}"


def ref_of_pr(body: str) -> str:
    """The item a pull request's body names on a line of its own, or '':
    exactly one such line counts; two different refs are none (a body can
    be edited, so this is a link, never a proof)."""
    found = {match.group(1) for match in _PR_LINE.finditer(str(body or "").replace("\r\n", "\n"))}
    return found.pop() if len(found) == 1 else ""


def _text(item: dict, vouched: bool) -> str:
    """The item's description as the ghost reads it: the copy's text, without
    the copy's footer (trackers.Source.ticket_body)."""
    body, _hidden = trackers.PLANE.ticket_body(item, "", vouched)
    return body.split("\n\n---\n" + trackers.PLANE.footer_start, 1)[0]


def task_of(item: dict, by: dict | None = None, judged: bool = False) -> tuple[str, str, tasks.Task]:
    """(title, body, Task) from the item as it is now. Its opt-in lines and
    read lines count only when `trackers.vouched(item, by)`; the fingerprint
    covers the title, the body, and the item and who wrote its description.
    `judged`: business.yml `existing_tests: judged` (agentlib/task.py `read`)."""
    vouched = trackers.vouched(item, by)
    title, body = trackers.ticket_title(item), _text(item, vouched)
    writers = sorted(str(w.get("id")) for w in item.get("written_by") or [] if isinstance(w, dict))
    sources: list[str] = []
    opened: list[str] = []
    reads: list = []
    behaviour = ""
    if vouched:
        opened = protected.opt_ins(body)
        reads = tasks.read_sources(body)
        behaviour = protected.behaviour_change(body) or (protected.done_when(body) if judged else "")
        if opened or reads:
            sources.append(f"body:plane:{item['id']}")
    # Who wrote the description is part of what the task is, whether or not it opens anything.
    sources += [f"writer:plane:{w}" for w in writers]
    task = tasks.Task(markers.task_hash(title, body, sources), tuple(dict.fromkeys(opened)), tuple(sorted(sources)), behaviour,
                      tuple(dict.fromkeys(reads))[: tasks.MAX_READS])
    return title, body, task


def handed_by(item: dict, ready_label: str) -> dict | None:
    """Who handed the item to the ghosts, as the planner's `handed_over`
    reads it: whoever put the ready label on, when it carries it; else
    whoever assigned it to a ghost's account. The `by` of `task_of` for a
    run that starts from the item (P4b 3c-2), so the run's fingerprint is
    the planner's."""
    labelled = any(isinstance(label, str) and label.casefold() == str(ready_label or "").casefold() for label in item.get("labels") or [])
    return item.get("ready_by") if labelled else item.get("assigned_by")


def run_task(item: dict, ready_label: str, judged: bool = False) -> tuple[str, str, tasks.Task]:
    """`task_of` the item, by who handed it over (`handed_by`): what a run
    of the item does, and the fingerprint the planner dispatches it with."""
    return task_of(item, handed_by(item, ready_label), judged)


COPY_WORDS = {"same": "the same task as their copy", "edited": "edited in Plane since their copy (a start from the item takes the new text)",
              "other": "with an issue that is not the system's copy"}


def compare_copy(item: dict, issue: dict, url: str = "") -> str:
    """The shadow's word for an item with an open copy: `same` when the copy's
    body is what the system writes for the item now (the task from the item
    is the copy's), `edited` when the item changed in Plane since the copy
    (a start from the item would take the new text), `other` when the issue
    is not a copy the system wrote for it."""
    # The copy kept the lines as written or took them apart, by who handed it over then: either is the copy.
    if any(trackers.PLANE.same_ticket(issue, item, url, vouched) for vouched in (True, False)):
        return "same"
    return "edited" if trackers.PLANE.mirrors(issue, item["id"]) else "other"


def _one_line(value, most: int = MAX_FIELD) -> str:
    text = " ".join(str(value or "").split())
    return text[:most]


def handoff_record(*, status: str, stop: str, ghost: str, attempt: int, branch_name: str = "", head: str = "", pull: str = "", ci_run: str = "",
                   next_owner: str = "", question_for: str = "", done_when: str = "", sections: dict | None = None) -> str:
    """The structured comment a stopping ghost writes on its item, as
    itself: a header, one `Field: value` line per field the system knows,
    then the ghost's own sections (Done, Left, Decisions, Facts checked,
    Guesses, Question), each its claims. Raises ValueError for a field out
    of shape; a section is cut to MAX_SECTION."""
    if status not in STATUSES or stop not in STOP_REASONS:
        raise ValueError("status and stop are words of STATUSES and STOP_REASONS")
    if not _WORD.fullmatch(ghost) or isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("ghost is a cast id and attempt a number from 1")
    if branch_name and not _BRANCH.fullmatch(branch_name) or head and not _SHA.fullmatch(head):
        raise ValueError("branch and head are a branch name and a commit")
    values = {"Status": status, "Stop": stop, "Ghost": ghost, "Attempt": str(attempt), "Branch": branch_name, "Head": head,
              "Pull request": _one_line(pull), "CI run": _one_line(ci_run), "Next": _one_line(next_owner), "Question for": _one_line(question_for),
              "Done when": _one_line(done_when)}
    lines = [f"{_HEADER} ({ghost}, attempt {attempt})", ""] + [f"{name}: {values[name]}" for name in _FIELDS if values[name]]
    for heading in _SECTIONS:
        text = str((sections or {}).get(heading) or "").replace("\r\n", "\n").strip()
        if text:
            lines += ["", f"{heading}:", text[:MAX_SECTION]]
    return "\n".join(lines)


def handoff_labels(stop: str) -> list[str]:
    """The item's labels for a handoff: `handoff` and `stop:<reason>`."""
    if stop not in STOP_REASONS:
        raise ValueError("stop is a word of STOP_REASONS")
    return ["handoff", f"stop:{stop}"]


def parse_handoff(text: str) -> dict | None:
    """A handoff record's fields and sections back from the comment's text
    (as the broker reads it, markup taken off), or None when it is not one.
    Fields out of shape are left out, never guessed."""
    lines = str(text or "").replace("\r\n", "\n").split("\n")
    if not lines or not lines[0].startswith(_HEADER + " ("):
        return None
    fields: dict = {}
    sections: dict = {}
    current = None
    for line in lines[1:]:
        heading = line[:-1] if line.endswith(":") else None
        if heading in _SECTIONS:
            current = heading
            sections[current] = ""
            continue
        if current is not None:
            sections[current] = (sections[current] + "\n" + line).strip("\n")
            continue
        name, sep, value = line.partition(": ")
        if sep and name in _FIELDS and name not in fields:
            fields[name] = value.strip()[:MAX_FIELD]
    if fields.get("Status") not in STATUSES or fields.get("Stop") not in STOP_REASONS or not _WORD.fullmatch(fields.get("Ghost", "")):
        return None
    if not fields.get("Attempt", "").isdigit():
        return None
    for name, shape in (("Branch", _BRANCH), ("Head", _SHA)):
        if name in fields and not shape.fullmatch(fields[name]):
            fields.pop(name)
    return {"fields": fields, "sections": {k: v.strip() for k, v in sections.items() if v.strip()}}
