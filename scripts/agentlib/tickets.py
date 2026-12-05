"""Tickets a scheduled job asks to file.

The model's answer is a digest plus, optionally, one fenced JSON block:

    ```json
    [{"repo": "name", "title": "...", "body": "..."}]
    ```

The model never files anything itself. This module takes the block out of the
digest and decides, deterministically, which tickets are filed: valid shape,
an allowed repository, not a duplicate of an open issue or of another ticket,
and no more than the schedule's `may_file`.
"""

from __future__ import annotations

import json
import re
import unicodedata

__all__ = ["split_answer", "normalise_title", "select", "select_tracker"]

_FENCE = re.compile(r"^```[ \t]*json[^\n]*\n(.*?)\n```[ \t]*$", re.S | re.M)
MAX_TITLE = 120
MIN_TITLE = 8
MAX_BODY = 8000
MAX_CANDIDATES = 50


def _is_ticket_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) and "title" in item for item in value)


def split_answer(answer: str) -> tuple[str, list, list[str]]:
    """(digest without the ticket block, raw ticket list, notes).

    The LAST fenced json block that holds a list of objects with a `title` is
    the ticket block; other code fences stay in the digest.
    """
    notes: list[str] = []
    chosen = None
    for match in _FENCE.finditer(answer or ""):
        try:
            value = json.loads(match.group(1))
        except ValueError:
            continue
        if _is_ticket_list(value):
            chosen = (match, value)
    if chosen is None:
        return (answer or "").strip(), [], notes
    match, value = chosen
    digest = (answer[: match.start()] + answer[match.end() :]).strip()
    if len(value) > MAX_CANDIDATES:
        notes.append(f"the ticket block listed {len(value)} tickets; only the first {MAX_CANDIDATES} were considered")
        value = value[:MAX_CANDIDATES]
    return digest, value, notes


def normalise_title(title: str) -> str:
    """Titles that differ only in case, punctuation, accents or spacing are
    the same ticket."""
    text = unicodedata.normalize("NFKD", title or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def select(raw: list, allowed_repos: set[str], open_titles: dict[str, set[str]], may_file: int) -> tuple[list[dict], list[str]]:
    """Pick the tickets to file.

    `open_titles` maps a repository to the normalised titles of its open
    issues. Returns (tickets, notes); every ticket left out gets a note, which
    ends up in the digest so nothing disappears silently.
    """
    tickets: list[dict] = []
    notes: list[str] = []
    seen: dict[str, set[str]] = {}
    for item in raw:
        if not isinstance(item, dict):
            notes.append("dropped a ticket that was not an object")
            continue
        repo, title, body = item.get("repo"), item.get("title"), item.get("body")
        if not all(isinstance(v, str) for v in (repo, title, body)) or set(item) - {"repo", "title", "body"}:
            notes.append("dropped a ticket with the wrong fields (need exactly repo, title, body as text)")
            continue
        title = " ".join(title.split())
        shown = title[:80]
        if repo not in allowed_repos:
            notes.append(f"dropped \"{shown}\": `{repo[:60]}` is not a repository this schedule may file in")
            continue
        if not MIN_TITLE <= len(title) <= MAX_TITLE:
            notes.append(f"dropped \"{shown}\": the title must be {MIN_TITLE} to {MAX_TITLE} characters")
            continue
        if not body.strip() or len(body) > MAX_BODY:
            notes.append(f"dropped \"{shown}\": the body is empty or longer than {MAX_BODY} characters")
            continue
        key = normalise_title(title)
        if not key:
            notes.append(f"dropped \"{shown}\": the title has no words")
            continue
        if key in open_titles.get(repo, set()):
            notes.append(f"skipped \"{shown}\" in {repo}: an open issue already has this title")
            continue
        if key in seen.setdefault(repo, set()):
            notes.append(f"skipped \"{shown}\" in {repo}: listed twice")
            continue
        if len(tickets) >= may_file:
            notes.append(f"not filed \"{shown}\" in {repo}: over this schedule's limit of {may_file}")
            continue
        seen[repo].add(key)
        tickets.append({"repo": repo, "title": title, "body": body.strip()})
    return tickets, notes


BOARDS = ("todo", "research")


def select_tracker(raw: list, people: set[str], may_file: int, open_titles: set[str] | None = None) -> tuple[list[dict], list[str]]:
    """Pick the items a `file_to: tracker` schedule asks for (docs/schedules.md,
    "Filing to the tracker"): each `{"title", "body"}` with, optionally,
    `"assignee"` (a person of business.yml's `people`, by GitHub login) and
    `"board"` (`todo` or `research`). Not a duplicate of another item or of
    an open item's title in the tracker snapshot (`open_titles`, normalised),
    no more than `may_file`. Returns ([{title, text, labels, assignee}], notes)."""
    items: list[dict] = []
    notes: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            notes.append("dropped an item that was not an object")
            continue
        title, body = item.get("title"), item.get("body")
        if not all(isinstance(v, str) for v in (title, body)) or set(item) - {"title", "body", "assignee", "board", "repo"}:
            notes.append("dropped an item with the wrong fields (need title and body as text; assignee and board optional)")
            continue
        title = " ".join(title.split())
        shown = title[:80]
        if not MIN_TITLE <= len(title) <= MAX_TITLE:
            notes.append(f"dropped \"{shown}\": the title must be {MIN_TITLE} to {MAX_TITLE} characters")
            continue
        if not body.strip() or len(body) > MAX_BODY or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", body + title):
            notes.append(f"dropped \"{shown}\": the body is empty, longer than {MAX_BODY} characters, or holds control characters")
            continue
        assignee = item.get("assignee") or ""
        if not isinstance(assignee, str) or (assignee and assignee not in people):
            notes.append(f"\"{shown}\": `{str(assignee)[:40]}` is not a person of business.yml's `people`; filed without an assignee")
            assignee = ""
        board = item.get("board") or ""
        if board not in ("", *BOARDS):
            notes.append(f"\"{shown}\": board `{str(board)[:20]}` is not todo or research; filed without one")
            board = ""
        key = normalise_title(title)
        if not key:
            notes.append(f"dropped \"{shown}\": the title has no words")
            continue
        if key in (open_titles or set()):
            notes.append(f"skipped \"{shown}\": an open item in the tracker already has this title")
            continue
        if key in seen:
            notes.append(f"skipped \"{shown}\": listed twice")
            continue
        if len(items) >= may_file:
            notes.append(f"not filed \"{shown}\": over this schedule's limit of {may_file}")
            continue
        seen.add(key)
        items.append({"title": title, "text": body.strip(), "labels": [f"board:{board}"] if board else [], "assignee": assignee})
    return items, notes
