"""What shipped since the founders' last call, for the page shown first at
the next one (docs/meetings.md, "Before the call").

A `call-demo` job (schedules/call-demo.md, pages/call-demo.json) starts
before each call (`on: call`) and keeps the company's "Since last call"
page. The page's live parts read the store (`store.shipped`: the tracker's
items closed since the call, which are live and verified). This module
builds the parts the store cannot know, by code and never by the model,
from the run's own GitHub snapshot (`<repo>.json`, `closed_in_last_14_days`)
and the wrap-up's carried block (`_carry.json`, the last call's date):

- every pull request merged since the last call, in every repository in
  scope, each with its link (`since_call.merged`, a timeline);
- the same grouped by feature: the tracker item its title names
  (``), with the item's title when the tracker snapshot has it,
  else its repository (`since_call.features`, a note);
- the preview screenshots and design shots their descriptions carry,
  each a link to the picture (`since_call.previews`, a timeline).

`collect` writes `_shipped.json` beside the snapshot in the prepare job, so
the model reads the same list; `fills` turns it into the page's parts in the
file step. Since when: the last call's date from the carried block (the
call's own day counts, so what merged after the call that day is in), else
the last 7 days, said so. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone

from . import snapshotfiles

__all__ = ["FILE", "collect", "fills", "previews_of", "ticket_of", "control_since", "FALLBACK_DAYS"]

FILE = "_shipped.json"
FALLBACK_DAYS = 7
MAX_MERGED = 100
MAX_PREVIEWS = 3
_TICKET = re.compile(r"\b([A-Z][A-Z0-9]{1,11}-[1-9][0-9]{0,6})\b")
_IMAGE_MD = re.compile(r"!\[[^\]]{0,200}\]\((https://[^)\s]{1,490})\)")
_IMAGE_TAG = re.compile(r"<img\b[^>]{0,400}?\bsrc=[\"'](https://[^\"'\s]{1,490})[\"']", re.IGNORECASE)
# Pictures GitHub keeps for a pull request's description: never an address elsewhere.
_PICTURE_HOSTS = ("github.com", "user-images.githubusercontent.com", "private-user-images.githubusercontent.com", "raw.githubusercontent.com")
_DATE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")


def previews_of(body: str) -> list:
    """The pictures a description shows (Markdown images and <img> tags), at
    most MAX_PREVIEWS, GitHub's own hosts only, in order, each once."""
    out = []
    for found in list(_IMAGE_MD.finditer(body or "")) + list(_IMAGE_TAG.finditer(body or "")):
        url = found.group(1)
        host = url[8:].split("/", 1)[0].lower()
        if host in _PICTURE_HOSTS and url not in out:
            out.append(url)
    return out[:MAX_PREVIEWS]


def ticket_of(title: str) -> str | None:
    """The tracker item a pull request's title names, ``, or None."""
    found = _TICKET.findall(title or "")
    return found[-1] if found else None


