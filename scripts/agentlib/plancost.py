"""What the tick's Plan step cost: seconds and GitHub calls, by phase.

The Plan step (scripts/plan.py, agentlib/planner.py) used to print nothing
until it ended, so nobody could say where its minutes went. A `Clock` times
the planner's own phases, as `_Planner.run` calls them, and counts the
GitHub calls each made (REST and GraphQL apart, and the seconds spent
waiting for GitHub's answers). It only reads clocks and counters: no
decision reads it, and a plan with a clock is the plan without one
(tests/test_plan_cost.py).

At the end of Plan, and when it fails, scripts/plan.py prints two lines
(`summary_lines`) and leaves the numbers in a file beside the plan; the next
step, scripts/plan_cost.py, writes them as one line in this month's
`Plan cost` ledger here (`ledger_line`). docs/how-it-works.md, "What Plan
cost", names the fields.

Both also say what is left of the token's rate-limit allowance when Plan
ended (`with_allowance`): the core and the GraphQL allowance, as the
`x-ratelimit-*` headers of GitHub's last answers stated them, so knowing it
costs no call (agentlib/github.py `rate_allowance`).

Phases nest (grooming runs inside the tracker's phase): a phase's time and
calls are its own, without those of the phases inside it, so the phases
add up to the whole.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from . import markers, watchdog

__all__ = ["Clock", "NULL", "GROUPS", "GROUP_WORDS", "PLAN_COST_TITLE", "PLAN_COST_BODY", "ledger_line", "entries", "summary_lines", "snapshot",
           "with_allowance", "RESOURCES", "MOST_ENDPOINTS", "PURPOSES", "PURPOSE_WORDS", "purpose_of", "by_purpose"]

PLAN_COST_TITLE = "Plan cost"
# The shadow of starting from the Plane item, by its words (planeitem `COPY_WORDS`).
PLANE_DIRECT_WORDS = ("same", "edited", "other")
PLAN_COST_BODY = ("What the tick's Plan step cost, one comment per tick, written by the tick: its seconds and its GitHub calls (REST and "
                  "GraphQL), by phase (docs/how-it-works.md, \"What Plan cost\"). For measuring the tick; nothing decides from it.")

# The four parts the phases add up to, each named by the planner's own
# methods. Every phase not named here is the planner deciding.
GROUPS = {
    # Reading the organisation before any decision: the control repository's
    # runs, the repositories in scope, the ledgers here, and every
    # repository's open issues and pull requests.
    "read": ("pace", "load_runs", "load_repos", "open_left", "load_ledgers", "open_items"),
    # The lead's grooming of the tracker's backlog and its "Done when" lines
    # (docs/lead.md, "Grooming the backlog").
    "groom": ("decide_words", "groom"),
    # Reads for the status feed and the session store that decide nothing:
    # feed.collect (titles, reasons, merged pull requests, project health)
    # and shipments.collect (what the projects shipped).
    "display": ("facts", "shipped"),
}
GROUP_WORDS = {"read": "reading the organisation", "groom": "grooming", "display": "display reads", "decide": "deciding"}
_PHASE = re.compile(r"[a-z_]{1,40}")
# The allowances the cost line says, by GitHub's resource name, and the
# prefix of their fields on the ledger line.
RESOURCES = {"core": "", "graphql": "graphql_"}
# The most kinds of request the ledger line names, most calls first.
MOST_ENDPOINTS = 20
# A request's kind (agentlib/github.py `endpoint`), or a GraphQL query named by
# the method that asked it, `graphql:issue_edits` (agents #1356). Refusing the
# colon left every Plan cost line unwritten from 2026-12-03, so the pace never
# saw the allowance and every woken tick ran a full Plan.
_ENDPOINT = re.compile(r"(?:graphql:[a-z_]{1,50}|[A-Za-z0-9._/-]{1,60})")
# What each kind of request is for, so a tick says how much of its GitHub
# allowance goes to what GitHub must do and how much to what could be read
# elsewhere (the architecture "Less GitHub", 2026-12-12): `tickets` is ticket
# state, ledgers and comments kept in GitHub issues (could live in Plane and
# the session store), `prs` is pull requests, their checks and branches
# (GitHub's own), `code` is reading code and history (a local mirror could
# answer), `actions` is GitHub Actions runs and artifacts (an in-cluster
# controller could own them). Anything else is `other`. Checked in order,
# first match wins, on agentlib/github.py `endpoint` names. A measurement:
# nothing decides from it.
PURPOSES = (
    ("code", re.compile(r"(?:repositories/N/)?(?:pulls/N/(?:files|commits)|git/(?:trees|blobs|commits)(?:/.*)?|contents(?:/.*)?|compare(?:/.*)?"
                        r"|commits(?:/(?:S|[A-Za-z0-9._-]+))?|releases(?:/.*)?|tags|readme)")),
    ("prs", re.compile(r"(?:repositories/N/)?(?:pulls(?:/.*)?|commits/[^/]+/(?:check-runs|check-suites|status|statuses)|check-runs(?:/.*)?"
                       r"|check-suites(?:/.*)?|statuses/.*|branches(?:/.*)?|rules/.*|merges|git/refs?(?:/.*)?)")),
    ("actions", re.compile(r"(?:repositories/N/)?actions(?:/.*)?")),
    ("tickets", re.compile(r"(?:repositories/N/)?(?:issues(?:/.*)?|labels(?:/.*)?|milestones(?:/.*)?)|search/issues"
                           r"|graphql:(?:issue_\w+|labelled_\w+|closed_issues_many|closed_items|comments_many)")),
)
PURPOSE_WORDS = {"tickets": "ticket state in issues", "prs": "pull requests and checks", "code": "code", "actions": "Actions runs",
                 "other": "other"}


def purpose_of(name: str) -> str:
    """What a kind of request (agentlib/github.py `endpoint`) is for: one of
    PURPOSE_WORDS' keys."""
    for purpose, pattern in PURPOSES:
        if pattern.fullmatch(name or ""):
            return purpose
    return "other"


def by_purpose(endpoints: dict) -> dict:
    """The calls by what they are for, in PURPOSE_WORDS' order, only those
    with calls: {purpose: calls}."""
    out = dict.fromkeys(PURPOSE_WORDS, 0)
    for name, count in (endpoints or {}).items():
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            out[purpose_of(str(name))] += count
    return {k: v for k, v in out.items() if v}


_OUTCOMES = ("ok", "failed", "crashed", "no_allowance", "yielded", "out_of_time")
# Why a tick ran no full Plan (agentlib/pace.py; scripts/plan.py `no_allowance`).
YIELDS = ("behind_pace", "too_soon", "no_allowance")


class _NullClock:
    """No clock: the planner's phases cost nothing to time."""

    class _Nothing:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    _NOTHING = _Nothing()

    def phase(self, name: str):
        return self._NOTHING

    def decided(self) -> None:
        """Nobody asks a plan without a clock when its decisions were complete."""


NULL = _NullClock()


