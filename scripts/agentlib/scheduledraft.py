"""A scheduled job VECTOR drafted for the owner (docs/lead.md, "Jobs: the
schedule kind"): the edit the lead leaves as a start request of kind
`schedule`, the file it makes, and the limits a drafted job is held to.

The lead reads the owner's words twice and, when both readings agree, leaves
a start request whose body is one JSON object, the *edit*:

    {"schedule_edit": 1, "action": "add" | "change" | "pause" | "resume" | "tune",
     "id": "<id>", "set": {...}, "prompt": "...", "notes": [...]}

    add      `set` has name, when, tools, may_file (and optionally ghost_role,
             model); `prompt` is required; the file must not exist yet
    change   `set` is a non-empty subset of name, when, tools, may_file,
             ghost_role, model; the file must exist
    pause    `enabled: false`; resume takes it out again
    tune     `notes`: 1 to 5 short lines of the owner's repeated feedback,
             appended to the prompt under "## The owner's feedback (<date>)"

The tick (scripts/act.py `draft_schedule`) makes the file from the edit and
the file on the default branch, holds it to `check` and opens a pull request
in the control repository; only the owner's yes to that exact file merges it
(`merge_schedule`). Deterministic and strict: an unknown key, a value of the
wrong kind or a file that would not load is refused, never mended.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date

from . import schedules

__all__ = ["template_text", "screen_text", "screen_branch", "screen_line", "raises_paid", "DraftError", "ACTIONS", "PATH_RE", "parse_edit", "apply", "check", "branch_name", "branch_prefix", "sha256", "preview", "path_of",
           "id_of_path", "MAX_MAY_FILE", "DRAFT_TOOLS", "make", "drop_model", "tier_of", "COMMIT_MESSAGE"]

ACTIONS = ("add", "change", "pause", "resume", "tune")
PATH_RE = re.compile(r"^schedules/([a-z0-9][a-z0-9-]{0,48})\.md$")
SET_KEYS = ("name", "when", "tools", "may_file", "ghost_role", "model")
# A drafted job may file at most this many tickets a run, never starts
# agents on them (no auto_start) and reads no more than these.
MAX_MAY_FILE = 3
DRAFT_TOOLS = tuple(t for t in ("github-read", "web", "tracker-read") if t in schedules.TOOLS)
MAX_PROMPT = 4000
MAX_NOTES, MAX_NOTE = 5, 200
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")
_ROLE = re.compile(r"^[a-z][a-z_]{0,39}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}$")
COMMIT_MESSAGE = "Schedule draft for the owner's yes (the lead's request {request})"


class DraftError(ValueError):
    """The edit cannot be made. `rule` is the Lead ledger's word for it."""

    def __init__(self, rule: str, message: str):
        super().__init__(message)
        self.rule = rule


def path_of(schedule_id: str) -> str:
    return f"schedules/{schedule_id}.md"


def id_of_path(path: str) -> str | None:
    match = PATH_RE.match(path or "")
    return match.group(1) if match else None


def branch_prefix(schedule_id: str) -> str:
    return f"schedule-draft/{schedule_id}-"


