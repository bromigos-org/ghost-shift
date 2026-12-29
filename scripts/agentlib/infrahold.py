"""Hold new starts on a path the infrastructure has broken.

A run that failed on infrastructure has its start taken back and its cause
on its refund line in the `Runs` ledger (`infra=<cause>`, agentlib/
failcause.py; `tool=<name>` for a tool the runner lacks). Taken back alone,
the next tick starts the same work on the same broken path again. So when
`failures` refunds of one cause on one path come within `window`, the
planner holds new starts on that path: the cause named in the plan, the
work waiting, nothing spent. The hold clears by itself: when a run on that
path succeeds after the last failure, or `ttl` after it, whichever is first.

After `ttl` the path is open again, one ticket at a time: that one run is
the cheap check (the planner's `infra_hold_for`). A missing tool
(`tool_missing`) is the exception: a ticket that failed on one waits after
its first failure, even before the path trips (`items_only`), because the
shell will lack the tool on its next start too; the shift doctor files one
ticket per tool for the lab's shell image. A ticket that has failed
there twice (`items`) is no check: it waits until a run on the path ends
well, or `ITEM_TTL` after the last failure, so no ticket is started more
than once again on the same broken path (the 3 December replay,
tests/test_infrahold.py). A missing tool is known by its name, and a run that
never called it says nothing of it: only a ticket that had failed on it and
ended well since frees the others that wait for it (until 2026-12-27 any good
run of the repository did, and lab-infra#2078 was started 16 times in 32 hours
for want of `ansible-playbook`). So does the lab, when it put in a new image
of the shell since that has the tool (`shell_got`). A path that tripped once
in `ITEM_TTL` trips again on its next failure alone: a check that fails
holds the path for another `ttl` at once, without a second failure.

The path a cause breaks:

  * `repo:<name>`: the repository's own (`tool_missing`: its tests call a
    program the shell lacks; `lane_mismatch`: its runs go to a runner it
    may not use). Other repositories go on.
  * `shell:<label>`: the shell set the failed run's model job asked for
    (`disk_full`, `network`, `runner_lost`), from its start line's `shell=`;
    `shell:` when the start named none (the business's one shell).
  * `*`: every start (`github_allowance`, `broker_down`, `broker_refused`,
    `sign_in`): the whole fleet goes through it.
    The allowance's lasts only while GitHub has not said since what is left
    (`read_since`): then the tick goes by that number.

A mirror that is away (`mirror_down`) is reported after `OVERDUE` even when
one run alone met it: its finished work waits, and no second failure may come.
A verdict the lab did not keep (`verdict_unkept`) holds nothing, and is reported
from the first one (`unkept`): the store refuses that kind of line every time.

`account_held` holds nothing here: the broker's holds and the planner's
account choice already keep work off a held account (docs/accounts.md). Nor
does `plans_spent`: the planner holds that one commit (agentlib/spentplans.py).
Nor does `ledgers_stale`: the one ticket it stopped waits for the next copy
(the planner's `copy_wait`), and no other. Until 2026-12-25 such a stop was
written down as `github_allowance`, and two of them held every start.
Nor do `history_missing`, `scope_unreadable` and `wrong_machine`: the ticket one
of them stopped twice in a row waits (`prepare_wait`).

A run that ended well on the lab's forge clears a hold as one at GitHub does,
but not `github_allowance`: it spends none of that, so it proves nothing.

The shift doctor reads the same holds (its `infra_holds` check) and says
what fixes each (FIXES).

Standard library only; plain functions of the ledger, no clock of their own.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from . import failcause

__all__ = ["FAILURES", "WINDOW", "ALLOWANCE_WINDOW", "read_since", "TTL", "ITEM_TTL", "OVERDUE", "FIXES", "unkept", "HALF_CALLS", "ROUND_CALLS", "MARGIN_CALLS", "PREPARES", "rounds_spent", "ROUND_GAP", "START_WAIT", "HOLD_WAIT", "NEAR_RESET", "START_CALLS", "ends_by", "round_share", "half_calls", "kept_calls", "start_calls", "start_floor", "path_of", "holds", "covers", "holds_item", "hold_for", "words"]

FAILURES = 2
WINDOW = timedelta(hours=1)
# GitHub's allowance is an hour's: a cut is over at most this long after it.
ALLOWANCE_WINDOW = timedelta(hours=1)
TTL = timedelta(minutes=45)
# How long a ticket that failed on a held path waits for a run there to end
# well before it is started on it again (ticket 1543: once, not again).
ITEM_TTL = timedelta(hours=24)
# How long finished public work may wait for the lab's git mirror
# (`mirror_down`) before the shift doctor files it, one failure or many.
OVERDUE = timedelta(hours=1)

_EVERY = ("github_allowance", "broker_down", "broker_refused", "sign_in")
_SHELL = ("disk_full", "network", "runner_lost")
_REPO = ("tool_missing", "lane_mismatch", "home_unknown", "mirror_down")

# What fixes each, for a person or a builder (the doctor's ticket says it).
FIXES = {
    "github_allowance": "the hour's GitHub allowance is spent: it comes back at the reset; find the job that spends most (each step's \"GitHub calls\" line)",
    "broker_down": "the account broker or the model gateway is not answering: look at its pod in the lab and its last restart",
    "broker_refused": "the account broker refuses the jobs' tickets: read the broker's log for the reason (the workflow file, branch or environment it checks)",
    "home_unknown": "projects.yml and the broker disagree on where the repository lives: check its `home:` there, the tick's last run (`scripts/lead_tick.py homes`) and the broker's forge",
    "sign_in": "a token was refused: rotate the account's token (docs/accounts.md) or the GitHub App's key",
    "tool_missing": "the shell has no `{tool}`: add it to the shell image (the lab's repository) or to the tests job's toolchain step",
    "lane_mismatch": "the repository's runs go to a runner it may not use: check its `arch:` in projects.yml against the lanes",
    "mirror_down": "the lab's git mirror does not answer the lane (agentlib/privatecopy.py): look at its pod and its last sweep (the lab repository's docs/git-mirror.md)",
    "verdict_unkept": "a verdict of a run on our own Git server was not kept: the run's log has the answer; compare what it sent with what the session store takes (sessions/verdicts.py)",
    "disk_full": "the shell's disk is full: clear its work folders or give the runner more disk",
    "network": "the shell's network failed (a reset connection, a name that did not resolve): look at the egress proxy and the lab's DNS",
    "runner_lost": "the runner was lost under the job: look at the runner pool's pods and the node they ran on",
}


def path_of(cause: str, repo: str, shell: str) -> str:
    """The path a cause breaks (see the module's words), or "" for none."""
    if cause in _EVERY:
        return "*"
    if cause in _SHELL:
        return f"shell:{shell}"
    if cause in _REPO:
        return f"repo:{repo}"
    return ""


def words(hold: dict) -> str:
    """The plan's words for a hold."""
    where = {"*": "every start"}.get(hold["path"]) or (f"`{hold['path'][5:]}`" if hold["path"].startswith("repo:")
                                                        else f"the shell `{hold['path'][6:] or 'default'}`")
    tool = f" (`{hold['tool']}`)" if hold.get("tool") else ""
    if hold.get("checking"):
        return (f"held: {failcause.words(hold['cause'])}{tool}, {hold['failures']} time(s) since {_hm(hold['first'])} UTC, on {where}; "
                f"another ticket is checking the path now, one at a time, and the next starts when that run ends")
    if not hold.get("open", True) and hold.get("cause") == "tool_missing":
        return (f"held: {failcause.words(hold['cause'])}{tool}, {hold['failures']} time(s) since {_hm(hold['first'])} UTC, on {where}, "
                f"and this ticket failed on it already; it starts again once the lab's shell has the tool, when another ticket that failed on it gets past it, "
                f"or at {_hm(hold['items_until'])} UTC")
    if not hold.get("open", True):
        return (f"held: {failcause.words(hold['cause'])}{tool}, {hold['failures']} time(s) since {_hm(hold['first'])} UTC, on {where}, "
                f"and this ticket failed there twice already; it starts again when a run there succeeds, or at {_hm(hold['items_until'])} UTC")
    return (f"held: {failcause.words(hold['cause'])}{tool}, {hold['failures']} time(s) since {_hm(hold['first'])} UTC, on {where}; "
            f"clears when a run there succeeds, or at {_hm(hold['until'])} UTC")


def _hm(when: datetime) -> str:
    return when.strftime("%H:%M")


# What of the hour's allowance a run or a round takes off the counter that runs out first (GitHub counts a token's requests
# in two, docs/how-it-works.md), measured 22 and 23 December 2026 over 68 stretches between two readings, 395 runs:
# a run's preparation takes 35 and its end (publish and record) 35, with next to nothing between them; a round 1,000 with
# its Act and its status. By these numbers 9 stretches in 10 took less than they say, 500 less at the median. Again on
# 23 December, with Plans of 1,070 REST calls at the median: a half 29, a round 804 at the median, 980 at the 75th
# percentile and 1,256 at most.
HALF_CALLS = 35
ROUND_CALLS = 1000
MARGIN_CALLS = 100
# What a merge asks the App, by its code (scripts/act.py `merge`, reviewguard.py `check`): 10 to 13. Its ledger reads are the workflow's own.
MERGE_CALLS = 12
# Of a round that is over, what it did take: this much of the REST calls GitHub counted for its Plan (0.73, fitted over the
# 21 stretches of 23 December from 05:00Z, give or take 102 calls a stretch), and its Act's own.
ROUND_SHARE = 0.75
ACT_CALLS = 75
# How long after it began a run may still prepare: 7 minutes at the 90th percentile of 395 runs; 21 started at once on
# 23 December, 15:51Z, took 1 to 11.
PREPARES = 8 * 60
# Of an hour's spending, what may go unexplained before it says that runs cost more than HALF_CALLS: twice the fit's error.
UNEXPLAINED = 200
# When the next round can take its share (seconds): not before this one ends, nor sooner than pace.MOVED_MINUTES after
# its Plan began; then over the ten minutes its Plan takes.
ROUND_BEGINS = 6 * 60
ROUND_GAP = 15 * 60
ROUND_TAKES = 10 * 60
# When the runs of 23 December came to their end job: minutes after they began, at every 5th percentile.
RUN_ENDS = (3, 8, 9, 12, 15, 18, 21, 24, 26, 27, 30, 32, 34, 37, 41, 46, 56, 64, 89, 120, 217)
# In the last minutes before the reset nothing is held: a preparation that runs out waits for it (scripts/work.py).
NEAR_RESET = 5 * 60
# What a preparation needs left to go on (its own requests, 43 at the median, 51 at the 75th percentile of 406).
START_CALLS = 50
# How near the reset a held run waits for it in place, and how long a refused request of a preparation is waited out.
HOLD_WAIT = 10 * 60
START_WAIT = 15 * 60
# Below this the store's missing ledgers are not read whole (scripts/work.py WHOLE_LEDGER_RESERVE).
ALLOWANCE_FLOOR = 1500


def _ended(minutes: float) -> float:
    """The share of runs that came to their end job within so many minutes."""
    if minutes <= RUN_ENDS[0]:
        return 0.0
    for k in range(1, len(RUN_ENDS)):
        if minutes <= RUN_ENDS[k]:
            return (k - 1 + (minutes - RUN_ENDS[k - 1]) / (RUN_ENDS[k] - RUN_ENDS[k - 1])) / (len(RUN_ENDS) - 1)
    return 1.0


def ends_by(age: float, to_come: float) -> float:
    """How likely a run that has gone for `age` seconds comes to its end within `to_come` more. Past the longest known, by the hour."""
    if to_come <= 0:
        return 0.0
    before = _ended(age / 60)
    if before > 0.97:
        return min(1.0, to_come / 3600)
    return (_ended((age + to_come) / 60) - before) / (1 - before)


def round_share(to_come: float, planned: float | None = None) -> float:
    """How much of one more planning round comes before the reset, 0 to 1. `planned`: seconds since this round's Plan began."""
    begins = max(ROUND_BEGINS, ROUND_GAP - planned) if planned is not None else ROUND_BEGINS
    return min(1.0, max(0.0, (to_come - begins) / ROUND_TAKES))


def rounds_spent(plans: list, since: float) -> float:
    """What the hour's planning rounds took off the counter: `plans`, each one's {at, seconds, calls} (`calls`: its REST calls
    GitHub counted; None: not known, then a whole round's), as far as they came after `since`, when the hour began."""
    out = 0.0
    for plan in plans:
        seconds = max(1.0, plan.get("seconds") or 0.0)
        after = min(1.0, max(0.0, (plan["at"] + seconds - since) / seconds))
        out += after * (ROUND_CALLS if plan.get("calls") is None else ROUND_SHARE * plan["calls"] + ACT_CALLS)
    return out


def half_calls(spent: float, rounds: float, moved: float) -> float:
    """What a preparation or an end costs this hour: HALF_CALLS, or more when the hour says so: what is `spent` already, less
    what its `rounds` took (`rounds_spent`) and UNEXPLAINED, over the preparations and ends since the hour began. Never by
    how many there were: on 21 December hours with six of them had 2,300 calls gone that no round and no usual run explains.
    2026-12-17 08:38Z says 152; 2026-12-23 16:11Z said 210 until the round's own cost and the preparations of runs begun
    just before the reset were counted, and 7 starts waited 45 minutes with 3,912 calls left."""
    return max(float(HALF_CALLS), (spent - rounds - UNEXPLAINED) / max(moved, 1.0))


def kept_calls(to_come: float, ages: list, half: float, planned: float | None = None) -> dict:
    """What is kept for others until the reset, `to_come` seconds away: {round, runs, margin}. One rule for any time to it:
    of the next round and of each run going (`ages`, seconds) what they will spend before the reset, not what they cost."""
    return {"round": round(ROUND_CALLS * round_share(to_come, planned)), "runs": round(half * sum(ends_by(age, to_come) for age in ages)),
            "margin": MARGIN_CALLS}


def start_calls(to_come: float, half: float) -> float:
    """What a start made now spends before the reset: its preparation, and its end as far as it comes before it."""
    return half * (1 + ends_by(0, to_come))


def start_floor(to_come: float | None) -> int:
    """The run's own check (scripts/work.py `prepare`): how many calls must be left for a run to go on, `to_come` seconds
    before the allowance returns (None: not known). Its own preparation, and half of what the tick kept for the next round,
    which may be half done by the time the run gets here: so never more than the tick asked for when it started the run
    (the week to 2026-12-22: 169 starts taken back here). Nothing in the last minutes and once it has returned."""
    if to_come is not None and to_come <= NEAR_RESET:
        return 0
    return START_CALLS + round(ROUND_CALLS / 2 * (1.0 if to_come is None else round_share(to_come)))


def read_since(allowance: dict | None, last: datetime) -> bool:
    """Did GitHub say what is left (`allowance`, {remaining, at}: the planner's answers' x-ratelimit headers) after a cut
    at `last`? Then the tick judges each start by that number (scripts/act.py `allowance_kept`), and the cut holds none."""
    if not isinstance(allowance, dict):
        return False
    remaining, at = allowance.get("remaining"), allowance.get("at")
    return isinstance(remaining, int) and not isinstance(remaining, bool) and isinstance(at, datetime) and at > last


def holds(entries: list, successes: list, now: datetime, failures: int = FAILURES, window: timedelta = WINDOW, ttl: timedelta = TTL,
          item_ttl: timedelta = ITEM_TTL, allowance: dict | None = None, shell_got=None) -> list:
    """The holds in force at `now`: [{cause, path, failures, first, last,
    until, items, items_until, open, tool, fix}], from the run ledger's
    entries (markers.run_entries: a refund's `infra` and `tool`, the latest
    start's `shell` before it) and `successes`, [{repo, issue, shell, at}] of work
    runs that ended well (`forge`: true for one on the lab's forge). A path trips on `failures` refunds of one cause
    inside `window`, within `item_ttl` before `now`; no success on the path
    after its last failure. While `open` (until `last` + `ttl`) it holds every
    start on the path; after, until `items_until`, only the tickets in
    `items` ((repo, issue) -> its failures there) that failed on it twice.
    `shell_got(tool, at)`: has the lab's shell a tool it had not at `at`?"""
    shell_of: dict = {}
    found: dict = {}
    lookback = max(window, item_ttl)
    for entry in sorted((e for e in entries if e.get("at")), key=lambda e: e["at"]):
        key = (entry.get("repo"), entry.get("issue"))
        if entry.get("kind") == "start":
            shell_of[key] = entry.get("shell") or ""
            continue
        cause = entry.get("infra") or ""
        if entry.get("kind") != "refund" or cause not in failcause.CAUSES or not now - lookback <= entry["at"] <= now:
            continue
        path = path_of(cause, str(entry.get("repo") or ""), shell_of.get(key, ""))
        if not path:
            continue
        row = found.setdefault((cause, path, (entry.get("tool") or "") if cause == "tool_missing" else ""), {"cause": cause, "path": path, "times": [], "items": {}, "tool": ""})
        row["times"].append(entry["at"])
        ticket = (str(entry.get("repo") or "").lower(), int(entry.get("issue") or 0))
        row["items"][ticket] = row["items"].get(ticket, 0) + 1
        row["tool"] = entry.get("tool") or row["tool"]
        if entry.get("reset"):
            row["reset"] = max(row.get("reset") or entry["reset"], entry["reset"])
    out = []
    for row in found.values():
        times = row.pop("times")
        # Tripped: `failures` of them inside one `window`, anywhere in the lookback.
        # A missing tool that has not tripped the path still holds the
        # tickets that failed on it (`items_only`): the shell will lack it on
        # their next start too, and the shift doctor asks the lab for it.
        items_only = not any(times[k + failures - 1] - times[k] <= window for k in range(len(times) - failures + 1))
        # Finished public work that could not be compared waits, even when only
        # one run met the outage: nothing else says so, so an hour with no good
        # run since is reported (`items_only`: no other start is held for it).
        overdue = row["cause"] == "mirror_down" and now - times[0] >= OVERDUE
        if items_only and row["cause"] != "tool_missing" and not overdue:
            continue
        last = times[-1]
        until, items_until = last + ttl, last + item_ttl
        reset = row.pop("reset", None)
        if row["cause"] == "github_allowance":
            # The allowance comes back by itself at GitHub's reset, for every
            # ticket at once: hold every start until then and no later (never
            # past ALLOWANCE_WINDOW after the last cut, GitHub's own hour),
            # then lift whole: no check one ticket at a time, no ticket held a
            # day for failing twice (2026-12-14: those held 30 of 63 ready
            # tickets behind one check run for hours, 0 of 23 slots in use).
            until = min(until, last + ALLOWANCE_WINDOW, *([reset] if reset and reset > last else []))
            items_until = until
            # And only while GitHub has not said since what is left: once it has, however little, each start is judged by
            # that number. In the week to 2026-12-22 this hold stopped every start for 19 hours, 2.6 of them with 1,500
            # or more left at the next reading and 1.1 after the reset.
            if read_since(allowance, last):
                continue
        if items_until <= now:
            continue
        # A run that ended well clears its path's hold.
        good = [s for s in successes if covers(row["path"], s.get("repo") or "", s.get("shell") or "") and s.get("at") and s["at"] > last
                and not (s.get("forge") and row["cause"] == "github_allowance")]
        if good and row["cause"] == "tool_missing" and row["tool"] and not any(
                (str(s.get("repo") or "").lower(), int(s.get("issue") or 0)) in row["items"] for s in good):
            items_only = True          # the path works for work that does not call the tool; who called it waits on
        elif good:
            continue
        if row["cause"] == "tool_missing" and row["tool"] and shell_got is not None and shell_got(row["tool"], last):
            continue
        fix = FIXES[row["cause"]].replace("{tool}", row["tool"] or "the tool its tests call")
        out.append({**row, "failures": len(times), "first": times[0], "last": last, "until": until, "items_until": items_until,
                    "open": until > now and not items_only, "fix": fix, **({"items_only": True} if items_only else {})})
    return sorted(out, key=lambda h: (h["path"] != "*", h["path"], h["cause"]))


def unkept(entries: list, now: datetime) -> list:
    """The verdicts of the last day that the lab did not keep, for the shift doctor alone: one row for each repository, shaped as a hold.
    No start waits for them."""
    found: dict = {}
    for entry in entries:
        if entry.get("kind") == "refund" and entry.get("infra") == "verdict_unkept" and entry.get("at") and now - ITEM_TTL <= entry["at"] <= now:
            found.setdefault(str(entry.get("repo") or ""), []).append(entry)
    out = []
    for repo, rows in sorted(found.items()):
        times = sorted(row["at"] for row in rows)
        out.append({"cause": "verdict_unkept", "path": f"repo:{repo}", "failures": len(rows), "first": times[0], "until": times[-1] + ITEM_TTL,
                    "items_until": times[-1] + ITEM_TTL, "tool": "", "fix": FIXES["verdict_unkept"], "items": {(repo.lower(), int(row.get("issue") or 0)) for row in rows}})
    return out


def holds_item(hold: dict, repo: str, issue: int) -> bool:
    """Does `hold` keep this ticket from starting on its path (the caller
    checks the path with `covers`)? Every ticket while the hold is open;
    after, only one that failed there twice: its one start again is spent.
    A missing tool (`tool_missing`) needs no second failure: the shell will
    not have it on the next start either, so a ticket that failed on it once
    waits for the tool (the shift doctor's ticket asks the lab for it) instead of being started again. Work that waits for the git
    mirror (`mirror_down`) is finished and needs no writer, so after the
    hold's open time it may be the path's check itself."""
    if hold.get("cause") == "mirror_down":
        return hold.get("open", True)
    failed = (hold.get("items") or {}).get(((repo or "").lower(), int(issue)), 0)
    return hold.get("open", True) or failed >= (1 if hold.get("cause") == "tool_missing" else FAILURES)


def hold_for(held: list, repo: str, issue: int, shell: str, in_flight: list, checks: set) -> dict | None:
    """The hold that keeps a new start of `repo`#`issue` (on `shell`) off
    its path, or None (the planner's `infra_hold_for`). `held`: `holds()`.
    `in_flight`: [(repo, shell, started_at)] of the work runs still running.
    `checks`: the holds' keys (cause, path) whose one check this tick has
    already started; a start let through as a check is added to it.

    An open hold keeps every ticket off; past its open time it keeps off
    the tickets that failed there twice (`holds_item`), and lets one other
    ticket through as the path's check: none while a run that started on the path
    after its last failure still runs, one a tick otherwise."""
    mine = set()
    for hold in held:
        if not covers(hold["path"], repo, shell):
            continue
        if holds_item(hold, repo, issue):
            return hold
        if hold.get("items_only"):
            # Only its failed tickets wait; the path is not held, so the
            # others start as usual (no check one at a time).
            continue
        key = (hold["cause"], hold["path"])
        if key in checks or any(covers(hold["path"], r, sh) and at and at > hold["last"] for r, sh, at in in_flight):
            return {**hold, "checking": True}
        mine.add(key)
    # Let through: the check of every hold it passed, so none takes another this tick.
    checks |= mine
    return None


def covers(path: str, repo: str, shell: str) -> bool:
    """Does a hold on `path` reach a start (or a success) for `repo` on `shell`?"""
    if path == "*":
        return True
    if path.startswith("repo:"):
        return path[5:].lower() == (repo or "").lower()
    if path.startswith("shell:"):
        return path[6:] == (shell or "")
    return False
