"""Where the lab's model may write: a route table learned from the Runs ledger
(decided 2026-12-09, the pipeline audit, control#2149).

From 2 to 9 Dec 2026 the lab's model took 95 starts and gave 1 merge, while
GPT gave 34 merges for 580 starts and Claude 17 for 255. The lab is the route
work falls to when the plans are spent and the first writer of two lanes
(quick, research), so a spent plan quietly turned into starts that do not
merge. This keeps the lab to the work it succeeds at:

  - a ticket's **route** is its kind and its size, `<kind>.<size>`:
    the kind is `docs`, `config` or `tests` when every path it names is one
    of those (its `agent-may-edit:` lines first, else the paths in its text),
    else when its title says so; otherwise its lane's name (business.yml
    `writers.lanes`), or `code`. The size is the first word of its own "Size
    and risk": `s`, `m`, `l`, or `u` when it states none;
  - every start line carries its route (`route=docs.s`), so the ledger
    measures each route per family: starts, and the tickets that merged
    with that family's start the last before the merge;
  - the table is learned from the 30 days before today's midnight (UTC), so
    it changes once a day, and costs no read: the planner reads the Runs
    ledger every tick already;
  - the lab may write a route when it has merged there at least as well as
    LAB_SPM_LINE starts per merge, or twice the frontier families' starts per
    merge on that route, whichever is looser, measured over at least
    MIN_STARTS lab starts; with fewer, only the default routes (DEFAULT:
    small docs, config and tests) and, while every paid plan is out and up to
    MIN_STARTS times, the routes the business has on trial (business.yml
    `work_local.when_plans_out.trial_routes`; none by default);
  - everything else goes to Claude or GPT first, and is never handed to the
    lab when their plans are out: it waits for them.

The scheduled jobs' model trials (agentlib/comparison.py) feed the same
table: `learn` given the Runs ledger's trial lines adds `jobs`, per job and
family the trials, the judges' mean, seconds and tokens, and `words` says
which jobs the lab does as well as a paid model. That part decides no
route: a person reads it, on the page "Model comparison" too.

A person's `model:lab` label, a `writer: lab` job's own article and a fix
round of an attempt the lab began still choose the lab: those are choices by
name, and their starts are what can earn a route back.

The values (the default routes, the lines, the days, each kind's paths and
words) are routing.yml's `lab_routes` (agentlib/routingrules.py). Each
decision names the rule that fired (`decide`): `lab_default`, `lab_trial`,
`lab_unproven`, `lab_merges` or `lab_shut`, and its words end with it
("rule lab_merges, routing v1"). Standard library only.
"""

from __future__ import annotations

import fnmatch
import re
from datetime import datetime, timedelta, timezone

from . import comparison, quicktrial, routingrules

__all__ = ["route_of", "kind_of", "size_of", "learn", "allowed", "decide", "words", "DEFAULT", "MIN_STARTS", "LAB_SPM_LINE", "DAYS", "valid"]

_RULES = routingrules.RULES["lab_routes"]
# The routes the lab may write before its own record says otherwise.
DEFAULT = _RULES["default"]
# A route's lab record counts from this many lab starts on it.
MIN_STARTS = _RULES["min_starts"]
# The lab keeps (or earns) a route at this many starts per merge or fewer
# (the work-flowing line the shift doctor holds the fleet to, control#2144),
# or within twice the frontier families' starts per merge on that route.
LAB_SPM_LINE = _RULES["starts_per_merge"]
# How far back the table reads.
DAYS = _RULES["days"]
FRONTIER = ("claude", "gpt")

_ROUTE = re.compile(r"[a-z][a-z0-9_]{0,14}\.[smlu]")
_KIND_PATHS = {kind: _RULES["kinds"][kind]["paths"] for kind in routingrules.KINDS}
_KIND_WORDS = {kind: _RULES["kinds"][kind]["words"] for kind in routingrules.KINDS}
_SIZE_WORD = re.compile(r"(?i)\A(?:(?P<s>small|s)|(?P<m>medium|m)|(?P<l>large|l|xl|big))[ \t]*(?:[:,.;(]|\Z|[-–—][ \t])")


def valid(route: str) -> bool:
    """Is this a route as a start line writes it?"""
    return bool(_ROUTE.fullmatch(str(route or "")))


def _kind_of_path(path: str) -> str:
    lowered = path.lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    for kind in routingrules.KINDS:
        if any(fnmatch.fnmatch(lowered, pattern) for pattern in _KIND_PATHS[kind]):
            return kind
    return ""


