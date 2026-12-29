"""The loop guard's head-to-head bench (docs/bench.md): its frozen case list
and the table it ends in.

The list is the business's own file, `data/bench-cases.json`, frozen once
by `scripts/bench.py freeze` from the replay suite (agentlib/replaycases.py)
and committed, so every run of the bench gets the same cases, the same
ticket text, the same starting commit and the same checks:

    {"schema": 1, "frozen": "YYYY-MM-DD", "model": "<gateway route>",
     "minutes": 30, "steps": 60,
     "harness": {"repository": "<owner>/<name>", "commit": "<40 hex>"},
     "started_by": ["<login>", ...],
     "cases": [{"id": "<repo>#<issue>", "repo": ..., "issue": ..., "set": "regression" | "capability",
                "base": "<40 hex>", "task": "<32 hex>", "title": ..., "body": ...,
                "checks": [{"n": 1, "check": "<command>", "pass": "<observable>"}, ...]}, ...]}

`started_by` are the accounts besides `allowed_actors` that may start a run
of the bench by hand (bench.yml is never started by a workflow's own token).
A copy of the engine has no such file (data/ is the business's own), so its
bench refuses every run.

A row is what one arm of one case did: the harness's own measurement
(harness/bench/measure.js in the harness repository: time, tokens, steps,
loops, the guard's acts, claims, changed files, stuck) plus the score
(`pass`: the repository's test command, when projects.yml has one, and the
case's checks, judged as the engine's tests job judges them). Rows come from
a machine a model ran on: data, held to their shape here before anything
counts them.

Standard library only: the ticket job (scripts/account_ticket.py) reads
`started_by` on a machine where nothing is installed.
"""

from __future__ import annotations

import json
import os
import re

__all__ = ["FILE", "ARMS", "NEW_ARM", "SETS", "BenchError", "load", "parse", "find", "may_start", "task_text", "clean_row", "summarize", "compare",
           "table_markdown", "order_for"]

FILE = os.path.join("data", "bench-cases.json")
# The arms (the harness's bench/run.mjs ARMS): the guard off; the guard as it
# ships (the first confirmed loop redirected, the next one stops the run);
# the same detector stopping at the first confirmed loop (ghost#26).
ARMS = ("baseline", "guard", "stop_first")
# The arm a batch is asked about: its lost passes and token difference
# against each of the others are reported under the table.
NEW_ARM = "stop_first"
SETS = ("regression", "capability")
STUCK_KINDS = ("limit", "repeat_call", "no_progress", "no_answer")
MAX_CASES = 60
MAX_BODY = 20_000
MAX_CHECKS = 20
MAX_FIELD = 4_000

_SHA = re.compile(r"[0-9a-f]{40}")
_TASK = re.compile(r"(?:[0-9a-f]{32})?")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_REPOSITORY = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,80}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class BenchError(ValueError):
    pass


def _need(condition: bool, what: str) -> None:
    if not condition:
        raise BenchError(what)


def _text(value, limit: int, what: str) -> str:
    _need(isinstance(value, str) and len(value) <= limit, f"{what} is not text of at most {limit} characters")
    return value


def _int(value, low: int, high: int, what: str) -> int:
    _need(isinstance(value, int) and not isinstance(value, bool) and low <= value <= high, f"{what} is not a number from {low} to {high}")
    return value


