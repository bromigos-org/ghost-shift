"""The text of a job's file (`schedules/<id>.md`) after an owner's change from the Schedules screen: the keys they changed, each on its
own line, and every other line as it was (docs/schedules.md, "On the lab's forge").

Two make it, from the same stored choice: the engine, which opens the pull request (scheduledraft.py `screen_text`), and the lab forge's
merge lane, which makes it again from main's file and lands nothing but exactly that (approvals.py `_not_an_owners`). So it is a module of
its own that loads nothing of the engine but its strict YAML reader, and only a person merges a change of it (controlpaths.py). Whether the
file loads as a job is the engine's to say (schedules.py), before the pull request is there.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

from . import miniyaml

__all__ = ["TextError", "INERT", "path_of", "written", "split", "set_keys", "after", "still", "branch_of", "switched_on", "confirmation", "DRAFT_TOOLS", "more_than_a_draft_may", "not_as_shown"]

KINDS = ("edit_job", "duplicate_job", "remove_job", "add_job")


# What a job VECTOR drafted may read, and how many tickets a run of it may file (scheduledraft.py).
DRAFT_TOOLS = ("github-read", "web", "tracker-read")
MAX_MAY_FILE = 3
STORE_MOST = 50         # what the session store has for a job that files `all` (schedcatalog.py)
# What its draft may set besides; every other key stays as it is on main.
_DRAFTED = frozenset({"name", "when", "tools", "may_file", "ghost_role", "model", "enabled"})


class TextError(ValueError):
    """It cannot be made; why, in words."""


def path_of(job: str) -> str:
    return f"schedules/{job}.md"


def branch_of(job: str, choice_id: str) -> str:
    """The branch of the pull request that makes it: it names the owner's choice."""
    return f"schedule-edit/{job}-{choice_id[4:12]}"


def written(key: str, value) -> str:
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


def split(text: str) -> tuple[list, list]:
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise TextError("the job's file has no front matter")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], lines[i + 1:]
    raise TextError("the job's file has no end to its front matter")


def set_keys(meta: list, values: dict) -> list:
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
                out.append(f"{key}: {written(key, values[key])}")
            continue
        out.append(line)
    for key, given in values.items():
        if key not in done and given is not None:
            out.append(f"{key}: {written(key, given)}")
    return out


# What a copy leaves out: every key that starts work, files tickets or items,
# or makes things through the business's product by itself.
# `writer` too: a job's `writer: lab` starts its content tickets (decision
# 20261202-232216), and a copy's tickets are not that job's.
INERT = {"auto_start": None, "may_file": None, "file_to": None, "shape": None, "writer": None, "labels": None, "structure_proposals": None, "may_create": None,
         "goals": None, "goal_checks": None, "standards": None, "follow_up_own": None}


def _front(text: str) -> dict:
    try:
        return miniyaml.split_front_matter(text)[0]
    except (miniyaml.YamlError, ValueError):
        return {}


def after(kind: str, detail: dict, current: str) -> tuple:
    """(the job it makes, its file's text, or None for a removal). `current`: the job's file on main, for a new job its template's."""
    job, to = detail["job"], detail.get("to") or {}
    if kind == "remove_job":
        return job, None
    meta, body = split(current)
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
    if kind == "duplicate_job":
        values.update({"name": detail["name"], "template": None})
        # A copy never starts work or files anything by itself (the owner's
        # decision, 2026-12-01): switching that on for it is a change of its
        # own, which says what it does (`auto_start`, `may_file`, `file_to`).
        values.update(INERT)
        was = _front(current)
        tools = was.get("tools")
        if isinstance(tools, list) and "admin-create" in tools:
            values["tools"] = [t for t in tools if t != "admin-create"]
        if was.get("no_public") is True and was.get("visibility") != "private":
            # `no_public` without a tracker to file to: what it reads stays private.
            values["visibility"] = "private"
        job = detail["new_id"]
    elif kind == "add_job":
        # `current` is the template's file: the new job says which.
        values.update({"name": detail["name"], "template": detail.get("template") or job})
        job = detail["new_id"]
    elif kind != "edit_job":
        raise TextError("not a change from the screen")
    elif not values:
        raise TextError("the change changes nothing")
    text = "---\n" + "\n".join(set_keys(meta, values)) + "\n---\n" + "\n".join(body)
    return job, text if text.endswith("\n") else text + "\n"


