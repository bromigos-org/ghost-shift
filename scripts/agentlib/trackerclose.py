"""A tracker item and its GitHub copy close together (decided 2026-12-09,
the work-flow audit's fourth root cause, "the two trackers drift apart",
control#2149).

One rule, in both directions, so neither side can undo the other:

  * **The item closes in the tracker** (Plane: finished or cancelled):
    its open GitHub copy is closed too, with a comment naming the item
    (finished: as completed; cancelled: as not planned), and the ghost's own
    open pull request with it, its branch kept (`closed_with_item`). A copy
    closed this way sends nothing back: the item is closed already.
  * **The GitHub copy closes without the ghost's merge**, by who closed it
    and how (`how_closed`):
      - a person closed it as completed: the item goes to its done state
        (that person said it is done);
      - the system closed it as completed (a change that closes it landed,
        its hand-off card was done, a ghost found it done already): the
        item is done too (`landed`), but for one only moved to the tracker;
      - a person closed it as not planned: the item is cancelled;
      - anything else (the system closed it otherwise, a duplicate, no reason, or who
        closed it cannot be read): the item goes back to the lead with the
        reason, out of In Progress into the backlog grooming reads, and may
        be offered to a ghost again. Never cancelled by itself.
  * An item the tracker lists as finished or cancelled is never moved by a
    GitHub close: that is the item closing first (the first rule), or a
    person who closed both.

Standard library only."""

from __future__ import annotations

import hashlib

__all__ = ["closed_items", "how_closed", "this_tick", "closing_words", "done_already", "landed", "LEAD", "DONE", "DROPPED", "BACKLOG", "FOUND_DONE", "reason_words", "first_comment", "closed_with_item", "person_wrote", "reviews", "pull_comment", "mirror_comment", "MARKER"]

LEAD, DONE, DROPPED = "lead", "done", "dropped"
# Where an item the lead takes back waits: the backlog grooming reads.
BACKLOG = "group:backlog"
ALREADY_DONE = "already-done"      # scripts/work.py DONE_LABEL
FOUND_DONE = "a ghost found nothing left to change, and the reviewer agreed that the default branch does what it asks"
# Accounts that are never "a person" closing an issue, besides the business's own bot.
_MACHINES = ("github-actions", "dependabot", "renovate")
MARKER = "<!-- agent-tracker-closed item={item} -->"


def closed_items(doc) -> dict | None:
    """{item id: {ref, group, updated_at, key}} of the items the tracker listed
    as finished (`completed`) or cancelled (`cancelled`) in its last days
    (the broker's `keep.closed`, docs/lead.md "Keeping the cards true"), or
    None when this tick's answer did not list them (a tracker without the
    card keeper, or an older broker): then nothing is known closed."""
    if not isinstance(doc, dict) or doc.get("keep") is not True:
        return None
    out: dict = {}
    for project in doc.get("projects") or []:
        if not isinstance(project, dict):
            continue
        for row in (project.get("keep") or {}).get("closed") or [] if isinstance(project.get("keep"), dict) else []:
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row.get("group") in ("completed", "cancelled"):
                out[row["id"]] = {"ref": str(row.get("ref") or ""), "group": row["group"], "updated_at": row.get("updated_at"), "key": str(row.get("key") or "")}
    return out


def by_system(login: str, bot_login: str) -> bool:
    """Is this account the system's own, the merge line's included: not a person, no Actions run and no dependency bot?"""
    return bool(login) and _machine(login, bot_login) and login.lower().removesuffix("[bot]") not in _MACHINES


def _machine(login: str, bot_login: str) -> bool:
    plain = str(login or "").lower().removesuffix("[bot]")
    return not plain or plain == str(bot_login or "").lower().removesuffix("[bot]") or str(login).lower().endswith("[bot]") or plain in _MACHINES


def done_already(issue: dict | None, bot_login: str) -> bool:
    """Did a ghost find the work done already, and the reviewer agree
    (docs/tickets.md, "Already done")? The run's last step then closes the
    issue as completed, as the system, with that label (scripts/work.py)."""
    if not isinstance(issue, dict) or issue.get("state") != "closed" or str(issue.get("state_reason") or "").lower() != "completed":
        return False
    by = ((issue.get("closed_by") or {}).get("login") or "") if isinstance(issue.get("closed_by"), dict) else ""
    names = {label.get("name") if isinstance(label, dict) else label for label in issue.get("labels") or []}
    return bool(by) and _machine(by, bot_login) and ALREADY_DONE in names


def landed(issue: dict | None, bot_login: str) -> bool:
    """Did the system close this copy as completed: a landed change's words closed it (then the merge line's account did), its
    hand-off card was done, or it was `done_already`? Until 2026-12-26 only the last counted: ticket 4701, whose change a builder
    landed that morning, was ready to be started once more. A GitHub Actions run or a dependency bot decides nothing here."""
    if not isinstance(issue, dict) or issue.get("state") != "closed" or str(issue.get("state_reason") or "").lower() != "completed":
        return False
    by = ((issue.get("closed_by") or {}).get("login") or "") if isinstance(issue.get("closed_by"), dict) else ""
    return by_system(by, bot_login)