def _case(raw, index: int) -> dict:
    where = f"case {index + 1}"
    _need(isinstance(raw, dict), f"{where} is not an object")
    repo = raw.get("repo")
    _need(isinstance(repo, str) and bool(_NAME.fullmatch(repo)) and repo not in (".", ".."), f"{where}: `repo` is not a repository name")
    issue = _int(raw.get("issue"), 1, 999_999_999, f"{where}: `issue`")
    _need(raw.get("id") == f"{repo}#{issue}", f"{where}: `id` is not `<repo>#<issue>`")
    _need(raw.get("set") in SETS, f"{where}: `set` is not one of {', '.join(SETS)}")
    _need(isinstance(raw.get("base"), str) and bool(_SHA.fullmatch(raw["base"])), f"{where}: `base` is not a full commit")
    _need(isinstance(raw.get("task", ""), str) and bool(_TASK.fullmatch(raw.get("task", ""))), f"{where}: `task` is not a task fingerprint")
    checks = raw.get("checks")
    _need(isinstance(checks, list) and len(checks) <= MAX_CHECKS, f"{where}: `checks` is not at most {MAX_CHECKS} rows")
    rows = []
    for row in checks:
        _need(isinstance(row, dict) and set(row) == {"n", "check", "pass"}, f"{where}: a check is not {{n, check, pass}}")
        rows.append({"n": _int(row["n"], 1, MAX_CHECKS, f"{where}: a check's `n`"), "check": _text(row["check"], MAX_FIELD, f"{where}: a check's command"),
                     "pass": _text(row["pass"], MAX_FIELD, f"{where}: a check's `pass`")})
        _need(bool(row["check"].strip()), f"{where}: a check has no command")
    return {"id": raw["id"], "repo": repo, "issue": issue, "set": raw["set"], "base": raw["base"], "task": raw.get("task", ""),
            "title": _text(raw.get("title"), 300, f"{where}: `title`"), "body": _text(raw.get("body", ""), MAX_BODY, f"{where}: `body`"), "checks": rows}


def parse(text: str) -> dict:
    """The case list, held to its shape; BenchError says what is wrong."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise BenchError(f"not JSON: {error}") from None
    _need(isinstance(data, dict) and data.get("schema") == 1, "not a case list of schema 1")
    _need(isinstance(data.get("frozen"), str) and bool(_DATE.fullmatch(data["frozen"])), "`frozen` is not a date")
    _need(isinstance(data.get("model"), str) and bool(_MODEL.fullmatch(data["model"])), "`model` is not a gateway route")
    minutes = _int(data.get("minutes"), 1, 60, "`minutes`")
    steps = _int(data.get("steps"), 1, 500, "`steps`")
    harness = data.get("harness")
    _need(isinstance(harness, dict) and isinstance(harness.get("repository"), str) and bool(_REPOSITORY.fullmatch(harness["repository"]))
          and isinstance(harness.get("commit"), str) and bool(_SHA.fullmatch(harness["commit"])), "`harness` is not {repository, commit}")
    started = data.get("started_by", [])
    _need(isinstance(started, list) and len(started) <= 10 and all(isinstance(s, str) and _LOGIN.fullmatch(s) for s in started),
          "`started_by` is not a list of at most 10 GitHub logins")
    raw = data.get("cases")
    _need(isinstance(raw, list) and 1 <= len(raw) <= MAX_CASES, f"`cases` is not 1 to {MAX_CASES} cases")
    cases = [_case(case, i) for i, case in enumerate(raw)]
    _need(len({c["id"] for c in cases}) == len(cases), "a case is listed twice")
    return {"schema": 1, "frozen": data["frozen"], "model": data["model"], "minutes": minutes, "steps": steps,
            "harness": {"repository": harness["repository"], "commit": harness["commit"]}, "started_by": list(started), "cases": cases}


def load(root: str) -> dict:
    path = os.path.join(root, FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read(4 * 1024 * 1024)
    except OSError:
        raise BenchError(f"{FILE} is not there: this business has frozen no case list for the bench (docs/bench.md)") from None
    return parse(text)


def find(data: dict, case_id: str) -> dict:
    found = next((c for c in data["cases"] if c["id"] == case_id), None)
    if found is None:
        raise BenchError(f"`{case_id[:120]}` is not one of the frozen cases")
    return found


def may_start(allowed_actors, data: dict, actors, bot: str) -> bool:
    """A run of the bench is a person's: never a workflow's own token, and
    every account that started it (the actor and whoever re-ran it) is in
    `allowed_actors` or the case list's `started_by`."""
    allowed = set(allowed_actors) | set(data.get("started_by") or ())
    people = [a for a in actors if a]
    return bool(people) and bot not in people and all(a in allowed for a in people)


def task_text(case: dict, org: str) -> str:
    """What the Builder is given: the ticket as it was when the ghost
    started it, and where it is. The same for every arm."""
    body = (case.get("body") or "").replace("\r\n", "\n").strip()
    return (f"Ticket {org}/{case['repo']}#{case['issue']}: {case['title'].strip()}\n\n{body}\n\n"
            "You are working in a checkout of that repository at the commit the ticket started from. "
            "Make the change the ticket asks for in this checkout and check it; nothing needs pushing.\n")


