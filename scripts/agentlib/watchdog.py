"""The fleet notices when its work stalls (the watchdog; docs/shift-doctor.md,
"The watchdog").

Every tick writes, on its `Plan cost` line, what it saw and did: how many
ready tickets waited (`ready`) and how many it started (`started`), how many
backlog items grooming promoted (`promoted`) out of how many open
(`backlog`), how many of those the owner asked for and wait to be promoted
(`asked`: his dated words or "Who raised it: the owner", `groom.owner_asked`),
how many tickets have been stuck for more than a day (`stuck_day`), and its
own reasons, as short codes: why ready work waited (`queued`), why grooming
promoted nothing (`groomwhy`) and why it did not promote the owner's asks
(`askwhy`).

`evaluate` reads the newest ticks and says which of three conditions holds:

- `starts`: ready work existed and the tick started nothing, three ticks in
  a row;
- `grooming`: the backlog held items the owner asked for and grooming
  promoted none, six ticks in a row (a line from before `asked` counts its
  open backlog);
- `stuck`: more tickets are stuck for more than a day than at the start of
  the window.

The tick turns each into one line in the founders' channel (a
`keeper.notice`, once a day, saying who has it); the shift doctor turns each
into one engine ticket on VECTOR's lane (once a day), with the counts and the
tick's reasons, the top reason first, for VECTOR to act on.

Apart from the tick's numbers, each owner's ask that nobody started
(`owner_ask_move`, `owner_ask_line`): an item the owner asked for
(`groom.owner_asked`) in Backlog or Todo, with no issue, pull request or
session, older than policy.yml `watchdog.owner_ask_hours`. The grooming
(agentlib/planner.py) says each in the tick report, notes it on the item
once a day (key `stall/owner-ask/<date>`), promotes it when a ghost can do
it and only room held it, and otherwise puts it on a person's lane, with the
reason. Standard library only.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta

__all__ = ["CONDITIONS", "queued_code", "tick_numbers", "fields", "parse", "evaluate", "STARTS_TICKS", "GROOMING_TICKS", "owner_ask_hours",
           "owner_ask_move", "owner_ask_line", "OWNER_ASK_KEY", "OWNER_ASK_LEAD_FIXES"]

STARTS_TICKS = 3
GROOMING_TICKS = 6
CONDITIONS = ("starts", "grooming", "stuck")
# Why ready work waited, from the planner's own words (its `queued` waits), as a short code.
QUEUED_CODES = (
    ("outage", "not started while"),
    ("slots", "no free work slot"),
    ("cap", "max_new_work_per_tick"),
    ("accounts", "account"),
    ("unreadable", "could not read"),
    ("lane", "lane"),
    ("trial", "trial"),
    ("size", "size"),
)
_CODE = re.compile(r"^[a-z_]{1,24}$")
WORDS = {"outage": "GitHub was down", "slots": "every work slot was taken", "cap": "the per-tick start cap was reached",
         "accounts": "no account had room", "unreadable": "the ticket could not be read", "lane": "no lane could take it",
         "trial": "trial repositories wait behind the business's own", "size": "the size check held it", "other": "another reason in the plan"}


def queued_code(why: str) -> str:
    text = (why or "").lower()
    for code, words in QUEUED_CODES:
        if words in text:
            return code
    return "other"


def _codes(reasons: dict | None) -> dict:
    return {re.sub(r"[^a-z_]", "_", str(k).lower())[:24]: int(v) for k, v in (reasons or {}).items()
            if isinstance(v, int) and not isinstance(v, bool) and v > 0}


def tick_numbers(waiting: list, actions: list, promoted: int, backlog: int | None, groom_reasons: dict, stuck_updated: list, now: datetime,
                 asked: int | None = None, asked_reasons: dict | None = None) -> dict:
    """This tick's watch numbers, from the plan as the planner made it."""
    queued = [w for w in waiting if isinstance(w, dict) and w.get("kind") == "queued"]
    ready = len({(w.get("repo"), w.get("number")) for w in queued})
    started = sum(1 for a in actions if isinstance(a, dict) and a.get("type") == "work")
    day_ago = now - timedelta(days=1)
    stuck_day = 0
    for value in stuck_updated:
        try:
            at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            continue
        stuck_day += at <= day_ago
    reasons = Counter(queued_code(w.get("why") or "") for w in queued)
    whole = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else None  # noqa: E731
    return {"ready": ready, "started": started, "promoted": int(promoted or 0), "backlog": whole(backlog), "asked": whole(asked),
            "stuck_day": stuck_day, "queued": dict(reasons.most_common(5)), "groomwhy": dict(Counter(_codes(groom_reasons)).most_common(5)),
            "askwhy": dict(Counter(_codes(asked_reasons)).most_common(5))}


