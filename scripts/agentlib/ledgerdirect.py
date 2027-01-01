"""The engine's ledger lines written to the session store directly
(docs/sessions.md, "Lines the engine writes here itself"; architecture P3,
control#2829).

Today every ledger line is a comment on a month's issue in the control
repository, and the session store's run copies it into the store
(agentlib/ledgerstore.py). The goal is the store alone: no comment at all.
This is the first step, the shadow:

1. **Noted as it is written.** Whenever a process of the tick comments on a
   ledger issue (any of ledgerstore.REGISTRY's, found through
   runtime.state_issues), `GitHub.comment` notes the comment GitHub answered
   with here (`note`): its ledger, id, issue month, time and text. Nothing
   is noted for any other comment.
2. **Kept for the step after.** At the end of the process, with
   LEDGER_DIRECT_FILE set (tick.yml, job-wide: a file name under
   RUNNER_TEMP), the notes are added to that file (`save`); each of the
   job's processes adds its own (Act, the Status step, what Plan cost).
3. **Sent with the tick's identity.** The step "Write the ledgers to the
   lab" (scripts/ledgers_direct.py), which holds no GitHub token, sends each
   ledger's notes as direct lines to the broker's `POST
   /v1/sessions/ledger`, which stamps the tick's run as their writer.

A direct line's key is derived from its comment's id (`direct_key`): the
session store's run compares the store's direct lines with the comments it
reads anyway (scripts/session_tick.py), and a line written twice is kept
once. No reader takes a direct line yet (the store leaves them out unless a
read asks), so nothing the engine decides changes here. The switch, when the
comparison has held for a week: the writers write the store first and no
comment, and the readers take direct lines (control#2829).

Pure standard library; never fails its caller.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
from datetime import datetime, timezone

from . import ledgerstore
from .github import ACTIONS_BOT

__all__ = ["OUTBOX", "note", "forget", "direct_key", "ledger_of_title", "save", "load", "out_path", "twins"]

# What this process wrote on ledger issues, in order: {ledger, key, month, body, at, comment_id}.
OUTBOX: list = []
_KEY = re.compile(r"st-[0-9a-f]{32}")
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
SCHEMA = 1


def direct_key(comment_id: int) -> str:
    """The direct line's key for the line its comment `comment_id` holds:
    the same comment, the same key, whoever sends it and however often."""
    return "st-" + hashlib.sha256(f"direct:gh-{int(comment_id)}".encode("ascii")).hexdigest()[:32]


def forget(comment_id: int) -> None:
    """Take back the note of a comment its writer made again (ledgerwrite.py), before it is sent as a line of its own."""
    OUTBOX[:] = [entry for entry in OUTBOX if entry.get("comment_id") != comment_id]


def ledger_of_title(title: str) -> str | None:
    """The store's name of the ledger an issue of this title is a month of
    (`Runs 2026-12` -> `runs`), or None for any other issue."""
    month = ledgerstore.month_of_title(title)
    if not month:
        return None
    return ledgerstore.BY_TITLE.get(str(title)[: -len(month) - 1])


def note(title: str, written, body: str) -> bool:
    """Note the comment GitHub answered `written` with, on an issue of this
    title, when that issue is a ledger's month: True when noted. A comment
    GitHub's answer does not describe is not noted (the comparison then
    finds its line missing, as it should)."""
    ledger = ledger_of_title(title)
    if ledger is None or not isinstance(written, dict):
        return False
    cid, at = written.get("id"), written.get("created_at")
    if not isinstance(cid, int) or isinstance(cid, bool) or cid <= 0 or not (isinstance(at, str) and _STAMP.fullmatch(at)):
        return False
    text = written.get("body") if isinstance(written.get("body"), str) else body
    # The bot's note on an issue made twice is no line (ledgerstore.mirror_lines).
    if not isinstance(text, str) or not text.strip() or ledgerstore._DUPLICATE_NOTE.match(text):
        return False
    OUTBOX.append({"ledger": ledger, "key": direct_key(cid), "month": ledgerstore.month_of_title(title), "body": text, "at": at, "comment_id": cid})
    return True


def out_path(environ=None) -> str | None:
    """Where this job keeps its notes: LEDGER_DIRECT_FILE, a plain file name,
    under RUNNER_TEMP; None when either is missing or off."""
    environ = os.environ if environ is None else environ
    name, temp = str(environ.get("LEDGER_DIRECT_FILE") or ""), str(environ.get("RUNNER_TEMP") or "")
    if not _FILE_NAME.fullmatch(name) or not temp:
        return None
    return os.path.join(temp, name)


def load(path: str) -> list:
    """The notes a file holds (each checked), [] when there is none."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("lines"), list):
        return []
    out = []
    for entry in data["lines"]:
        if (isinstance(entry, dict) and entry.get("ledger") in ledgerstore.LEDGERS and isinstance(entry.get("key"), str) and _KEY.fullmatch(entry["key"])
                and isinstance(entry.get("body"), str) and entry["body"] and isinstance(entry.get("at"), str) and _STAMP.fullmatch(entry["at"])
                and isinstance(entry.get("month"), str) and isinstance(entry.get("comment_id"), int)
                and entry["key"] == direct_key(entry["comment_id"])):
            out.append({k: entry[k] for k in ("ledger", "key", "month", "body", "at", "comment_id")})
    return out


def save(path: str | None = None, entries: list | None = None) -> int:
    """Add this process's notes to the job's file (the steps run one after
    another; each adds, none overwrites): how many it holds now. Never
    raises: a note that cannot be kept is a line the comparison finds
    missing."""
    path = out_path() if path is None else path
    entries = OUTBOX if entries is None else entries
    if not path or not entries:
        return 0
    try:
        held = load(path)
        seen = {entry["key"] for entry in held}
        held += [entry for entry in entries if entry["key"] not in seen and not seen.add(entry["key"])]
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"schema": SCHEMA, "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "lines": held}, handle)
        os.replace(tmp, path)
        return len(held)
    except (OSError, TypeError, ValueError):
        return 0


def as_store_lines(entries: list) -> dict:
    """The notes as the store's direct lines, by ledger: {ledger: [{key,
    month, body, author, at}]}, each ledger's in the order written."""
    out: dict = {}
    for entry in entries:
        out.setdefault(entry["ledger"], []).append({"key": entry["key"], "month": entry["month"], "body": entry["body"], "author": ACTIONS_BOT,
                                                    "at": entry["at"]})
    return out


def twins(mirror: list, direct_keys) -> dict:
    """The store's direct lines of a ledger against the mirror's comments
    (ledgerstore.mirror_lines): `twinned`, the mirror's lines with a direct
    line; `orphans`, the direct keys with no comment in the mirror (a line
    written to the store whose comment is gone, or that was never one: the
    switch waits until there are none)."""
    expected = {direct_key(line["comment_id"]) for line in mirror}
    keys = set(direct_keys)
    return {"twinned": len(expected & keys), "orphans": sorted(keys - expected)}


def _save_at_exit() -> None:
    try:
        save()
    except Exception:  # noqa: BLE001 - a shadow write never fails the step
        pass


atexit.register(_save_at_exit)