def _counts(gh) -> tuple[int, int, float]:
    def number(name, kind):
        value = getattr(gh, name, 0)
        return value if isinstance(value, kind) and not isinstance(value, bool) else 0
    return number("calls", int), number("graphql_calls", int), float(number("wait_seconds", (int, float)))


class Clock:
    """Seconds and GitHub calls per phase. `with clock.phase("name"):` around
    a phase; nested phases count apart from the phase around them."""

    def __init__(self, gh=None, now=time.monotonic, resident=None, tracer=None):
        self.gh, self._now = gh, now
        self.started = now()
        # The process's memory at each phase's end (agentlib/memtrace.py `resident`): name -> [MiB, high water MiB].
        self._resident, self.tracer = resident, tracer
        self.memory: dict[str, list] = {}
        self.memory_start = resident() if resident else None
        self.start_counts = _counts(gh)
        # name -> [seconds, calls, graphql calls, seconds waiting for GitHub]
        self.phases: dict[str, list] = {}
        self._stack: list[list] = []
        self._raised: tuple = (None, "")
        # The error that failed the plan, when plan.py caught it.
        self.failure = None
        # Every decision was made with nothing refused (`decided`): from here on Plan only shows what it decided.
        self.decisions_whole = False

    def decided(self) -> None:
        """The planner has made its last decision. Whole only when GitHub refused nothing until now: past the deadline
        (github.py `OutOfTime`) or with the allowance spent, a phase goes on without what it could not read."""
        self.decisions_whole = getattr(self.gh, "exhausted", None) is None

    def _flush(self) -> None:
        name, since, counts = self._stack[-1]
        now, current = self._now(), _counts(self.gh)
        row = self.phases.setdefault(name, [0.0, 0, 0, 0.0])
        row[0] += now - since
        row[1] += current[0] - counts[0]
        row[2] += current[1] - counts[1]
        row[3] += current[2] - counts[2]
        self._stack[-1][1:] = [now, current]

    def phase(self, name: str):
        return _Phase(self, name)

    def elapsed(self) -> float:
        """Seconds since this clock started (Plan's start)."""
        return self._now() - self.started

    def _enter(self, name: str) -> None:
        if self._stack:
            self._flush()
        self._stack.append([name, self._now(), _counts(self.gh)])

    def _exit(self, name: str, error) -> None:
        self._flush()
        self._stack.pop()
        found = self._resident() if self._resident else None
        if found:
            row = self.memory.setdefault(name, [0, 0])
            row[0], row[1] = max(row[0], found[0]), found[1]
        if self.tracer is not None and not self._stack:
            self.tracer.done(name)
        if self._stack:
            self._stack[-1][1:] = [self._now(), _counts(self.gh)]
        if error is not None and self._raised[0] is not error:
            self._raised = (error, name)   # the innermost phase it left first

    def raised_in(self, error) -> str:
        """The innermost phase `error` was raised in, or ''."""
        return self._raised[1] if error is not None and self._raised[0] is error else ""

    def snapshot(self, outcome: str = "ok", error=None, run: int = 0, at: datetime | None = None) -> dict:
        """The numbers, as plan.py leaves them in the file beside the plan."""
        total = self._now() - self.started
        calls, graphql, waited = (now - then for now, then in zip(_counts(self.gh), self.start_counts))
        phases = {name: {"seconds": round(row[0], 1), "calls": row[1], "graphql": row[2], "github_seconds": round(row[3], 1)}
                  for name, row in self.phases.items()}
        return snapshot(outcome, total, calls, graphql, waited, phases, self.raised_in(error), run, at)


class _Phase:
    def __init__(self, clock: Clock, name: str):
        self.clock, self.name = clock, name

    def __enter__(self):
        self.clock._enter(self.name)
        return self

    def __exit__(self, kind, error, trace):
        self.clock._exit(self.name, error)
        return False


def snapshot(outcome: str, total: float, calls: int, graphql: int, waited: float, phases: dict, stopped_in: str = "", run: int = 0,
             at: datetime | None = None) -> dict:
    groups = {group: {"seconds": 0.0, "calls": 0} for group in GROUP_WORDS}
    for name, row in phases.items():
        group = next((g for g, names in GROUPS.items() if name in names), "decide")
        groups[group]["seconds"] += row["seconds"]
        groups[group]["calls"] += row["calls"]
    timed = sum(row["seconds"] for row in phases.values())
    counted = sum(row["calls"] for row in phases.values())
    # Outside any phase: the setup before the planner and writing the plan.
    groups["other"] = {"seconds": max(0.0, total - timed), "calls": max(0, calls - counted)}
    for row in groups.values():
        row["seconds"] = round(row["seconds"], 1)
    return {"schema": 1, "outcome": outcome, "run": int(run), "at": markers.iso(at) if at else "", "seconds": round(total, 1),
            "calls": calls, "rest": calls - graphql, "graphql": graphql, "github_seconds": round(waited, 1), "stopped_in": stopped_in,
            "groups": groups, "phases": phases}


# A frame as the ledger line holds it: the line's values take [A-Za-z0-9._:/,-] only (`_LINE`), so a code
# object's own name in angle brackets (<genexpr>, <lambda>, <module>, <listcomp>) is written without them.
_HOT = re.compile(r"[A-Za-z0-9_./-]{1,120}\.py:[A-Za-z_][A-Za-z0-9_]{0,80}")


def with_memory(cost: dict, clock, end=None) -> dict:
    """`cost` with the process's memory (agentlib/memtrace.py `resident`):
    at the clock's start, at the end of each phase (the most at any of its
    ends, and the high water then), and at `end`, in MiB. Unchanged when
    none was read."""
    phases = getattr(clock, "memory", None) or {}
    start = getattr(clock, "memory_start", None)
    if not phases and not start and not end:
        return cost
    out = {"phases": {name: list(row) for name, row in phases.items()}}
    if start:
        out["start"] = list(start)
    if end:
        out["end"] = list(end)
    return {**cost, "memory": out}


def with_hot(cost: dict, hot: dict | None) -> dict:
    """`cost` with where Plan's own compute went (agentlib/sampler.py): the
    sampler's result, or unchanged without one."""
    if not isinstance(hot, dict) or not hot.get("samples"):
        return cost
    return {**cost, "hot": hot}


def hot_words(hot: dict) -> str:
    """`hot=<file>:<function>:<percent>,...` for the ledger line: the top
    frames of Plan's own compute, each checked for its shape."""
    out = []
    for name, percent in hot.get("top") or []:
        name = name.replace("<", "").replace(">", "") if isinstance(name, str) else name
        if not isinstance(name, str) or not _HOT.fullmatch(name):
            raise ValueError("a hot frame is out of shape")
        out.append(f"{name}:{_number(percent):.1f}")
    return ",".join(out)