def branch_name(schedule_id: str, request_id: str) -> str:
    return branch_prefix(schedule_id) + request_id[:8]


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _line(value, high: int, what: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= high or _CONTROL.search(value) or "\n" in value or "\r" in value:
        raise DraftError("schedule-invalid", f"`{what}` is not one line of 1 to {high} characters")
    return value


def parse_edit(body: str) -> dict:
    """The start request's body as an edit, strictly: exactly one JSON
    object, its known keys only, each of its kind, as its action allows."""
    try:
        data = json.loads(body, object_pairs_hook=_pairs, parse_constant=lambda _c: (_ for _ in ()).throw(ValueError("constant")))
    except ValueError:
        raise DraftError("schedule-invalid", "the body is not one JSON object") from None
    if not isinstance(data, dict) or data.get("schedule_edit") != 1 or isinstance(data.get("schedule_edit"), bool):
        raise DraftError("schedule-invalid", "the body is not a schedule edit (schedule_edit: 1)")
    extra = sorted(set(data) - {"schedule_edit", "action", "id", "set", "prompt", "notes"})
    if extra:
        raise DraftError("schedule-invalid", f"unknown key(s) in the edit: {', '.join(extra)}")
    action, job = data.get("action"), data.get("id")
    if action not in ACTIONS:
        raise DraftError("schedule-invalid", "`action` is add, change, pause, resume or tune")
    if not isinstance(job, str) or not schedules.ID_RE.match(job):
        raise DraftError("schedule-invalid", "`id` is a schedule's file name: lowercase letters, digits and dashes")
    given = {key for key in ("set", "prompt", "notes") if key in data}
    allowed = {"add": {"set", "prompt"}, "change": {"set"}, "pause": set(), "resume": set(), "tune": {"notes"}}[action]
    needed = {"add": {"set", "prompt"}, "change": {"set"}, "pause": set(), "resume": set(), "tune": {"notes"}}[action]
    if given - allowed or needed - given:
        raise DraftError("schedule-invalid", f"`{action}` takes {', '.join(sorted(needed)) or 'nothing else'}")
    out = {"action": action, "id": job}
    if "set" in data:
        values = data["set"]
        if not isinstance(values, dict) or not values or set(values) - set(SET_KEYS):
            raise DraftError("schedule-invalid", f"`set` holds some of: {', '.join(SET_KEYS)}")
        if action == "add" and not {"name", "when", "tools", "may_file"} <= set(values):
            raise DraftError("schedule-invalid", "a new job's `set` has name, when, tools and may_file")
        clean = {}
        for key, value in values.items():
            if key == "name":
                if not isinstance(value, str) or not _NAME.match(value):
                    raise DraftError("schedule-invalid", "`name` has an unexpected shape")
            elif key == "when":
                _line(value, 40, "when")
            elif key == "tools":
                if (not isinstance(value, list) or not value or len(set(value)) != len(value)
                        or not all(isinstance(t, str) and t in DRAFT_TOOLS for t in value)):
                    raise DraftError("schedule-invalid", f"`tools` is a list drawn from {', '.join(DRAFT_TOOLS)}")
            elif key == "may_file":
                if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_MAY_FILE:
                    raise DraftError("schedule-invalid", f"`may_file` is 0 to {MAX_MAY_FILE} for a drafted job")
            elif key == "ghost_role":
                if not isinstance(value, str) or not _ROLE.match(value) or value == "lead":
                    raise DraftError("schedule-invalid", "`ghost_role` is a role, like `scout`")
            elif key == "model":
                if not isinstance(value, str) or not _MODEL.match(value):
                    raise DraftError("schedule-invalid", "`model` has an unexpected shape")
                # A job file says `local` or `frontier` (docs/schedules.md,
                # "Which model"); a model's name is put as its tier.
                value = value if value in schedules.MODELS else tier_of(value)
            clean[key] = value
        out["set"] = clean
    if "prompt" in data:
        prompt = data["prompt"]
        if not isinstance(prompt, str) or not 20 <= len(prompt.strip()) <= MAX_PROMPT or _CONTROL.search(prompt.replace("\r\n", "\n")):
            raise DraftError("schedule-invalid", f"`prompt` is text of 20 to {MAX_PROMPT} characters")
        if any(line.strip() == "---" for line in prompt.splitlines()):
            raise DraftError("schedule-invalid", "`prompt` may not hold a `---` line")
        out["prompt"] = prompt.replace("\r\n", "\n").strip() + "\n"
    if "notes" in data:
        notes = data["notes"]
        if not isinstance(notes, list) or not 1 <= len(notes) <= MAX_NOTES:
            raise DraftError("schedule-invalid", f"`notes` is 1 to {MAX_NOTES} lines")
        out["notes"] = [_line(note, MAX_NOTE, "notes").strip() for note in notes]
    return out


# --------------------------------------------------------------- the file

def _value(key: str, value) -> str:
    if key == "when" and isinstance(value, str) and re.fullmatch(r"[a-z]+(?:,[a-z]+)* [0-9]{2}:[0-9]{2}(?:,[0-9]{2}:[0-9]{2})*|monthly [0-9]{1,2} [0-9]{2}:[0-9]{2}|hourly :[0-9]{2}", value):
        # As every job file writes it: `daily 06:35,10:35`, unquoted.
        return value
    if key == "tools":
        return "[" + ", ".join(value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    # A plain scalar where the strict parser takes one as written; else quoted.
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._:/-]*", value) and not value.endswith(" ") and ": " not in value and " #" not in value:
        return value
    return json.dumps(value, ensure_ascii=True)


def _split(text: str) -> tuple[list, list]:
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise DraftError("schedule-invalid", "the job's file has no front matter")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], lines[i + 1:]
    raise DraftError("schedule-invalid", "the job's file has no end to its front matter")