# ---------------------------------------------------------------- the rows

def _num(value, high: float = 1e12):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= high else None


def clean_row(raw, case: dict | None = None) -> dict | None:
    """One row held to its shape, or None. Only what the table counts."""
    if not isinstance(raw, dict) or raw.get("arm") not in ARMS:
        return None
    tokens = raw.get("tokens") if isinstance(raw.get("tokens"), dict) else {}
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    stuck = raw.get("stuck") if isinstance(raw.get("stuck"), list) else []
    guarded = [str(a)[:40] for a in (raw.get("guarded") if isinstance(raw.get("guarded"), list) else []) if isinstance(a, str)][:200]
    # A run the loop guard stopped on purpose is counted on its own, never as
    # stuck by how it ended (the harness's measure.js since ghost #8; a row
    # from an older harness is read the same way, from its guard's acts).
    guard_stop = raw.get("guard_stop") is True or "stop" in guarded
    if guard_stop:
        stuck = [k for k in stuck if k not in ("repeat_call", "no_answer")]
    row = {
        "case": case["id"] if case else (raw.get("case") if isinstance(raw.get("case"), str) and len(raw["case"]) <= 120 else ""),
        "set": case["set"] if case else (raw.get("set") if raw.get("set") in SETS else ""),
        "arm": raw["arm"],
        "seconds": _num(raw.get("seconds")),
        "tokens": {"input": _num(tokens.get("input")) or 0, "output": _num(tokens.get("output")) or 0, "reasoning": _num(tokens.get("reasoning")) or 0,
                   "cache_read": _num(cache.get("read")) or 0},
        "steps": _num(raw.get("steps")) or 0,
        "loops": _num(raw.get("loops")) or 0,
        "stuck": [k for k in stuck if k in STUCK_KINDS],
        "guarded": guarded,
        "guard_stop": guard_stop,
        "changed_files": _num(raw.get("changed_files")) or 0,
        "limit_hit": raw.get("limit_hit") is True,
        "error": str(raw.get("error") or "")[:300],
        "pass": raw.get("pass") if isinstance(raw.get("pass"), bool) else None,
    }
    return row


def _median(values):
    values = sorted(v for v in values if isinstance(v, (int, float)))
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def summarize(rows: list) -> list:
    """One line per arm: runs, stuck runs (and by kind), tokens (input plus
    output: total and median), steps, loops, the guard's acts, pass rate."""
    out = []
    for arm in ARMS:
        mine = [r for r in rows if r["arm"] == arm]
        if not mine:
            continue
        ran = [r for r in mine if not r["error"]]
        tokens = [r["tokens"]["input"] + r["tokens"]["output"] for r in ran]
        scored = [r for r in mine if r["pass"] is not None]
        acts: dict = {}
        for r in ran:
            for act in r["guarded"]:
                acts[act] = acts.get(act, 0) + 1
        out.append({
            "arm": arm, "runs": len(mine), "errors": len(mine) - len(ran),
            "stuck": sum(1 for r in ran if r["stuck"]),
            "stuck_by_kind": {k: sum(1 for r in ran if k in r["stuck"]) for k in STUCK_KINDS},
            "tokens_total": sum(tokens), "tokens_median": _median(tokens),
            "steps_total": sum(r["steps"] for r in ran), "steps_median": _median([r["steps"] for r in ran]),
            "loops": sum(r["loops"] for r in ran),
            "seconds_median": _median([r["seconds"] for r in ran]),
            "guard_actions": sum(acts.values()), "guard_by_action": dict(sorted(acts.items())),
            "guard_stops": sum(1 for r in ran if r["guard_stop"]),
            "passed": sum(1 for r in scored if r["pass"]), "scored": len(scored),
        })
    return out


def order_for(index: int) -> list:
    """The arms of the case at `index`, in the order it runs them: each arm
    goes first in a third of the cases, so none always meets a warm gateway."""
    shift = index % len(ARMS)
    return list(ARMS[shift:] + ARMS[:shift])