def with_allowance(cost: dict, gh) -> dict:
    """`cost` with what is left of the token's allowance: {core: {remaining,
    limit, reset (Unix time)}, graphql: ...}, for the resources GitHub's
    answers named (agentlib/github.py `rate_allowance`: no call, unless no
    answer said it), and the calls by kind of request (`endpoints`: the
    client's `endpoint_calls`, taken before that). Whatever goes wrong
    leaves them empty: a measurement."""
    try:
        endpoints = {str(k): int(v) for k, v in (getattr(gh, "endpoint_calls", None) or {}).items() if isinstance(v, int) and v > 0}
    except Exception:  # noqa: BLE001 - a measurement never fails the plan
        endpoints = {}
    try:
        sites = {str(k): int(v) for k, v in (getattr(gh, "site_calls", None) or {}).items() if isinstance(v, int) and v > 0}
    except Exception:  # noqa: BLE001 - a measurement never fails the plan
        sites = {}
    rate = {}
    try:
        found = gh.rate_allowance() if hasattr(gh, "rate_allowance") else {}
        for name in RESOURCES:
            row = (found or {}).get(name)
            if isinstance(row, dict):
                rate[name] = {key: _number(row.get(key), int) for key in ("remaining", "limit", "reset")}
    except Exception:  # noqa: BLE001 - a measurement never fails the plan
        rate = {}
    # Requests GitHub answered 304 from an ETag Plan kept (agentlib/kept.py):
    # sent, and counted in `calls`, but not against the rate limit.
    free = getattr(gh, "not_modified", 0)
    free = free if isinstance(free, int) and not isinstance(free, bool) and free >= 0 else 0
    # Finished runs used from what the tick before kept, without a request.
    used = getattr(getattr(gh, "kept", None), "kept_used", 0)
    used = used if isinstance(used, int) and not isinstance(used, bool) and used >= 0 else 0
    # Pages of comments, issues and comparisons used from what the tick
    # before kept, without a request.
    kept = getattr(gh, "kept", None)
    pages, issues, compares = (_count(getattr(kept, name, 0)) for name in ("pages_used", "issues_used", "compares_used"))
    # Items GitHub's REST lists hid that the GraphQL fallbacks found
    # (agentlib/runtime.py `lagged_found`), for the doctor's weekly count of
    # what GitHub costs us (agentlib/ghcost.py).
    try:
        lagged = len(getattr(gh, "lagged_found", None) or ())
    except Exception:  # noqa: BLE001 - a measurement never fails the plan
        lagged = 0
    return {**cost, "rate": rate, "endpoints": endpoints, **({"sites": sites} if sites else {}), "not_modified": free, "kept_runs": used, "kept_pages": pages, "kept_issues": issues,
            "kept_compares": compares, **({"lagged": lagged} if lagged else {})}


