"""The goal keeper (docs/goals.md, "The goal keeper"; docs/schedules.md,
"The goal keeper"): a company's standing job that works toward its own
objectives every day.

Code decides everything that matters; the model only drafts words:

  1. **The numbers** (the prepare job, `numbers`): each objective of goals.md
     whose check the schedule's `goal_checks` gives a measure is counted
     from what the run read (the repositories' snapshot, this repository's
     digests), and its gap to the target worked out. One without a measure
     is "no number" and is said so, never guessed.
  2. **Work in flight** (`numbers` for GitHub, `plan` for the tracker): the
     open tracker items, issues and pull requests that name the objective
     (a `goal:O3` label, or "goal O3" / "objective O3" in their words; the
     system writes "goal O3" into every ticket that serves one).
  3. **The plan** (`plan`, in the model job and again in the file job, from
     the same inputs): the objective with the biggest gap is today's; while
     fewer than IN_FLIGHT_CAP items are in flight for it, up to
     MAX_TICKETS new tickets may be filed for it (room = the cap less what is
     in flight), each optionally a narrower part of one in flight (`parent`);
     with the cap reached, at most NARROW_MAX ticket, and only a narrower
     part of one in flight.
  4. **The hold** (`hold`, the file job): the model's tickets are held to
     the plan: one naming another objective or a parent not in flight is
     dropped, the rest capped at the plan's room, and each gets the
     objective and its number written into it by code.

A measure is one line (`goal_checks` in the schedule file, by objective id):

    digests <job>[,<job>...] in <N>d at least <T|all>   how many of those jobs filed a digest in N days (1..15)
    merged <repo,...|any> in <N>d at least <T>            pull requests merged in those repositories in N days (1..14)
    green <repo,...|any> at least <T|all>                 repositories whose default branch's latest run of every workflow passed
    open <repo,...|any|tracker> label <name> at most <T>  open issues and pull requests (or tracker items) with that label

Standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

__all__ = ["Check", "CheckError", "EVERY", "FILE", "PLAN_FILE", "MAX_TICKETS", "IN_FLIGHT_CAP", "NARROW_MAX", "parse_check", "parse_checks", "measure",
           "numbers", "names_of", "plan", "hold", "render"]

FILE = "_goalchecks.json"        # the prepare job's: each objective's number and the GitHub work in flight
PLAN_FILE = "_goalplan.json"     # the model job's: today's objective and what may be filed for it
MAX_TICKETS = 3                  # the most tickets one run files or narrows
IN_FLIGHT_CAP = 3                # an objective with this many items in flight gets no new ones, only a narrower part
NARROW_MAX = 1                   # with the cap reached: at most this many narrower parts a run
MAX_CHECKS = 12                  # goals.md's own limit on objectives
MAX_FLIGHT_LISTED = 8            # items in flight listed per objective
_OBJECTIVE = re.compile(r"^O[1-9][0-9]?$")
_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
_NAMES = rf"{_NAME}(?:,{_NAME}){{0,9}}"
_LINES = {
    "digests": re.compile(rf"^digests ({_NAMES}) in ([1-9][0-9]?)d at least ([0-9]{{1,4}}|all)$"),
    "merged": re.compile(rf"^merged ({_NAMES}) in ([1-9][0-9]?)d at least ([0-9]{{1,4}})$"),
    "green": re.compile(rf"^green ({_NAMES}) at least ([0-9]{{1,4}}|all)$"),
    "open": re.compile(rf"^open ({_NAMES}) label ([A-Za-z0-9:._/ -]{{1,50}}) at most ([0-9]{{1,4}})$"),
}
_MOST_DAYS = {"digests": 15, "merged": 14}
# How an item names the objective it serves: the system's own "goal O3" (the
# ticket's details), "Goal: O3", "objective O3", or the label `goal:O3`.
_NAMED = re.compile(r"\b(?:goal|objective)s?[:\s]+(O[1-9][0-9]?)\b", re.I)
_GREEN = ("success", "skipped", "neutral")


class CheckError(ValueError):
    pass


@dataclass(frozen=True)
class Check:
    kind: str                 # digests, merged, green or open
    names: tuple              # schedule ids or repository names; ("any",) or ("tracker",)
    days: int = 0
    label: str = ""
    target: int | None = 0    # None: all of `names`
    at_most: bool = False
    line: str = ""


def parse_check(line) -> Check:
    """One measure line, strictly; CheckError says what it should be."""
    if not isinstance(line, str):
        raise CheckError("a measure is one line of words")
    text = " ".join(line.split())
    kind = text.split(" ", 1)[0]
    found = _LINES.get(kind) and _LINES[kind].match(text)
    if not found:
        raise CheckError(f"`{text[:80]}` is not a measure: `digests <jobs> in <N>d at least <T|all>`, `merged <repos|any> in <N>d at least <T>`, "
                         "`green <repos|any> at least <T|all>` or `open <repos|any|tracker> label <name> at most <T>`")
    groups = found.groups()
    names = tuple(dict.fromkeys(groups[0].split(",")))
    if ("any" in names or "tracker" in names) and len(names) > 1:
        raise CheckError(f"`{text[:80]}`: `any` and `tracker` stand alone")
    if "tracker" in names and kind != "open":
        raise CheckError(f"`{text[:80]}`: only `open` counts the tracker")
    if kind == "digests" and "any" in names:
        raise CheckError(f"`{text[:80]}`: name the jobs whose digests count")
    days = int(groups[1]) if kind in _MOST_DAYS else 0
    if kind in _MOST_DAYS and days > _MOST_DAYS[kind]:
        raise CheckError(f"`{text[:80]}`: at most {_MOST_DAYS[kind]} days (what the run reads)")
    raw = groups[-1]
    target = None if raw == "all" else int(raw)
    return Check(kind, names, days, groups[1].strip() if kind == "open" else "", target, kind == "open", text)


def parse_checks(raw) -> tuple:
    """`goal_checks`: a mapping of objective ids to measure lines, as
    ((id, Check), ...) in id order. () for none."""
    if raw is None:
        return ()
    if not isinstance(raw, dict) or not 1 <= len(raw) <= MAX_CHECKS:
        raise CheckError(f"`goal_checks` maps 1 to {MAX_CHECKS} objective ids (O1, O2, ...) to one measure each")
    out = []
    for key, line in raw.items():
        if not isinstance(key, str) or not _OBJECTIVE.match(key):
            raise CheckError(f"`goal_checks`: `{str(key)[:20]}` is not an objective id (O1, O2, ...)")
        out.append((key, parse_check(line)))
    return tuple(sorted(out, key=lambda pair: int(pair[0][1:])))


def _when(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")) if text else None
    except ValueError:
        return None


def _repos(check: Check, repos: dict) -> list:
    return sorted(repos) if check.names == ("any",) else [name for name in check.names]


def measure(check: Check, repos: dict, digests: list, now: datetime) -> dict:
    """{value, target, source, missing}: the measure's number from the
    repositories' snapshot files ({name: data}) and this repository's
    digests ([{labels, created_at}]). An `open ... tracker` measure is
    counted later, with the tracker (`plan`): value None, `tracker` true.
    `missing` names what was not in the run (a repository not covered)."""
    out = {"value": None, "target": check.target, "at_most": check.at_most, "measure": check.line, "missing": [], "tracker": False}
    if check.kind == "digests":
        since = now - timedelta(days=check.days)
        filed = {name for name in check.names for issue in digests
                 if f"schedule:{name}" in (issue.get("labels") or []) and (_when(issue.get("created_at")) or since) >= since}
        out.update(value=len(filed), target=len(check.names) if check.target is None else check.target, source="this repository's digests")
        return out
    if check.names == ("tracker",):
        out.update(tracker=True, label=check.label, source="the tracker")
        return out
    names = _repos(check, repos)
    out["missing"] = [name for name in names if name not in repos]
    held = [repos[name] for name in names if name in repos]
    if check.kind == "merged":
        since = now - timedelta(days=check.days)
        value = sum(1 for data in held for item in data.get("closed_in_last_14_days") or []
                    if item.get("merged_at") and (_when(item["merged_at"]) or since) >= since)
        out.update(value=value, source="merged pull requests in the snapshot")
    elif check.kind == "green":
        ran, green = 0, 0
        for data in held:
            latest: dict = {}
            for run in data.get("default_branch_runs") or []:
                if run.get("status") == "completed" and run.get("workflow") not in latest:
                    latest[run.get("workflow")] = run
            if not latest:
                continue                       # no workflow ran: neither green nor red
            ran += 1
            green += all(run.get("conclusion") in _GREEN for run in latest.values())
        out.update(value=green, target=ran if check.target is None else check.target, source="default-branch runs in the snapshot")
    else:
        wanted = check.label.casefold()
        value = sum(1 for data in held for item in (data.get("open_issues") or []) + (data.get("open_pull_requests") or [])
                    if wanted in {str(label).casefold() for label in item.get("labels") or []})
        out.update(value=value, source="open issues and pull requests in the snapshot")
    return out


def gap(value, target, at_most: bool) -> float | None:
    """How far from met, 0 (met) to 1; None without a number."""
    if value is None or target is None:
        return None
    if at_most:
        return round((value - target) / value, 3) if value > target else 0.0
    return round((target - value) / target, 3) if target > 0 and value < target else 0.0


def names_of(*texts, labels=()) -> set:
    """The objective ids an item names: "goal O3", "objective O3", or a
    `goal:O3` label."""
    found = {match.upper() for text in texts for match in _NAMED.findall(str(text or ""))}
    found |= {str(label)[5:].upper() for label in labels or () if str(label).casefold().startswith("goal:")
              and _OBJECTIVE.match(str(label)[5:].upper())}
    return found


def numbers(checks: tuple, objectives: list, repos: dict, digests: list, now: datetime) -> dict:
    """`_goalchecks.json`: each objective of goals.md ([{id, text, check}])
    with its measure's number and gap ("no number" without one), and the
    GitHub issues and pull requests in flight for it; and the measures
    that name an objective goals.md does not have."""
    by_id = dict(checks)
    out = []
    for objective in objectives:
        entry = {"id": objective["id"], "text": objective.get("text") or "", "check": objective.get("check") or "", "value": None, "target": None,
                 "gap": None, "measure": "", "github": []}
        found = by_id.get(objective["id"])
        if found is None:
            entry["why"] = "no number: goal_checks gives this objective no measure"
        else:
            entry.update(measure(found, repos, digests, now))
            entry["gap"] = gap(entry["value"], entry["target"], entry["at_most"])
            if entry["missing"]:
                entry["why"] = "counted without " + ", ".join(entry["missing"]) + " (not in this run's snapshot)"
        out.append(entry)
    flights = {}
    for name in sorted(repos):
        data = repos[name]
        for kind, key in (("issue", "open_issues"), ("pull request", "open_pull_requests")):
            for item in data.get(key) or []:
                for objective in names_of(item.get("title"), item.get("body"), labels=item.get("labels")):
                    flights.setdefault(objective, []).append({"ref": f"{name}#{item.get('number')}", "kind": kind, "title": str(item.get("title") or "")[:120],
                                                              "url": item.get("url") or ""})
    for entry in out:
        entry["github"] = flights.get(entry["id"], [])
    known = {objective["id"] for objective in objectives}
    return {"schema": 1, "at": now.isoformat(), "objectives": out, "unknown": [key for key, _check in checks if key not in known]}


def _tracker_items(snapshot) -> list:
    return [item for tracker in (snapshot or {}).get("trackers") or [] for project in tracker.get("projects") or []
            for item in project.get("items") or [] if isinstance(item, dict)]


def plan(held: dict, snapshot, may_file: int = MAX_TICKETS) -> dict:
    """Today's plan, from `_goalchecks.json` and the tracker snapshot: each
    objective with its tracker items in flight, then the one with the
    biggest gap (fewer in flight first, then the lower id), how many tickets
    may be filed for it (`room`), whether new (`file`) or only narrower
    parts of one in flight (`narrow`, `parents`). Deterministic: the model
    job and the file job make the same plan from the same inputs."""
    items = _tracker_items(snapshot)
    objectives = []
    for entry in (held or {}).get("objectives") or []:
        entry = dict(entry)
        flying = [{"ref": item.get("ref") or "", "kind": "tracker item", "title": str(item.get("title") or "")[:120], "url": item.get("url") or ""}
                  for item in items if entry["id"] in names_of(item.get("title"), item.get("text"), labels=item.get("labels"))]
        if entry.get("tracker"):
            wanted = str(entry.get("label") or "").casefold()
            entry["value"] = sum(1 for item in items if wanted in {str(label).casefold() for label in item.get("labels") or []})
            entry["gap"] = gap(entry["value"], entry.get("target"), True)
            if snapshot is None:
                entry.update(value=None, gap=None, why="no number: the tracker could not be read")
        entry["tracker_items"] = flying
        entry["in_flight"] = len(flying) + len(entry.get("github") or [])
        objectives.append(entry)
    out = {"schema": 1, "objectives": objectives, "target": "", "mode": "", "room": 0, "parents": [], "why": ""}
    open_gaps = [e for e in objectives if e.get("gap")]
    if not open_gaps:
        counted = [e for e in objectives if e.get("gap") is not None]
        out["why"] = ("every objective with a number meets its target" if counted else
                      "no objective has a number yet: give their checks a measure in goal_checks")
        return out
    top = sorted(open_gaps, key=lambda e: (-e["gap"], e["in_flight"], int(e["id"][1:])))[0]
    parents = [flight["ref"] for flight in top["tracker_items"] if flight["ref"]]
    most = max(0, min(int(may_file), MAX_TICKETS))
    if top["in_flight"] < IN_FLIGHT_CAP:
        out.update(target=top["id"], mode="file", room=min(most, IN_FLIGHT_CAP - top["in_flight"]), parents=parents,
                   why=f"{top['id']} has the biggest gap ({_number(top)}) and {top['in_flight']} item(s) in flight")
    elif parents:
        out.update(target=top["id"], mode="narrow", room=min(most, NARROW_MAX), parents=parents,
                   why=f"{top['id']} has the biggest gap ({_number(top)}) and already {top['in_flight']} item(s) in flight: "
                       "only a narrower part of one of them")
    else:
        out.update(target=top["id"], why=f"{top['id']} has the biggest gap ({_number(top)}) and already {top['in_flight']} pull request(s) "
                                         "and issue(s) in flight: nothing more today")
    return out


def _number(entry: dict) -> str:
    if entry.get("value") is None:
        return "no number"
    sign = "at most" if entry.get("at_most") else "of"
    return f"{entry['value']} {sign} {entry.get('target')}"


def hold(raw: list, today: dict) -> tuple[list, list]:
    """(the tickets the plan allows, notes): each a dict of the shared
    ticket shape whose `goal` is today's objective (one with none gets it)
    and whose `parent`, if any, is one of its items in flight (with
    `narrow`, a parent is required); at most the plan's room. Each kept
    ticket says, in code's words, the objective and the number it should
    move, and carries the label `goal:<id>`."""
    target, notes, kept = today.get("target") or "", [], []
    if not target or not today.get("room"):
        if raw:
            notes.append(f"goal keeper: no ticket today ({today.get('why') or 'nothing to aim at'}); {len(raw)} proposal(s) not filed")
        return [], notes
    entry = next((e for e in today.get("objectives") or [] if e.get("id") == target), {})
    sentence = (f"It serves goal {target} ({str(entry.get('text') or '')[:120].rstrip('.')}). Its check stands at {_number(entry)} "
                f"({entry.get('measure') or 'the check in goals.md'}); this should move that number.")
    for ticket in raw:
        title = str(ticket.get("title") or "")[:60] if isinstance(ticket, dict) else ""
        if not isinstance(ticket, dict):
            notes.append("goal keeper: dropped a proposal that is not a ticket")
            continue
        goal = str(ticket.get("goal") or target).upper()
        if goal != target:
            notes.append(f"goal keeper: dropped \"{title}\": it aims at {goal}, and today's biggest gap is {target}")
            continue
        parent = str(ticket.get("parent") or "")
        if parent and parent not in today.get("parents", []):
            notes.append(f"goal keeper: dropped \"{title}\": its parent {parent[:20]} is not an item in flight for {target}")
            continue
        if today.get("mode") == "narrow" and not parent:
            notes.append(f"goal keeper: dropped \"{title}\": {target} has {IN_FLIGHT_CAP} or more items in flight, so only a narrower part of one")
            continue
        if len(kept) >= today["room"]:
            notes.append(f"goal keeper: dropped \"{title}\": over today's room of {today['room']} for {target}")
            continue
        labels = [label for label in ticket.get("labels") or [] if isinstance(label, str)] if isinstance(ticket.get("labels"), list) else []
        kept.append({**ticket, "goal": target, "why": f"{sentence} {str(ticket.get('why') or '').strip()}".strip(),
                     "labels": list(dict.fromkeys([f"goal:{target}", *labels]))[:6]})
    return kept, notes


def _cell(text) -> str:
    return " ".join(str(text or "").replace("|", "/").split())


def render(today: dict) -> str:
    """The digest's opening, by code: each objective's number, gap and work
    in flight, then today's decision."""
    rows = ["**Goals, as code counted them**", "", "| Objective | Number | Gap | In flight |", "| --- | --- | --- | --- |"]
    for entry in today.get("objectives") or []:
        number = _number(entry) if entry.get("value") is not None else (entry.get("why") or "no number")
        measure = f" ({_cell(entry.get('measure'))})" if entry.get("measure") else ""
        gap_cell = "" if entry.get("gap") is None else ("met" if entry["gap"] == 0 else f"{round(entry['gap'] * 100)}%")
        flights = [*(entry.get("tracker_items") or []), *(entry.get("github") or [])]
        listed = ", ".join(f["ref"] for f in flights[:MAX_FLIGHT_LISTED]) + (f" and {len(flights) - MAX_FLIGHT_LISTED} more" if len(flights) > MAX_FLIGHT_LISTED else "")
        rows.append(f"| {entry['id']}: {_cell(entry.get('text'))[:90]} | {_cell(number)}{measure} | {gap_cell} | {len(flights)}{': ' + listed if listed else ''} |")
    if today.get("target") and today.get("room"):
        verb = "narrower part(s) of an item in flight" if today.get("mode") == "narrow" else "ticket(s)"
        rows += ["", f"Today: up to {today['room']} {verb} for {today['target']}, because {today['why']}."]
    else:
        rows += ["", f"Today: no ticket, because {today.get('why') or 'nothing to aim at'}."]
    return "\n".join(rows) + "\n"


class _Every:
    """Every kind: the goal keeper's tickets all go the ghost tickets' way."""

    def __contains__(self, _kind) -> bool:
        return True

    def __bool__(self) -> bool:
        return True


EVERY = _Every()
