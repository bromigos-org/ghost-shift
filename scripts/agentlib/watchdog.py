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
  a row; or, whatever held the ready tickets (a question, a stuck card, a
  preflight refusal, no writer), no work run has started for `IDLE_MINUTES`
  (`idle`): its line names the causes in plain words, the largest first;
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

__all__ = ["idle_fill", "escalation", "ESCALATE_MINUTES", "ESCALATE_TICKS", "CONDITIONS", "queued_code", "tick_numbers", "fields", "parse", "evaluate", "STARTS_TICKS", "GROOMING_TICKS", "IDLE_MINUTES", "idle_cause", "notice_line", "owner_ask_hours",
           "owner_ask_move", "owner_ask_line", "OWNER_ASK_KEY", "OWNER_ASK_LEAD_FIXES"]

STARTS_TICKS = 3
# Past this, a stall the lead's ticket did not end goes to the coordinator's
# lane too, for a builder (2026-12-14: 47 of 63 ready tickets held for 13 h
# by an engine fault, the lead's ticket filed and nothing started). Either
# no work run for ESCALATE_MINUTES, or ESCALATE_TICKS ticks in a row with
# ready tickets and no start when the ticks do not say since when.
ESCALATE_MINUTES = 240
ESCALATE_TICKS = 12
# Ready tickets and no work run started for this long: a stall whatever held
# them (2026-12-07: 73 ready, nothing started for over six hours, and the
# three-tick check counted only the 7 that waited for a writer).
IDLE_MINUTES = 120
GROOMING_TICKS = 6
CONDITIONS = ("starts", "grooming", "stuck", "idle")
# Why ready work waited, from the planner's own words (its `queued` waits), as a short code.
QUEUED_CODES = (
    # A hold on a path the infrastructure broke (agentlib/infrahold.py `words`):
    # first, since its words can name an account or a lane.
    ("infra", "held: "),
    ("copy", "fresh copy of the ledgers"),        # planner.py `copy_wait`: the ledgers' names hold other codes' words
    ("prepare", "stopped the same way before its ghost"),   # planner.py `prepare_wait`
    ("outage", "not started while"),
    ("slots", "no free work slot"),
    ("sandbox", "every sandbox it may use"),
    ("cap", "max_new_work_per_tick"),
    ("accounts", "account"),
    ("unreadable", "could not read"),
    ("lane", "lane"),
    ("trial", "trial"),
    ("size", "size"),
)
_CODE = re.compile(r"^[a-z_]{1,24}$")
WORDS = {"infra": "a path the infrastructure broke is held (its check one ticket at a time)", "copy": "the lab's copy of the ledgers was too old", "outage": "GitHub was down", "slots": "every work slot was taken", "sandbox": "every sandbox was taken", "cap": "the per-tick start cap was reached",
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
                 asked: int | None = None, asked_reasons: dict | None = None, ready_all: int | None = None, held: dict | None = None,
                 idle_minutes: int | None = None, out: dict | None = None, free: int | None = None) -> dict:
    """This tick's watch numbers, from the plan as the planner made it.
    `ready_all`: every ready ticket (`ready` counts only those that waited for
    room); `held`: what held them, by class (agentlib/held.py); `idle_minutes`:
    since the newest work start; `out`: the writers with no room, each the
    hours until it has room again (`claude`, `gpt`), and `lab_busy` when the
    lab's writers were all busy."""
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
            "askwhy": dict(Counter(_codes(asked_reasons)).most_common(5)), "ready_all": whole(ready_all),
            "held": dict(Counter(_codes({str(k).replace("-", "_"): v for k, v in (held or {}).items()})).most_common(8)),
            "idle_m": whole(idle_minutes), "out": _codes_any(out), "free": whole(free)}


def _codes_any(counts: dict | None) -> dict:
    """Like `_codes`, keeping zeros (a writer out for less than an hour)."""
    return {re.sub(r"[^a-z_]", "_", str(k).lower())[:24]: int(v) for k, v in (counts or {}).items()
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0}


