"""A shadow replay of the cheap-draft route on small tickets (ticket 2565,
control#4356; after draftjudge.py).

The question it answers: had a cheaper model drafted the tickets the planner
already rates small, and a read-only judge of another family scored each
draft, would the drafts the judge kept have been the ones that merged? It is
a replay over recorded cases, never a live route:

- `sample` takes the tickets the planner's own rule calls small (the quick
  lane, `quicktrial.lane_of` on business.yml `writers.lanes`, the function
  the planner calls), in the order given, each ticket once, at most `cap`.
- `replay` scores each sampled case's recorded draft with draftjudge's
  `judge`, through a stand-in that returns the case's recorded judge answer
  (`recorded_judge`). The judge must be known to be of another family than
  the drafter (`verdict.other_family`, the rule a change's gate follows);
  otherwise the case is not judged.
- Each row reports the judge's score and whether it kept the draft, every
  call's tokens, each call's subscription quota use (`quota`) and the real
  change's outcome as recorded: merged, reverted after merging, or never
  merged.
- `table` sets kept and escalated drafts against those outcomes.

It reads only the cases it is given and the rate tables passed in. It asks
no model, reads no ledger, writes nothing, opens no connection and routes
nothing: no planner, Act or work-step code is imported (verdict.py, read for
`model_family`, brings the GitHub client module in with it, and nothing here
calls it). Anything unreadable in a case is reported on that case's row as
an error, never guessed.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Callable

from . import draftjudge, quicktrial, runcredit, usage
from .verdict import model_family, other_family

__all__ = ["QUICK", "CAP", "MAX_CAP", "OUTCOMES", "StubRefused", "rubric_id", "small", "sample", "recorded_judge", "tokens", "quota", "replay_case",
           "replay", "table", "render"]

QUICK = quicktrial.QUICK
CAP = 20                 # the original ticket's "at least 20 shadow pairs"
MAX_CAP = 200
OUTCOMES = ("merged", "reverted", "not_merged")
OUTCOME_WORDS = {"merged": "merged", "reverted": "reverted", "not_merged": "never merged"}
# Claude's quota is the account's seven-day window as its CLI reports it
# (usage.py: `utilization`, a fraction of the window).
CLAUDE_WINDOW = "seven_day"
# Copilot's quota is AI credits (1 credit is $0.01), as the gateway meters
# them: its spend counter times 100 (docs/copilot.md, "What the plan is" and
# the `copilot` check's `copilot_credits_month`). A call's record carries the
# gateway's count for it as `credits`; nothing here prices Copilot itself.
COPILOT_CREDITS = "credits"


def rubric_id(rubric) -> str:
    """The sha256 of a rubric's scale, as canonical JSON: what a judge's
    recording names as the rubric it was asked under."""
    return hashlib.sha256(json.dumps([list(line) for line in rubric], separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


class StubRefused(ValueError):
    """The recorded judge was asked something its recording is not an answer to."""


def small(item: dict, lanes) -> bool:
    """True when the planner's lane rule puts the ticket in the quick lane."""
    lane = quicktrial.lane_of(lanes, item if isinstance(item, dict) else {})
    return lane is not None and lane.name == QUICK


def _cap(cap) -> int:
    if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= MAX_CAP:
        raise ValueError(f"cap must be a whole number from 1 to {MAX_CAP}")
    return cap


def sample(cases: list, lanes, cap: int = CAP) -> list:
    """The cases whose ticket the planner rates small, in the given order,
    each ticket once (its first case), at most `cap`."""
    cap = _cap(cap)
    chosen, seen = [], set()
    for case in cases or []:
        if not isinstance(case, dict):
            continue
        ticket = case.get("ticket")
        if not isinstance(ticket, str) or not ticket or ticket in seen:
            continue
        if not small(case.get("item") or {}, lanes):
            continue
        seen.add(ticket)
        chosen.append(case)
        if len(chosen) >= cap:
            break
    return chosen


# What a judge recording holds, each field as a real call gives it. The real
# thing is a model call through draftjudge.judge's adapter (draftjudge.py
# `judge`: it returns (raw answer, usage), usage {model, input_tokens,
# output_tokens} as draftjudge `cost` reads it). A real answer is one piece
# of text (responses.py `response_text`, which raises NoAnswer for anything
# else); its token counts are whole numbers under 10**10, cached ones part of
# the input (responses.py `usage_of`). A Claude account's window reading is
# usage.py's {utilization} before and after; a Copilot call's `credits` is the
# gateway's count (docs/copilot.md), checked where it is read (`quota`).
RECORDING_FIELDS = {"model", "answer", "input_tokens", "cached_tokens", "output_tokens", "account", "window", "credits", "rubric_sha256"}
MAX_TOKENS = 10 ** 10


