"""What became of the plans the reviewer passed (2026-12-17; docs/schedules.md,
"A second opinion on plans").

The lead writes a big ticket's plan on GPT, and GPT-6.2 Astra reviews it: the
one named exception to the rule that a reviewer is of another family than the
writer (lab-infra helm/lead/tests/test_family_rule.py). Flaws planted in plans
showed Astra catches most of what can be planted. They cannot show what two GPT
models would both overlook; only what happens to the tickets can.

So a model of another family (business.yml `review.plan_second_model`) is asked
about each reviewed plan too, once, by the experiments job, with the lead's own
prompt. Its answer changes nothing and nobody waits for it: a line in the
`Planted defects` ledger. A plan Astra passed and the other objected to is where
a shared blind spot would be. `compare` sets how those tickets went against the
ones both passed, and, once reviewers of two families have each passed enough
plans themselves, one family's against the other's. The shift doctor's weekly
`routing_evidence` files the ticket.

Pure functions over the ledgers' parsed lines. Standard library only.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from . import markers

DAYS = 90               # few big tickets: about twenty plans a month
SETTLE_DAYS = 5         # a ticket not merged this long after its plan has failed so far
MANY_ATTEMPTS = 3       # this many attempts after its plan is rework (two is usual here)
MIN_OBJECTED = 5        # plans passed by the reviewer that the other objected to, settled
MIN_PASSED = 5          # plans both passed, settled
MIN_FAMILY = 10         # plans each of two families passed as the reviewer, settled
GAP = 0.20              # the share that went badly, one over the other by this much
PER_RUN = 4
VERDICTS = ("agree", "disagree")
_KEY = re.compile(r"plan/[A-Za-z0-9._-]{1,100}/[0-9]{1,9}/[0-9TZ]{1,20}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_LINE = re.compile(rf"\A<!-- agent-plan-second key=({_KEY.pattern}) model=({_MODEL.pattern}) verdict=(agree|disagree) run=([0-9]{{1,15}}) -->")
_RECEIPT = "Plan receipt. The size check found this big enough to plan first"


def plans(split_lines: list[dict]) -> list[dict]:
    """The reviewed plans of the Split ledger (sizecheck.lines), oldest first:
    {key, repo, issue, at, done_when, model, verdict}."""
    out = []
    for line in split_lines:
        block = line.get("block") or {}
        trial = block.get("trial") or {}
        if line.get("rule") == "plan.in" and line.get("at") is not None and trial.get("verdict") in VERDICTS:
            out.append({"key": line["key"], "repo": line["repo"], "issue": int(line["issue"]), "at": line["at"], "done_when": str(block.get("reason") or ""),
                        "model": str(trial.get("model") or ""), "verdict": trial["verdict"]})
    return sorted(out, key=lambda p: p["at"])


def comment(key: str, model: str, verdict: str, run: int) -> str:
    """The second opinion's line. Its reason is not kept: nothing reads it."""
    line = f"<!-- agent-plan-second key={key} model={model} verdict={verdict} run={int(run)} -->\n{key}: {model} would {'pass' if verdict == 'agree' else 'object to'} this plan."
    if not _LINE.match(line):
        raise ValueError("bad second opinion line")
    return line


def seconds(comments: list, author: str) -> dict:
    """{key: {model, verdict}} of the second opinions `author` wrote, the first for each plan."""
    out: dict = {}
    for entry in comments:
        match = _LINE.match(str(entry.get("body") or "")) if (entry.get("user") or {}).get("login") == author else None
        if match:
            out.setdefault(match.group(1), {"model": match.group(2), "verdict": match.group(3)})
    return out


def receipt(comments: list, done_when: str, authors) -> dict | None:
    """{plan, done_when} from the ticket's plan receipt (sizecheck.plan_words)
    whose definition of done is this plan's; None when it has none (a public
    ticket's plan that names something private is not written there)."""
    want = " ".join(done_when.split())
    for entry in comments:
        body = str(entry.get("body") or "")
        if (entry.get("user") or {}).get("login") not in authors or _RECEIPT not in body or "\n\nDone when: " not in body:
            continue
        head, _, rest = body.partition("\n\nDone when: ")
        said = " ".join(rest.split("\n", 1)[0].split())
        lines = [line[2:] if line.startswith("> ") else "" for line in head.splitlines() if line.startswith(">")]
        if lines and want and (said == want or said[:200] == want[:200]):
            return {"plan": "\n".join(lines).strip(), "done_when": said}
    return None


def due(found: list[dict], asked: dict, now: datetime, most: int = PER_RUN) -> list[dict]:
    """The plans to ask the second opinion about now: none asked before, newest first."""
    since = now - timedelta(days=DAYS)
    return [p for p in reversed(found) if p["key"] not in asked and p["at"] >= since][:max(0, most)]


def read_verdict(answer) -> str | None:
    """`agree` or `disagree` of an answer, whatever its reason's length."""
    raw = re.sub(r"\A```(?:json)?\s*|\s*```\Z", "", str(answer or "").strip())
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return data["verdict"] if isinstance(data, dict) and data.get("verdict") in VERDICTS else None


