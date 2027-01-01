"""This control repository's number at GitHub, which its sessions are known by
(`github:<number>#<issue>`, docs/sessions.md) wherever its engine runs.

A run at GitHub has it in GITHUB_REPOSITORY_ID. A run on the lab's forge has
the forge's own number there: another repository's at GitHub. So nothing else
reads that variable (tests/test_own_number.py), and on the forge the number is
the account broker's word, from its configuration, in each answer of
`POST /v1/sessions/runs/read` (`learn`); a job that was handed the ledgers' file
finds it there (scripts/ledgers_fetch.py, ledgerread.load_file).

Standard library only.
"""

from __future__ import annotations

import os
import re

from . import brokerclient

__all__ = ["FIELD", "learn", "told", "at_github", "number", "forget"]

FIELD = "repository_id"
_NUMBER_RE = re.compile(r"[1-9][0-9]{0,15}")
_told: int | None = None


def learn(answer) -> None:
    """What the broker's answer, or this run's own ledgers file, says of it. An answer without the field (an older broker's) says nothing."""
    global _told
    value = answer.get(FIELD) if isinstance(answer, dict) else None
    if isinstance(value, str) and _NUMBER_RE.fullmatch(value):
        _told = int(value)


def told() -> str:
    """The broker's word as it came, for the ledgers' file; '' before there is one."""
    return str(_told) if _told else ""


def at_github() -> bool:
    """Is this run GitHub's? Both words for it have to say so: one set wrong gives no number, not the forge's."""
    return not brokerclient.on_forge() and os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/") == "https://github.com"


def number() -> int | None:
    """None when it is not known: then there is no anchor, never one under the forge's number."""
    if not at_github():
        return _told
    own = os.environ.get("GITHUB_REPOSITORY_ID", "")
    return int(own) if _NUMBER_RE.fullmatch(own) else None


def forget() -> None:
    """For the tests: as a process that has just begun."""
    global _told
    _told = None
