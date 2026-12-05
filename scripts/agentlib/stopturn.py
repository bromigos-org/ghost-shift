"""A durable cursor for reading stopped tickets, advanced by completed plans."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Sequence
from typing import TypeAlias

Ticket: TypeAlias = tuple[str, int]
JsonValue: TypeAlias = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]


class Rotation:
    """Stage a turn during planning and commit it only after a complete plan."""

    def __init__(self, cursor: Ticket | None = None) -> None:
        self.cursor = cursor
        self.pending: Ticket | None = None

    def select(self, tickets: Sequence[Ticket], limit: int) -> tuple[Ticket, ...]:
        ordered = sorted(set(tickets))
        if not ordered or limit <= 0:
            self.pending = None
            return ()
        start = bisect_right(ordered, self.cursor) if self.cursor is not None else 0
        selected = tuple(ordered[(start + i) % len(ordered)] for i in range(min(limit, len(ordered))))
        self.pending = selected[-1]
        return selected

    def finish(self, completed: bool) -> None:
        if completed and self.pending is not None:
            self.cursor = self.pending
        self.pending = None

    def dump(self) -> list[str | int] | None:
        return list(self.cursor) if self.cursor is not None else None


def restore(value: JsonValue) -> Rotation | None:
    """Missing metadata is an older cache; malformed metadata refuses it."""
    if value is None:
        return Rotation()
    if not isinstance(value, list) or len(value) != 2:
        return None
    repo, number = value
    if not isinstance(repo, str) or not isinstance(number, int) or isinstance(number, bool):
        return None
    if not 0 < number < 10**10 or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", repo):
        return None
    return Rotation((repo, number))
