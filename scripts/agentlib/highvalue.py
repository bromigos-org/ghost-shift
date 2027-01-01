"""High-value tickets: two or three first attempts across Claude and GPT,
the best picked by tests and a rubric (ticket 994, control#5432;
docs/how-it-works.md, "High-value tickets: several first attempts").

Research on agent fleets found that parallel attempts raise the share of
solvable tasks by 10 to 25 points, and that a rubric-based judge picks
better than voting or a plain judge. What exists before this: a failed
ticket's next attempt on the other family (`writers.second_try`), paired
attempts after two failures, and pairwise selection
. What this adds is the rule for *first* attempts on a
high-value ticket, and how the best one is chosen:

- **Which tickets** (`eligible`): labelled `tier:high-value` (`LABEL`) and
  carrying an executable acceptance test: a `Check:` line with a command
  in backticks, or a `check:` line of an acceptance contract. Without one,
  nothing can tell the attempts apart by tests, so the ticket gets one
  attempt as before.
- **How many, by whom** (`plan`): two attempts by default (`DEFAULT_ATTEMPTS`,
  VECTOR's narrowing of 2026-12-24), three when asked for (`MAX_ATTEMPTS`),
  alternating Claude (provider `claude`, Claude Code) and GPT (provider
  `codex`, Codex), Claude first. Each family needs room for its attempts; without room for
  at least one of each, the plan waits rather than running every attempt
  on one family.
- **Pruning** (`prune`): an attempt that made no change, failed the
  repository's own tests (a regression), or did not finish is dropped;
  attempts with the same change (the same diff fingerprint) are one
  attempt, and the best-graded of them is kept.
- **The rubric** (`grade`): every criterion comes from the repository's
  own checks, never from a model's taste: the share of the acceptance
  contract's checks that pass (weight 4), the reviewer's verdict (2), the
  change staying within the paths the ticket names (1), no protected file
  touched (1), and the size of the change against the smallest survivor
  (1). Each row says what it read.
- **The pick** (`select`): the survivor with the highest grade, marked
  "chosen by tests and rubric". When two survivors with different changes
  grade within `MARGIN` of each other, the attempts disagree, and that is
  the cue to escalate: nothing is picked and the ticket goes to VECTOR.
  With no survivor, it escalates too. Nothing is pruned or picked until
  every planned attempt has reported: a pick made before the last attempt
  is in would not be a pick among all of them.

Pure logic over plain dictionaries; the tick does not dispatch parallel
attempts yet (work.yml runs one work run per issue at a time: its
concurrency group is `work-<repo>-<issue>`). Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["LABEL", "MIN_ATTEMPTS", "MAX_ATTEMPTS", "DEFAULT_ATTEMPTS", "DEFAULT_ROOM", "MARGIN", "HARNESS",
           "PROVIDER", "CHOSEN_BY", "RUBRIC_MAX", "eligible", "plan", "summary", "prune", "grade", "select",
           "process"]

# Under the engine's `tier:` prefix, one of the labels that decide something (agentlib/decidinglabels.py):
# on the lab forge only the organisation's label of this name counts, never a repository's look-alike.
LABEL = "tier:high-value"
MIN_ATTEMPTS = 2
MAX_ATTEMPTS = 3
DEFAULT_ATTEMPTS = MIN_ATTEMPTS
# Free attempt slots per family when a ticket names none.
DEFAULT_ROOM = {"claude": 2, "gpt": 1}
# Two survivors with different changes this close in grade disagree: escalate.
MARGIN = 0.5
HARNESS = {"claude": "Claude Code", "gpt": "Codex"}
# The provider each family's attempt runs on, as the plan line names it.
PROVIDER = {"claude": "claude", "gpt": "codex"}
CHOSEN_BY = "chosen by tests and rubric"
# The rubric's criteria and their weights (`grade`).
WEIGHTS = {"contract": 4.0, "review": 2.0, "scope": 1.0, "protected": 1.0, "size": 1.0}
RUBRIC_MAX = sum(WEIGHTS.values())
_REVIEW = {"approve": 1.0, "none": 0.5, "": 0.5, "reject": 0.0}

# "Check: `python process_tickets.py --high-value`", or a contract's "check: <command>".
_CHECK = re.compile(r"(?im)\bcheck:\s*`[^`\n]+`|^\s*check:\s*\S")


def _labels(ticket: dict) -> list[str]:
    out = []
    for label in ticket.get("labels") or []:
        name = label.get("name") if isinstance(label, dict) else label
        if isinstance(name, str):
            out.append(name.strip().lower())
    return out


def eligible(ticket: dict) -> tuple[bool, str]:
    """(taken, why) for one ticket: labelled tier:high-value, with an executable acceptance test."""
    if LABEL not in _labels(ticket):
        return False, f"not labelled {LABEL}"
    if not _CHECK.search(str(ticket.get("body") or "")):
        return False, "no executable acceptance test (a Check: command)"
    return True, f"labelled {LABEL}, with an executable acceptance test"


def plan(room: dict | None = None, wanted: int = DEFAULT_ATTEMPTS) -> tuple[list[dict], str]:
    """The attempts to start, and why there are none when there are none.

    `room`: free attempt slots per family ({"claude": 2, "gpt": 1}); None
    means `DEFAULT_ROOM`, and a family left out of a given room has none (so
    an explicit {} waits). `wanted` is clamped to two or three. Attempts
    alternate Claude, GPT, Claude; one family never takes every attempt."""
    if room is None:
        room = DEFAULT_ROOM
    room = {family: max(0, int(room.get(family) or 0)) for family in HARNESS}
    wanted = max(MIN_ATTEMPTS, min(MAX_ATTEMPTS, int(wanted)))
    if not room["claude"] or not room["gpt"]:
        short = " and ".join(f"{'Claude' if f == 'claude' else 'GPT'}" for f in HARNESS if not room[f])
        return [], f"waits: no room on {short}; a high-value ticket's attempts are split across Claude and GPT"
    attempts: list[dict] = []
    left = dict(room)
    order = ["claude", "gpt"]
    while len(attempts) < wanted:
        family = order[len(attempts) % 2]
        if not left[family]:
            family = order[(len(attempts) + 1) % 2]
            if not left[family]:
                break
        left[family] -= 1
        attempts.append({"id": f"a{len(attempts) + 1}", "family": family, "harness": HARNESS[family],
                         "provider": PROVIDER[family]})
    return attempts, ""


def summary(attempts: list[dict]) -> str:
    """"attempts=2 providers=claude,codex: a1 claude (Claude Code), a2 gpt (Codex)"."""
    return (f"attempts={len(attempts)} providers={','.join(a['provider'] for a in attempts)}: "
            + ", ".join(f"{a['id']} {a['family']} ({a['harness']})" for a in attempts))


def _lines(attempt: dict) -> int:
    return max(0, int(attempt.get("changed_lines") or 0))


def prune(attempts: list[dict]) -> tuple[list[dict], list[tuple[dict, str]]]:
    """(survivors, [(dropped, why)]): no change, unfinished, regression
    failures, then duplicates of the same change (the best graded kept)."""
    kept: list[dict] = []
    dropped: list[tuple[dict, str]] = []
    for attempt in attempts:
        if attempt.get("finished") is False:
            dropped.append((attempt, "did not finish"))
        elif not attempt.get("diff") or not _lines(attempt):
            dropped.append((attempt, "made no change"))
        elif int(attempt.get("regressions") or 0) > 0 or attempt.get("tests") == "fail":
            failed = int(attempt.get("regressions") or 0)
            dropped.append((attempt, f"regression: {failed} repository test(s) failed" if failed else "regression: the repository's tests failed"))
        else:
            kept.append(attempt)
    graded = grade(kept)
    best: dict = {}
    for attempt in kept:
        diff = attempt["diff"]
        if diff not in best or graded[attempt["id"]]["total"] > graded[best[diff]["id"]]["total"]:
            best[diff] = attempt
    survivors = []
    for attempt in kept:
        if best[attempt["diff"]] is attempt:
            survivors.append(attempt)
        else:
            dropped.append((attempt, f"duplicate of {best[attempt['diff']]['id']} (the same change)"))
    return survivors, dropped


def grade(attempts: list[dict], paths: list[str] | None = None) -> dict:
    """{attempt id: {"total": float, "rows": [(criterion, points, weight, what it read)]}}."""
    smallest = min((_lines(a) for a in attempts if _lines(a)), default=0)
    out = {}
    for attempt in attempts:
        rows = []
        passed, total = int(attempt.get("contract_passed") or 0), int(attempt.get("contract_total") or 0)
        share = passed / total if total else 0.0
        rows.append(("contract", share * WEIGHTS["contract"], WEIGHTS["contract"], f"{passed}/{total} acceptance checks pass"))
        verdict = str(attempt.get("review") or "none")
        rows.append(("review", _REVIEW.get(verdict, 0.0) * WEIGHTS["review"], WEIGHTS["review"], f"review: {verdict}"))
        changed = [str(p) for p in attempt.get("paths") or []]
        named = paths if paths is not None else attempt.get("ticket_paths")
        inside = not named or all(any(p == n or p.startswith(n.rstrip("/") + "/") for n in named) for p in changed)
        rows.append(("scope", WEIGHTS["scope"] if inside else 0.0, WEIGHTS["scope"],
                     "within the ticket's paths" if inside else "outside the ticket's paths"))
        protected = bool(attempt.get("protected_changed"))
        rows.append(("protected", 0.0 if protected else WEIGHTS["protected"], WEIGHTS["protected"],
                     "touches a protected file" if protected else "no protected file touched"))
        lines = _lines(attempt)
        rows.append(("size", (smallest / lines if lines else 0.0) * WEIGHTS["size"], WEIGHTS["size"], f"{lines} changed lines"))
        out[attempt["id"]] = {"total": round(sum(r[1] for r in rows), 2), "rows": rows}
    return out


def select(survivors: list[dict], paths: list[str] | None = None) -> dict:
    """{"chosen": attempt or None, "escalate": why or "", "grades": ...}."""
    grades = grade(survivors, paths)
    if not survivors:
        return {"chosen": None, "escalate": "no attempt survived pruning", "grades": grades}
    ranked = sorted(survivors, key=lambda a: grades[a["id"]]["total"], reverse=True)
    top = ranked[0]
    close = [a for a in ranked[1:] if a["diff"] != top["diff"] and grades[top["id"]]["total"] - grades[a["id"]]["total"] < MARGIN]
    if close:
        names = ", ".join(f"{a['id']} {a.get('family') or '?'} {grades[a['id']]['total']:g}" for a in [top] + close)
        return {"chosen": None, "escalate": f"attempts disagree ({names}, within {MARGIN:g} of each other)", "grades": grades}
    return {"chosen": top, "escalate": "", "grades": grades}


def _ref(ticket: dict) -> str:
    return f"{ticket.get('repo') or '?'}#{ticket.get('issue') or '?'}"


def process(tickets: list[dict], log, wanted: int = DEFAULT_ATTEMPTS) -> list[dict]:
    """Plan, prune, grade and pick for each ticket; `log(line)` gets every
    step. A ticket's own `room` and `wanted` win over the defaults (None or
    absent means the default). Returns one result per ticket: {"ticket",
    "attempts", "chosen", "escalate", "skipped"}."""
    results = []
    for ticket in tickets:
        ref = _ref(ticket)
        taken, why = eligible(ticket)
        if not taken:
            log(f"{ref}: skipped: {why}")
            results.append({"ticket": ref, "attempts": [], "chosen": None, "escalate": "", "skipped": why})
            continue
        own = ticket.get("wanted")
        attempts, waits = plan(ticket.get("room"), wanted if own is None else own)
        if waits:
            log(f"{ref}: {why}; {waits}")
            results.append({"ticket": ref, "attempts": [], "chosen": None, "escalate": "", "skipped": waits})
            continue
        log(f"{ref}: {why}: {summary(attempts)}")
        done = {str(a.get("id")): a for a in ticket.get("attempts") or [] if isinstance(a, dict)}
        if not done:
            log(f"{ref}: no attempt has finished yet; nothing to choose")
            results.append({"ticket": ref, "attempts": attempts, "chosen": None, "escalate": "", "skipped": ""})
            continue
        missing = [planned for planned in attempts if planned["id"] not in done]
        if missing:
            names = ", ".join(f"{a['id']} {a['family']} ({a['harness']})" for a in missing)
            log(f"{ref}: waiting for {names}; nothing is pruned or chosen until every planned attempt has reported")
            results.append({"ticket": ref, "attempts": attempts, "chosen": None, "escalate": "", "skipped": ""})
            continue
        ran = [dict(done[planned["id"]], id=planned["id"], family=planned["family"]) for planned in attempts]
        survivors, dropped = prune(ran)
        for attempt, reason in dropped:
            log(f"  pruned {attempt['id']} {attempt['family']}: {reason}")
        picked = select(survivors, ticket.get("paths"))
        for attempt in survivors:
            g = picked["grades"][attempt["id"]]
            rows = "; ".join(f"{name} {points:g}/{weight:g} ({what})" for name, points, weight, what in g["rows"])
            log(f"  rubric {attempt['id']} {attempt['family']}: {g['total']:g}/{RUBRIC_MAX:g}: {rows}")
        if picked["chosen"] is not None:
            chosen = picked["chosen"]
            log(f"{ref}: chosen: {chosen['id']} {chosen['family']} ({HARNESS[chosen['family']]}), {CHOSEN_BY}")
        else:
            log(f"{ref}: escalate: {picked['escalate']}; nothing chosen, VECTOR decides")
        results.append({"ticket": ref, "attempts": attempts, "chosen": picked["chosen"] and picked["chosen"]["id"],
                        "escalate": picked["escalate"], "skipped": ""})
    return results
