"""A ready Linear issue whose GitHub issue closed, and that nobody handed
over again (docs/linear.md, "A ready issue whose GitHub issue closed";
decided 2026-12-09 after the pipeline audit, control#2149).

Linear lists an issue as ready for as long as it carries the ready label and
is open. When the GitHub issue the tick filed for it closed, the take path
took it again only if a member handed it over again after the close; else it
counted "its issue was closed and it was not handed over again" every tick,
forever, and the issue sat ready in Linear with no word (one company had 5 on
9 Dec 2026). Linear has no grooming of its own, so nothing else moved them.

Now each such issue gets one step, decided here in code from what GitHub and
the tick's own ledgers say, never from what a model wrote:

  * `wait`: closed less than STALE_AFTER ago. A person who closed it may
    still hand it over again, and the follow-back's "closed without a merge"
    comment has just told them how.
  * `done`: its work merged (the Runs ledger's merged line), or a person
    closed the GitHub issue as completed. The Linear issue moves to the
    team's done state, the comment naming the pull request or who closed it.
  * `cancel`: a person closed it as not planned or a duplicate, or the
    owner dropped it (the system's "Dropped by the owner" comment), or the
    system closed it without a merge a second time. The Linear issue moves
    to the team's first cancelled state, with the reason, and goes back to
    whoever handed it over.
  * `again`: the system closed it without a merge, once (a stopped run the
    lead dropped, a split, an alert that cleared). Nobody declined the
    Linear issue itself, so the lead hands it to a ghost once more: a fresh
    GitHub issue through the same take path and the same checks, with a
    comment saying why.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

__all__ = ["STALE_AFTER", "READS_PER_TICK", "step", "closing_words", "text", "count_line"]

STALE_AFTER = timedelta(days=1)
# Comments read a tick to tell the system's closures apart (one per issue).
READS_PER_TICK = 3
_OWNER_DROP = re.compile(r"\ADropped by the owner\b")
_MARKER = re.compile(r"<!--.*?-->", re.S)
_HOW = {"completed": "as completed", "not_planned": "as not planned", "duplicate": "as a duplicate"}


def _time(value) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _login(issue: dict, key: str) -> str:
    return str(((issue or {}).get(key) or {}).get("login") or "")


def closing_words(comments: list[dict], bots, closed_at) -> str:
    """The system's own last word on an issue up to its close (a bot's
    newest comment then), on one line, without markers: why the system
    closed it. '' when it said nothing."""
    until = _time(closed_at)
    said = [c for c in comments or () if str((c.get("user") or {}).get("login") or "") in set(bots)
            and (until is None or (_time(c.get("created_at")) or until) <= until + timedelta(minutes=5))]
    said.sort(key=lambda c: str(c.get("created_at") or ""))
    if not said:
        return ""
    body = _MARKER.sub("", str(said[-1].get("body") or "")).strip()
    return " ".join(body.split("\n\n", 1)[0].split())[:300]


def step(issue: dict, now: datetime, bots, merged_pr: int | None = None, filings: int = 1, words: str | None = None) -> tuple[str, str]:
    """(`wait`, `done`, `cancel`, `again` or `read`, the reason in words)
    for a ready Linear issue whose GitHub issue (`issue`, as GitHub gives
    it: closed_at, state_reason, closed_by) closed and was not handed over
    again. `merged_pr`: the pull request the Runs ledger says merged for it.
    `filings`: how many times the tick filed an issue for this item (its
    ledger lines). `words`: the system's closing comment (`closing_words`),
    or None when not read yet: a closure by the system then answers `read`,
    and the caller reads the comments and asks again."""
    closed = _time((issue or {}).get("closed_at"))
    if closed is None or now - closed < STALE_AFTER:
        return "wait", ""
    number = (issue or {}).get("number")
    if merged_pr:
        return "done", f"its work merged in pull request #{int(merged_pr)}"
    how = _HOW.get(str((issue or {}).get("state_reason") or ""), "")
    by = _login(issue, "closed_by")
    if by and by not in set(bots):
        if (issue or {}).get("state_reason") == "completed":
            return "done", f"{by} closed issue #{number} on GitHub as completed"
        return "cancel", f"{by} closed issue #{number} on GitHub {how or 'without a merge'}"
    if words is None:
        return "read", ""
    said = f" (it said: \"{words}\")" if words else ""
    if _OWNER_DROP.match(words or ""):
        return "cancel", f"the owner dropped issue #{number} on GitHub{said}"
    if filings >= 2:
        return "cancel", (f"the system closed issue #{number} without a merge, and this was already its second try"
                          f"{said}; a person decides what comes next")
    return "again", f"the system closed issue #{number} {how or ''} without a merge{said}, and nobody declined this item".replace("  ", " ")


def text(kind: str, why: str, where: str, ready_label: str, back: bool) -> str:
    """The one comment on the Linear issue for its step."""
    if kind == "again":
        return (f"Handed to a ghost again: {why} ({where}). The lead files a fresh GitHub issue for it, once, and the same checks judge "
                "the work. If it should not be done, cancel it here.")
    if kind == "done":
        return (f"Closed as done: {why} ({where}), and this item was still marked ready. To hand it to a ghost again, reopen it and take "
                f"the label `{ready_label}` off and put it back on.")
    return (f"Cancelled: {why} ({where}), and nobody handed this item over again for a day" + (", so it goes back to the person who handed it "
            "over" if back else "") + f". To hand it to a ghost again, reopen it and take the label `{ready_label}` off and put it back on.")


def count_line(kind: str) -> str:
    """The tick's count of ready items, for each step."""
    return {"wait": "its issue was closed and it was not handed over again (waits a day)",
            "read": "its issue was closed by the system; read next tick",
            "done": "its issue was closed: closed as done in the tracker",
            "cancel": "its issue was closed: cancelled in the tracker, with the reason",
            "again": "its issue was closed by the system: handed to a ghost again"}[kind]