def still(before: dict, current: str) -> bool:
    """Does main's file still say what they were shown (`from`)? A `model` of an older kind has no word there to compare."""
    now = _front(current)
    said = {"when": now.get("when"), "skip_unchanged": bool(now.get("skip_unchanged")), "auto_start": bool(now.get("auto_start")),
            "may_file": min(_count(now.get("may_file")), STORE_MOST), "file_to": "tracker" if now.get("file_to") == "tracker" else "github"}
    if now.get("model") in ("local", "gateway", "frontier"):
        said["model"] = now["model"]
    return bool(now) and all(said[key] == value for key, value in before.items() if key in said)


def _count(value) -> int:
    """`may_file` as a number: `all` is more than any."""
    return 10 ** 6 if value == "all" else value if type(value) is int else 0


def switched_on(text: str | None, current: str | None) -> list:
    """What the job in `text` does by itself that the one on main (None for a new job) doesn't: the store keeps the words the owner confirmed
    for each (sessions/schedact.py)."""
    now, was = _front(text) if text is not None else {}, _front(current) if current is not None else {}
    return [key for key, more in (("auto_start", bool(now.get("auto_start")) and not was.get("auto_start")), ("may_file", _count(now.get("may_file")) > _count(was.get("may_file"))),
                                  ("file_to", now.get("file_to") == "tracker" and was.get("file_to") != "tracker")) if more]


def confirmation(detail: dict, words: list) -> str:
    """The SHA-256 of the words an owner confirmed together with exactly the change they were about, as the store keeps it (sessions/schedact.py)."""
    whole = json.dumps([{k: v for k, v in detail.items() if k != "confirmed"}, words], sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(whole.encode()).hexdigest()


def more_than_a_draft_may(text: str, current: str | None) -> str:
    """Why the job in `text` may do more than one VECTOR drafts may, or ''. `current`: its file on main, None for a new job. The engine holds
    a draft to the same when it makes it (scheduledraft.py `check`); this is the lane's own look."""
    job, was = _front(text), _front(current) if current is not None else {}
    if not job or (current is not None and not was):
        return "its front matter cannot be read"
    tools = job.get("tools") or []
    if not isinstance(tools, list) or any(tool not in DRAFT_TOOLS for tool in tools):
        return "it reads more than a drafted job may"
    if {"github-read", "web"} <= set(tools):
        return "it reads the snapshot and the web in one job"
    if job.get("auto_start"):
        return "it starts agents by itself"
    files = job.get("may_file") or 0
    if files != was.get("may_file") and not (type(files) is int and 0 <= files <= MAX_MAY_FILE):
        return f"it files more than {MAX_MAY_FILE} tickets a run"
    allowed = _DRAFTED if current is not None else _DRAFTED | {"auto_start", "repos"}
    other = sorted(key for key in set(job) | set(was) if key not in allowed and job.get(key) != was.get(key))
    return f"it changes `{other[0]}`, which a draft may not" if other else ""


def not_as_shown(shown: dict, job_id: str, text: str, current: str | None) -> str:
    """Why the card they answered did not say what the job in `text` is, or ''. `shown`: its `id` and `action`, and its `when`, `tools` and
    `may_file` as far as it had them. The store puts every line that changes on the card too."""
    job, was = _front(text), _front(current) if current is not None else {}
    if shown.get("id") != job_id:
        return "the card they answered was about another job"
    if (shown.get("action") == "add") is not (current is None):
        return "the card they answered said something else than whether it is a new job"
    if (job.get("enabled") is not False) is not (was.get("enabled") is not False) and shown.get("action") not in ("pause", "resume"):
        return "the card they answered did not say that it is paused or resumed"
    for key in ("when", "tools", "may_file"):
        now, before = job.get(key) or None, was.get(key) or None
        if key in shown and (shown[key] or None) != now:
            return f"the card they answered said another `{key}`"
        if key not in shown and now != before:
            return f"the card they answered did not say that `{key}` changes"
    return ""
