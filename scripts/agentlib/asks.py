"""What the owner asked for, and where each request stands (docs/pages.md,
"Parts built by code"): built by code from the tracker snapshot's `asks`
(the broker's owner-quoted Plane items of any state, agentlib/trackerread.py)
and the GitHub snapshot's issues and pull requests that name their tickets.
Never by a model.

One row per request: the items that quote the same words on the same day
are one request (one ask often becomes several tickets). Each row says
the request in the owner's words, its date, its tickets, the issues and
pull requests that name them, who has it now, and its state:

    ticketed     every ticket waits (backlog, to do), nothing names it on GitHub
    being built  a ticket is started, or an issue names it, and no pull request is open
    in review    a pull request that names it is open
    merged       a pull request that names it merged, a ticket is still open
    live         its tickets are done and a pull request that names it merged
    done         its tickets are done, no pull request named it
    dropped      every ticket was cancelled

`stuck` is a row not merged, live, done or dropped whose newest change
(a ticket's, a pull request's or an issue's) is more than a day old.

Standard library only.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone

from . import snapshotfiles

STATES = ("ticketed", "being built", "in review", "merged", "live", "done", "dropped")
OPEN_STATES = ("ticketed", "being built", "in review")
COUNTED = (("asked", ("ticketed",)), ("being built", ("being built",)), ("in review", ("in review", "merged")), ("live", ("live", "done")))
STUCK_AFTER = timedelta(days=1)
MAX_ROWS = 200
_REF = re.compile(r"\b([A-Z][A-Z0-9]{1,11}-[1-9][0-9]{0,8})\b")


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def asks_of(tracker: dict | None) -> list:
    """The owner-quoted items of every tracker in the snapshot."""
    out = []
    for source in (tracker or {}).get("trackers") or []:
        out += [ask for ask in source.get("asks") or [] if isinstance(ask, dict) and ask.get("ref")]
    return out


def github_items(data_dir: str) -> list:
    """Every issue and pull request of the GitHub snapshot (`<repo>.json`),
    open and closed in the window, with its repository and the refs it names."""
    out = []
    try:
        names = sorted(os.listdir(data_dir))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json") or name.startswith("_") or name.endswith(snapshotfiles.CLOSED):
            continue
        try:
            data = snapshotfiles.load(data_dir, name[:-len(".json")])
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or "open_counts" not in data:
            continue
        repo = name[:-len(".json")]
        lists = [("open_issues", False, True), ("open_pull_requests", True, True)]
        lists += [(key, None, False) for key in data if key.startswith("closed_in_last_")]
        for key, pull, is_open in lists:
            for item in data.get(key) or []:
                if not isinstance(item, dict) or not isinstance(item.get("number"), int):
                    continue
                is_pull = pull if pull is not None else ("merged_at" in item or "draft" in item)
                text = f"{item.get('title') or ''}\n{item.get('body') or ''}"
                out.append({"repo": repo, "number": item["number"], "pull": bool(is_pull), "open": is_open,
                            "merged": bool(item.get("merged_at")), "url": item.get("url"), "title": str(item.get("title") or "")[:200],
                            "updated_at": item.get("updated_at"), "refs": sorted(set(_REF.findall(text)))})
    return out


def _state(items: list, linked: list) -> str:
    groups = {item.get("group") for item in items}
    pulls = [g for g in linked if g["pull"]]
    if groups == {"cancelled"}:
        return "dropped"
    if groups <= {"completed", "cancelled"}:
        return "live" if any(p["merged"] for p in pulls) else "done"
    if any(p["merged"] for p in pulls):
        return "merged"
    if any(p["open"] for p in pulls):
        return "in review"
    if "started" in groups or any(not g["pull"] for g in linked):
        return "being built"
    return "ticketed"


def rows(tracker: dict | None, data_dir: str, now: datetime) -> list:
    """The table: one row per request, the newest first."""
    github = github_items(data_dir)
    requests: dict = {}
    for ask in asks_of(tracker):
        key = (ask.get("date") or (ask.get("created_at") or "")[:10], " ".join(str(ask.get("quote") or "").lower().split()))
        requests.setdefault(key, []).append(ask)
    out = []
    for (date, _words), items in requests.items():
        refs = sorted({item["ref"] for item in items}, key=lambda ref: (ref.split("-")[0], int(ref.split("-")[1])))
        linked = [g for g in github if set(g["refs"]) & set(refs)]
        state = _state(items, linked)
        open_items = [item for item in items if item.get("group") not in ("completed", "cancelled")]
        holders = sorted({name for item in (open_items or items) for name in item.get("assignees") or []})
        changes = [t for t in (_time(item.get("updated_at")) for item in items) if t] + [t for t in (_time(g["updated_at"]) for g in linked) if t]
        newest = max(changes) if changes else None
        out.append({
            "date": date or None, "quote": items[0].get("quote") or "", "refs": refs,
            "urls": {item["ref"]: item.get("url") for item in items if item.get("url")},
            "issues": [f"{g['repo']}#{g['number']}" for g in linked if not g["pull"]],
            "pulls": [{"display": f"{g['repo']}#{g['number']}", "url": g["url"], "state": "merged" if g["merged"] else "open" if g["open"] else "closed"}
                      for g in linked if g["pull"]],
            "holder": ", ".join(holders) if holders else "nobody yet", "state": state,
            "changed_at": newest.strftime("%Y-%m-%dT%H:%M:%SZ") if newest else None,
            "stuck": state in OPEN_STATES and newest is not None and now - newest > STUCK_AFTER,
        })
    out.sort(key=lambda row: (row["date"] or "", row["changed_at"] or ""), reverse=True)
    return out[:MAX_ROWS]


def counts(table: list) -> dict:
    return {name: sum(1 for row in table if row["state"] in states) for name, states in COUNTED}


def _tickets(row: dict) -> str:
    return ", ".join(row["refs"] + row["issues"])


def _cut(text: str, most: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= most else text[:most - 1].rsplit(" ", 1)[0] + "…"


# What a page part filled by code (`options.fill`, pagefile.FILLS) gets: by its kind.

def fill_counts(table: list) -> dict:
    found = counts(table)
    return {"text": " · ".join(f"**{found[name]}** {name}" for name, _states in COUNTED)
            + f"\n\n{len(table)} requests in all; {sum(1 for row in table if row['stuck'])} stuck for more than a day."}


def fill_stuck(table: list) -> dict:
    stuck = [row for row in table if row["stuck"]][:30]
    if not stuck:
        return {"items": [{"text": "Nothing has been stuck for more than a day.", "done": True}]}
    return {"items": [{"text": _cut(f"{row['quote']} · {_tickets(row)} · {row['state']}", 200), "done": False, "who": _cut(row["holder"], 60)}
                      for row in stuck]}


def fill_requests(table: list) -> dict:
    """As a checklist, a line per request (a table once the store keeps written rows)."""
    if not table:
        return {"items": [{"text": "No request of the owner's is in the tracker yet.", "done": False}]}
    items = []
    for row in table[:30]:
        pulls = ", ".join(p["display"] + ("" if p["state"] == "merged" else f" ({p['state']})") for p in row["pulls"])
        line = f"{row['date'] or 'undated'} · {row['quote']}"
        tail = f" · {_tickets(row)}" + (f" · PR {pulls}" if pulls else "")
        items.append({"text": _cut(line, 200 - min(len(tail), 120)) + _cut(tail, 120), "done": row["state"] in ("merged", "live", "done"),
                      "who": _cut(f"{row['state']} · {row['holder']}", 60)})
    return {"items": items}


def fill_table(table: list) -> dict:
    """As a written table: the columns and a row per request."""
    columns = ["Asked", "Request", "Tickets", "Who has it", "State", "Pull requests"]
    out = []
    for row in table:
        out.append([row["date"] or "", _cut(row["quote"], 240), _tickets(row), _cut(row["holder"], 80), row["state"],
                    ", ".join(f"{p['display']} ({p['state']})" for p in row["pulls"])])
    return {"columns": columns, "rows": out}


BUILDERS = {"owner_asks.counts": ("note", fill_counts), "owner_asks.stuck": ("checklist", fill_stuck),
            "owner_asks.requests": ("checklist", fill_requests), "owner_asks.table": ("table", fill_table)}
