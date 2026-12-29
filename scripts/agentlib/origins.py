"""Tickets and pull requests from before their repository moved to the lab
forge (docs/sessions.md, "Tickets from before a move").

They are opened again there by the engine's own account, comments and all
(scripts/reopen.py). So for these the forge's word on who wrote a thing, and
when, is the engine's and the day of the move. What GitHub said is kept in the
session store, one row each, and agentlib/forgetickets.py answers from it.

While a repository has no last row (`end`), not every ticket's row is there,
and none of its tickets or pull requests is read: one without its row would
read as the engine's own words.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

from .forgeread import ForgeError

__all__ = ["Origins", "Moving", "BECAME", "OPENED", "digest_of", "opening", "comment_opening"]

OPENED = re.compile(r"> Moved here from GitHub, where it was #[1-9][0-9]*, ")      # how each starts (`opening`)

# What had become of a number that did not move: the store's own list (sessions/ticketorigin.py).
BECAME = ("completed", "not_planned", "open", "merged", "closed", "open_pulls")


def digest_of(rows: list) -> str:
    """As the store's (sessions/ticketorigin.py `digest_of`): what a repository's last row says of the others."""
    said = [json.dumps(row, sort_keys=True, separators=(",", ":")) for row in sorted(rows, key=lambda row: row["number"])]
    return hashlib.sha256("\n".join(said).encode("utf-8")).hexdigest()


def opening(old: int, author: str, at: str) -> str:
    """The line a ticket opened again starts with: for people, left out of what the engine reads."""
    return f"> Moved here from GitHub, where it was #{old}, written by {author} on {at[:10]}.\n\n"


def comment_opening(author: str, at: str) -> str:
    return f"> Written on GitHub by {author} on {at[:10]}.\n\n"


class Moving(ForgeError):
    """The repository's tickets are still being opened again here: the tick says so, for a tick that starts nothing of it looks idle."""

    def __init__(self, repo: str, here: int):
        super().__init__(0, repo, f"its tickets are being moved to the lab's forge, {here} are there so far; nothing is started from them until all are there")


class Origins:
    """One repository's. `number` in: the forge's; `old`: GitHub's."""

    def __init__(self, repo: str, rows: list, end: dict | None):
        if end is None:
            raise Moving(repo, len(rows))
        try:
            good = end["count"] == len(rows) and digest_of(rows) == end["digest"] and set(end["old"]) == set(BECAME)
            self.twice = frozenset(end["twice"])        # made by the move and made again: no tickets
            self.by_number = {row["number"]: row for row in rows if row["number"] not in self.twice}
            self.by_old = {row["old"]: row for row in self.by_number.values()}
            good = good and len(self.by_old) == len(self.by_number)
            self.became = {number: name for name in BECAME for number in end["old"][name]}
            self.at = end["at"]
        except (KeyError, TypeError, AttributeError):
            good = False
        if not good:
            raise ForgeError(0, repo, "what is kept of its tickets from before the move is not whole")
        self.repo = repo

    def get(self, number: int, kind: str = "issue") -> dict | None:
        """What GitHub said of this one, or None: it was written on the forge."""
        if number in self.twice:
            raise ForgeError(0, f"{self.repo}#{number}", "made twice when the repository moved: it is no ticket")
        row = self.by_number.get(number)
        if row is not None and row["kind"] != kind:
            raise ForgeError(0, f"{self.repo}#{number}", f"kept as {row['kind']}, and it is not one")
        return row["origin"] if row is not None else None

    def old_of(self, number: int) -> int | None:
        row = self.by_number.get(number)
        return row["old"] if row is not None else None

    def gone(self, old: int, kind: str) -> dict:
        """A number of GitHub's that did not move, as far as it is known: closed or not, and how."""
        name = self.became.get(old)
        if name is None or (name in BECAME[3:]) != (kind == "pull"):
            raise ForgeError(0, f"{self.repo}#{old}", "a number from before the repository moved here, and nobody knows what became of it")
        out = {"number": old, "place": "github", "state": "open" if name in ("open", "open_pulls") else "closed", "labels": [], "user": None}
        if kind == "pull":
            return {**out, "merged": name == "merged", "merged_at": self.at if name == "merged" else None, "merge_commit_sha": None}
        return {**out, "state_reason": name if name != "open" else None}