def _set_keys(meta: list, values: dict) -> list:
    """The front matter's lines with each key in `values` set (None: taken
    out), in place where it was, else at the end. A key's block (an
    indented list under it) goes with it."""
    out, done, skip = [], set(), False
    for line in meta:
        if skip and (line.startswith(" ") or line.startswith("-")):
            continue
        skip = False
        match = re.match(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*):", line)
        if match and match.group(1) in values:
            key = match.group(1)
            done.add(key)
            skip = True
            if values[key] is not None:
                out.append(f"{key}: {_value(key, values[key])}")
            continue
        out.append(line)
    for key, value in values.items():
        if key not in done and value is not None:
            out.append(f"{key}: {_value(key, value)}")
    return out


def apply(edit: dict, current: str | None, today: date) -> str:
    """The job's file after the edit. `current` is the file on the default
    branch, or None when there is none."""
    action = edit["action"]
    if action == "add":
        if current is not None:
            raise DraftError("schedule-exists", f"schedules/{edit['id']}.md already exists: ask for a change instead")
        values = dict(edit["set"])
        order = [k for k in ("name", "when", "tools", "may_file", "ghost_role", "model") if k in values]
        meta = [f"{key}: {_value(key, values[key])}" for key in order]
        meta += ["auto_start: false", "repos: any"]
        return "---\n" + "\n".join(meta) + "\n---\n" + edit["prompt"]
    if current is None:
        raise DraftError("schedule-missing", f"schedules/{edit['id']}.md does not exist")
    meta, body = _split(current)
    if action == "change":
        meta = _set_keys(meta, dict(edit["set"]))
    elif action == "pause":
        meta = _set_keys(meta, {"enabled": False})
    elif action == "resume":
        meta = _set_keys(meta, {"enabled": None})
    elif action == "tune":
        text = "\n".join(body).rstrip("\n")
        text += f"\n\n## The owner's feedback ({today.isoformat()})\n\n" + "\n".join(f"- {note}" for note in edit["notes"])
        body = text.split("\n") + [""]
    out = "---\n" + "\n".join(meta) + "\n---\n" + "\n".join(body)
    return out if out.endswith("\n") else out + "\n"


def check(schedule_id: str, text: str) -> schedules.Schedule:
    """The file loads (agentlib/schedules.py `parse`) and stays within what a
    drafted job may be: a digest (never a doctor, no lab repository),
    never starting agents by itself, reading at most the snapshot or the
    web (never both), at most MAX_MAY_FILE tickets a run, every repository's
    snapshot."""
    try:
        job = schedules.parse(schedule_id, text)
    except schedules.ScheduleError as error:
        raise DraftError("schedule-invalid", str(error)) from None
    if job.kind != "digest" or job.lab_repo or job.lab_ignore or job.hourly:
        raise DraftError("schedule-invalid", "a drafted job is a digest: no doctor, no lab repository, no hourly runs")
    if job.auto_start or job.writer:
        raise DraftError("schedule-invalid", "a drafted job never starts agents on its tickets by itself")
    if not set(job.tools) <= set(DRAFT_TOOLS) or {"github-read", "web"} <= set(job.tools):
        raise DraftError("schedule-invalid", "a drafted job reads the snapshot or the web, never both")
    if job.may_file > MAX_MAY_FILE:
        raise DraftError("schedule-invalid", f"a drafted job files at most {MAX_MAY_FILE} tickets a run")
    if job.visibility != "any":
        raise DraftError("schedule-invalid", "a drafted job reads every repository's snapshot (visibility any)")
    return job


# ------------------------------------------- a change from the screen
#
# An owner's change to a job from the Schedules screen (docs/sessions.md):
# the store checked it and kept it as the owner's choice; the tick makes the
# file from it here, holds the file to the loader (agentlib/schedules.py:
# every rule a job file is held to, not the narrower ones of a job VECTOR
# drafts, since it may be any job, a doctor too), and merges it on that
# choice (scripts/act.py `edit_schedule`).