def recording_fault(recording) -> str | None:
    """Why a judge recording cannot be a real call's, or None when it can."""
    if not isinstance(recording, dict):
        return "it is not a record"
    unknown = sorted(set(recording) - RECORDING_FIELDS)
    if unknown:
        return f"unknown field {unknown[0]}"
    if not isinstance(recording.get("model"), str) or not recording["model"].strip():
        return "it names no model"
    if not isinstance(recording.get("answer"), str):
        return "its answer is not one piece of text"
    for key in ("input_tokens", "output_tokens", "cached_tokens"):
        if key not in recording and key == "cached_tokens":
            continue
        value = recording.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < MAX_TOKENS:
            return f"{key} is not a whole number of tokens"
    if recording.get("cached_tokens", 0) > recording["input_tokens"]:
        return "cached_tokens is more than input_tokens"
    if "account" in recording and (isinstance(recording["account"], bool) or not isinstance(recording["account"], int)):
        return "account is not an account number"
    if "window" in recording and not isinstance(recording["window"], dict):
        return "window is not a reading before and after"
    return None


def recorded_judge(recording: dict, diff: str) -> Callable[[str, tuple], tuple]:
    """A stand-in for the judge's model call: draftjudge.judge's adapter
    contract, `adapter(diff, RUBRIC) -> (raw answer, usage)`
    (draftjudge.py `judge`). It answers only the question it was recorded
    for, the case's own draft diff under the rubric it was recorded under,
    and refuses anything else, as a recording cannot answer a different
    question, and refuses a recording no real call could have made
    (`recording_fault`): the recording's `rubric_sha256` must be `rubric_id` of the
    rubric it is asked under (today's draftjudge.RUBRIC), so a recording made
    under an earlier scale is never shown as today's judgement. Its
    usage carries the judge's model and token counts as recorded; draftjudge
    reads the raw answer as untrusted text, as for a live call."""
    def adapter(asked: str, rubric: tuple) -> tuple:
        fault = recording_fault(recording)
        if fault:
            raise StubRefused(f"the judge recording is not a recording of a real call: {fault}")
        if asked != diff:
            raise StubRefused("the recorded judge answer is for another diff")
        if rubric != draftjudge.RUBRIC or recording.get("rubric_sha256") != rubric_id(rubric):
            raise StubRefused("the recorded judge answer was not recorded under today's rubric")
        return recording.get("answer"), {"model": recording.get("model"), "input_tokens": recording.get("input_tokens"),
                                         "output_tokens": recording.get("output_tokens")}
    return adapter


