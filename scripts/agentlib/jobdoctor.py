"""The jobs doctor (docs/schedules.md, "Which model each job runs on now"):
for every registered job (each file in `schedules/`), the model it runs on
now and how much room the plan behind it has left, as one table.

It reads the routing data the engine already keeps and changes none of it:

- which path a job takes and its model: business.yml through the schedule
  loader (`schedules.model_of`, the same function the prepare job decides
  with), the job's own `model:` first;
- the Claude accounts' room: the status feed's `accounts[]` (the tick's
  `feed.json`, or the broker's envelope of it), each account's latest usage
  reading, read by the same rule the planner uses: a resting account, or a
  reading older than policy.yml `schedule_claude.max_age_hours` (as of the
  feed's own `generated_at`), counts as no room;
- whether a job is paused or held: the feed's `schedules[]`.

scripts/agentlib/routing.yml is not read or written here: it routes the
ghosts' coding tickets, not the scheduled jobs.

Standard library only. It decides nothing and starts nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from . import schedules as schedules_mod

__all__ = ["Row", "rows", "claude_room", "table", "feed_of", "FeedError"]

COLUMNS = ("JOB", "PATH", "MODEL", "CAPACITY LEFT", "NOTE")


class FeedError(ValueError):
    """The status feed given is not one: the command says so and stops."""


@dataclass(frozen=True)
class Row:
    job: str
    path: str        # frontier, local, gateway, or `error` when model_of refused the job
    model: str
    capacity: str
    note: str = ""


def feed_of(data) -> dict:
    """The feed itself from what was read: the tick's `feed.json` (an object
    with `schema`), or the broker's `GET /v1/feed` envelope with exactly one
    business in `feeds[]` (docs/status-feed.md). Anything else is a FeedError."""
    if not isinstance(data, dict):
        raise FeedError("the feed is not a JSON object")
    if "feeds" in data:
        feeds = data.get("feeds")
        if not isinstance(feeds, list) or len(feeds) != 1 or not isinstance(feeds[0], dict) or not isinstance(feeds[0].get("feed"), dict):
            raise FeedError("a broker envelope must hold exactly one business's feed (ask with ?business=<name>)")
        data = feeds[0]["feed"]
    if "schema" not in data:
        raise FeedError("the feed has no `schema`: not a status feed")
    return data


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def claude_room(feed: dict | None, max_age_hours: int) -> tuple[str, bool]:
    """(the words for the Claude accounts' room, whether any has room).

    An account has room when it is `available`, has a usage reading, that
    reading is at most `max_age_hours` older than the feed's `generated_at`,
    and the reading is under 100%. The words name the most room left, its
    window and account, and how many accounts have any."""
    if feed is None:
        return "unknown: no status feed given (--feed)", False
    accounts = [a for a in (feed.get("accounts") or []) if isinstance(a, dict)]
    if not accounts:
        return "unknown: the feed lists no Claude account", False
    now = _time(feed.get("generated_at"))
    best = None
    with_room = 0
    for account in accounts:
        used = account.get("utilization")
        if account.get("state") != "available" or not isinstance(used, (int, float)) or isinstance(used, bool):
            continue
        as_of = _time(account.get("as_of"))
        if now is None or as_of is None or (now - as_of).total_seconds() > max_age_hours * 3600:
            continue
        left = 1.0 - float(used)
        if left <= 0:
            continue
        with_room += 1
        if best is None or left > best[0]:
            best = (left, account.get("window") or "window", account.get("number"))
    if best is None:
        return f"none: 0 of {len(accounts)} Claude accounts with a fresh reading and room", False
    return (f"{round(best[0] * 100)}% of {best[1]} (account {best[2]}; "
            f"{with_room} of {len(accounts)} accounts with room)"), True


def _claude_model(cfg) -> str:
    """The Claude model a frontier job asks for (docs/schedules.md, "Which
    model"): `schedule_model` when it names one, else `agent_model`, else the
    subscription's default."""
    for name in (getattr(cfg, "schedule_model", ""), getattr(cfg, "agent_model", "")):
        if name and name != "local":
            return f"Claude {name}"
    return "Claude (the subscription's default)"


def _note(entry: dict) -> str:
    if entry.get("paused") is True:
        return "paused"
    held = entry.get("held")
    return str(held)[:120] if isinstance(held, str) and held else ""


def rows(schedule_list, cfg, feed: dict | None, max_age_hours: int) -> list[Row]:
    """One Row per job, by id."""
    room_words, has_room = claude_room(feed, max_age_hours)
    gateway = getattr(cfg, "schedule_gateway_model", "") or ""
    by_id = {s.get("id"): s for s in ((feed or {}).get("schedules") or []) if isinstance(s, dict)}
    out = []
    for job in sorted(schedule_list, key=lambda s: s.id):
        note = _note(by_id.get(job.id) or {})
        try:
            path = schedules_mod.model_of(job, cfg)
        except schedules_mod.ScheduleError as error:
            # The runner refuses such a job; it is never shown on Claude.
            out.append(Row(job.id, "error", f"cannot be worked out ({job.model or 'default'})", "-", str(error)[:200]))
            continue
        if path == "local":
            out.append(Row(job.id, path, f"lab {cfg.schedule_local_model}", "no plan limit: the lab's own model, no Claude account", note))
        elif path == "gateway":
            out.append(Row(job.id, path, f"gateway {gateway}", "not read: the feed has no reading of the ChatGPT plan", note))
        elif not getattr(cfg, "writers_schedules_on_claude", True) and gateway:
            out.append(Row(job.id, path, f"gateway {gateway} (Claude kept for writing)",
                           "not read: the feed has no reading of the ChatGPT plan", note))
        else:
            capacity = room_words
            if feed is not None and not has_room:
                capacity += f"; runs on gateway {gateway}" if gateway else "; waits for an account"
            out.append(Row(job.id, path, _claude_model(cfg), capacity, note))
    return out


def table(found: list[Row]) -> str:
    """The rows as a plain text table, columns padded to their widest cell."""
    cells = [COLUMNS] + [(r.job, r.path, r.model, r.capacity, r.note) for r in found]
    widths = [max(len(row[i]) for row in cells) for i in range(len(COLUMNS))]
    lines = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in cells]
    return "\n".join(lines) + "\n"