def kind_of(item: dict, lanes=()) -> str:
    """The ticket's kind: docs, config or tests by the paths it names (all of
    them one kind), else by its title; else its lane's name; else `code`."""
    from . import groom
    paths = quicktrial.may_edit(item) or groom.paths_named(str(item.get("body") or ""))
    kinds = {_kind_of_path(path) for path in paths}
    if len(kinds) == 1 and "" not in kinds:
        return kinds.pop()
    if not paths:
        title = str(item.get("title") or "").lower()
        for kind in routingrules.KINDS:
            if any(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", title) for word in _KIND_WORDS[kind]):
                return kind
    lane = quicktrial.lane_of(lanes, item)
    if lane is not None and re.fullmatch(r"[a-z][a-z0-9_]{0,14}", lane.name or ""):
        return lane.name
    return "code"


def size_of(item: dict) -> str:
    """The first word of the ticket's own "Size and risk": s, m, l, or u."""
    body = str(item.get("body") or "").replace("\r\n", "\n")
    found = quicktrial._SIZE_HEADING.search(body) or quicktrial._SIZE_INLINE.search(body)
    match = _SIZE_WORD.match(found.group(1).strip()) if found else None
    if not match:
        return "u"
    return next(size for size in ("s", "m", "l") if match.group(size))


def route_of(item: dict, lanes=()) -> str:
    """`<kind>.<size>`, as a start line writes it."""
    return f"{kind_of(item, lanes)}.{size_of(item)}"


def learn(run_lines: list, merged_lines: list, now: datetime, days: int = DAYS, trials: list | None = None) -> dict:
    """The route table from the Runs ledger: {"day": the date it was learned
    on, "routes": {route: {family: [starts, merges]}}}. Over the `days` days
    before today's midnight (UTC), so every tick of one day learns the same.
    A trial repository's starts are left out, as in every measure. With
    `trials` (the ledger's model trial lines, agentlib/comparison.py), also
    "jobs": {job: {family: {trials, scored, mean, seconds, tokens}}}."""
    day = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    since = day - timedelta(days=days)
    starts = [e for e in run_lines if e.get("kind") == "start" and e.get("at") is not None and since <= e["at"] < day
              and not e.get("trial") and valid(e.get("route", ""))]
    routes: dict = {}
    for e in starts:
        cell = routes.setdefault(e["route"], {}).setdefault(e.get("family") or "claude", [0, 0])
        cell[0] += 1
    counted = set()
    for merged in sorted((m for m in merged_lines if m.get("at") is not None and since <= m["at"] < day and not m.get("trial")),
                         key=lambda m: m["at"]):
        key = (merged["repo"], merged["issue"])
        if key in counted:
            continue
        before = [e for e in starts if (e["repo"], e["issue"]) == key and e["at"] <= merged["at"]]
        if not before:
            continue
        last = before[-1]
        routes[last["route"]][last.get("family") or "claude"][1] += 1
        counted.add(key)
    table = {"day": day.date().isoformat(), "routes": {route: routes[route] for route in sorted(routes)}}
    if trials:
        table["jobs"] = comparison.learn(trials, now, days)
    return table


def _spm(cell) -> float | None:
    starts, merges = (cell or [0, 0])[:2]
    return starts / merges if merges else None


def allowed(table: dict, route: str) -> tuple[bool, str]:
    """(may the lab write this route, why in words, ending with the rule
    that fired)."""
    ok, why, rule = decide(table, route)
    return ok, f"{why}; {routingrules.label(rule)}"


def decide(table: dict, route: str, trial: tuple = (), today: int = 0) -> tuple[bool, str, str]:
    """(may the lab write this route, why in words, the rule that fired:
    routing.yml `lab_routes.rules`). `trial`: the routes the business has on
    trial, given only for a ticket that would wait because every paid plan is
    out. `today`: the lab's starts on this route since the table was learned,
    so that one busy day cannot spend more than the trial."""
    cells = ((table or {}).get("routes") or {}).get(route) or {}
    lab = cells.get("lab") or [0, 0]
    if lab[0] < MIN_STARTS:
        if route in DEFAULT:
            return True, f"a {route} ticket is one of the lab's default routes ({lab[1]} merged of {lab[0]} lab starts so far)", "lab_default"
        if route in trial and lab[0] + today < MIN_STARTS:
            return True, (f"a {route} ticket is on trial for the lab while the plans are out ({lab[0] + today} of {MIN_STARTS} trial "
                          f"starts used in {DAYS} days)"), "lab_trial"
        return False, (f"the lab's model has not shown it can write a {route} ticket ({lab[1]} merged of {lab[0]} lab starts in "
                       f"{DAYS} days; it writes {', '.join(DEFAULT)} until its record says otherwise)"), "lab_unproven"
    frontier = [sum((cells.get(f) or [0, 0])[i] for f in FRONTIER) for i in (0, 1)]
    line = LAB_SPM_LINE
    spm = _spm(frontier)
    if spm is not None and frontier[0] >= MIN_STARTS:
        line = max(line, 2 * spm)
    lab_spm = _spm(lab)
    said = f"{lab[1]} merged of {lab[0]} lab starts in {DAYS} days" + (f", Claude and GPT {frontier[1]} of {frontier[0]}" if frontier[0] else "")
    if lab_spm is not None and lab_spm <= line:
        return True, f"the lab's model merges {route} tickets ({said})", "lab_merges"
    return False, f"the lab's model does not merge {route} tickets ({said}; the line is {round(line, 1)} starts per merge)", "lab_shut"


def words(table: dict, trial: tuple = ()) -> str:
    """The tick summary's one line: which routes the lab may write today."""
    routes = (table or {}).get("routes") or {}
    names = sorted(set(routes) | set(DEFAULT))
    open_ = [r for r in names if decide(table, r)[0]]
    trying = [r for r in trial if decide(table, r, trial)[2] == "lab_trial"]
    shut = [r for r in names if not decide(table, r)[0] and (routes.get(r) or {}).get("lab")]
    lab = [sum((cells.get("lab") or [0, 0])[i] for cells in routes.values()) for i in (0, 1)]
    return (f"Learned {table.get('day', '?')} from the Runs ledger ({DAYS} days): the lab's model writes {', '.join(open_) or 'nothing'}"
            + (f"; not {', '.join(shut)}" if shut else "") + f". Its record: {lab[1]} merged of {lab[0]} starts with a route. "
            + (f"On trial while the plans are out: {', '.join(trying)}. " if trying else "")
            + f"Everything else goes to Claude or GPT first, and waits for them when their plans are out (routing v{routingrules.RULES['version']})."
            + (" " + comparison.words(table["jobs"]) if (table or {}).get("jobs") else ""))