def _count(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def tokens(call: dict) -> dict | None:
    """A call's tokens as {input, cached, output}; input counts the cached
    part, as runcredit.tokens_of states them. None when any count is
    missing or not a whole non-negative number, or cached exceeds input."""
    counts = {key: _count(call.get(f"{key}_tokens", 0 if key == "cached" else None)) for key in ("input", "cached", "output")}
    if None in counts.values() or counts["cached"] > counts["input"]:
        return None
    return counts


def _utilization(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return float(value) if 0 <= value <= usage.MAX_UTILIZATION else None


def quota(call: dict, families: dict, credits: dict) -> dict:
    """One call's subscription quota use: {plan, unit, used}, `used` None
    when it cannot be measured from what was recorded.

    - ChatGPT plan: credits, from the call's tokens at the plan's credits per
      million (data/routing-costs.json `chatgpt_credits_per_million`:
      [input, cached input, output]), as routingcost.spent prices them.
    - Claude: the share of the account's seven-day window the call took, its
      `utilization` after the call less before it (usage.py). Other runs on
      the same account in that time are counted too: an upper bound.
    - Lab: nothing (the lab's models draw on no subscription).
    - Copilot: AI credits, the gateway's count for the call as recorded
      (`credits`, COPILOT_CREDITS): a finite number, zero or more.
    - Anything else: not measured here."""
    model = str(call.get("model") or "")
    family = model_family(model, families)
    plan = runcredit.plan_of(family, call.get("account") if isinstance(call.get("account"), int) else None, model, families)
    counts = tokens(call)
    if plan == "Lab":
        return {"plan": plan, "unit": "none", "used": 0}
    if plan == "ChatGPT plan":
        price = (credits or {}).get(model)
        if counts is None or not isinstance(price, (list, tuple)) or len(price) != 3:
            return {"plan": plan, "unit": "credits", "used": None}
        plain, cached, output = price
        fresh = counts["input"] - counts["cached"]
        return {"plan": plan, "unit": "credits", "used": round((fresh * plain + counts["cached"] * cached + counts["output"] * output) / 1e6, 4)}
    if plan.startswith("Claude"):
        window = call.get("window") if isinstance(call.get("window"), dict) else {}
        before, after = _utilization(window.get("before")), _utilization(window.get("after"))
        used = round(after - before, 6) if before is not None and after is not None and after >= before else None
        return {"plan": plan, "unit": f"{CLAUDE_WINDOW} window", "used": used}
    if plan == "Copilot":
        spent = call.get(COPILOT_CREDITS)
        ok = not isinstance(spent, bool) and isinstance(spent, (int, float)) and math.isfinite(spent) and spent >= 0
        return {"plan": plan, "unit": "credits", "used": round(float(spent), 4) if ok else None}
    return {"plan": plan, "unit": "unmeasured", "used": None}


def replay_case(case: dict, families: dict, credits: dict) -> dict:
    """One case's row. The draft and the judge are the case's recordings;
    nothing is asked, pushed or routed."""
    ticket = case.get("ticket")
    draft = case.get("draft") if isinstance(case.get("draft"), dict) else {}
    recording = case.get("judge") if isinstance(case.get("judge"), dict) else {}
    outcome = case.get("outcome")
    draft_model, judge_model = str(draft.get("model") or ""), str(recording.get("model") or "")
    draft_family = model_family(draft_model, families)
    row = {"ticket": ticket, "outcome": outcome if outcome in OUTCOMES else None,
           "draft": {"model": draft_model, "family": draft_family, "tokens": tokens(draft), "quota": quota(draft, families, credits)},
           "judge": {"model": judge_model, "family": model_family(judge_model, families), "tokens": None, "quota": None},
           "score": None, "kept": None, "reason": "", "error": None}
    if row["outcome"] is None:
        row["error"] = f"outcome must be one of {', '.join(OUTCOMES)}"
        return row
    if draft_family == "unknown" or not other_family(judge_model, draft_family, families):
        row["error"] = "the judge is not known to be of another family than the drafter: not judged"
        return row
    diff = draft.get("diff")
    try:
        verdict = draftjudge.judge(diff, recorded_judge(recording, diff))
    except StubRefused as refused:
        row["error"] = str(refused)
        return row
    row.update(score=verdict.score, kept=not verdict.escalate, reason=verdict.reason)
    if verdict.usage is not None:
        row["judge"].update(tokens=tokens(recording), quota=quota(recording, families, credits))
    return row


def replay(cases: list, lanes, families: dict, credits: dict, cap: int = CAP) -> dict:
    """The capped sample's rows and the table of kept drafts against outcomes."""
    rows = [replay_case(case, families, credits) for case in sample(cases, lanes, cap)]
    return {"cap": cap, "sampled": len(rows), "rows": rows, "table": table(rows)}


def table(rows: list) -> dict:
    """Judged rows counted by the judge's decision (kept or escalated)
    against the real outcome; rows with an error are counted apart."""
    counts = {decision: {outcome: 0 for outcome in OUTCOMES} for decision in ("kept", "escalated")}
    errors = 0
    for row in rows:
        if row.get("error") or row.get("kept") is None:
            errors += 1
            continue
        counts["kept" if row["kept"] else "escalated"][row["outcome"]] += 1
    return {**counts, "not_judged": errors}


def _number(value) -> str:
    return "-" if value is None else f"{value:g}"


def render(result: dict) -> str:
    """The report as plain text: one line per ticket, then the table."""
    lines = [f"Shadow drafts on small tickets: {result['sampled']} sampled (cap {result['cap']})", ""]
    for row in result["rows"]:
        score = f"score {row['score']}" if row["score"] is not None else ("not judged" if row["kept"] is None else "no readable score")
        decision = "" if row["kept"] is None else ("kept" if row["kept"] else "escalated")
        parts = [str(row["ticket"]), score]
        if decision:
            parts.append(decision)
        for role in ("draft", "judge"):
            call = row[role]
            counted = call["tokens"]
            spent = call["quota"]
            words = f"{role} {call['model'] or '-'}"
            words += " tokens -" if counted is None else f" tokens {counted['input']} in/{counted['output']} out"
            if spent is not None:
                words += f", {spent['plan']} {_number(spent['used'])} {spent['unit']}"
            parts.append(words)
        parts.append(OUTCOME_WORDS.get(row["outcome"], "outcome unknown"))
        if row["error"]:
            parts.append(f"error: {row['error']}")
        lines.append(" | ".join(parts))
    counts = result["table"]
    lines += ["", "| Judge | Merged | Reverted | Never merged |", "| --- | --- | --- | --- |"]
    for decision, words in (("kept", "Kept"), ("escalated", "Escalated")):
        lines.append(f"| {words} | " + " | ".join(str(counts[decision][o]) for o in OUTCOMES) + " |")
    lines.append(f"Not judged: {counts['not_judged']}")
    return "\n".join(lines)
