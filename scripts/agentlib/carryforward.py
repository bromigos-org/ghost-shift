"""Last call's items, carried into the next brief (docs/meetings.md,
"Carried into the next brief").

A digest schedule with `carry_forward: <the wrap-up's id>` opens with what
the last call asked for and where each item stands. All of it is code, not
the model's:

- The prepare job finds the wrap-up's newest digest (github-actions[bot]'s)
  and reads its machine block (agentlib/wrapup.py `block`): the call's date,
  the next call's date, and every action, automation ask and open question
  still standing, each with its identity (`meeting/<date>/L0123`). It writes
  them as `_carry.json` beside the snapshot, so the model sees them too.
- The file step matches each item to the tracker snapshot by identity, never
  by title: the item whose text carries `key meeting/<date>/L0123` (the
  wrap-up's proposals end with that line), or the ticket ref the wrap-up
  already found. Where it stands is the tracker's state, with the item as
  evidence. An item the snapshot does not show has **no evidence**. That
  is never "done": the snapshot holds open items, so a finished item is
  missing from it as much as one nobody filed.
- From `follow_through_days` after the call, every item with no movement is
  listed as such. No movement means:
  - no ticket at all;
  - a ticket not started, and not updated since the call;
  - no evidence.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import date as Date, datetime, timedelta

from . import wrapup

__all__ = ["FILE", "find", "standing", "render", "dashboard", "DASHBOARD_RE"]

FILE = "_carry.json"
_STARTED = ("started", "in progress", "in review")
_DONE = ("completed", "done")
_DECLINED = ("cancelled", "canceled", "declined", "duplicate")
STATES = ("done", "moving", "updated since the call", "declined", "not started", "no evidence", "said, no ticket", "the founders'")
MOVED = ("done", "moving", "updated since the call", "declined")
DASHBOARD = "<!-- agent-call-dashboard call={} -->"
DASHBOARD_RE = re.compile(r"<!-- agent-call-dashboard call=(20[0-9]{2}-[0-9]{2}-[0-9]{2}) -->")


def find(digests: list[dict], bot: str) -> dict | None:
    """The newest wrap-up digest's block, from that schedule's digests (each
    an issue), by `bot` only: {"call", "digest": {number, url, created_at}}."""
    for issue in sorted(digests, key=lambda i: (i.get("created_at") or "", i.get("number") or 0), reverse=True):
        if ((issue.get("user") or {}).get("login") or "") != bot:
            continue
        block = wrapup.parse_block(issue.get("body") or "")
        if block is not None:
            return {"call": block, "digest": {"number": issue.get("number"), "url": issue.get("html_url"), "created_at": issue.get("created_at")}}
    return None


def _items(snapshot: dict | None) -> list[dict]:
    return [i for t in (snapshot or {}).get("trackers") or [] for p in t.get("projects") or [] for i in p.get("items") or [] if isinstance(i, dict)]


# Linear's Markdown escapes every punctuation character the broker writes
# (broker/linear.py `doc_markdown`), so the snapshot of a Linear item reads
# `For the system\: key meeting/2026\-11\-29/L0165`.
_ESCAPED = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|<>~@:&=])")


def _has_key(text: str, identity: str) -> bool:
    """Does an item's text carry the system's key line for `identity`, as
    the broker writes it for any tracker (broker.py `_has_key`'s rule)?"""
    plain = _ESCAPED.sub(r"\1", text or "")
    return re.search(r"(?:\bKey:|For the system: key)\s+" + re.escape(identity) + r"(?![A-Za-z0-9/._-])", plain) is not None


def _day(value) -> Date | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date() if value else None
    except ValueError:
        return None


def standing(carry: dict, snapshot: dict | None, today: Date, days: int) -> dict:
    """Each carried item with where it stands: {"rows", "untracked",
    "still", "due", "due_on"}. Each row has `state` (done, declined, moving,
    not started, said with no ticket, no evidence, the founders'), its
    `evidence` (ref and url) or None, and `still` (no movement, once due)."""
    call = carry["call"]
    called = _day(call["date"])
    due_on = called + timedelta(days=days) if called else None
    due = bool(due_on and today >= due_on)
    tracked = _items(snapshot)
    rows = []
    for entry in call["items"]:
        hit = next((i for i in tracked if _has_key(i.get("text") or "", entry["identity"])), None)
        if hit is None and entry["ticket"]:
            hit = next((i for i in tracked if i.get("ref") == entry["ticket"]), None)
        group = ((hit or {}).get("group") or (hit or {}).get("state") or "").lower()
        if hit is not None:
            if group in _DONE:
                state = "done"
            elif group in _DECLINED:
                state = "declined"
            elif group in _STARTED:
                state = "moving"
            else:
                updated = _day(hit.get("updated_at"))
                state = "updated since the call" if updated and called and updated > called else "not started"
        elif entry["outward"]:
            state = "the founders'"
        elif entry["ticket"] or entry["proposed"]:
            state = "no evidence"
        else:
            state = "said, no ticket"
        rows.append(dict(entry, state=state, evidence={"ref": hit.get("ref"), "url": hit.get("url"), "state": hit.get("state")} if hit else None,
                         still=due and state in ("not started", "no evidence", "said, no ticket")))
    return {"rows": rows, "untracked": [r for r in rows if r["state"] == "said, no ticket"], "still": [r for r in rows if r["still"]], "due": due,
            "due_on": due_on.isoformat() if due_on else None}


def _evidence(row: dict) -> str:
    ev = row["evidence"]
    if not ev:
        return "no evidence in the tracker snapshot"
    where = ev["ref"] or "the tracker item"
    return f"{where}" + (f" ({ev['url']})" if ev.get("url") else "") + (f", {ev['state']}" if ev.get("state") else "")


def _line(row: dict, call_date: str) -> str:
    who = row["owner"] or "owner unclear"
    due = f"; due {row['due']}" if row["due"] else ""
    lines = ", ".join(f"L{n:04d}" for n in row["lines"]) or "its record"
    return f"- {row['title']} [{who}{due}]: **{row['state']}**, {_evidence(row)}. Said in the call of {call_date}, {lines}."


def render(carry: dict | None, result: dict | None, schedule_id: str) -> str:
    """The section the digest opens with. Without a wrap-up, it says so."""
    if carry is None or result is None:
        return (f"## Since the last call\n\nNo wrap-up of a call was found (`{schedule_id}` has filed none yet), so nothing is carried forward.\n")
    call, digest = carry["call"], carry["digest"]
    link = f" ([wrap-up]({digest['url']}))" if digest.get("url") else ""
    out = [f"## Since the last call ({call['date']}){link}", ""]
    out.append(f"Next call: {call['next']}." if call["next"] else "Next call: not set. The last call's record has no `Next call: YYYY-MM-DD` line.")
    out += ["", f"{len(result['rows'])} item(s) from the call. Where each stands, from the tracker snapshot; an item the snapshot doesn't show has no "
            "evidence, which is not the same as done.", ""]
    out += [_line(r, call["date"]) for r in result["rows"]] or ["- Nothing was carried: the wrap-up listed no action, automation ask or open question."]
    out += ["", "### Said in the call, still no ticket", ""]
    out += [_line(r, call["date"]) for r in result["untracked"]] or ["- None."]
    out += ["", "### No movement since the call", ""]
    if result["due"]:
        out += [_line(r, call["date"]) for r in result["still"]] or ["- None: every item moved or is done."]
    else:
        out.append(f"- Checked from {result['due_on']}, a few days after the call." if result["due_on"] else "- The call's date could not be read.")
    return "\n".join(out) + "\n"


def dashboard(carry: dict, result: dict, today: Date, clean) -> str:
    """The call's one-page dashboard (docs/meetings.md, "The call's
    dashboard"): counts by state and by owner, what moved since the call,
    what hasn't, as a comment on the wrap-up's digest, edited in place by
    every brief that carries the call forward. The pie is GitHub's own
    Mermaid; nothing is rendered elsewhere. `clean` neutralises text the
    model wrote (titles, owners)."""
    call, rows = carry["call"], result["rows"]
    counts = {state: sum(1 for r in rows if r["state"] == state) for state in STATES}
    owners: dict = {}
    for row in rows:
        mine = owners.setdefault(clean(row["owner"] or "owner unclear"), {"items": 0, "moved": 0, "still": 0})
        mine["items"] += 1
        mine["moved"] += row["state"] in MOVED
        mine["still"] += row["still"]
    out = [DASHBOARD.format(call["date"]), f"## Call dashboard: {call['date']}", "",
           f"As of {today.isoformat()}, from the tracker snapshot: {len(rows)} item(s) from the call, "
           f"{sum(counts[s] for s in MOVED)} moved, {len(result['still'])} with no movement"
           + ("" if result["due"] else f" (the follow-through check starts {result['due_on']})") + ". No evidence is not done.", ""]
    out.append(f"Next call: {call['next']}." if call["next"] else "Next call: not set.")
    if rows:
        out += ["", "```mermaid", "pie showData title Items by state"]
        out += [f'    "{state}" : {count}' for state, count in counts.items() if count]
        out += ["```"]
    out += ["", "### By state", "", "| State | Items |", "| --- | --- |"]
    out += [f"| {state} | {count} |" for state, count in counts.items() if count] or ["| none | 0 |"]
    out += ["", "### By owner", "", "| Owner | Items | Moved | No movement |", "| --- | --- | --- | --- |"]
    out += [f"| {owner} | {n['items']} | {n['moved']} | {n['still']} |" for owner, n in sorted(owners.items(), key=lambda kv: (kv[0] == "owner unclear", kv[0]))] \
        or ["| none | 0 | 0 | 0 |"]
    out += ["", "### Moved since the call", ""]
    out += [f"- {clean(r['title'])}: **{r['state']}**, {clean(_evidence(r))}" for r in rows if r["state"] in MOVED] or ["- Nothing yet."]
    out += ["", "### No movement", ""]
    if result["due"]:
        out += [f"- {clean(r['title'])} [{clean(r['owner'] or 'owner unclear')}]: **{r['state']}**" for r in result["still"]] or ["- None."]
    else:
        out.append(f"- Checked from {result['due_on']}.")
    return "\n".join(out) + "\n"

