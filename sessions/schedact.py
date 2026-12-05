"""Acting on a scheduled job from the Schedules screen (docs/sessions.md, "The
Schedules screen", "Acting"): change when it runs, its model, whether an
unchanged run is skipped; duplicate it; remove it.

A job is a file in its company's control repository, so nothing here
changes it. The store checks the owner's choice (what it changes from and
to, in the engine's own rules and plain words), keeps it on the choice table
like a pause or a run now, and the tick turns it into a small pull request
to the control repository, merged on that choice (the owner's yes to
exactly that change), and says what came of it. Part of the session store's
image; standard library only, and nothing of sessions.py.
"""

from __future__ import annotations

import re

import overview  # beside this file
import schedboard  # beside this file
import schedpreview  # beside this file
from agentlib import whenwords  # carried in the image

__all__ = ["KINDS", "ROUTES", "MODELS", "Refused", "check", "check_add", "change_row", "words_of", "with_words"]

# The route's last word and the choice's kind.
ROUTES = {"edit": "edit_job", "duplicate": "duplicate_job", "remove": "remove_job"}
KINDS = tuple(ROUTES.values()) + ("add_job",)
# A job file's `model` (docs/schedules.md, "Which model").
MODELS = ("local", "gateway", "frontier")
MODEL_WORDS = {"local": "the lab's model", "gateway": "the gateway's model", "frontier": "Claude"}
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,48}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}")


class Refused(ValueError):
    """The change cannot be asked for: `code` and the plain words a screen
    shows as they are."""

    def __init__(self, status: int, code: str, words: str):
        super().__init__(words)
        self.status, self.code, self.words = status, code, words


def _when(data, definition: dict, rows: list, job_id: str | None) -> str:
    try:
        when = whenwords.from_structured(data)
    except whenwords.Invalid as invalid:
        raise Refused(400, "bad_request", str(invalid)[:1].upper() + str(invalid)[1:] + ".") from None
    problems = whenwords.problems(when, doctor=definition.get("kind") == "doctor")
    if problems:
        raise Refused(400, "bad_request", problems[0])
    if (when.kind == "hourly" and when.minute == 0) or any(m == 0 for _h, m in when.times):
        raise Refused(400, "bad_request", "That time is on the hour: pick a few minutes past.")
    clashes = schedpreview.clashes_of(when, rows, job_id)
    if clashes:
        raise Refused(400, "bad_request", f"{clashes[0]['title']} starts at {clashes[0]['at']} too: pick another minute.")
    return whenwords.to_file(when)


def _current(definition: dict) -> dict:
    return {"when": definition.get("when"), "model": schedboard.model_of(definition)["path"],
            "skip_unchanged": bool(definition.get("skip_unchanged")), "auto_start": bool(definition.get("auto_start")),
            "may_file": definition.get("may_file") or 0, "file_to": "tracker" if definition.get("file_to") == "tracker" else "github"}


# What a job may do by itself, each said in the words the owner confirms.
ACT_WORDS = {
    "auto_start": "Tickets this job files will start ghosts by themselves.",
    "may_file": "This job will file up to {n} tickets a run by itself.",
    "file_to": "This job will file its tickets as tracker items for people.",
}


def _acts_more(current: dict, to: dict) -> list:
    """What the change switches on that acts by itself, in plain words."""
    out = []
    if to.get("auto_start") and not current["auto_start"]:
        out.append(ACT_WORDS["auto_start"])
    if "may_file" in to and to["may_file"] > current["may_file"]:
        out.append(ACT_WORDS["may_file"].format(n=to["may_file"]))
    if to.get("file_to") == "tracker" and current["file_to"] != "tracker":
        out.append(ACT_WORDS["file_to"])
    return out


