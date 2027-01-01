"""The number a page job's own issue counts by in its session's address
(docs/pages.md, "A job's own page").

A page belongs to a session and a name, and the session's address has the
number of the job's own issue. That issue doesn't move to the lab's forge
with the repository, so the job's first run there opens a new one, and with
its number the company's page would stop and a second, empty one begin. So the
new issue says in its text which one the job had at GitHub, and the job, the
planner and the session run count by that number.

The number decides whose page is written. So on the forge it is believed only
from an issue the engine's own account opened (runtime.titled_issue), whose
whole text is the one written here for this very job, and which nobody has
edited since, as the broker kept it (forgetickets.py `issue_edits`). A comment
is never read. Anything else is `NotOwn`: no address, so no page that run,
and never another one.

Standard library only.
"""

from __future__ import annotations

import re

from . import brokerclient, pullkeys

__all__ = ["BODY", "NotOwn", "text", "number"]

BODY = ("This job keeps a page of the company's (docs/pages.md, \"A job's own page\"). This issue anchors the job's session, "
        "which its page lives in; its digests are filed as before.")
_KEPT = re.compile(r"<!-- agent-own-issue job=([a-z0-9][a-z0-9-]{0,63}) github=(none|[1-9][0-9]{0,5}) -->"
                   r"(?:\n<!-- agent-write key=[0-9a-f]{64} by=[A-Za-z0-9_.-]{1,64}#[0-9]{1,15} -->)?")       # the broker's own line (forgewrites.py)


class NotOwn(ValueError):
    """The issue doesn't say, in the engine's own words, which one it follows."""

    def __init__(self, why: str):
        super().__init__(why + ". Rename that issue: the job's next run opens a new one")


def text(job: str, before: int | None) -> str:
    """What a page job's own issue says when it is opened on the forge. `before`: the one it had at GitHub."""
    return f"{BODY}\n<!-- agent-own-issue job={job} github={before or 'none'} -->"


def number(gh, cfg, schedule, issue: dict | None) -> int | None:
    """The number for the session's address, from `runtime.titled_issue`'s answer. At GitHub, and for a doctor, the issue's own.
    Raises NotOwn, and GitHubError when who edited it can't be read."""
    if issue is None:
        return None
    own = issue.get("number")
    if not brokerclient.on_forge() or getattr(schedule, "kind", "digest") == "doctor" or not isinstance(own, int) or own < pullkeys.FIRST:
        return own
    said = str(issue.get("body") or "").replace("\r\n", "\n")
    kept = _KEPT.fullmatch(said[len(BODY) + 1:]) if said.startswith(BODY + "\n") else None
    if kept is None:
        raise NotOwn(f"#{own} doesn't have the text the engine opened it with")
    if kept[1] != schedule.id:
        raise NotOwn(f"#{own} was opened for the job {kept[1]}")
    before = own if kept[2] == "none" else int(kept[2])
    if kept[2] != "none" and before >= pullkeys.FIRST:
        raise NotOwn(f"#{own} names #{before}, which is no issue of GitHub's")
    if gh.issue_edits(cfg.org, cfg.control_repo, own):
        raise NotOwn(f"the text of #{own} was edited")
    return before