def _pairs(counts: dict) -> str:
    return ",".join(f"{k}:{int(v)}" for k, v in counts.items() if _CODE.fullmatch(str(k))) or "-"


def fields(numbers: dict | None) -> list[str]:
    """The `Plan cost` line's watch fields, or none."""
    if not isinstance(numbers, dict):
        return []
    whole = lambda v: int(v) if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10 ** 6 else 0  # noqa: E731
    backlog, asked = numbers.get("backlog"), numbers.get("asked")
    optional = lambda v: whole(v) if isinstance(v, int) and not isinstance(v, bool) else "-"  # noqa: E731
    return [f"ready={whole(numbers.get('ready'))}", f"started={whole(numbers.get('started'))}", f"promoted={whole(numbers.get('promoted'))}",
            f"backlog={whole(backlog) if isinstance(backlog, int) else '-'}", f"asked={whole(asked) if isinstance(asked, int) else '-'}",
            f"stuck_day={whole(numbers.get('stuck_day'))}", f"queued={_pairs(numbers.get('queued') or {})}",
            f"groomwhy={_pairs(numbers.get('groomwhy') or {})}", f"askwhy={_pairs(numbers.get('askwhy') or {})}",
            f"ready_all={optional(numbers.get('ready_all'))}", f"idle_m={optional(numbers.get('idle_m'))}",
            f"held={_pairs(numbers.get('held') or {})}", f"out={_pairs(numbers.get('out') or {})}", f"free={optional(numbers.get('free'))}"]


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
            "askwhy": counts(raw.get("askwhy")), "ready_all": number(raw.get("ready_all")), "idle_m": number(raw.get("idle_m")),
            "held": counts(raw.get("held")), "out": counts(raw.get("out")), "free": number(raw.get("free"))}


# What held the ready tickets, in the founders' words (agentlib/held.py's
# classes, `-` as `_`); a class not here is said by its name.
HELD_WORDS = {"blocked": "{n} wait on an answer to a question", "stuck": "{n} stuck (VECTOR or a person decides)",
              "needs_file": "{n} refused at preflight (they need a file opened first)",
              "cannot_pass": "{n} cannot pass as written (VECTOR narrows or closes them)", "base_red": "{n} wait for a red default branch", "parked": "{n} wait on another item",
              "split": "{n} wait for an earlier part", "has_pr": "{n} wait on their pull request", "review": "{n} in review",
              "queued_account": "{n} wait for a writer", "queued_slots": "{n} wait for a work slot",
              "queued_tick": "{n} wait for the per-tick start limit", "needs_split": "{n} too large to start again",
              "size": "{n} in the size check", "paused": "{n} paused by an owner", "untrusted": "{n} labelled by someone who may not start work",
              "unexplained": "{n} with no reason in the plan", "queued_infra": "{n} held for GitHub's allowance or on a path the infrastructure broke (infra_holds says which)",
              "queued_read": "{n} wait for a read to try again next tick"}


def writers_out(out: dict) -> str:
    """Why a ticket that waits for a writer has none, in plain words."""
    parts = []
    if "claude" in out:
        parts.append(f"every Claude account at its limit, {out['claude']} h more" if out["claude"] else "every Claude account at its limit")
    if "gpt" in out:
        parts.append(f"GPT at its plan's limit, {out['gpt']} h more" if out["gpt"] else "GPT at its plan's limit")
    parts.append("the lab's writers all busy" if "lab_busy" in out else "the lab's fallback took none of them")
    return "; ".join(parts)


def notice_line(line: str, who: str = ". VECTOR has it (the shift doctor files the ticket).", most: int = 160) -> str:
    """A firing's line for the founders' channel, which keeps `most`
    characters: a long line of causes is cut, never who has it."""
    if len(line) + len(who) > most:
        who = ". VECTOR has it."
        if len(line) + len(who) > most:
            line = line[:most - len(who) - 3].rstrip(" ,;(") + "..."
    return f"{line}{who}"


