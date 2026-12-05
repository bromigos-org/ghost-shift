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
           "with_allowance", "RESOURCES", "MOST_ENDPOINTS"]

PLAN_COST_TITLE = "Plan cost"
PLAN_COST_BODY = ("What the tick's Plan step cost, one comment per tick, written by the tick: its seconds and its GitHub calls (REST and "
                  "GraphQL), by phase (docs/how-it-works.md, \"What Plan cost\"). For measuring the tick; nothing decides from it.")

# The four parts the phases add up to, each named by the planner's own
# methods. Every phase not named here is the planner deciding.
GROUPS = {
    # Reading the organisation before any decision: the control repository's
    # runs, the repositories in scope, the ledgers here, and every
    # repository's open issues and pull requests.
    "read": ("pace", "load_runs", "load_repos", "load_ledgers", "open_items"),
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
_ENDPOINT = re.compile(r"[A-Za-z0-9._/-]{1,60}")
_OUTCOMES = ("ok", "failed", "crashed", "no_allowance", "yielded")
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


NULL = _NullClock()


def _counts(gh) -> tuple[int, int, float]:
    def number(name, kind):
        value = getattr(gh, name, 0)
        return value if isinstance(value, kind) and not isinstance(value, bool) else 0
    return number("calls", int), number("graphql_calls", int), float(number("wait_seconds", (int, float)))


class Clock:
    """Seconds and GitHub calls per phase. `with clock.phase("name"):` around
    a phase; nested phases count apart from the phase around them."""

    def __init__(self, gh=None, now=time.monotonic):
        self.gh, self._now = gh, now
        self.started = now()
        self.start_counts = _counts(gh)
        # name -> [seconds, calls, graphql calls, seconds waiting for GitHub]
        self.phases: dict[str, list] = {}
        self._stack: list[list] = []
        self._raised: tuple = (None, "")
        # The error that failed the plan, when plan.py caught it.
        self.failure = None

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

    def _enter(self, name: str) -> None:
        if self._stack:
            self._flush()
        self._stack.append([name, self._now(), _counts(self.gh)])

    def _exit(self, name: str, error) -> None:
        self._flush()
        self._stack.pop()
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
    return {**cost, "rate": rate, "endpoints": endpoints, "not_modified": free, "kept_runs": used, "kept_pages": pages, "kept_issues": issues,
            "kept_compares": compares, **({"lagged": lagged} if lagged else {})}


def _count(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def with_yield(cost: dict, why: str) -> dict:
    """`cost` with why this tick ran no full Plan (YIELDS), when it did not."""
    return {**cost, "yielded": why} if why in YIELDS else cost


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
# their fields on the cost line (the related change).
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


def with_ledgers(cost: dict, reads: dict | None) -> dict:
    """`cost` with where each ledger was read from (agentlib/ledgerread.py;
    the related change), by ledger: {from: store|github, lines, tail, tail_calls,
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
    if cost.get("endpoints"):
        lines.append("Plan calls by request: " + ", ".join(f"{name} {n}" for name, n in _top(cost["endpoints"])))
    if "lead_basis_calls" in cost:
        lines.append(f"The lead's basis reads since the broker began: {cost['lead_basis_calls']} GitHub calls (the egress App's, not Plan's).")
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
    [endpoints=<request>:<n>,...] [not_modified=<n>] [kept_runs=<n>] [kept_pages=<n>] [kept_issues=<n>] [kept_compares=<n>] [lagged=<n>] [yielded=<why>]
    [<ledger>_from=store|github <ledger>_lines=<n> <ledger>_tail=<n> <ledger>_tail_calls=<n> <ledger>_saved=<n> [<ledger>_why=<fallback>]]
    for each of runs, reviews and accounts -->`

    `remaining`, `limit` and `reset` are the core (REST) allowance left when
    Plan ended, `-` when no answer said it; the `graphql_` three are there
    when Plan used GraphQL. `endpoints` names the MOST_ENDPOINTS kinds of
    request with the most calls (agentlib/github.py `endpoint`);
    `not_modified` the calls GitHub answered 304 from an ETag Plan kept
    (agentlib/kept.py), which the rate limit does not count; `kept_runs` the
    finished runs taken from the last tick's kept answers without a request;
    `kept_pages`, `kept_issues` and `kept_compares` the pages of issues'
    comments, the issues and the comparisons of two commits taken from them
    without a request;
    `lagged` the items GitHub's REST lists hid that the GraphQL fallbacks
    found (agentlib/runtime.py `lagged_found`);
    `yielded` why the tick ran no full Plan (agentlib/pace.py): behind_pace,
    too_soon or no_allowance.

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
    # The watchdog's numbers (agentlib/watchdog.py): what this tick saw and did.
    fields += watchdog.fields(cost.get("watch"))
    # Where each ledger was read from, and the GitHub calls that saved (the related change).
    for name in LEDGER_READS:
        read = (cost.get("ledger_reads") or {}).get(name)
        if isinstance(read, dict) and read.get("from") in RUNS_SOURCES:
            fields += [f"{name}_from={read['from']}", f"{name}_lines={_number(read.get('lines', 0), int)}", f"{name}_tail={_number(read.get('tail', 0), int)}",
                       f"{name}_tail_calls={_number(read.get('tail_calls', 0), int)}", f"{name}_saved={_number(read.get('saved', 0), int)}"]
            if read["from"] == "github" and _WHY.fullmatch(str(read.get("why_code") or "")):
                fields.append(f"{name}_why={read['why_code']}")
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
            entry["endpoints"] = {}
            for part in (fields.get("endpoints") or "").split(","):
                if part:
                    name, count = part.rsplit(":", 1)
                    entry["endpoints"][name] = int(count)
            if "lead_basis" in fields:
                entry["lead_basis"] = int(fields["lead_basis"])
            # The run checks' runs from the store and from GitHub (the related change follow-up); 0 on a line from before.
            entry["store_runs"], entry["asked_runs"] = int(fields.get("store_runs") or 0), int(fields.get("asked_runs") or 0)
            entry["young_runs"], entry["listed_runs"] = int(fields.get("young_runs") or 0), int(fields.get("listed_runs") or 0)
            # The other ledgers together (slice 3); None on a line from before it said so.
            entry["other_ledgers"] = ({"store": int(fields["ledgers_store"]), "github": int(fields.get("ledgers_github") or 0),
                                       "saved": int(fields.get("ledgers_saved") or 0),
                                       "why": dict(part.split(":", 1) for part in (fields.get("ledgers_why") or "").split(",") if ":" in part)}
                                      if fields.get("ledgers_store", "").isdigit() else None)
            # Where each ledger was read from (the related change); None on a line from before it said so.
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
