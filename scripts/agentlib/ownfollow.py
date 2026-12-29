"""A scheduled job follows up its own earlier tickets (docs/schedules.md,
"A job follows up its own tickets"; GS-301).

A job with `follow_up_own: true` (and `tracker-read`, `file_to: tracker`)
asks the tracker snapshot for every item the system made for its requests,
of any state (the broker's `own`: key `schedule/<job>/...`). Code sorts
them three ways, before the model starts and again when the file job files:

- **done** (the tracker's `completed`, changed in the last JUDGE_DAYS): its
  after picture is queued for judging. The run gets it in `_own_tickets.json`
  (`judge`) and says, against today's renders, whether the change did what
  the ticket asked.
- **open for more than OPEN_DAYS** since it was made: raised to the lead. The
  file job asks for one `for:lead` ticket per such item, keyed by the item
  and the day it was made, so it is one ticket ever (the tick makes each key
  once).
- **declined** (the tracker's `cancelled`): never proposed again. The run is
  told, and the file job drops any proposal whose title is the same idea
  (`schedroute.similar`) and says so in the digest.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import schedroute

__all__ = ["FILE", "OPEN_DAYS", "JUDGE_DAYS", "own_items", "follow", "prompt_section", "lead_entries", "drop_declined"]

FILE = "_own_tickets.json"
OPEN_DAYS = 14
JUDGE_DAYS = 14
MAX_EACH = 20
_OPEN_GROUPS = ("backlog", "unstarted", "started", "triage")
_REF = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")


def _when(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def own_items(snapshot: dict | None) -> list[dict]:
    """The job's own items in a tracker snapshot (agentlib/trackerread.py),
    every tracker's, with a reference."""
    out = []
    for tracker in (snapshot or {}).get("trackers") or []:
        for item in tracker.get("own") or [] if isinstance(tracker, dict) else []:
            if isinstance(item, dict) and isinstance(item.get("ref"), str) and _REF.fullmatch(item["ref"]):
                out.append(item)
    return out


def follow(items: list[dict], now: datetime) -> dict:
    """{judge, to_lead, declined}: each a list of {ref, url, title, ...}, oldest first."""
    judge, to_lead, declined = [], [], []
    for item in items:
        group = str(item.get("group") or "")
        made, changed = _when(item.get("created_at")), _when(item.get("updated_at"))
        row = {"ref": item["ref"], "url": item.get("url"), "title": str(item.get("title") or "")[:200]}
        if group == "completed":
            if changed is not None and now - changed <= timedelta(days=JUDGE_DAYS):
                judge.append(dict(row, done_at=item.get("updated_at")))
        elif group == "cancelled":
            declined.append(dict(row, declined_at=item.get("updated_at")))
        elif group in _OPEN_GROUPS and made is not None and now - made > timedelta(days=OPEN_DAYS):
            to_lead.append(dict(row, created_at=item.get("created_at"), days=(now - made).days, state=item.get("state")))
    judge.sort(key=lambda r: (str(r.get("done_at") or ""), r["ref"]))
    to_lead.sort(key=lambda r: (str(r.get("created_at") or ""), r["ref"]))
    declined.sort(key=lambda r: (str(r.get("declined_at") or ""), r["ref"]))
    return {"schema": 1, "judge": judge[:MAX_EACH], "to_lead": to_lead[:MAX_EACH], "declined": declined, "open_days": OPEN_DAYS,
            "judge_days": JUDGE_DAYS}


def prompt_section(followed: dict) -> str:
    """What the run reads of its own earlier tickets, in the prompt's words."""
    def lines(rows, what):
        return "\n".join(f"- {r['ref']} {r['title']}" + (f" ({what(r)})" if what else "") for r in rows) or "- none"
    return ("\n\n**Your earlier tickets** (`" + FILE + "`, from the tracker; code sorted them):\n"
            f"- **Done in the last {followed['judge_days']} days: judge each.** Find its surface in today's renders (`_renders.json`) and say, "
            "under a heading `Judged:`, one line each: the ticket, whether the screens now do what it asked (yes, partly, no) and the render "
            "that shows it. A ticket whose surface is not in today's renders: say \"not in today's renders\".\n"
            + lines(followed["judge"], None) + "\n"
            f"- **Open for more than {followed['open_days']} days: raised to the lead.** The file step asks the lead to decide each (work it, "
            "narrow it or close it); you propose nothing about them.\n" + lines(followed["to_lead"], lambda r: f"{r['days']} days") + "\n"
            "- **Declined: never propose these ideas again**, in any words; the file step drops a proposal that repeats one.\n"
            + lines(followed["declined"], None) + "\n")


def lead_entries(followed: dict, job_name: str, control_repo: str, run_url: str = "") -> list[dict]:
    """One `for:lead` tracker entry per item open past OPEN_DAYS: keyed by
    the item and the day it was made, so it is asked for on every run and
    made once."""
    out = []
    for row in followed.get("to_lead") or []:
        made = str(row.get("created_at") or "")[:10]
        title = f"Decide {row['ref']}: open {row['days']} days since {job_name} filed it"[:110]
        body = (f"{job_name} filed {row['ref']} ({row['title']}) on {made}, and it has been open {row['days']} days"
                f"{' in ' + str(row['state']) if row.get('state') else ''}. Its follow-up raises it to the lead: work it (a ghost starts it), "
                "narrow it, or close it as not needed with the reason.\n\n"
                f"Item: {row.get('url') or row['ref']}")
        key = schedroute.identity(schedroute.fingerprint(f"follow up {row['ref']}"), made)
        _where, labels = schedroute.route("", body, control_repo, "lead")
        out.append({"title": title, "text": schedroute.text(title, body, job_name, "lead", key, run_url, size="S"), "labels": labels,
                    "assignee": "", "identity": key})
    return out


def drop_declined(items: list[dict], followed: dict) -> tuple[list[dict], list[str]]:
    """(the proposals that repeat no declined idea, a note for each dropped)."""
    kept, notes = [], []
    declined = followed.get("declined") or []
    for item in items:
        same = next((d for d in declined if schedroute.similar(str(item.get("title") or ""), d["title"])), None)
        if same is None:
            kept.append(item)
        else:
            notes.append(f"dropped \"{str(item.get('title') or '')[:80]}\": {same['ref']} proposed this and it was declined")
    return kept, notes