def compare(rows: list, new: str = NEW_ARM) -> list:
    """The new arm against each other arm, case by case: the cases that
    passed in the other arm and did not pass in the new one (lost), the
    reverse (gained), the cases where either arm has no pass measured
    (flagged, never counted as a fail), and the tokens of each (input plus
    output) on the cases both ran."""
    by = {}
    for r in rows:
        by.setdefault(r["arm"], {})[r["case"]] = r
    mine = by.get(new) or {}
    out = []
    if not mine:
        return out
    for arm in ARMS:
        if arm == new or arm not in by:
            continue
        other = by[arm]
        cases = sorted(set(mine) | set(other))
        tokens = lambda r: r["tokens"]["input"] + r["tokens"]["output"]
        both_ran = [c for c in cases if c in mine and c in other and not mine[c]["error"] and not other[c]["error"]]
        unmeasured = [c for c in cases if (mine.get(c) or {}).get("pass") is None or (other.get(c) or {}).get("pass") is None]
        out.append({
            "arm": arm, "new": new, "cases": len(cases),
            "lost": [c for c in cases if c not in unmeasured and other[c]["pass"] and not mine[c]["pass"]],
            "gained": [c for c in cases if c not in unmeasured and mine[c]["pass"] and not other[c]["pass"]],
            "unmeasured": unmeasured,
            "paired": len(both_ran),
            "tokens_new": sum(tokens(mine[c]) for c in both_ran), "tokens_other": sum(tokens(other[c]) for c in both_ran),
        })
    return out


def _n(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.1f}"
    return f"{int(value):,}"


def table_markdown(rows: list, title: str = "") -> str:
    """The table, per arm, and the same split by case set."""
    lines = [f"### {title}", ""] if title else []
    head = ("| Arm | Runs | Stuck | Stuck by kind | Guard stops | Tokens (median) | Tokens (total) | Steps (median) | Steps (total) | Loops | "
            "Guard actions | Passed | Median time (s) |")
    rule = "|" + "---|" * 13

    def block(subset):
        found = [head, rule]
        for line in summarize(subset):
            kinds = ", ".join(f"{k} {v}" for k, v in line["stuck_by_kind"].items() if v) or "none"
            acts = ", ".join(f"{k} {v}" for k, v in line["guard_by_action"].items())
            rate = f"{line['passed']}/{line['scored']}" + (f" ({100 * line['passed'] / line['scored']:.0f}%)" if line["scored"] else "")
            found.append(f"| {line['arm']} | {line['runs']}" + (f" ({line['errors']} did not run)" if line["errors"] else "")
                         + f" | {line['stuck']} | {kinds} | {line['guard_stops']} | {_n(line['tokens_median'])} | {_n(line['tokens_total'])} | {_n(line['steps_median'])} | "
                         f"{_n(line['steps_total'])} | {line['loops']} | {line['guard_actions']}" + (f" ({acts})" if acts else "")
                         + f" | {rate} | {_n(line['seconds_median'])} |")
        return found

    lines += block(rows)
    found = compare(rows)
    if found:
        lines += ["", f"{NEW_ARM} against each other arm, case by case:", "",
                  f"| Against | Passes lost (passed there, not in {NEW_ARM}) | Passes gained | No pass measured in one arm | Tokens, {NEW_ARM} | Tokens, the other | Difference |",
                  "|" + "---|" * 7]
        for line in found:
            diff = line["tokens_new"] - line["tokens_other"]
            share = f" ({100 * diff / line['tokens_other']:+.1f}%)" if line["tokens_other"] else ""
            lines.append(f"| {line['arm']} | {', '.join(line['lost']) or 'none'} | {', '.join(line['gained']) or 'none'} | {', '.join(line['unmeasured']) or 'none'} | "
                         f"{_n(line['tokens_new'])} | {_n(line['tokens_other'])} | {'+' if diff > 0 else ''}{_n(diff)}{share} on the {line['paired']} cases both ran |")
    for name in SETS:
        subset = [r for r in rows if r["set"] == name]
        if subset:
            lines += ["", f"{name.capitalize()} cases ({len({r['case'] for r in subset})}):", ""] + block(subset)
    return "\n".join(lines) + "\n"