# What a copy leaves out: every key that starts work, files tickets or items,
# or makes things through the business's product by itself.
# `writer` too: a job's `writer: lab` starts its content tickets (decision
# 20261202-232216), and a copy's tickets are not that job's.
INERT = {"auto_start": None, "may_file": None, "file_to": None, "shape": None, "writer": None, "labels": None, "structure_proposals": None, "may_create": None,
         "goals": None, "goal_checks": None}
# What an owner may switch on for a job from the screen, as a change of its own.
ACTS = ("auto_start", "may_file", "file_to")


def template_text(template_id: str, root: str | None = None) -> str | None:
    """A template's file (`templates/schedules/<id>.md` in this repository),
    or None when there is no such template."""
    import os

    if not ID_RE.fullmatch(template_id or ""):
        return None
    if root is None:
        from . import config

        root = config.repo_root()
    try:
        with open(os.path.join(root, "templates", "schedules", f"{template_id}.md"), encoding="utf-8") as handle:
            return handle.read(65536)
    except OSError:
        return None


ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,48}")


def screen_branch(job: str, choice_id: str) -> str:
    return f"schedule-edit/{job}-{choice_id[4:12]}"


def screen_text(kind: str, detail: dict, current: str | None) -> tuple:
    """(the path, the file's new text, or None for a removal), from the
    job's file on the default branch. Raises DraftError when it cannot be
    made or would not load."""
    job = detail["job"]
    if current is None:
        raise DraftError("schedule-missing", f"schedules/{job}.md does not exist")
    meta, body = _split(current)
    to = detail.get("to") or {}
    values = {}
    if "when" in to:
        values["when"] = to["when"]
    if "model" in to:
        values["model"] = to["model"]
    if "skip_unchanged" in to:
        # Off: the key goes, and `quiet_hours` with it (it needs the key).
        values.update({"skip_unchanged": True} if to["skip_unchanged"] else {"skip_unchanged": None, "quiet_hours": None})
    # Switched on (or off) by an owner, each a change of its own that says
    # what it does; the loader holds the file to every rule (auto_start only
    # with github-read and may_file above 0, file_to tracker for people).
    if "auto_start" in to:
        values["auto_start"] = True if to["auto_start"] else None
    if "may_file" in to:
        values["may_file"] = to["may_file"] or None
    if "file_to" in to:
        values["file_to"] = "tracker" if to["file_to"] == "tracker" else None
    if kind == "remove_job":
        return path_of(job), None
    if kind == "duplicate_job":
        values.update({"name": detail["name"], "template": None})
        # A copy never starts work or files anything by itself (the owner's
        # decision, 2026-12-01): switching that on for it is a change of its
        # own, which says what it does (`auto_start`, `may_file`, `file_to`).
        values.update(INERT)
        try:
            original = schedules.parse(job, current)
        except schedules.ScheduleError:
            original = None
        if original is not None:
            if "admin-create" in original.tools:
                values["tools"] = [t for t in original.tools if t != "admin-create"]
            if original.no_public and original.visibility != "private":
                # `no_public` without a tracker to file to: what it reads stays private.
                values["visibility"] = "private"
        target = detail["new_id"]
    elif kind == "add_job":
        # `current` is the template's file: the new job says which.
        values.update({"name": detail["name"], "template": detail.get("template") or job})
        target = detail["new_id"]
    elif kind == "edit_job":
        if not values:
            raise DraftError("schedule-invalid", "the change changes nothing")
        target = job
    else:
        raise DraftError("schedule-invalid", "not a change from the screen")
    meta = _set_keys(meta, values)
    text = "---\n" + "\n".join(meta) + "\n---\n" + "\n".join(body)
    text = text if text.endswith("\n") else text + "\n"
    try:
        schedules.parse(target, text)
    except schedules.ScheduleError as error:
        raise DraftError("schedule-invalid", str(error).split(": ", 1)[-1]) from None
    return path_of(target), text


def raises_paid(before, after, cfg) -> bool:
    """Would this change put a job on a paid model (the gateway's, or
    Claude's accounts), or make a job on one run more often? Only a person's
    choice may (an owner's from the screen, or his yes to a card); a ghost or
    VECTOR may only propose it."""
    def path(job):
        try:
            return schedules.model_of(job, cfg)
        except schedules.ScheduleError:
            return "frontier"
    if after is None or path(after) == "local":
        return False
    weekly = lambda job: (24 * 7 if job.hourly else len(job.days) * max(1, len(getattr(job, "times", ()) or (1,))))  # noqa: E731
    return before is None or path(before) != path(after) or weekly(after) > weekly(before)


