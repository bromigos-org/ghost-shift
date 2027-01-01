"""Which of a scheduled job's proposals may be filed, decided before any
filing plan exists (ticket 1472, from control#691: a nightly review that
proposes improvements and changes nothing).

The shared ticket check (ticketshape.check) sees one proposal and nothing
else: not which job proposed it, not what that job's run read. So it cannot
tell a proposal the run proved from one the model made up, and the guard on
the system's own proposals (groom.system_guard) only runs in the planner,
after the proposal is already a tracker item. Decision 20261202-170000:
nothing the system proposes may touch a founder's matter or the engine's
guards. This answers both questions with the job's identity and its run's
evidence in hand, and creates nothing: it returns lists, it reads no
network, it builds no tracker item and writes no file.

  * `Job`: who proposed: the schedule's id (schedules/<id>.md), the run's
    number and whether the run finished. Without a whole identity, or after
    a failed run, nothing is eligible: an eligible proposal is keyed by it
    (trackeritems.schedule_key), so the same job's same run is never filed
    twice and an anonymous one never at all.
  * `Evidence`: what the run read: the sources citations.collect_sources
    gathers from the prepare job's archive (addresses, `<repo>#<n>`, tracker
    refs, the snapshot's file names), the pages the run itself fetched, and
    for each whole file it was given to read (`read_files`), by repository
    and path, how many of its lines the archive's copy holds whole. A
    `path:line` citation is verified by that copy alone: a section-only
    read, a read that failed (no copy) or a line past the copy's cap
    verifies nothing.
  * `eligible(proposals, job, evidence, control_repo)`: (eligible, rejected).
    Each proposal is held to the shared ticket shape first ("shape"). Then
    it is "protected" when it would change a workflow, a file that instructs
    agents, a closed or gated engine path in the control repository, or the
    job's own schedule file, or when what it asks is a founder's matter or
    the engine's guards in words (groom.system_guard), read in its why,
    what, if_accepted and acceptance each on its own, so a "Done when" in
    one never hides another. Else it is "unverified" when any of its
    evidence names something the run did not read. The rest are eligible, in their order.

Standard library only.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from . import citations, controlpaths, groom, guardwords, sanitizer, schedules, ticketshape, trackeritems

__all__ = ["Job", "Evidence", "eligible", "REASONS"]

# Why a proposal is not eligible, in fixed words.
REASONS = {
    "job": "the job's identity is incomplete or its run did not finish",
    "config": "no control repository was named, so the engine's closed and gated paths cannot be checked",
    "shape": "it is not in the shared ticket shape",
    "protected": "it would touch a founder's matter or the engine's own guards",
    "unverified": "its evidence names something the run did not read",
}

_PATH_LINE = re.compile(r"^(?P<path>[A-Za-z0-9._/+-]{1,200}):(?P<first>[1-9][0-9]{0,6})(?:-(?P<last>[1-9][0-9]{0,6}))?$")


@dataclass(frozen=True)
class Job:
    """Who proposed: the schedule's id, the run's number, whether it finished."""
    schedule: str
    run: int
    ok: bool

    def whole(self) -> bool:
        return (isinstance(self.schedule, str) and bool(schedules.ID_RE.match(self.schedule))
                and isinstance(self.run, int) and not isinstance(self.run, bool) and self.run > 0 and self.ok is True)


# As scripts/schedule.py writes a read file into the archive
# (`read_files`, `read_file_name`, MAX_READ_FILE_CHARS): "Address: <url>"
# and a blank line, then at most this many characters of the file's text.
# tests/test_proposalgate.py writes its copies with that real writer, so a
# name or a cap out of step with it fails those tests.
MAX_READ_FILE_CHARS = 60_000
_ADDRESS = "Address: "


def copy_name(repo: str, path: str) -> str:
    """The archive's name for a whole file's copy (schedule.read_file_name
    without a heading)."""
    name = "file--" + repo + "--" + path.replace("/", "_")
    return name if name.lower().endswith(".md") else name + ".md"


def whole_lines(data_dir: str, repo: str, path: str, org: str = "") -> int:
    """How many of the file's lines the archive's copy holds whole: 0 when
    there is no copy, or it is not this repository's file at this path.
    Read without newline translation, so the cap is measured on the
    characters as written: a CRLF file cut mid-line is still cut, and its
    partial last line never counts."""
    try:
        with open(os.path.join(data_dir, copy_name(repo, path)), encoding="utf-8", newline="") as handle:
            text = handle.read(MAX_READ_FILE_CHARS + 4096)
    except (OSError, UnicodeDecodeError, ValueError):
        return 0
    head, sep, body = text.partition("\n\n")
    if not sep or not head.startswith(_ADDRESS) or len(body) > MAX_READ_FILE_CHARS:
        return 0
    address = head[len(_ADDRESS):]
    if not address.startswith("https://github.com/"):
        return 0
    parts = address[len("https://github.com/"):].split("/", 3)
    if (len(parts) != 4 or parts[2] != "blob" or parts[1].lower() != repo.lower()
            or (org and parts[0].lower() != org.lower()) or not parts[3].endswith("/" + path)):
        return 0
    pieces = body.split("\n")
    count = len(pieces) - 1
    # The text after the last newline is a whole line only when nothing was
    # cut: a copy at the cap may end in the middle of one.
    if pieces[-1] and len(body) < MAX_READ_FILE_CHARS:
        count += 1
    return count


@dataclass(frozen=True)
class Evidence:
    """What the run read: citable sources, and for each whole file it read,
    (repository in lower case, path) -> the number of its lines read whole."""
    sources: frozenset = field(default_factory=frozenset)
    files: dict = field(default_factory=dict)

    @classmethod
    def from_run(cls, data_dir: str, read_files=(), read_sources=(), org: str = "", control_repo: str = "") -> "Evidence":
        """The run's evidence as the file step has it: the prepare job's
        archive (`data_dir`, already verified), the files the job was given
        (`repo:path` as schedules write them), counted by what the archive's
        copy holds, and the pages its own run fetched. An entry without its
        repository is left out, since a path alone could be any
        repository's; so is a section (`repo:path#Heading`), whose lines are
        not the file's."""
        control_repo = control_repo.strip() if isinstance(control_repo, str) else ""
        sources = set(citations.collect_sources(data_dir, org, control_repo))
        sources |= {citations.normal_url(u) for u in read_sources if isinstance(u, str)}
        files: dict = {}
        for entry in read_files:
            if not isinstance(entry, str):
                continue
            spec, _, heading = entry.partition("#")
            repo, sep, path = spec.partition(":")
            if heading or not sep or not repo.strip() or not path:
                continue
            count = whole_lines(data_dir, repo.strip(), path, org)
            if count:
                files[(repo.strip().lower(), path)] = count
        return cls(frozenset(sources), files)

    def knows(self, citation: str, repo: str = "") -> bool:
        """Did the run read what `citation` names? A `path:line` citation
        names lines of a file of `repo` (the proposal's repository): every
        line it names must be whole in the run's copy of that file, and
        reading the same path in another repository does not verify it."""
        citation = str(citation or "").strip().strip("<>`").strip()
        if not citation:
            return False
        if citation.lower().startswith("https://"):
            return citations.normal_url(citation) in self.sources
        found = _PATH_LINE.match(citation)
        if found:
            first, last = int(found.group("first")), int(found.group("last") or found.group("first"))
            return bool(repo) and first <= last <= self.files.get((repo.lower(), found.group("path")), 0)
        return citation in self.sources