def _time(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def _since(carry: dict | None, now: datetime) -> tuple:
    """(since: a date, since_at: the exact moment, why). The call's own day
    counts from its start in the business's time zone (`now`'s); with no
    call on record, exactly FALLBACK_DAYS before now."""
    call = (carry or {}).get("call") if isinstance(carry, dict) else None
    date = call.get("date") if isinstance(call, dict) else None
    if isinstance(date, str) and _DATE.fullmatch(date):
        start = datetime.fromisoformat(date).replace(tzinfo=now.tzinfo or timezone.utc)
        return date, start, f"since the call of {date}"
    start = now - timedelta(days=FALLBACK_DAYS)
    return start.date().isoformat(), start, f"the last {FALLBACK_DAYS} days: no wrapped-up call is on record"


def collect(snapshots: dict, carry: dict | None, tracker: dict | None, now: datetime) -> dict:
    """`_shipped.json`: {schema, since, since_at, since_why, merged: [{repo,
    number, title, url, merged_at, ticket, feature, previews}], features:
    [{feature, ticket, pulls: [repo#n]}]}. `snapshots`: {repository: its
    snapshot}. Each merge is compared with `since_at` by its time, never by
    its UTC date."""
    since, since_at, why = _since(carry, now)
    titles = {}
    for item in ((tracker or {}).get("items") or []) if isinstance(tracker, dict) else []:
        if isinstance(item, dict) and isinstance(item.get("ref"), str) and isinstance(item.get("title"), str):
            titles[item["ref"]] = item["title"][:120]
    merged = []
    for repo, data in sorted((snapshots or {}).items()):
        for item in (data or {}).get("closed_in_last_14_days") or [] if isinstance(data, dict) else []:
            if not isinstance(item, dict) or not item.get("merged_at") or not isinstance(item.get("number"), int):
                continue
            at = _time(item["merged_at"])
            if at is None or at < since_at:
                continue
            title = str(item.get("title") or "")[:200]
            ticket = ticket_of(title)
            feature = (f"{ticket} {titles[ticket]}" if ticket in titles else ticket) if ticket else repo
            url = item.get("url") if isinstance(item.get("url"), str) and item["url"].startswith("https://") else None
            merged.append({"repo": repo, "number": item["number"], "title": title, "url": url,
                           "merged_at": at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "ticket": ticket, "feature": feature,
                           "previews": [p for p in item.get("previews") or [] if isinstance(p, str)][:MAX_PREVIEWS]})
    unread = sorted(repo for repo, data in (snapshots or {}).items() if isinstance(data, dict) and snapshotfiles.unread(data, "_closed"))
    merged.sort(key=lambda m: m["merged_at"], reverse=True)
    count, merged = len(merged), merged[:MAX_MERGED]
    groups: dict = {}
    for entry in merged:
        group = groups.setdefault(entry["feature"], {"feature": entry["feature"], "ticket": entry["ticket"], "pulls": []})
        group["pulls"].append(f"{entry['repo']}#{entry['number']}")
    features = sorted(groups.values(), key=lambda g: (-len(g["pulls"]), g["feature"]))
    return {"schema": 1, **({"not_read": unread} if unread else {}), "since": since, "since_at": since_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "since_why": why, "today": now.date().isoformat(), "merged_count": count, "merged": merged, "features": features}


def _merged_moments(data: dict) -> list:
    return [{"at": m["merged_at"], "title": f"{m['repo']}#{m['number']} {m['title']}",
             "detail": f"Feature: {m['feature']}" + (" · has a preview" if m["previews"] else ""), "link": m["url"]} for m in data.get("merged") or []]


def _features_text(data: dict) -> str:
    merged = data.get("merged") or []
    unread = f" Not known: what merged in {', '.join(data['not_read'])}, which could not be read." if data.get("not_read") else ""
    if not merged:
        return f"Nothing merged {data.get('since_why') or 'since the last call'}" + (" in what could be read." if unread else ".") + unread
    by = {}
    for m in merged:
        by.setdefault(m["feature"], []).append(m)
    count = data.get("merged_count") or len(merged)
    lines = [f"{count} pull request(s) merged, {data.get('since_why')}" + (f"; the newest {len(merged)}" if count > len(merged) else "") + f", in {len(by)} feature(s).{unread}"]
    for group in data.get("features") or []:
        lines.append("")
        lines.append(f"### {group['feature']}")
        for m in by.get(group["feature"], []):
            lines.append(f"- {m['repo']}#{m['number']} {m['title']}")
    return "\n".join(lines)


def _preview_moments(data: dict) -> list:
    out = []
    for m in data.get("merged") or []:
        for n, url in enumerate(m["previews"], 1):
            out.append({"at": m["merged_at"], "title": f"{m['repo']}#{m['number']} {m['title']}",
                        "detail": f"Preview {n} of {len(m['previews'])} · Feature: {m['feature']}", "link": url})
    return out


def control_since(control: dict, carry: dict | None, now: datetime, own: str, key: str = "digests_last_8_days") -> dict:
    """`_control.json` for a job that briefs a call (`on: call`, a
    carry-forward): only the digests filed since the last call (by time, as
    `collect`), newest first, and of this job's own refreshes (every 20
    minutes before a call) only the newest. The last call's date and items
    are `_carry.json`, the wrap-up's machine block, read whole: never looked
    for here. One business's eight days of digests were 337,000 characters,
    and a run paged the first 20,000 of them (ticket 2594)."""
    if not isinstance(control, dict) or not isinstance(control.get(key), list):
        return control
    since, since_at, _why = _since(carry, now)
    if not (isinstance(carry, dict) and isinstance(carry.get("call"), dict)):
        since_at = None
    kept, own_seen = [], False
    for digest in sorted((d for d in control[key] if isinstance(d, dict)), key=lambda d: str(d.get("created_at") or ""), reverse=True):
        at = _time(digest.get("created_at"))
        if since_at is not None and (at is None or at < since_at):
            continue
        if f"schedule:{own}" in (digest.get("labels") or []):
            if own_seen:
                continue
            own_seen = True
        kept.append(digest)
    out = dict(control)
    out[key] = kept
    out["digests_since"] = since if since_at is not None else None
    out["digests_left_out"] = len(control[key]) - len(kept)
    return out


def fills(data_dir: str) -> dict:
    """The page's filled parts from `_shipped.json` in `data_dir`, by fill
    name (agentlib/pagefile.py FILLS); {} when the file is not there."""
    path = os.path.join(data_dir, FILE)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("schema") != 1:
        return {}
    today = data.get("today")
    return {"since_call.merged": {"moments": _merged_moments(data), "today": today},
            "since_call.features": _features_text(data),
            "since_call.previews": {"moments": _preview_moments(data), "today": today}}
