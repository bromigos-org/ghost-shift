"""How one request stays one ticket: the switches (business.yml `filing:`;
docs/tickets.md, "One request, one ticket").

In the 17 days to 2026-12-17 one company's tracker took 3,249 new tickets and
closed 1,085; most of the new ones were the system's copies of its own. Each
rule here has a word that puts the old behaviour back.

A desk's ticket that an open issue already covers: `desk_result`
answers it `never`, rule `duplicate`, with the open issue it matched as its
`ref` (`repo#n`, the shape broker/desktickets.py `parse_results` takes), and
never calls `create`; only a ticket nothing open covers is created. The match
is the lead's title rule (ghosttickets.titles_agree), as the tick's own
duplicate check. The tick's filing does not call it yet: that hookup is in
gated engine files and is split out of this ticket.

Standard library and agentlib only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["Filing", "FilingError", "CHOICES", "parse", "duplicate_of", "desk_result"]

# A repository's name, as the broker's desk results take it in a `ref`.
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")


class FilingError(ValueError):
    """business.yml `filing` is not of its shape."""


# Each switch: the new way first (the default), then the old.
CHOICES = {
    # What asks for nothing (agentlib/nottickets.py): kept where it is shown, or filed.
    "notes": ("keep", "file"),
}


@dataclass(frozen=True)
class Filing:
    notes: str = "keep"

    @property
    def keeps_notes(self) -> bool:
        return self.notes == "keep"


def parse(data) -> Filing:
    """`filing`, or the new ways when absent. Strict: unknown keys are errors."""
    if data is None:
        return Filing()
    if not isinstance(data, dict):
        raise FilingError("`filing` must be a mapping")
    extra = sorted(set(data) - set(CHOICES))
    if extra:
        raise FilingError(f"unknown key(s) in filing: {', '.join(extra)}")
    for key, value in data.items():
        if value not in CHOICES[key]:
            raise FilingError(f"`filing.{key}` is one of: {', '.join(CHOICES[key])}")
    return Filing(**data)


def duplicate_of(title: str, open_items) -> int:
    """The number of the open issue whose title agrees with `title` (the
    lead's rule), the lowest when several do, else 0. `open_items` is a
    repository's open issues and pull requests as GitHub lists them
    (github.py `open_items`); a pull request (`pull_request`) is not a
    ticket and never matches, nor is an item without a number or a title."""
    # Here, not at the top: config.py imports this module, and ghosttickets imports config.
    from . import ghosttickets

    if not isinstance(title, str) or not title.strip():
        return 0
    numbers = sorted(item["number"] for item in open_items or ()
                     if isinstance(item, dict) and "pull_request" not in item and isinstance(item.get("number"), int)
                     and not isinstance(item["number"], bool) and item["number"] > 0
                     and isinstance(item.get("title"), str) and ghosttickets.titles_agree(item["title"], title))
    return numbers[0] if numbers else 0


def desk_result(key: str, ticket: dict, open_items, create, outcome: str = "proposed") -> dict:
    """What became of a desk's ticket `key` ({"key", "outcome", "rule",
    "ref", "url"}). A duplicate of an open issue in the ticket's repository:
    `never`, rule `duplicate`, `ref` that issue, and `create` is not called.
    Otherwise `create(ticket)` files it once and returns the new issue as
    GitHub does ({"number", "html_url"}): `outcome`, `ref` the new issue."""
    repo, title = ticket.get("repo"), ticket.get("title")
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo) or not isinstance(title, str) or not title.strip():
        raise ValueError("a desk ticket needs a repository and a title")
    if outcome not in ("proposed", "started"):
        raise ValueError(f"not an outcome of a filed ticket: {outcome!r}")
    number = duplicate_of(title, open_items)
    if number:
        return {"key": key, "outcome": "never", "rule": "duplicate", "ref": f"{repo}#{number}", "url": None}
    made = create(ticket)
    number = made.get("number") if isinstance(made, dict) else None
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise ValueError(f"the created issue has no number: {made!r}")
    url = made.get("html_url")
    return {"key": key, "outcome": outcome, "rule": None, "ref": f"{repo}#{number}",
            "url": url if isinstance(url, str) and url.startswith("https://") else None}
