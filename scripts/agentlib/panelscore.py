"""One frozen reviewer against a panel's majority, on the same labeled
cases (ticket 2459, the rest of control#2758 / ticket 1887;
scripts/panel_replay.py).

A replay asks each pinned model once per case, with one pinned rubric (the
prompt's fingerprint is kept with the answers), and keeps every answer in an
answers file. This module scores that file by code: the single reviewer's
verdict and the panel's majority are each scored against the cases' known
outcomes (agentlib/replaycases.py `expected`, `score`), on exactly the same
cases. A case either side has no verdict for is left out of both, and
listed.

The panel's verdict is a strict majority of the whole panel: with three
members, two that agree decide, whether or not the third answered. A tie, or
too few answers to make a majority, is no verdict.

Nothing here asks a model or changes the review gate. Standard library only.
"""

from __future__ import annotations

import re

from agentlib import replaycases

__all__ = ["SCHEMA", "VERDICTS", "majority", "check", "score", "scorecard"]

SCHEMA = 1
VERDICTS = ("approve", "request_changes")
ANSWERS = VERDICTS + ("unavailable",)
SETS = ("regression", "capability")


def majority(votes: list[str], size: int) -> str:
    """The panel's verdict from its members' `votes`: the verdict more than
    half of all `size` members gave, else `unavailable`."""
    for said in VERDICTS:
        if sum(1 for v in votes if v == said) * 2 > size:
            return said
    return "unavailable"


def check(data) -> list[str]:
    """What is wrong with an answers file, in words; [] when it can be scored."""
    if not isinstance(data, dict):
        return ["the answers file is not one JSON object"]
    problems = []
    if data.get("schema") != SCHEMA:
        problems.append(f"schema must be {SCHEMA}")
    single, panel = data.get("single"), data.get("panel")
    if not isinstance(single, str) or not single:
        problems.append("`single` must name the one frozen reviewer's model")
    if not isinstance(panel, list) or len(panel) < 2 or any(not isinstance(m, str) or not m for m in panel) or len(set(panel)) != len(panel):
        problems.append("`panel` must name at least two distinct models")
        panel = []
    fingerprint = data.get("prompt_sha256", "")
    if not isinstance(fingerprint, str) or (fingerprint and not re.fullmatch(r"[0-9a-f]{64}", fingerprint)):
        problems.append("`prompt_sha256` must be the rubric's sha256 as 64 lowercase hex digits, or empty")
    cases, answers = data.get("cases"), data.get("answers")
    if not isinstance(cases, list) or not cases:
        problems.append("`cases` must list at least one labeled case")
        cases = []
    if not isinstance(answers, dict):
        problems.append("`answers` must map each case's id to each model's verdict")
        answers = {}
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or case.get("set") not in SETS:
            problems.append(f"a case needs an id and a set of {' or '.join(SETS)}: {case!r:.80}")
            continue
        if case["id"] in seen:
            problems.append(f"case {case['id']} is listed twice")
        seen.add(case["id"])
        said = answers.get(case["id"])
        if not isinstance(said, dict):
            problems.append(f"case {case['id']} has no answers")
            continue
        for model in ([single] if isinstance(single, str) and single else []) + list(panel):
            if said.get(model) not in ANSWERS:
                problems.append(f"case {case['id']}: {model}'s answer must be one of {', '.join(ANSWERS)}, not {said.get(model)!r}")
    for extra in sorted(set(answers) - seen):
        problems.append(f"answers for {extra}, which is not a listed case")
    return problems


def score(data: dict) -> dict:
    """{single, panel, cases, left_out}: each side's replaycases.score on
    the same cases (those both have a verdict for), and the ids left out.
    `data` must pass `check`."""
    single, panel = data["single"], list(data["panel"])
    mine, ours, kept, left_out = {}, {}, [], []
    for case in data["cases"]:
        said = data["answers"][case["id"]]
        alone = said[single]
        together = majority([said[m] for m in panel], len(panel))
        if alone in VERDICTS and together in VERDICTS:
            mine[case["id"]], ours[case["id"]] = alone, together
            kept.append(case)
        else:
            left_out.append(case["id"])
    return {"single": replaycases.score(kept, mine), "panel": replaycases.score(kept, ours), "cases": len(kept), "left_out": left_out}


def _rate(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "no cases"


def scorecard(data: dict, scored: dict) -> str:
    """The comparison in words: both accuracy scores on the same cases, or
    that there is no comparison when no case has a verdict from both sides."""
    one, many = scored["single"], scored["panel"]
    if not scored["cases"]:
        return (f"No comparison: none of the {len(scored['left_out'])} case(s) has a verdict from both the single reviewer "
                f"({data['single']}) and the panel's majority ({', '.join(data['panel'])}).")
    lines = [f"Replayed {scored['cases']} labeled case(s) on both sides; {len(scored['left_out'])} left out (no verdict from one side)"
             + (f": {', '.join(scored['left_out'])}." if scored["left_out"] else "."),
             f"single reviewer ({data['single']}): {one['right']} of {one['answered']} right ({_rate(one['right'], one['answered'])})",
             f"panel majority ({', '.join(data['panel'])}): {many['right']} of {many['answered']} right ({_rate(many['right'], many['answered'])})"]
    if one["second"] or many["second"]:
        lines.append(f"agreed with the second reviewer: single {one['second_agreed']} of {one['second']}, panel {many['second_agreed']} of {many['second']}")
    if one["right"] > many["right"]:
        lines.append("The single reviewer got more cases right than the panel's majority.")
    elif one["right"] < many["right"]:
        lines.append("The panel's majority got more cases right than the single reviewer.")
    else:
        lines.append("The single reviewer and the panel's majority got the same number of cases right.")
    if data.get("prompt_sha256"):
        lines.append(f"Rubric: prompts/review.md at sha256 {data['prompt_sha256'][:12]}.")
    return "\n".join(lines)