def how_closed(issue: dict | None, bot_login: str) -> str:
    """How a GitHub copy closed without the ghost's merge decides its item
    (REST's issue: `closed_by`, `state_reason`): DONE (a person, as
    completed; or the system, `landed`), DROPPED (a
    person, as not planned), or LEAD (the system, a duplicate, no reason, or
    unreadable)."""
    if not isinstance(issue, dict) or issue.get("state") != "closed":
        return LEAD
    by = ((issue.get("closed_by") or {}).get("login") or "") if isinstance(issue.get("closed_by"), dict) else ""
    if _machine(by, bot_login):
        return DONE if landed(issue, bot_login) else LEAD
    reason = str(issue.get("state_reason") or "").lower()
    return DONE if reason == "completed" else DROPPED if reason == "not_planned" else LEAD


def this_tick(copies: list, now, most: int) -> list:
    """The closed copies this tick reads, at most `most` of [(line, ...)]: an
    order of its own each tick, so every one has its turn. Oldest first until
    2026-12-17: two items that a later rule had put back In Progress after
    their one "Back to the lead" took the same two of six reads every tick,
    and about 180 waited behind them."""
    def turn(copy) -> str:
        return hashlib.sha256(f"{now.isoformat()}|{copy[0].get('item')}".encode("utf-8")).hexdigest()

    return sorted(copies, key=turn)[:max(0, most)]


def closing_words(issue: dict, comments: list) -> str:
    """What the person who closed a copy last wrote on it, for its item
    ("Duplicate of ..."), or '' (the system closed it, or they wrote nothing)."""
    by = str(((issue or {}).get("closed_by") or {}).get("login") or "")
    if not by:
        return ""
    said = [c for c in comments or [] if isinstance(c, dict) and str((c.get("user") or {}).get("login") or "") == by]
    return str(said[-1].get("body") or "").strip() if said else ""


def reason_words(issue: dict | None, bot_login: str, labels=(), stop: str = "") -> str:
    """Why a copy was closed, in plain words, for the item's comment: who
    closed it and how, the stop labels it carried, and the system's own last
    stop (`stop`, agentlib/feed.py `explain`) when there is one."""
    parts = []
    if isinstance(issue, dict):
        by = ((issue.get("closed_by") or {}).get("login") or "") if isinstance(issue.get("closed_by"), dict) else ""
        reason = {"completed": "as completed", "not_planned": "as not planned", "duplicate": "as a duplicate"}.get(
            str(issue.get("state_reason") or "").lower(), "")
        who = "the system" if by and _machine(by, bot_login) else by or "someone"
        parts.append(f"closed by {who}" + (f" {reason}" if reason else ""))
    shown = [label for label in labels if label]
    if shown:
        parts.append("it carried " + ", ".join(f"`{label}`" for label in shown[:4]))
    out = "; ".join(parts) or "closed without a merge"
    return out + (f". The last stop: {stop}" if stop else "")


def first_comment(ref: str, repo: str, pr: int, item: str) -> str:
    """The comment on the ticket a builder's hand-off was for, once the
    hand-off's own ticket is done."""
    return (f"What was left of this ticket was done from its hand-off card, {ref}: {repo}#{int(pr)} merged, and the card is done. So this ticket is closed "
            "as completed. Reopen it if something of it is still missing.\n\n" + MARKER.format(item=item))


def mirror_comment(ref: str, group: str, item: str) -> str:
    """The comment a GitHub copy gets when its item closed in the tracker."""
    word = "finished" if group == "completed" else "cancelled"
    how = "as completed" if group == "completed" else "as not planned, with the ghost's own open pull request"
    return (f"{ref or 'Its tracker item'} was {word} in the tracker, so this copy is closed {how}. "
            "To work on it again, reopen the item in the tracker and hand it to a ghost; the next tick files a fresh issue.\n\n"
            + MARKER.format(item=item))


def closed_with_item(issue: dict, comments: list, bot_login: str) -> str | None:
    """The item (ticket 12, or '' when its comment names none) a closed ticket was closed with by the system, or None:
    its last closing was somebody else's, or for another reason."""
    by = ((issue.get("closed_by") or {}).get("login") or "") if isinstance(issue.get("closed_by"), dict) else ""
    said = [str(c.get("body") or "") for c in comments or [] if ((c.get("user") or {}).get("login") or "") == bot_login and "<!-- agent-tracker-closed item=" in str(c.get("body") or "")]
    if not said or not by or not _machine(by, bot_login):
        return None
    first = said[-1].split(" ", 1)[0]
    return first if first.replace("-", "").isalnum() and first[-1:].isdigit() else ""


def person_wrote(entries: list, bot_login: str) -> bool:
    """Did a person write one of these comments or reviews? An account of the lab's forge the business has no name for is a
    machine's there (forgeread.py `_person`); one with no name at all may be anybody's."""
    return any(not login or not (_machine(login, bot_login) or login.endswith("@forge"))
               for login in (str(((entry or {}).get("user") or {}).get("login") or "") for entry in entries or []))


def reviews(gh, org: str, repo: str, number: int) -> list:
    """Who reviewed a pull request, each with `user`; a comment on a line of it is part of a review."""
    from . import homes
    if homes.on_forge(gh, repo):
        return gh.pull_reviews(org, repo, number)
    return gh.paginate(f"repos/{org}/{repo}/pulls/{int(number)}/reviews", max_pages=3)


def pull_comment(ref: str, issue: int, reason: str) -> str:
    """What the ghost's pull request gets when it is closed with its ticket."""
    return (f"{ref or 'Its item'} was {'cancelled' if reason == 'not_planned' else 'finished'} in the tracker and its ticket #{int(issue)} is closed, so nothing would move this change any more. "
            "It is closed without being merged, and its branch stays. To go on with it, reopen the item in the tracker.")