def screen_line(kind: str, detail: dict, name: str, words: str | None) -> str:
    """What the card says once the change is merged."""
    to = detail.get("to") or {}
    if kind == "remove_job":
        return f"Removed: {name} won't run again; its file is gone from the control repository."[:200]
    if kind == "duplicate_job":
        return (f"Added: {detail.get('name')}, a copy of {name}" + (f", runs {words[:1].lower() + words[1:]}" if words else "")
                + ". It does not start work or file tickets by itself.")[:200]
    if kind == "add_job":
        return (f"Added: {detail.get('name')}, from the template {detail.get('template')}"
                + (f", runs {words[:1].lower() + words[1:]}" if words else "") + ".")[:200]
    parts = []
    if "when" in to and words:
        parts.append(f"runs {words[:1].lower() + words[1:]}")
    if "model" in to:
        parts.append({"local": "runs on the lab's model", "gateway": "runs on the gateway's model", "frontier": "runs on Claude"}[to["model"]])
    if "skip_unchanged" in to:
        parts.append("skips a run when nothing changed" if to["skip_unchanged"] else "runs the model every time")
    if "may_file" in to:
        parts.append(f"may file up to {to['may_file']} tickets a run" if to["may_file"] else "files nothing")
    if "file_to" in to:
        parts.append("files to the tracker, for people" if to["file_to"] == "tracker" else "files GitHub issues")
    if "auto_start" in to:
        parts.append("starts ghosts on the tickets it files, by itself" if to["auto_start"] else "leaves the tickets it files for a person to start")
    return (f"Applied: {name} now " + " and ".join(parts) + ", from its next run.")[:200]


def drop_model(text: str) -> str:
    """The file without a `model` key, for an engine whose schedules know no
    per-job model yet: the job then runs on the subscription."""
    meta, body = _split(text)
    meta = _set_keys(meta, {"model": None})
    out = "---\n" + "\n".join(meta) + "\n---\n" + "\n".join(body)
    return out if out.endswith("\n") else out + "\n"


def make(edit: dict, current: str | None, today: date) -> tuple[str, schedules.Schedule, list, str | None]:
    """(the new file, the job it loads as, notes for the pull request, the
    job's model or None)."""
    text = apply(edit, current, today)
    notes = []
    try:
        job = check(edit["id"], text)
    except DraftError as error:
        if "unknown key(s): model" not in str(error):
            raise
        text = drop_model(text)
        job = check(edit["id"], text)
        notes.append("This engine has no per-job model yet: the job runs on the company's Claude subscription.")
        return text, job, notes, None
    return text, job, notes, getattr(job, "model", None) or None


_TOOL_WORDS = {"github-read": "GitHub (a snapshot)", "web": "the public web", "tracker-read": "the company's tracker", "lab-read": "the lab's numbers"}


def tier_of(model: str | None) -> str:
    if not model:
        return "subscription"
    if model in schedules.MODELS:
        return model
    return "local" if model.split("/")[-1] in ("hive",) else "frontier"


def preview(edit: dict, job: schedules.Schedule, timezone: str, notes: list, model: str | None = None) -> str:
    """The pull request's text: what the job will do, in plain words. No
    mention, no closing keyword, nothing a person or a model worded but the
    job's name and the owner's feedback lines, each in a code span."""
    def span(text: str) -> str:
        return "`" + text.replace("`", "'") + "`"

    reads = ", ".join(_TOOL_WORDS.get(t, t) for t in job.tools)
    writes = "a digest only" if job.may_file == 0 else f"a digest and up to {job.may_file} tickets a run, each waiting for your label"
    lines = [
        f"**{edit['action'].capitalize()}** the scheduled job {span(job.id)} ({span(job.name)}).",
        "",
        f"- When: {span(job.when)} ({timezone})" + ("" if job.enabled else ", paused"),
        f"- Reads: {reads}",
        f"- Writes: {writes}",
        f"- Model: {tier_of(model)}",
    ]
    if edit.get("notes"):
        lines += ["", "The owner's feedback it adds to the prompt:", ""] + [f"- {span(note)}" for note in edit["notes"]]
    for note in notes:
        lines += ["", note]
    lines += ["", "Drafted by the lead for the owner; it merges only on the owner's yes, answered in the Command Center."]
    return "\n".join(lines)