def check(kind: str, job_id: str, data: dict, rows: list) -> dict:
    """The change as the tick carries it out: {job, from, to} (and for a
    duplicate `new_id`, `name`), or Refused with the reason."""
    row = next((r for r in rows if r[0] == job_id), None)
    if row is None:
        raise Refused(404, "not_found", "There is no such job any more.")
    definition = row[2] or {}
    if definition.get("kind") == "automation":
        raise Refused(409, "not_offered", "An automation is changed in its own product, not here.")
    current = _current(definition)
    if kind == "edit_job":
        wanted = data.get("set")
        if not isinstance(wanted, dict) or not wanted or set(wanted) - {"when", "model", "skip_unchanged", "auto_start", "may_file", "file_to"}:
            raise Refused(400, "bad_request", "Say what to change: when, model, skip_unchanged, auto_start, may_file or file_to.")
        to = {}
        if "when" in wanted:
            to["when"] = _when(wanted["when"], definition, rows, job_id)
        if "model" in wanted:
            if wanted["model"] not in MODELS:
                raise Refused(400, "bad_request", "The model is local, gateway or frontier.")
            to["model"] = wanted["model"]
        if "skip_unchanged" in wanted:
            if not isinstance(wanted["skip_unchanged"], bool):
                raise Refused(400, "bad_request", "skip_unchanged is true or false.")
            to["skip_unchanged"] = wanted["skip_unchanged"]
        if "auto_start" in wanted:
            if not isinstance(wanted["auto_start"], bool):
                raise Refused(400, "bad_request", "auto_start is true or false.")
            to["auto_start"] = wanted["auto_start"]
        if "may_file" in wanted:
            if isinstance(wanted["may_file"], bool) or not isinstance(wanted["may_file"], int) or not 0 <= wanted["may_file"] <= 9:
                raise Refused(400, "bad_request", "may_file is a whole number from 0 to 9.")
            to["may_file"] = wanted["may_file"]
        if "file_to" in wanted:
            if wanted["file_to"] not in ("github", "tracker"):
                raise Refused(400, "bad_request", "file_to is github or tracker.")
            to["file_to"] = wanted["file_to"]
        to = {k: v for k, v in to.items() if v != current[k]}
        if not to:
            raise Refused(409, "not_offered", "That is how it runs already.")
        # Switching on what acts by itself is an explicit change: the owner
        # confirms the words that say what it does.
        more = _acts_more(current, to)
        if more and data.get("confirm") is not True:
            raise Refused(400, "confirm_needed", " ".join(more) + " Send confirm: true to switch it on.")
        return {"job": job_id, "from": {k: current[k] for k in to}, "to": to}
    if kind == "duplicate_job":
        taken = {r[0] for r in rows}
        new_id = data.get("new_id")
        if new_id is None:
            new_id = next(f"{job_id[:44]}-{n}" for n in range(2, 99) if f"{job_id[:44]}-{n}" not in taken)
        if not isinstance(new_id, str) or not _ID.fullmatch(new_id):
            raise Refused(400, "bad_request", "The new job's id is lowercase letters, digits and dashes.")
        if new_id in taken:
            raise Refused(409, "not_offered", "A job with that id exists already.")
        name = data.get("name") or f"{definition.get('title') or job_id} 2"[:61]
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise Refused(400, "bad_request", "The name is letters, digits, spaces, dots, dashes and underscores.")
        to = {"when": _when(data["when"], definition, rows, None)} if data.get("when") is not None else {}
        # The copy never starts work or files anything by itself; `from`
        # says what the original does, for the screen's words.
        acts = {k: current[k] for k in ("auto_start", "may_file", "file_to")}
        return {"job": job_id, "new_id": new_id, "name": name, "from": acts, "to": to}
    if kind == "remove_job":
        if data.get("confirm") is not True:
            raise Refused(400, "confirm_needed", "Removing a job needs confirm: true.")
        return {"job": job_id, "from": {"when": current["when"]}, "to": {}}
    raise Refused(400, "bad_request", "Not a change to a job.")


def check_add(data: dict, rows: list, templates: dict) -> dict:
    """A new job from a template: {job: the template, template, new_id,
    name, from: {}, to: {when?, model?}}, or Refused with the reason."""
    template_id = data.get("from_template")
    if not isinstance(template_id, str) or template_id not in templates:
        raise Refused(404, "not_found", "There is no such template.")
    meta = templates[template_id]
    taken = {r[0] for r in rows}
    new_id = data.get("new_id")
    if new_id is None:
        new_id = template_id if template_id not in taken else next(f"{template_id[:44]}-{n}" for n in range(2, 99) if f"{template_id[:44]}-{n}" not in taken)
    if not isinstance(new_id, str) or not _ID.fullmatch(new_id):
        raise Refused(400, "bad_request", "The new job's id is lowercase letters, digits and dashes.")
    if new_id in taken:
        raise Refused(409, "not_offered", "A job with that id exists already.")
    name = data.get("name") or meta["name"]
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise Refused(400, "bad_request", "The name is letters, digits, spaces, dots, dashes and underscores.")
    to = {}
    if data.get("when") is not None:
        to["when"] = _when(data["when"], {}, rows, None)
    else:
        parsed = whenwords.parse_file(meta["when"])
        clashes = schedpreview.clashes_of(parsed, rows, None) if parsed else []
        if clashes:
            raise Refused(409, "not_offered", f"{clashes[0]['title']} starts at {clashes[0]['at']} too: pick another time for it.")
    if data.get("model") is not None:
        if data["model"] not in MODELS:
            raise Refused(400, "bad_request", "The model is local, gateway or frontier.")
        to["model"] = data["model"]
    return {"job": template_id, "template": template_id, "new_id": new_id, "name": name, "from": {}, "to": to}