def _count(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def with_yield(cost: dict, why: str) -> dict:
    """`cost` with why this tick ran no full Plan (YIELDS), when it did not."""
    return {**cost, "yielded": why} if why in YIELDS else cost


def with_short(cost: dict, short: bool) -> dict:
    """`cost` with that this Plan missed a ledger only the session store holds (agentlib/ledgerread.py `away_line`), so
    what needs it is still waiting (agentlib/pace.py). Of a full Plan alone."""
    return {**cost, "short": True} if short and cost.get("outcome") == "ok" else cost


# What may have woken a tick, on its line (`woke`), so a later tick can tell a wake it yielded (a run ended, a
# review, the doorbell) from a heartbeat's (agentlib/pace.py `moved`; scripts/plan.py moved_since).
WOKE = ("work", "review", "bell")


def with_woke(cost: dict, woke: str) -> dict:
    """`cost` with what woke this tick, when it was one of WOKE."""
    return {**cost, "woke": woke} if woke in WOKE else cost


def _free_words(cost: dict) -> str:
    free = cost.get("not_modified") or 0
    used = cost.get("kept_runs") or 0
    pages = cost.get("kept_pages") or 0
    issues = cost.get("kept_issues") or 0
    compares = cost.get("kept_compares") or 0
    return ((f"; {free} answered 304 Not Modified, which the rate limit does not count" if free else "")
            + (f"; {used} finished runs taken from the last tick's, not asked" if used else "")
            + (f"; {pages} pages of comments taken from the last tick's, not asked" if pages else "")
            + (f"; {issues} issues taken from the last tick's, not asked" if issues else "")
            + (f"; {compares} comparisons taken from the last tick's, not asked" if compares else ""))


def with_watch(cost: dict, numbers: dict | None) -> dict:
    """`cost` with the tick's watch numbers (agentlib/watchdog.py), when the
    planner left them; unchanged otherwise."""
    return {**cost, "watch": numbers} if isinstance(numbers, dict) else cost


def with_basis(cost: dict, basis: dict | None) -> dict:
    """`cost` with the lead's basis reads since the broker began (`basis`:
    {calls, since}), the egress App's calls, counted on this line apart from
    Plan's own; unchanged without them."""
    try:
        calls = basis.get("calls") if isinstance(basis, dict) else None
        if isinstance(calls, int) and not isinstance(calls, bool) and 0 <= calls < 10 ** 9:
            return {**cost, "lead_basis_calls": calls}
    except Exception:  # noqa: BLE001 - a measurement never fails the plan
        pass
    return cost


RUNS_SOURCES = ("store", "github")
_WHY = re.compile(r"[a-z_]{1,20}")


# The ledgers Plan may read from the session store, by name, and the prefix of
# their fields on the cost line.
LEDGER_READS = {"runs": "Runs", "reviews": "Reviews", "accounts": "Accounts"}
_LEDGER_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")


def _ledger_read(info) -> dict | None:
    if not isinstance(info, dict) or info.get("source") not in RUNS_SOURCES:
        return None
    out = {"from": info["source"]}
    for key in ("lines", "tail", "tail_calls", "saved"):
        value = info.get(key, 0)
        out[key] = int(value) if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 9 else 0
    if info["source"] == "github" and isinstance(info.get("why"), str):
        out["why"] = info["why"][:200]
    # Which fallback fired (agentlib/ledgerread.py FALLBACKS), for the line.
    if info["source"] == "github" and isinstance(info.get("why_code"), str) and _WHY.fullmatch(info["why_code"]):
        out["why_code"] = info["why_code"]
    return out


def with_runs_kept(cost: dict, counts: dict | None) -> dict:
    """`cost` with the run checks' runs: how many the session store's kept
    runs answered (`store_runs`) and how many were asked of GitHub
    (`asked_runs`). Unchanged without any: a measurement."""
    try:
        store, asked = int((counts or {}).get("kept") or 0), int((counts or {}).get("asked") or 0)
        listed = int((counts or {}).get("listed") or 0)
        if store or asked or listed:
            # `young_runs`: of those asked, the runs younger than the settle window (agentlib/github.py KEPT_SETTLED_HOURS).
            # `listed_runs`: answered by the tick's own list of its newest runs, asked of neither.
            return {**cost, "store_runs": store, "asked_runs": asked, "young_runs": int((counts or {}).get("young") or 0), "listed_runs": listed}
    except (TypeError, ValueError):
        pass
    return cost


def _named(part: dict, key: str, words: str) -> str:
    """` <words>: a, b.` for the shadow's named reads (names only: a repository, a number or a commit's first seven, a
    kind, field names; never an answer), at most five, each one line; '' without any."""
    names = [" ".join(str(n).split())[:200] for n in (part.get(key) or []) if isinstance(n, str)][:5]
    return f" {words}: " + "; ".join(names) + "." if names else ""


def with_incremental(cost: dict, objects, how: str) -> dict:
    """`cost` with the incremental Plan's shadow (agentlib/incremental.py):
    in `shadow` or `on`, how many per-issue reads of issues whose
    `updated_at` did not move answered as the tick before (`same`) and
    differently (`differ`), by kind. Unchanged in `off`: a measurement."""
    try:
        if how in ("shadow", "on") and objects is not None:
            return {**cost, "incremental": objects.fields(how)}
    except Exception:  # noqa: BLE001 - a measurement
        pass
    return cost


# The unused share asking ahead keeps under (agentlib/readahead.py ASK_SHARE), as the line says it.
ASK_SHARE_WORDS = 0.12


def with_ahead(cost: dict, counts: dict | None) -> dict:
    """`cost` with what the round asked ahead of the last full Plan's
    questions (agentlib/readahead.py `AskAhead`): how many it asked, how many
    the code took, and the unused ones, which are calls a round without it
    would not have made. Unchanged without any."""
    try:
        if isinstance(counts, dict) and int(counts.get("asked") or 0) > 0:
            return {**cost, "ahead": {k: int(counts.get(k) or 0) for k in ("questions", "asked", "used", "unused", "new", "moves")} | {"stopped": str(counts.get("stopped") or "")[:160]}}
    except (TypeError, ValueError):
        pass
    return cost


def with_plane_direct(cost: dict, counts: dict | None) -> dict:
    """`cost` with the shadow of starting from the Plane item (planeitem
    `compare_copy`; docs/plane.md, "The shadow, now"): of the ready items
    with an open copy this tick, how many the item's task would have read
    the same as the copy, edited in Plane since, or with another issue.
    Unchanged without any: a measurement, for the shift doctor's
    `plane_direct` check."""
    try:
        found = {word: int((counts or {}).get(word) or 0) for word in PLANE_DIRECT_WORDS}
        if any(found.values()):
            return {**cost, "plane_direct": found}
    except (TypeError, ValueError):
        pass
    return cost


def with_forge_room(cost: dict, room) -> dict:
    """`cost` with how many places the lab said its room for models has, or "unsaid" (forgestarts.py `room`), for the
    shift doctor's `forge_room` check. Unchanged when no model works there."""
    return {**cost, "forge_room": room} if room == "unsaid" or type(room) is int and room >= 0 else cost


def with_ledgers(cost: dict, reads: dict | None) -> dict:
    """`cost` with where each ledger was read from (agentlib/ledgerread.py), by ledger: {from: store|github, lines, tail, tail_calls,
    saved: the calls a whole read from GitHub would have cost, less the
    tail's}, with `why` and `why_code` when it was GitHub's. Unchanged
    without them: a measurement."""
    try:
        every = {name: read for name, read in ((n, _ledger_read(r)) for n, r in (reads or {}).items() if isinstance(n, str) and _LEDGER_NAME.fullmatch(n)) if read}
        out = {name: read for name, read in every.items() if name in LEDGER_READS}
        rest = {name: read for name, read in every.items() if name not in LEDGER_READS}
        if not every:
            return cost
        # The other ledgers (slice 3), together: how many from the store, how many from
        # GitHub, the calls saved, and each fallback's ledger and code.
        more = {}
        if rest:
            more["other_ledgers"] = {"store": sum(1 for r in rest.values() if r["from"] == "store"), "github": sum(1 for r in rest.values() if r["from"] == "github"),
                                     "saved": sum(r.get("saved", 0) for r in rest.values()),
                                     "why": {n: r["why_code"] for n, r in sorted(rest.items()) if r.get("why_code") and r["why_code"] != "not_fetched"}}
        return {**cost, "ledger_reads": out, **({"runs_read": out["runs"]} if "runs" in out else {}), **more}
    except Exception:  # noqa: BLE001 - a measurement never fails the plan
        return cost


def with_runs(cost: dict, info: dict | None) -> dict:
    """`with_ledgers` for the Runs ledger alone (slice 1b's form)."""
    return with_ledgers(cost, {"runs": info})


def _allowance_words(rate: dict) -> str:
    parts = []
    for name, words in (("core", "REST"), ("graphql", "GraphQL")):
        row = (rate or {}).get(name)
        if row:
            reset = datetime.fromtimestamp(row["reset"], timezone.utc)
            parts.append(f"{words} {row['remaining']} of {row['limit']} (resets {reset:%H:%M} UTC)")
    return (" Allowance left: " + ", ".join(parts) + ".") if parts else ""


def summary_lines(cost: dict) -> list[str]:
    """What plan.py prints: the whole and the four parts, and what is left of
    the token's allowance, then every phase, slowest first."""
    groups = cost["groups"]
    parts = ", ".join(f"{GROUP_WORDS.get(g, 'outside the phases' if g == 'other' else g)} {groups[g]['seconds']:.1f} s ({groups[g]['calls']} calls)"
                      for g in (*GROUP_WORDS, "other") if g in groups)
    head = (f"Plan cost ({cost['outcome']}" + (f", stopped in {cost['stopped_in']}" if cost.get("stopped_in") else "")
            + (f", yielded: {cost['yielded']}" if cost.get("yielded") in YIELDS else "") + "): "
            f"{cost['seconds']:.1f} s, {cost['calls']} GitHub calls ({cost['rest']} REST, {cost['graphql']} GraphQL; "
            f"{cost['github_seconds']:.1f} s waiting for GitHub{_free_words(cost)}). {parts[:1].upper()}{parts[1:]}.{_allowance_words(cost.get('rate'))}")
    phases = sorted(cost["phases"].items(), key=lambda kv: -kv[1]["seconds"])
    lines = [head, "Plan phases: " + ", ".join(f"{name} {row['seconds']:.1f} s/{row['calls']}" for name, row in phases)]
    memory = cost.get("memory")
    if isinstance(memory, dict) and (memory.get("phases") or memory.get("end")):
        # In the order the phases first ended (an inner one before the one around it): where the process grew, and its high water then.
        def mib(row) -> str:
            return f"{row[0]}" + (f" (high {row[1]})" if row[1] > row[0] else "")
        parts = ([f"start {mib(memory['start'])}"] if memory.get("start") else []) + [f"{name} {mib(row)}" for name, row in memory.get("phases", {}).items()] \
            + ([f"end {mib(memory['end'])}"] if memory.get("end") else [])
        lines.append("Plan memory by phase (MiB resident at the phase's end): " + ", ".join(parts))
    hot = cost.get("hot")
    if isinstance(hot, dict) and hot.get("top"):
        lines.append(f"Plan's own compute, where it ran ({hot['samples']} samples, {hot['github']} of them waiting for GitHub and left out; "
                     f"the sampler's own cost {hot.get('overhead_pct', 0):.2f}%): " + ", ".join(f"{name} {pct:.1f}%" for name, pct in hot["top"]))
    if cost.get("endpoints"):
        lines.append("Plan calls by request: " + ", ".join(f"{name} {n}" for name, n in _top(cost["endpoints"])))
        lines.append("Plan calls by what they are for: " + ", ".join(f"{PURPOSE_WORDS[k]} {n}" for k, n in by_purpose(cost["endpoints"]).items()))
    if cost.get("sites"):
        # Which code asked (agentlib/github.py `call_site`), the most first: where to cut.
        lines.append("Plan calls by who asked: " + ", ".join(f"{name} {n}" for name, n in _top(cost["sites"], MOST_SITES)))
    ahead = cost.get("ahead")
    if isinstance(ahead, dict):
        share = 100 * ahead["unused"] / max(int(cost.get("calls") or 0), 1)
        lines.append(f"Asked ahead from the last full Plan's {ahead['questions']} reads: {ahead['asked']} asked, {ahead['used']} used, "
                     f"{ahead['unused']} unused ({share:.1f}% of the round's calls; at most {int(100 * ASK_SHARE_WORDS)}%)"
                     + (f"; {ahead['new']} question(s) of this round were not among them, and it went on from another place {ahead['moves']} time(s)" if "new" in ahead else "")
                     + (f"; paused for {ahead['stopped']}" if ahead.get("stopped") else "") + ".")
    if "lead_basis_calls" in cost:
        lines.append(f"The lead's basis reads since the broker began: {cost['lead_basis_calls']} GitHub calls (the egress App's, not Plan's).")
    incr = cost.get("incremental")
    if isinstance(incr, dict):
        each = ", ".join(f"{kind} {s} same/{d} differ" for kind, (s, d) in (incr.get("kinds") or {}).items())
        lists = incr.get("lists") or [0, 0, 0]
        late = ", ".join(f"{kind} {n}" for kind, n in (incr.get("late_kinds") or {}).items())
        lines.append(f"Incremental Plan ({incr['mode']}): {incr['same']} per-issue read(s) answered as the tick before, {incr['differ']} differently"
                     + (f" ({each})" if each else "")
                     + (f", {incr['late']} late, GitHub's answer having caught up or changed during the tick ({late})" if incr.get("late") else "")
                     + f"; {incr['objects']} issue(s) remembered; since-lists {lists[0]} same, {lists[1]} different, "
                     f"{lists[2]} not compared" + (f"; {incr['answered']} per-issue read(s) answered from the lab instead of GitHub" if incr.get("answered") else "")
                     + "." + _named(incr, "named", "Differing") + _named(incr, "named_counts", "Item counts of those GitHub only adds to")
                     + _named(incr, "lists_named", "Since-lists that differed"))
        rule = incr.get("comments_rule")
        if isinstance(rule, dict) and rule:
            refused = ", ".join(f"{why} {rule[why]}" for why in ("unread", "changed", "count", "command") if rule.get(why))
            lines.append(f"Comments by comment (control#5465): {rule.get('same', 0)} read(s) the rule would have answered from memory as GitHub did, "
                         f"{rule.get('differ', 0)} differently" + (f"; asked of GitHub: {refused}" if refused else "") + "."
                         + _named(incr, "comments_rule_named", "Differing"))
        prs = incr.get("prs")
        if isinstance(prs, dict):
            lines.append(f"Pull requests, by the bus ({'read' if prs.get('bus') == 'ok' else 'not read'}): {prs.get('same', 0)} read(s) memory would have "
                         f"answered as GitHub did ({prs.get('saved', 0)} call(s)), {prs.get('differ', 0)} differently, {prs.get('moved', 0)} moved on the bus, "
                         f"{prs.get('late', 0)} changed after the bus was read, {prs.get('unknown', 0)} not judged"
                         + (f"; {prs.get('answered', 0)} answered from memory instead of GitHub" if prs.get("answered") else "") + "."
                         + _named(prs, "named", "Differing") + _named(prs, "changes", "What changed (field names)"))
        checks = incr.get("checks")
        if isinstance(checks, dict):
            lines.append(f"Checks, by the bus ({'read' if checks.get('bus') == 'ok' else 'not read'}): {checks.get('same', 0)} settled read(s) memory would "
                         f"have answered as GitHub did ({checks.get('saved', 0)} call(s)), {checks.get('differ', 0)} differently, "
                         + (f"{checks['started']} with a run started since (no event comes until it ends), " if checks.get("started") else "")
                         + f"{checks.get('moved', 0)} "
                         f"moved on the bus, {checks.get('pending', 0)} not settled, {checks.get('unknown', 0)} not judged"
                         + (f"; {checks.get('answered', 0)} answered from memory instead of GitHub" if checks.get("answered") else "") + "."
                         + _named(checks, "named", "Differing") + _named(checks, "started_named", "Started")
                         + _named(checks, "changes", "What changed (field names)"))
    if "store_runs" in cost:
        lines.append(f"Run checks: {cost['store_runs']} run(s) from the session store's kept runs, {cost.get('listed_runs', 0)} from this tick's "
                     f"own run list, {cost.get('asked_runs', 0)} asked of GitHub ({cost.get('young_runs', 0)} of them younger than the settle window).")
    other = cost.get("other_ledgers")
    if isinstance(other, dict):
        lines.append(f"Other ledgers: {other['store']} from the session store, {other['github']} from GitHub; {other['saved']} GitHub call(s) saved"
                     + (" (" + ", ".join(f"{n} {c}" for n, c in other["why"].items()) + ")" if other.get("why") else "") + ".")
    for name, words in LEDGER_READS.items():
        read = (cost.get("ledger_reads") or {}).get(name)
        if isinstance(read, dict) and read.get("from") == "store":
            lines.append(f"{words} ledger: from the session store, {read['lines']} line(s), and {read['tail']} newer from GitHub in {read['tail_calls']} "
                         f"call(s); {read['saved']} GitHub call(s) saved.")
        elif isinstance(read, dict) and read.get("from") == "github":
            lines.append(f"{words} ledger: from GitHub, {read['lines']} comment(s)" + (f" ({read['why']})" if read.get("why") else "")
                         + (f" [{read['why_code']}]" if read.get("why_code") else "") + ".")
    return lines


# The most callers the cost line names.
MOST_SITES = 30


def _top(endpoints: dict, most: int | None = None) -> list:
    return sorted(endpoints.items(), key=lambda kv: (-kv[1], kv[0]))[:most]


def _number(value, kind=float, most=10 ** 13):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= most:
        raise ValueError("not a number in range")
    return round(float(value), 1) if kind is float else int(value)


def ledger_line(cost: dict) -> str:
    """One line for the `Plan cost` ledger, from the file plan.py left:

    `<!-- agent-plan-cost run=<tick> at=<time> outcome=ok|failed|crashed|no_allowance
    seconds=<s> calls=<n> rest=<n> graphql=<n> github_s=<s> read=<s>/<n>
    groom=<s>/<n> display=<s>/<n> decide=<s>/<n> other=<s>/<n>
    stopped_in=<phase>|- phases=<name>:<s>/<n>,... remaining=<n>|- limit=<n>|-
    reset=<time>|- [graphql_remaining=<n> graphql_limit=<n> graphql_reset=<time>]
    [endpoints=<request>:<n>,... purposes=<purpose>:<n>,...] [not_modified=<n>] [kept_runs=<n>] [kept_pages=<n>] [kept_issues=<n>] [kept_compares=<n>] [lagged=<n>] [yielded=<why>] [short=1]
    [<ledger>_from=store|github <ledger>_lines=<n> <ledger>_tail=<n> <ledger>_tail_calls=<n> <ledger>_saved=<n> [<ledger>_why=<fallback>]]
    for each of runs, reviews and accounts -->`

    `remaining`, `limit` and `reset` are the core (REST) allowance left when
    Plan ended, `-` when no answer said it; the `graphql_` three are there
    when Plan used GraphQL. `endpoints` names the MOST_ENDPOINTS kinds of
    request with the most calls (agentlib/github.py `endpoint`), and
    `purposes` every call by what it is for (`by_purpose`: tickets, prs,
    code, actions, other);
    `not_modified` the calls GitHub answered 304 from an ETag Plan kept
    (agentlib/kept.py), which the rate limit does not count; `kept_runs` the
    finished runs taken from the last tick's kept answers without a request;
    `kept_pages`, `kept_issues` and `kept_compares` the pages of issues'
    comments, the issues and the comparisons of two commits taken from them
    without a request;
    `lagged` the items GitHub's REST lists hid that the GraphQL fallbacks
    found (agentlib/runtime.py `lagged_found`);
    `yielded` why the tick ran no full Plan (agentlib/pace.py): behind_pace,
    too_soon or no_allowance;
    `short` that a full Plan missed a ledger only the session store holds.

    Every value is checked for its shape first (ValueError otherwise), so
    the line says only numbers and the planner's own phase names."""
    if not isinstance(cost, dict) or cost.get("outcome") not in _OUTCOMES:
        raise ValueError("no outcome")
    at = markers.parse_time(cost["at"]) if cost.get("at") else None
    groups = cost.get("groups") or {}
    fields = [f"run={_number(cost.get('run', 0), int)}", f"at={markers.epoch_of(at)}", f"outcome={cost['outcome']}",
              f"seconds={_number(cost.get('seconds')):.1f}", f"calls={_number(cost.get('calls'), int)}", f"rest={_number(cost.get('rest'), int)}",
              f"graphql={_number(cost.get('graphql'), int)}", f"github_s={_number(cost.get('github_seconds')):.1f}"]
    for group in (*GROUP_WORDS, "other"):
        row = groups.get(group) or {}
        fields.append(f"{group}={_number(row.get('seconds')):.1f}/{_number(row.get('calls'), int)}")
    stopped = cost.get("stopped_in") or ""
    if stopped and not _PHASE.fullmatch(stopped):
        raise ValueError("stopped_in is not a phase name")
    fields.append(f"stopped_in={stopped or '-'}")
    phases = []
    for name, row in sorted((cost.get("phases") or {}).items()):
        if not isinstance(name, str) or not _PHASE.fullmatch(name) or not isinstance(row, dict):
            raise ValueError("a phase is out of shape")
        phases.append(f"{name}:{_number(row.get('seconds')):.1f}/{_number(row.get('calls'), int)}")
    fields.append("phases=" + (",".join(phases) or "-"))
    # Where Plan's own compute went, by the innermost frame of our code (agentlib/sampler.py).
    hot = cost.get("hot")
    if isinstance(hot, dict) and hot.get("top"):
        fields += [f"hot={hot_words(hot)}", f"hot_samples={_number(hot.get('samples', 0), int)}",
                   f"hot_github={_number(hot.get('github', 0), int)}", f"hot_overhead={_number(hot.get('overhead_pct', 0)):.1f}"]
    # The watchdog's numbers (agentlib/watchdog.py): what this tick saw and did.
    fields += watchdog.fields(cost.get("watch"))
    # Where each ledger was read from, and the GitHub calls that saved.
    for name in LEDGER_READS:
        read = (cost.get("ledger_reads") or {}).get(name)
        if isinstance(read, dict) and read.get("from") in RUNS_SOURCES:
            fields += [f"{name}_from={read['from']}", f"{name}_lines={_number(read.get('lines', 0), int)}", f"{name}_tail={_number(read.get('tail', 0), int)}",
                       f"{name}_tail_calls={_number(read.get('tail_calls', 0), int)}", f"{name}_saved={_number(read.get('saved', 0), int)}"]
            if read["from"] == "github" and _WHY.fullmatch(str(read.get("why_code") or "")):
                fields.append(f"{name}_why={read['why_code']}")
    incr = cost.get("incremental")
    if isinstance(incr, dict) and incr.get("mode") in ("shadow", "on"):
        fields += [f"incr={incr['mode']}", f"incr_same={_number(incr.get('same', 0), int)}", f"incr_differ={_number(incr.get('differ', 0), int)}",
                   f"incr_late={_number(incr.get('late', 0), int)}",
                   f"incr_saved={_number(int(incr.get('same', 0)) + int(incr.get('differ', 0)) + int(incr.get('late', 0)), int)}",
                   f"incr_objects={_number(incr.get('objects', 0), int)}"]
        kinds = [f"{kind}:{_number(s, int)}/{_number(d, int)}" for kind, (s, d) in (incr.get("kinds") or {}).items() if re.fullmatch(r"[a-z_]{1,20}", kind)]
        if kinds:
            fields.append("incr_kinds=" + ",".join(kinds))
        if incr.get("mode") == "on":
            fields.append(f"incr_answered={_number(incr.get('answered', 0), int)}")
        lists = incr.get("lists")
        if isinstance(lists, list) and len(lists) == 3:
            fields.append("incr_lists=" + "/".join(str(_number(n, int)) for n in lists))
        # The comment-level rule's shadow (incremental.py `comment_rule`, control#5465): comments reads it would have answered
        # from memory as GitHub did, differently, and asked of GitHub.
        rule = incr.get("comments_rule")
        if isinstance(rule, dict) and rule:
            asked = sum(_number(rule.get(why, 0), int) for why in ("unread", "changed", "count", "command"))
            fields.append(f"incr_comments={_number(rule.get('same', 0), int)}/{_number(rule.get('differ', 0), int)}/{asked}")
        # The pull request reads, judged by the bus (agentlib/prshadow.py).
        prs = incr.get("prs")
        if isinstance(prs, dict):
            fields += [f"prs_{name}={_number(prs.get(name, 0), int)}" for name in ("same", "differ", "moved", "late", "unknown", "saved")]
            if prs.get("mode") == "on":
                fields.append(f"prs_answered={_number(prs.get('answered', 0), int)}")
            fields.append(f"prs_bus={'ok' if prs.get('bus') == 'ok' else 'none'}")
            kinds = [f"{kind}:{_number(s, int)}/{_number(d, int)}" for kind, (s, d) in (prs.get("kinds") or {}).items() if re.fullmatch(r"[a-z_]{1,20}", kind)]
            if kinds:
                fields.append("prs_kinds=" + ",".join(kinds))
        # The check reads, judged by the bus (agentlib/checkshadow.py).
        checks = incr.get("checks")
        if isinstance(checks, dict):
            fields += [f"checks_{name}={_number(checks.get(name, 0), int)}" for name in ("same", "differ", "moved", "pending", "unknown", "saved")]
            # A run started on a settled commit (control#6952): on the line when there was one, so a line from before reads as it did.
            if checks.get("started"):
                fields.append(f"checks_started={_number(checks.get('started', 0), int)}")
            if checks.get("mode") == "on":
                fields.append(f"checks_answered={_number(checks.get('answered', 0), int)}")
            fields.append(f"checks_bus={'ok' if checks.get('bus') == 'ok' else 'none'}")
            kinds = [f"{kind}:{_number(s, int)}/{_number(d, int)}" for kind, (s, d) in (checks.get("kinds") or {}).items() if re.fullmatch(r"[a-z_]{1,20}", kind)]
            if kinds:
                fields.append("checks_kinds=" + ",".join(kinds))
    direct = cost.get("plane_direct")
    if isinstance(direct, dict):
        fields += [f"pd_{word}={_number(direct.get(word, 0), int)}" for word in PLANE_DIRECT_WORDS]
    if "forge_room" in cost:
        fields.append(f"forge_room={'unsaid' if cost['forge_room'] == 'unsaid' else _number(cost['forge_room'], int)}")
    ahead = cost.get("ahead")
    if isinstance(ahead, dict):
        fields += [f"ahead_{word}={_number(ahead.get(word, 0), int)}" for word in ("asked", "used", "unused")]
    if "store_runs" in cost:
        fields += [f"store_runs={_number(cost['store_runs'], int)}", f"asked_runs={_number(cost.get('asked_runs', 0), int)}",
                   f"young_runs={_number(cost.get('young_runs', 0), int)}", f"listed_runs={_number(cost.get('listed_runs', 0), int)}"]
    other = cost.get("other_ledgers")
    if isinstance(other, dict):
        fields += [f"ledgers_store={_number(other.get('store', 0), int)}", f"ledgers_github={_number(other.get('github', 0), int)}",
                   f"ledgers_saved={_number(other.get('saved', 0), int)}"]
        why = [f"{n}:{c}" for n, c in (other.get("why") or {}).items() if _LEDGER_NAME.fullmatch(n) and _WHY.fullmatch(str(c))]
        if why:
            fields.append("ledgers_why=" + ",".join(why))
    rate = cost.get("rate") or {}
    for name, prefix in RESOURCES.items():
        row = rate.get(name)
        if not row and prefix:
            continue
        if not row:
            fields += [f"{prefix}remaining=-", f"{prefix}limit=-", f"{prefix}reset=-"]
            continue
        reset = datetime.fromtimestamp(_number(row.get("reset"), int), timezone.utc)
        fields += [f"{prefix}remaining={_number(row.get('remaining'), int)}", f"{prefix}limit={_number(row.get('limit'), int)}",
                   f"{prefix}reset={markers.epoch_of(reset)}"]
    endpoints = []
    for name, count in _top(cost.get("endpoints") or {}, MOST_ENDPOINTS):
        if not isinstance(name, str) or not _ENDPOINT.fullmatch(name):
            raise ValueError("a request's name is out of shape")
        endpoints.append(f"{name}:{_number(count, int)}")
    if endpoints:
        fields.append("endpoints=" + ",".join(endpoints))
        # From every kind of request, not only the MOST_ENDPOINTS named above.
        fields.append("purposes=" + ",".join(f"{k}:{n}" for k, n in by_purpose(cost.get("endpoints")).items()))
    if "lead_basis_calls" in cost:
        fields.append(f"lead_basis={_number(cost['lead_basis_calls'], int)}")
    if cost.get("not_modified"):
        fields.append(f"not_modified={_number(cost['not_modified'], int)}")
    if cost.get("kept_runs"):
        fields.append(f"kept_runs={_number(cost['kept_runs'], int)}")
    for name in ("kept_pages", "kept_issues", "kept_compares"):
        if cost.get(name):
            fields.append(f"{name}={_number(cost[name], int)}")
    if cost.get("lagged"):
        fields.append(f"lagged={_number(cost['lagged'], int)}")
    if cost.get("yielded"):
        if cost["yielded"] not in YIELDS:
            raise ValueError("yielded is not a known reason")
        fields.append(f"yielded={cost['yielded']}")
    if cost.get("short"):
        fields.append("short=1")
    if cost.get("woke"):
        if cost["woke"] not in WOKE:
            raise ValueError("woke is not a known wake")
        fields.append(f"woke={cost['woke']}")
    return f"<!-- agent-plan-cost {' '.join(fields)} -->"


_LINE = re.compile(r"\A<!-- agent-plan-cost((?: [a-z_]+=[A-Za-z0-9._:/,-]+)+) -->")
_PAIR = re.compile(r"([0-9.]+)/([0-9]+)")


def entries(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed `Plan cost` line written by `author`, oldest first:
    {run, at, outcome, seconds, calls, rest, graphql, github_s, stopped_in,
    <group>: (seconds, calls) for each group, phases: {name: (seconds, calls)},
    rate: {core|graphql: {remaining, limit, reset (datetime)}} for the
    allowances the line says (none on a line from before it said them),
    endpoints: {request: calls} (none on a line without them)}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        match = _LINE.match(comment.get("body") or "")
        if not match:
            continue
        fields = dict(pair.split("=", 1) for pair in match.group(1).split())
        try:
            entry = {"run": int(fields["run"]), "at": markers.parse_epoch(fields["at"]), "outcome": fields["outcome"],
                     "seconds": float(fields["seconds"]), "calls": int(fields["calls"]), "rest": int(fields["rest"]),
                     "graphql": int(fields["graphql"]), "github_s": float(fields["github_s"]),
                     "stopped_in": "" if fields.get("stopped_in", "-") == "-" else fields["stopped_in"], "phases": {}}
            for group in (*GROUP_WORDS, "other"):
                pair = _PAIR.fullmatch(fields[group])
                entry[group] = (float(pair.group(1)), int(pair.group(2)))
            for part in ("" if fields.get("phases", "-") == "-" else fields["phases"]).split(","):
                if part:
                    name, pair_text = part.split(":", 1)
                    pair = _PAIR.fullmatch(pair_text)
                    entry["phases"][name] = (float(pair.group(1)), int(pair.group(2)))
            entry["rate"] = {}
            for name, prefix in RESOURCES.items():
                if fields.get(f"{prefix}remaining", "-") != "-":
                    entry["rate"][name] = {"remaining": int(fields[f"{prefix}remaining"]), "limit": int(fields[f"{prefix}limit"]),
                                           "reset": markers.parse_epoch(fields[f"{prefix}reset"])}
            entry["not_modified"] = int(fields.get("not_modified") or 0)
            entry["kept_runs"] = int(fields.get("kept_runs") or 0)
            entry["kept_pages"] = int(fields.get("kept_pages") or 0)
            entry["kept_issues"] = int(fields.get("kept_issues") or 0)
            entry["kept_compares"] = int(fields.get("kept_compares") or 0)
            entry["lagged"] = int(fields.get("lagged") or 0)
            entry["yielded"] = fields.get("yielded") if fields.get("yielded") in YIELDS else ""
            entry["short"] = fields.get("short") == "1"
            entry["woke"] = fields.get("woke") if fields.get("woke") in WOKE else ""
            entry["endpoints"] = {}
            for part in (fields.get("endpoints") or "").split(","):
                if part:
                    name, count = part.rsplit(":", 1)
                    entry["endpoints"][name] = int(count)
            entry["purposes"] = {}
            for part in (fields.get("purposes") or "").split(","):
                if part:
                    name, count = part.split(":", 1)
                    if name in PURPOSE_WORDS:
                        entry["purposes"][name] = int(count)
            if "lead_basis" in fields:
                entry["lead_basis"] = int(fields["lead_basis"])
            # The shadow of starting from the Plane item: None on a line without it.
            # What the round asked ahead (agentlib/readahead.py): None on a line without it.
            entry["ahead"] = ({word: int(fields[f"ahead_{word}"]) for word in ("asked", "used", "unused")}
                              if all(re.fullmatch(r"[0-9]+", fields.get(f"ahead_{word}") or "") for word in ("asked", "used", "unused")) else None)
            entry["plane_direct"] = ({word: int(fields.get(f"pd_{word}") or 0) for word in PLANE_DIRECT_WORDS}
                                     if all(re.fullmatch(r"[0-9]+", fields.get(f"pd_{word}") or "") for word in PLANE_DIRECT_WORDS) else None)
            # The incremental Plan (agentlib/incremental.py): None on a line in `off` or from before.
            entry["incremental"] = None
            if fields.get("incr") in ("shadow", "on"):
                lists = [int(n) for n in fields["incr_lists"].split("/")] if re.fullmatch(r"[0-9]+/[0-9]+/[0-9]+", fields.get("incr_lists") or "") else [0, 0, 0]
                kinds = {}
                for part in (fields.get("incr_kinds") or "").split(","):
                    pair = re.fullmatch(r"([a-z_]{1,20}):([0-9]+)/([0-9]+)", part)
                    if pair:
                        kinds[pair.group(1)] = (int(pair.group(2)), int(pair.group(3)))
                entry["incremental"] = {"mode": fields["incr"], "same": int(fields.get("incr_same") or 0), "differ": int(fields.get("incr_differ") or 0),
                                        # GitHub's answer caught up, not a difference (incremental.py `late`); 0 on a line from before.
                                        "late": int(fields["incr_late"]) if re.fullmatch(r"[0-9]+", fields.get("incr_late") or "") else 0,
                                        "answered": int(fields.get("incr_answered") or 0), "lists": lists, "kinds": kinds}
                # The pull request reads, judged by the bus (agentlib/prshadow.py): when the line says them.
                if re.fullmatch(r"[0-9]+", fields.get("prs_same") or ""):
                    prs_kinds = {}
                    for part in (fields.get("prs_kinds") or "").split(","):
                        pair = re.fullmatch(r"([a-z_]{1,20}):([0-9]+)/([0-9]+)", part)
                        if pair:
                            prs_kinds[pair.group(1)] = (int(pair.group(2)), int(pair.group(3)))
                    entry["incremental"]["prs"] = {**{name: int(fields.get(f"prs_{name}") or 0) if re.fullmatch(r"[0-9]+", fields.get(f"prs_{name}") or "0") else 0
                                                      for name in ("same", "differ", "moved", "late", "unknown", "saved", "answered")},
                                                   "bus": "ok" if fields.get("prs_bus") == "ok" else "none", "kinds": prs_kinds,
                                                   # prs_answered is on the line in `on` alone.
                                                   "mode": "on" if "prs_answered" in fields else "shadow"}
                # The check reads, judged by the bus (agentlib/checkshadow.py): when the line says them.
                if re.fullmatch(r"[0-9]+", fields.get("checks_same") or ""):
                    checks_kinds = {}
                    for part in (fields.get("checks_kinds") or "").split(","):
                        pair = re.fullmatch(r"([a-z_]{1,20}):([0-9]+)/([0-9]+)", part)
                        if pair:
                            checks_kinds[pair.group(1)] = (int(pair.group(2)), int(pair.group(3)))
                    entry["incremental"]["checks"] = {
                        **{name: int(fields.get(f"checks_{name}") or 0) if re.fullmatch(r"[0-9]+", fields.get(f"checks_{name}") or "0") else 0
                           for name in ("same", "differ", "moved", "pending", "unknown", "saved", "answered")},
                        **({"started": int(fields["checks_started"])} if re.fullmatch(r"[0-9]+", fields.get("checks_started") or "") else {}),
                        "bus": "ok" if fields.get("checks_bus") == "ok" else "none", "kinds": checks_kinds,
                        # checks_answered is on the line in `on` alone.
                        "mode": "on" if "checks_answered" in fields else "shadow"}
            # The places of the lab's room for models, or "unsaid"; None when no model works there.
            room = fields.get("forge_room", "")
            entry["forge_room"] = room if room == "unsaid" else int(room) if room.isdigit() else None
            # The run checks' runs from the store and from GitHub (ticket 732 follow-up); 0 on a line from before.
            entry["store_runs"], entry["asked_runs"] = int(fields.get("store_runs") or 0), int(fields.get("asked_runs") or 0)
            entry["young_runs"], entry["listed_runs"] = int(fields.get("young_runs") or 0), int(fields.get("listed_runs") or 0)
            # The other ledgers together (slice 3); None on a line from before it said so.
            entry["other_ledgers"] = ({"store": int(fields["ledgers_store"]), "github": int(fields.get("ledgers_github") or 0),
                                       "saved": int(fields.get("ledgers_saved") or 0),
                                       "why": dict(part.split(":", 1) for part in (fields.get("ledgers_why") or "").split(",") if ":" in part)}
                                      if fields.get("ledgers_store", "").isdigit() else None)
            # Where each ledger was read from; None on a line from before it said so.
            for name in LEDGER_READS:
                entry[name] = ({"from": fields[f"{name}_from"], "lines": int(fields.get(f"{name}_lines") or 0), "tail": int(fields.get(f"{name}_tail") or 0),
                                "tail_calls": int(fields.get(f"{name}_tail_calls") or 0), "saved": int(fields.get(f"{name}_saved") or 0),
                                "why_code": fields.get(f"{name}_why", "") if _WHY.fullmatch(fields.get(f"{name}_why", "")) else ""}
                               if fields.get(f"{name}_from") in RUNS_SOURCES else None)
            # What the tick saw and did, for the watchdog (agentlib/watchdog.py); None on a line without it.
            entry["watch"] = watchdog.parse(fields)
        except (KeyError, ValueError, AttributeError):
            continue
        out.append(entry)
    return out