def _pairs(counts: dict) -> str:
    return ",".join(f"{k}:{int(v)}" for k, v in counts.items() if _CODE.fullmatch(str(k))) or "-"


def fields(numbers: dict | None) -> list[str]:
    """The `Plan cost` line's watch fields, or none."""
    if not isinstance(numbers, dict):
        return []
    whole = lambda v: int(v) if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10 ** 6 else 0  # noqa: E731
    backlog, asked = numbers.get("backlog"), numbers.get("asked")
    return [f"ready={whole(numbers.get('ready'))}", f"started={whole(numbers.get('started'))}", f"promoted={whole(numbers.get('promoted'))}",
            f"backlog={whole(backlog) if isinstance(backlog, int) else '-'}", f"asked={whole(asked) if isinstance(asked, int) else '-'}",
            f"stuck_day={whole(numbers.get('stuck_day'))}", f"queued={_pairs(numbers.get('queued') or {})}",
            f"groomwhy={_pairs(numbers.get('groomwhy') or {})}", f"askwhy={_pairs(numbers.get('askwhy') or {})}"]


def parse(raw: dict) -> dict | None:
    """The watch numbers of one `Plan cost` line's fields, or None when the
    line has none (an older tick, or one that ran no full Plan)."""
    if not all(k in raw for k in ("ready", "started", "promoted", "stuck_day")):
        return None

    def number(value):
        return int(value) if isinstance(value, str) and value.isdigit() and len(value) <= 6 else None

    def counts(value) -> dict:
        out = {}
        for pair in str(value or "").split(","):
            name, _, count = pair.partition(":")
            if _CODE.fullmatch(name) and count.isdigit() and len(count) <= 6:
                out[name] = int(count)
        return out
    values = [number(raw.get(k)) for k in ("ready", "started", "promoted", "stuck_day")]
    if any(v is None for v in values):
        return None
    return {"ready": values[0], "started": values[1], "promoted": values[2], "stuck_day": values[3], "backlog": number(raw.get("backlog")),
            "asked": number(raw.get("asked")), "queued": counts(raw.get("queued")), "groomwhy": counts(raw.get("groomwhy")),
            "askwhy": counts(raw.get("askwhy"))}


def _top(counts: list[dict], words: dict | None = None) -> tuple[str, int]:
    total: Counter = Counter()
    for item in counts:
        total.update(item)
    if not total:
        return "", 0
    code, count = total.most_common(1)[0]
    return (words or {}).get(code, code.replace("_", " ")), count


def _held(tick: dict) -> int:
    """What grooming should have moved on one tick: the owner's asks that
    wait (`asked`); a line from before `asked` counts its open backlog."""
    asked = tick.get("asked")
    return asked if isinstance(asked, int) else (tick.get("backlog") or 0)