def _protected(made: dict, job: Job, control_repo: str) -> str:
    """Why this checked proposal is protected, or ''."""
    in_control = str(made.get("repo") or "").lower() == control_repo.lower()
    own = f"schedules/{job.schedule}.md"
    for path in made.get("paths") or []:
        lowered = str(path).lower().lstrip("/")
        if in_control:
            why = controlpaths.merge_guarded(path)
            if why:
                return why
            if lowered == own:
                return f"`{path}` is this job's own schedule file"
        elif controlpaths.workflow_file(lowered):
            return f"`{path}` is a workflow"
        elif sanitizer.steering_path(lowered):
            return f"`{path}` instructs agents"
    # What it asks, its acceptance included: before filing, what the
    # proposal says must be true once done is part of what it asks for.
    # system_guard reads a filed item, so it stops at "Done when" and the
    # system's own provenance words, and narrows to the sections its
    # headings name. Here every word is the proposer's: each field is read
    # on its own, on one line, with those stop words taken out, so words in
    # one field never hide what another asks.
    for key in ("why", "what", "if_accepted", "acceptance"):
        part = guardwords.PROVENANCE.sub(" ", " ".join(str(made.get(key) or "").split()))
        why = groom.system_guard(made["title"], part)
        if why:
            return why
    return groom.system_guard(made["title"], "")


def eligible(proposals, job: Job, evidence: Evidence, control_repo: str, goal_ids=None) -> tuple[list[dict], list[dict]]:
    """(eligible, rejected). Eligible: {key, ticket}, the ticket as the shared
    shape checked it, keyed by this job's run. Rejected: {title, reason,
    why}, `reason` one of REASONS. Without a control repository nothing is
    eligible: the closed, gated and own-schedule checks need it. The name is
    taken without surrounding whitespace. Nothing is created."""
    kept: list[dict] = []
    rejected: list[dict] = []
    whole = isinstance(job, Job) and job.whole()
    # Normalized once: every check below sees the same name, so a padded
    # one never makes the control repository's paths look like another's.
    control_repo = control_repo.strip() if isinstance(control_repo, str) else ""
    configured = bool(control_repo)
    for entry in proposals if isinstance(proposals, list) else []:
        title = str(entry.get("title") or "")[:120] if isinstance(entry, dict) else ""
        if not whole:
            rejected.append({"title": title, "reason": "job", "why": REASONS["job"]})
            continue
        if not configured:
            rejected.append({"title": title, "reason": "config", "why": REASONS["config"]})
            continue
        made, why, _notes = ticketshape.check(entry, "", goal_ids)
        if made is None:
            rejected.append({"title": title, "reason": "shape", "why": why})
            continue
        guard = _protected(made, job, control_repo)
        if guard:
            rejected.append({"title": made["title"], "reason": "protected", "why": guard})
            continue
        unread = [c for c in made["evidence"] if not evidence.knows(c, made["repo"])]
        if unread:
            rejected.append({"title": made["title"], "reason": "unverified", "why": "the run did not read " + ", ".join(unread[:5])})
            continue
        kept.append({"key": trackeritems.schedule_key(job.schedule, job.run, len(kept) + 1), "ticket": made})
    return kept, rejected