def with_words(schedule, tz_fallback: str | None = None, now=None):
    """A drafted job's card (a request's `schedule`) with its time in words
    and its next five runs, so the card says when it will run."""
    if not isinstance(schedule, dict) or not schedule.get("when"):
        return schedule
    parsed = whenwords.parse_file(schedule["when"])
    if parsed is None:
        return schedule
    from datetime import datetime, timezone
    tz = schedule.get("timezone") or tz_fallback
    moment = now or datetime.now(timezone.utc)
    return {**schedule, "words": whenwords.words(parsed, tz, tz, moment),
            "next": [overview.iso(t) for t in whenwords.next_runs(parsed, tz, moment, 5)]}


def words_of(kind: str, detail: dict, tz: str | None) -> str:
    """The change in one plain line, for the screen and the pull request."""
    before, after = detail.get("from") or {}, detail.get("to") or {}
    parts = []
    if "when" in after:
        parts.append(f"when: from {(whenwords.words(before.get('when'), tz) or 'its old time').lower()} to "
                     f"{(whenwords.words(after['when'], tz) or after['when']).lower()}" if before.get("when") else
                     f"when: {(whenwords.words(after['when'], tz) or after['when']).lower()}")
    if "model" in after:
        parts.append(f"model: from {MODEL_WORDS.get(before.get('model'), 'its model')} to {MODEL_WORDS[after['model']]}")
    if "skip_unchanged" in after:
        parts.append("skips a run when nothing changed" if after["skip_unchanged"] else "runs the model every time, changed or not")
    if "may_file" in after:
        parts.append(f"files up to {after['may_file']} tickets a run" if after["may_file"] else "files nothing")
    if "file_to" in after:
        parts.append("files to the tracker, for people" if after["file_to"] == "tracker" else "files GitHub issues")
    if "auto_start" in after:
        parts.append("tickets it files start ghosts by themselves" if after["auto_start"] else "tickets it files wait for a person to start them")
    if kind == "duplicate_job":
        acts = before.get("auto_start") or before.get("may_file") or before.get("file_to") == "tracker"
        return (f"Duplicate as {detail.get('name')} ({detail.get('new_id')})" + (f", {parts[0]}" if parts else "")
                + ". This copy does not start work or file tickets by itself" + ("; the original does." if acts else "."))
    if kind == "remove_job":
        return "Remove the job"
    if kind == "add_job":
        return f"Add {detail.get('name')} ({detail.get('new_id')}) from the template {detail.get('template')}" + (f", {parts[0]}" if parts else "")
    line = "; ".join(parts)
    return line[:1].upper() + line[1:]


def change_row(slug: str, row, sub: str | None, tz: str | None) -> dict:
    """One change as the screens follow it: pending, applied (with the
    pull request), or refused (with the reason)."""
    choice_id, kind, state, line, detail, url, by, created, updated, target = row
    detail = detail or {}
    number = None
    found = re.search(r"/pull/([0-9]{1,9})$", url or "")
    if found:
        number = int(found.group(1))
    action = {"edit_job": "edit", "duplicate_job": "duplicate", "remove_job": "remove", "add_job": "add", "pause_job": "pause",
              "resume_job": "resume", "run_again": "run"}.get(kind, kind)
    return {"change_id": choice_id, "company": slug, "job": target, "action": action,
            "state": {"queued": "pending", "done": "applied", "refused": "refused"}.get(state, state),
            "from": detail.get("from"), "to": detail.get("to"), "new_id": detail.get("new_id"),
            "words": words_of(kind, detail, tz) if kind in KINDS else None,
            "line": line, "pr": {"number": number, "url": url} if url else None,
            "by": "you" if sub and by == sub else "an owner", "at": overview.iso(created), "updated_at": overview.iso(updated)}