def evaluate(ticks: list[dict]) -> list[dict]:
    """Which conditions hold over the ticks (newest first, each its watch
    numbers): [{condition, line, evidence, top}]."""
    out = []
    starts = ticks[:STARTS_TICKS]
    if len(starts) == STARTS_TICKS and all(t["ready"] > 0 and t["started"] == 0 for t in starts):
        top, count = _top([t["queued"] for t in starts], WORDS)
        out.append({"condition": "starts", "top": top or "no reason in the plan",
                    "line": f"Work has stalled: {starts[0]['ready']} ready ticket(s), nothing started for {STARTS_TICKS} ticks; top reason: {top or 'none given'}",
                    "evidence": [f"tick {n + 1} back: {t['ready']} ready, {t['started']} started; why: "
                                 + (", ".join(f"{WORDS.get(k, k)} ({v})" for k, v in t["queued"].items()) or "none given") for n, t in enumerate(starts)]})
    grooming = ticks[:GROOMING_TICKS]
    if len(grooming) == GROOMING_TICKS and all(_held(t) > 0 and t["promoted"] == 0 for t in grooming):
        # The top reason is why the owner's asks were not promoted, when the
        # ticks say; otherwise why nothing in the backlog was.
        top, count = _top([t.get("askwhy") or {} for t in grooming])
        if not top:
            top, count = _top([t["groomwhy"] for t in grooming])
        what = (f"{_held(grooming[0])} item(s) the owner asked for wait in the backlog" if isinstance(grooming[0].get("asked"), int)
                else f"{grooming[0].get('backlog')} backlog item(s)")
        out.append({"condition": "grooming", "top": top or "no reason in the plan",
                    "line": f"Grooming has stalled: {what}, none promoted for {GROOMING_TICKS} ticks; top reason: {top or 'none given'}",
                    "evidence": [f"tick {n + 1} back: {t.get('backlog')} in the backlog"
                                 + (f", {t['asked']} the owner asked for" if isinstance(t.get("asked"), int) else "")
                                 + f", {t['promoted']} promoted; why not: "
                                 + (", ".join(f"{k.replace('_', ' ')} ({v})" for k, v in (t.get("askwhy") or t["groomwhy"]).items()) or "none given")
                                 for n, t in enumerate(grooming)]})
    if len(ticks) >= 2 and ticks[0]["stuck_day"] > 0 and ticks[0]["stuck_day"] > ticks[-1]["stuck_day"]:
        out.append({"condition": "stuck", "top": "tickets stuck for more than a day, waiting for a person",
                    "line": f"Stuck work is growing: {ticks[0]['stuck_day']} ticket(s) stuck for more than a day, {ticks[-1]['stuck_day']} at the start of the window",
                    "evidence": [f"now: {ticks[0]['stuck_day']} stuck for more than a day", f"{len(ticks) - 1} tick(s) earlier: {ticks[-1]['stuck_day']}"]})
    return out


# -- the owner's asks that nobody started (docs/lead.md, "The owner's asks that nobody started")

OWNER_ASK_KEY = "stall/owner-ask/"
# Its own text says what it waits on: not a stall.
_ASK_WAITS = ("not-yet", "open-parts", "depends")
# A ghost can do it and only room held it: promoted past grooming's caps.
_ASK_ROOM = ("waits-for-room", "system-cap")
# Someone has it already, or its text was not read this tick: said, never moved.
_ASK_KEEP = ("lane", "assigned", "no-text", "started")
# The lead fixes these itself in grooming (writes the Done when, adds the
# standard's structure, splits it by repository, settles or asks for the
# repository): said, never moved, since a lane would take it out of grooming.
OWNER_ASK_LEAD_FIXES = ("no-done", "style", "repo-ambiguous", "no-repo")
# Only the owner can decide or do it: his list.
_ASK_OWNER = ("owner", "owner-act")


def owner_ask_hours(created_at, now: datetime) -> int | None:
    """How many whole hours ago the item was created, or None unreadable."""
    try:
        at = datetime.fromisoformat(str(created_at or "").replace("Z", "+00:00"))
        return max(0, int((now - at).total_seconds() // 3600))
    except (ValueError, TypeError):
        return None


def owner_ask_move(reason: str) -> str:
    """What becomes of an owner's ask nobody started, by why grooming left it:
    `promote` (a ghost can do it; only room held it), `keep` (someone has
    it, or the lead fixes it in grooming: said and noted, not moved), `needs-owner` (his own to decide or
    do), `for:coordinator` (no ghost can take it as it stands), or '' (its
    own text says what it waits on: not a stall)."""
    if reason in _ASK_WAITS:
        return ""
    if reason in _ASK_ROOM:
        return "promote"
    if reason in _ASK_KEEP or reason in OWNER_ASK_LEAD_FIXES:
        return "keep"
    if reason in _ASK_OWNER:
        return "needs-owner"
    return "for:coordinator"


def owner_ask_line(hours: int, ref: str, title: str, what: str) -> str:
    """The tick report's line: "Owner ask not started for N h: REF title (what)"."""
    return f"Owner ask not started for {int(hours)} h: {ref} {' '.join(str(title).split())[:120]} ({what})"