def idle_cause(tick: dict) -> str:
    """What held the ready tickets on a stalled tick, largest first, in plain words."""
    held = tick.get("held") or {}
    out = tick.get("out") or {}
    parts = []
    for code, count in sorted(held.items(), key=lambda kv: (-kv[1], kv[0])):
        if code == "working":
            continue
        words = HELD_WORDS.get(code, "{n} " + code.replace("_", " ")).format(n=count)
        if code == "queued_account":
            words += f" ({writers_out(out)})"
        parts.append(words)
    return ", ".join(parts) or "no reason in the plan"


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
    now = ticks[0] if ticks else {}
    idle, ready_all = now.get("idle_m"), now.get("ready_all")
    waiting = ready_all - (now.get("held") or {}).get("working", 0) if isinstance(ready_all, int) else 0
    if isinstance(idle, int) and waiting > 0 and now.get("started") == 0 and idle >= IDLE_MINUTES:
        # Ready tickets and no work run for two hours, whatever held them: the causes, largest first.
        cause = idle_cause(now)
        hours = f"{idle / 60:.1f}".rstrip("0").rstrip(".")
        evidence = [f"{count} {code.replace('_', ' ')}" for code, count in sorted((now.get("held") or {}).items(), key=lambda kv: -kv[1])]
        if (now.get("held") or {}).get("queued_account"):
            evidence.append(f"the writers: {writers_out(now.get('out') or {})}")
        out.append({"condition": "starts", "top": cause.split(", ")[0],
                    "line": f"No work run started for {hours} h with {ready_all} ticket(s) ready: {cause}",
                    "evidence": [f"now: {ready_all} ready, none started for {hours} h (the newest work start)"] + evidence})
    elif len(starts) == STARTS_TICKS and all(t["ready"] > 0 and t["started"] == 0 for t in starts):
        top, count = _top([t["queued"] for t in starts], WORDS)
        out.append({"condition": "starts", "top": top or "no reason in the plan",
                    "line": f"Work has stalled: {starts[0]['ready']} ready ticket(s), nothing started for {STARTS_TICKS} ticks; top reason: {top or 'none given'}",
                    "evidence": [f"tick {n + 1} back: {t['ready']} ready, {t['started']} started; why: "
                                 + (", ".join(f"{WORDS.get(k, k)} ({v})" for k, v in t["queued"].items()) or "none given") for n, t in enumerate(starts)]})
    free = now.get("free")
    if isinstance(idle, int) and isinstance(free, int) and free > 0 and now.get("started") == 0 and idle >= IDLE_MINUTES:
        # 2026-12-08 17:00Z to 12-09: writers stood free, nothing started for
        # 15 hours, and a large backlog waited. Whatever the ready tickets say,
        # free writers with nothing started is a stall of the system's own; the
        # lead fills them from the backlog while it lasts (`idle_fill`).
        hours = f"{idle / 60:.1f}".rstrip("0").rstrip(".")
        top, _count = _top([now.get("groomwhy") or {}])
        out.append({"condition": "idle", "top": top or "no reason in the plan",
                    "line": f"No work started for {hours} h while {free} writer(s) are free; the lead fills them from the backlog"
                            + (f"; grooming's top hold: {top}" if top else ""),
                    "evidence": [f"now: {free} free work slot(s), {now.get('ready_all') if isinstance(now.get('ready_all'), int) else 0} ready, "
                                 f"none started for {hours} h", f"{now.get('promoted', 0)} promoted this tick, {now.get('backlog') or 0} in the backlog"]
                    + ([f"held: {idle_cause(now)}"] if now.get("held") else [])})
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


