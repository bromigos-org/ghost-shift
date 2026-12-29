"""The founders' own items from calls (docs/sessions.md, "The founders' own
items"; docs/meetings.md): what a call gave one founder to do. The wrap-up
files each in the company's tracker, assigned to them, with the call's label
(`meeting:<date>`) and a due day; the tracker index brings it here like any
item. This module reads them for the company's page and reminds each founder
of their own.

- **Whose.** An item with a call's label whose assignee is a member by one of
  their tracker names. Nobody's address or account id is in an answer.
- **Reminders**, where the company turned them on (`remind_founders`). One the morning before the due day and one the morning of it,
  from REMIND_HOUR in the company's own time zone, only to the person it is
  assigned to, once each (`item_reminder`, migration 130). An item filed after
  that hour is reminded of at once. Nothing is said once it is late: the page
  and Needs you say that. The card is taken back when the item is done, given
  to somebody else or moved to a later day.
- **Where it goes.** A notice of the kind `due`: BRODEC and the person's own
  screens, held in their quiet hours. Never Slack, Discord or mail.

The tracker stays the record: nothing here decides or changes an item.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import tracker

__all__ = ["PRIORITY", "REMIND_HOUR", "call_of", "page", "wanted", "remind"]

PRIORITY = "due"
REMIND_HOUR = 8
MAX_ITEMS, MAX_DONE = 60, 20
CALL_LABEL_RE = re.compile(r"meeting:(20[0-9]{2}-[0-9]{2}-[0-9]{2})")
WORDS = {"before": "Due tomorrow", "day": "Due today"}


def call_of(record: dict) -> str | None:
    """The date of the call an item came from, by its label, or None."""
    return next((m.group(1) for m in (CALL_LABEL_RE.fullmatch(str(label)) for label in record.get("labels") or []) if m), None)


def _items(conn, tenant) -> list:
    """The tracker's items with a call's label, each with its owners among the members."""
    out = []
    for kind, project, record, session_id in conn.execute(
            "SELECT tracker, project, record, session_id FROM tracker_entry WHERE tenant_id = %s AND what = 'item' AND removed_at IS NULL "
            "AND record->>'labels' LIKE '%%\"meeting:%%' ORDER BY project, native_id", (tenant.id,)).fetchall():
        item = {**(record or {}), "tracker": kind, "project": project, "session_id": session_id}
        call = call_of(item)
        owners = [sub for sub, role in tenant.members if role in ("owner", "member") and tracker._assigned_to(item, tenant.names_of(sub))]
        if call and item.get("ref") and owners:
            out.append((item, call, owners))
    return out


def _today(conn, tenant, now: datetime) -> tuple:
    zone = tracker.zone(tracker.timezone_of(tracker.projects_of(conn, tenant, now)))
    local = now.astimezone(zone)
    return local.date(), local.hour


def page(conn, tenant, sub: str | None, now: datetime, who) -> dict:
    """`GET /v1/t/{slug}/founder-items`: the open ones, soonest due first,
    then those done; each with its due day, how many days that is from today
    in the company's time zone (negative: late), whose it is (`who(sub)`: a
    handle and a name), the call it came from and when its person was last
    reminded. `remind_hour` is null where the company has no reminders. At most MAX_ITEMS, MAX_DONE of them done."""
    today, _hour = _today(conn, tenant, now)
    said: dict = {}
    for who_sub, kind, ref, due, moment, at in conn.execute(
            "SELECT sub, tracker, ref, due, moment, reminded_at FROM item_reminder WHERE tenant_id = %s AND due >= %s ORDER BY reminded_at",
            (tenant.id, today - timedelta(days=60))).fetchall():
        said[who_sub, kind, ref, due] = {"moment": moment, "at": tracker.iso(at)}
    rows = []
    for item, call, owners in _items(conn, tenant):
        done = item.get("group") == "completed"
        if not done and not tracker.is_open(item):
            continue            # declined, a duplicate, or still a proposal: nobody's to do
        due = tracker.parse_date(item.get("due"))
        rows.append({"ref": item["ref"], "title": item.get("title") or item["ref"], "state": item.get("state"), "group": item.get("group"), "done": done,
                     "due": due.isoformat() if due else None, "days": (due - today).days if due else None, "call": call, "yours": sub in owners,
                     "owners": [who(one) for one in owners], "url": item.get("url"),
                     "reminded": next((said[one, item["tracker"], item["ref"], due] for one in owners if (one, item["tracker"], item["ref"], due) in said), None)})
    rows.sort(key=lambda r: (r["done"], r["due"] is None, r["due"] or "", r["ref"]))
    still, over = [r for r in rows if not r["done"]], [r for r in rows if r["done"]]
    over.sort(key=lambda r: (r["call"], r["due"] or ""), reverse=True)
    return {"company": tenant.slug, "today": today.isoformat(), "remind_hour": REMIND_HOUR if tenant.remind_founders else None, "open": len(still), "done": len(over),
            "items": still[:MAX_ITEMS] + over[:MAX_DONE]}


def key_of(tenant, item: dict) -> str:
    """The one card an item has (a notice's `collapse_key`)."""
    return f"{tenant.slug}/{item['session_id']}/due/{item['ref']}"


def wanted(conn, tenant, now: datetime) -> tuple:
    """(what is to be said now: [(sub, item, due day, moment)], every card
    that still stands: {(sub, collapse key)}). An open item's card stands
    from the day before until it is done, given away or moved."""
    today, hour = _today(conn, tenant, now)
    say, stand = [], set()
    for item, _call, owners in _items(conn, tenant):
        due = tracker.parse_date(item.get("due"))
        if due is None or not tracker.is_open(item) or due > today + timedelta(days=1):
            continue
        stand.update((sub, key_of(tenant, item)) for sub in owners)
        moment = "day" if due == today else "before" if due > today else None
        if moment and hour >= REMIND_HOUR:
            say += [(sub, item, due, moment) for sub in owners]
    return say, stand


def remind(conn, tenant, now: datetime) -> tuple:
    """Writes each reminder that is due and was not given ({sub, key,
    session_id, when, title, open, source_seq} each, for the notice maker), and says which
    cards still stand. The row and the notice are one transaction, so a
    reminder is never recorded without its notice, nor given twice."""
    say, stand = wanted(conn, tenant, now)
    out = []
    for sub, item, due, moment in say:
        fresh = conn.execute("INSERT INTO item_reminder (tenant_id, sub, tracker, ref, due, moment, reminded_at) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                             "ON CONFLICT DO NOTHING RETURNING 1", (tenant.id, sub, item["tracker"], item["ref"], due, moment, now)).fetchone()
        if fresh:
            out.append({"sub": sub, "key": key_of(tenant, item), "session_id": item["session_id"],
                        "when": WORDS[moment], "title": item.get("title") or item["ref"], "open": f"/c/{tenant.slug}/s/{item['session_id']}",
                        # Which reminder of the item this is, so a card held in quiet hours is not said once another took its place.
                        "source_seq": due.toordinal() * 2 + (moment == "day")})
    return out, stand