def went(plan: dict, runs: list[dict], merged: list[dict], now: datetime) -> str:
    """How the ticket went after its plan: `badly` (not merged SETTLE_DAYS
    on, or MANY_ATTEMPTS attempts or more before the merge), `well`, or ''
    while that is not settled."""
    mine = (plan["repo"], plan["issue"])
    landed = min((m["at"] for m in merged if (m["repo"], m["issue"]) == mine and m.get("at") and m["at"] >= plan["at"]), default=None)
    attempts = sum(1 for r in runs if r["kind"] == "start" and (r["repo"], r["issue"]) == mine and r.get("at") and plan["at"] <= r["at"]
                   and (landed is None or r["at"] <= landed))
    if attempts >= MANY_ATTEMPTS:
        return "badly"
    if landed is not None:
        return "well"
    return "badly" if attempts and now - plan["at"] >= timedelta(days=SETTLE_DAYS) else ""


def last_per_ticket(found: list[dict]) -> list[dict]:
    """A ticket planned again counts once, by its last plan."""
    return list({(p["repo"], p["issue"]): p for p in found}.values())


def _rate(results: list[str]) -> dict:
    bad = results.count("badly")
    return {"settled": len(results), "badly": bad, "share": bad / len(results) if results else None}


def compare(found: list[dict], asked: dict, runs: list[dict], merged: list[dict], families, now: datetime) -> dict:
    """{passed, both, objected, by_family, early}: settled tickets whose plan
    the reviewer passed, and of those the ones the second opinion passed and
    objected to, each with how many went badly; and the passed plans by the
    reviewer's family (`families`: model -> family)."""
    groups: dict = {"passed": [], "both": [], "objected": []}
    by_family: dict = {}
    for plan in last_per_ticket([p for p in found if p["at"] >= now - timedelta(days=DAYS)]):
        how = went(plan, runs, merged, now)
        if plan["verdict"] != "agree" or not how:
            continue
        groups["passed"].append(how)
        by_family.setdefault(families(plan["model"]) or "unknown", []).append(how)
        second = asked.get(plan["key"])
        if second:
            groups["both" if second["verdict"] == "agree" else "objected"].append(how)
    return {**{name: _rate(results) for name, results in groups.items()}, "by_family": {name: _rate(results) for name, results in sorted(by_family.items())}}


def beaten(found: dict) -> list[dict]:
    """In `routingwatch.beaten`'s shape: the reviewer's passed plans going worse
    where another family objected, or worse than another family's own."""
    out = []
    fix = ("lab-infra helm/lead `planReviewModel` and its named exception (helm/lead/tests/test_family_rule.py): read the tickets behind it, and "
           "give the seat to a reviewer of another family if the plans are what failed")
    both, objected = found.get("both") or {}, found.get("objected") or {}
    if (objected.get("settled", 0) >= MIN_OBJECTED and both.get("settled", 0) >= MIN_PASSED and objected["share"] - both["share"] >= GAP):
        out.append({"kind": "plan_blind_spot", "said": f"Of the plans the reviewer passed and another family objected to, {objected['badly']} of "
                    f"{objected['settled']} tickets went badly, against {both['badly']} of {both['settled']} where both passed", "fix": fix})
    sides = {name: side for name, side in (found.get("by_family") or {}).items() if side["settled"] >= MIN_FAMILY and name != "unknown"}
    for name, side in sides.items():
        best = min((other for other in sides if other != name), key=lambda other: sides[other]["share"], default=None)
        if best and side["share"] - sides[best]["share"] >= GAP:
            out.append({"kind": "plan_reviewer", "said": f"Tickets whose plan a {name} reviewer passed went badly in {side['badly']} of {side['settled']}, "
                        f"a {best} reviewer's in {sides[best]['badly']} of {sides[best]['settled']}", "fix": fix})
    return out


def summary(found: dict) -> list[str]:
    """The week's line. While there is too little to compare it says so: a check that cannot speak yet must not read as a pass."""
    passed, both, objected = (found.get(k) or _rate([]) for k in ("passed", "both", "objected"))
    if not passed["settled"]:
        return ["Plans the reviewer passed: none has settled yet, so nothing is known of how they turn out"]
    said = f"Plans the reviewer passed: {passed['badly']} of {passed['settled']} tickets went badly (not merged in {SETTLE_DAYS} days, or {MANY_ATTEMPTS} attempts or more)"
    said += f"; where another family objected {objected['badly']} of {objected['settled']}, where it passed them too {both['badly']} of {both['settled']}"
    if objected["settled"] < MIN_OBJECTED or both["settled"] < MIN_PASSED:
        said += f". Too few to compare yet ({MIN_OBJECTED} and {MIN_PASSED} are needed)"
    return [said]


def parse_key(key: str) -> tuple[str, int] | None:
    match = _KEY.fullmatch(str(key or ""))
    return (key.split("/")[1], int(key.split("/")[2])) if match else None


__all__ = ["plans", "comment", "seconds", "receipt", "due", "read_verdict", "went", "compare", "beaten", "summary", "parse_key", "markers"]