def escalation(ticks: list[dict]) -> dict | None:
    """Ready work and no start for long enough that the lead's ticket did not
    end it (ESCALATE_MINUTES since the newest work start, or ESCALATE_TICKS
    ticks in a row with ready tickets and none started): {hours, ticks, line,
    evidence}, or None. Over the ticks newest first, as `evaluate`."""
    if not ticks:
        return None
    now = ticks[0]
    ready_all = now.get("ready_all")
    ready = ready_all - (now.get("held") or {}).get("working", 0) if isinstance(ready_all, int) else now.get("ready") or 0
    if ready <= 0 or now.get("started") != 0:
        return None
    run = 0
    for tick in ticks:
        tick_ready = tick.get("ready_all") if isinstance(tick.get("ready_all"), int) else tick.get("ready") or 0
        if tick_ready <= 0 or tick.get("started") != 0:
            break
        run += 1
    idle = now.get("idle_m")
    if not ((isinstance(idle, int) and idle >= ESCALATE_MINUTES) or run >= ESCALATE_TICKS):
        return None
    hours = f"{idle / 60:.1f}".rstrip("0").rstrip(".") if isinstance(idle, int) else ""
    since = f"no work run started for {hours} h" if hours else f"nothing started for {run} ticks in a row"
    queued = now.get("queued") or {}
    why = ", ".join(f"{WORDS.get(code, code.replace('_', ' '))} ({count})" for code, count in sorted(queued.items(), key=lambda kv: (-kv[1], kv[0])))
    evidence = [f"now: {ready} ready ticket(s) not running, {now.get('free') if isinstance(now.get('free'), int) else 'unknown'} free work slot(s), "
                f"{since}; {run} tick(s) in a row in the window started none",
                f"held: {idle_cause(now)}"]
    if why:
        evidence.append(f"why the queued ones waited, in the planner's words: {why}")
    return {"hours": hours, "ticks": run, "evidence": evidence,
            "line": f"The fleet has started no work: {ready} ready ticket(s), {since}, past the lead's ticket"}


def idle_fill(idle_minutes, free) -> bool:
    """The watchdog's own fix for `idle`: no work started for IDLE_MINUTES
    while work slots are free. The planner's grooming then fills them from
    the system's own proposals as `groom.fill` does, whatever that says."""
    return isinstance(idle_minutes, int) and isinstance(free, int) and free > 0 and idle_minutes >= IDLE_MINUTES


# -- the owner's asks that nobody started (docs/lead.md, "The owner's asks that nobody started")

OWNER_ASK_KEY = "stall/owner-ask/"
# Its own text says what it waits on: not a stall.
_ASK_WAITS = ("not-yet", "open-parts", "depends", "permission", "closed-file", "waits-on")
# A ghost can do it and only room held it: promoted past grooming's caps.
_ASK_ROOM = ("waits-for-room", "system-cap")
# Someone has it already, or its text was not read this tick: said, never moved.
_ASK_KEEP = ("lane", "assigned", "no-text", "started")
# The lead fixes these itself in grooming (writes the Done when, adds the
# standard's structure, names its repository or splits it by repository):
# said, never moved, since a lane would take it out of grooming.
OWNER_ASK_LEAD_FIXES = ("no-done", "style", "repo-ambiguous", "no-repo", "parts-wait")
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
    do), `for:lead` (no ghost can take it as it stands: the lead narrows
    it, splits it or closes it), or '' (its own text, or a file only a
    person opens, says what it waits on: not a stall)."""
    if reason in _ASK_WAITS:
        return ""
    if reason in _ASK_ROOM:
        return "promote"
    if reason in _ASK_KEEP or reason in OWNER_ASK_LEAD_FIXES:
        return "keep"
    if reason in _ASK_OWNER:
        return "needs-owner"
    return "for:lead"


def owner_ask_line(hours: int, ref: str, title: str, what: str) -> str:
    """The tick report's line: "Owner ask not started for N h: REF title (what)"."""
    return f"Owner ask not started for {int(hours)} h: {ref} {' '.join(str(title).split())[:120]} ({what})"
