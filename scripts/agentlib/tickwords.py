"""Fixed words one step of the tick writes and another part of the system reads.

    LIST_UNREAD   how a warning starts that says a list of the session store
                  was not read (scripts/tickets_tick.py `_list`): in the plan's
                  warnings, so on the status feed, where the shift doctor
                  finds it (`store_answer_size`)
    UNREAD_FILE   the file beside the trackers' that carries them to the plan,
                  one JSON string a line
"""
from __future__ import annotations

import json
import os

LIST_UNREAD = "The tick could not read"
UNREAD_FILE = "unread.jsonl"


def unread(beside: str) -> list[str]:
    """The lists this tick's fetch could not read, in its words (`beside`:
    one of the trackers' files it left)."""
    if not beside:
        return []
    try:
        with open(os.path.join(os.path.dirname(beside), UNREAD_FILE), encoding="utf-8") as handle:
            lines = [json.loads(line) for line in handle.read(20000).splitlines()[:20]]
    except (OSError, ValueError):
        return []
    return [line for line in lines if isinstance(line, str) and line.startswith(LIST_UNREAD)]
