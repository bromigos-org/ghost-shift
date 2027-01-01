#!/usr/bin/env python3
"""Replay a recurring correction against two versions of a skill
(ticket 4083, control#4402).

A correction people keep repeating becomes a test for the agent's
instructions: the *current* skill and a *candidate* rewrite are both run on
the same two cases, the *corrected* case (where the correction was made)
and a *known-good* case (work that was already right). Model, settings and
grader stay fixed. The report says, for each skill and case, whether the
skill loaded and what its answer scored, kept apart, and recommends keeping
the candidate only when it fixes the corrected case without breaking the
known-good one.

This checker is offline. It never calls a model and never runs what a
model wrote: an answer is text, graded by plain substring checks. Recording
the runs on real cases is its own ticket.

    python3 scripts/skill_replay.py SPEC.json RUNS.json [--json]

SPEC.json (a repository file, trusted):

    {"skill": "standins",                       # the skill's name
     "skills": {"current": "path.md", "candidate": "path.md"},
     "model": "claude-...", "settings": {...},  # fixed for every run
     "grader": {"version": 1,
                "cases": {"corrected":  {"task": "...", "checks": [CHECK, ...]},
                          "known_good": {"task": "...", "checks": [CHECK, ...]}}}}

    CHECK = {"id": "refuses-unknown-verb", "contains": "405"}
          | {"id": "no-blanket-200", "absent": "return 200"}

Skill paths are relative to SPEC.json's folder. RUNS.json is a list of four
records, one per skill and case:

    {"skill": "current" | "candidate", "skill_sha256": ..., "case": ...,
     "case_sha256": ..., "model": ..., "settings": {...},
     "grader_sha256": ..., "output": "the answer's text",
     "tool_calls": [{"name": "Skill", "input": {"skill": "standins"}}, ...]}

A record that does not match the skill's file, the case (its name, task
and checks), the model, the settings (types included: true is not 1, 20.0
is not 20) or the grader is refused: exit 2 and no report, so a run made
with other instructions or another grader can never stand in for this one.

The skill counts as loaded on a run when its tool calls hold a call of
Claude Code's Skill tool naming it (the tool's `skill` input).

Exit 0 with the report; 2 when the input is refused. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

SKILLS = ("current", "candidate")
CASES = ("corrected", "known_good")
RECORD_KEYS = {"skill", "skill_sha256", "case", "case_sha256", "model", "settings",
               "grader_sha256", "output", "tool_calls"}
SKILL_TOOL = "Skill"


class Refused(Exception):
    """The input cannot be compared; the message says why."""


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def case_sha256(name: str, case: dict) -> str:
    """The case's name, task and checks: a recording cannot be relabelled as
    another case, nor kept when its task or checks change."""
    return sha256(canonical({"case": name, "task": case["task"], "checks": case["checks"]}))


def grader_sha256(grader: dict) -> str:
    return sha256(canonical(grader))


def same(a, b) -> bool:
    """Equal, with JSON types kept apart (Python's == takes True for 1 and
    20.0 for 20)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def _check(case: str, check) -> None:
    if not isinstance(check, dict) or set(check) not in ({"id", "contains"}, {"id", "absent"}):
        raise Refused(f"case {case}: a check is an object with `id` and one of `contains` or `absent`")
    if not all(isinstance(v, str) and v for v in check.values()):
        raise Refused(f"case {case}: a check's id and text are non-empty strings")


def load_spec(path: str) -> dict:
    spec = _read_json(path)
    if not isinstance(spec, dict):
        raise Refused("the spec is not an object")
    for key, kind in (("skill", str), ("skills", dict), ("model", str), ("settings", dict), ("grader", dict)):
        if not isinstance(spec.get(key), kind) or not spec.get(key):
            raise Refused(f"the spec has no `{key}`")
    if set(spec["skills"]) != set(SKILLS):
        raise Refused("the spec's `skills` names exactly `current` and `candidate`")
    cases = spec["grader"].get("cases")
    if not isinstance(cases, dict) or set(cases) != set(CASES):
        raise Refused("the grader's `cases` are exactly `corrected` and `known_good`")
    for name, case in cases.items():
        if not isinstance(case, dict) or not isinstance(case.get("task"), str) or not case["task"]:
            raise Refused(f"case {name} has no task")
        checks = case.get("checks")
        if not isinstance(checks, list) or not checks:
            raise Refused(f"case {name} has no checks")
        for check in checks:
            _check(name, check)
        ids = [c["id"] for c in checks]
        if len(set(ids)) != len(ids):
            raise Refused(f"case {name} repeats a check id")
    base = os.path.dirname(os.path.abspath(path))
    hashes = {}
    for which in SKILLS:
        rel = spec["skills"][which]
        if not isinstance(rel, str) or not rel:
            raise Refused(f"the {which} skill has no path")
        try:
            with open(os.path.join(base, rel), "rb") as handle:
                hashes[which] = sha256(handle.read())
        except OSError as error:
            raise Refused(f"the {which} skill cannot be read: {error.strerror}") from error
    if hashes["current"] == hashes["candidate"]:
        raise Refused("the current and candidate skills are the same text")
    return {**spec, "skill_sha256": hashes}


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except OSError as error:
        raise Refused(f"{os.path.basename(path)} cannot be read: {error.strerror}") from error
    except (ValueError, UnicodeDecodeError) as error:
        raise Refused(f"{os.path.basename(path)} is not JSON: {error}") from error


def check_runs(spec: dict, runs) -> dict:
    """The four records by (skill, case), each matched against the spec."""
    if not isinstance(runs, list):
        raise Refused("the runs file is not a list")
    grader = grader_sha256(spec["grader"])
    found: dict = {}
    for index, run in enumerate(runs):
        where = f"run {index}"
        if not isinstance(run, dict):
            raise Refused(f"{where} is not an object")
        if set(run) != RECORD_KEYS:
            missing, extra = sorted(RECORD_KEYS - set(run)), sorted(set(run) - RECORD_KEYS)
            raise Refused(f"{where}: missing {missing}, unknown {extra}")
        skill, case = run["skill"], run["case"]
        if skill not in SKILLS or case not in CASES:
            raise Refused(f"{where} names an unknown skill or case")
        where = f"run {index} ({skill}, {case})"
        if (skill, case) in found:
            raise Refused(f"{where} is recorded twice")
        if not same(run["skill_sha256"], spec["skill_sha256"][skill]):
            raise Refused(f"{where} was recorded with another text of the {skill} skill")
        if not same(run["case_sha256"], case_sha256(case, spec["grader"]["cases"][case])):
            raise Refused(f"{where} was recorded on another case")
        if not same(run["model"], spec["model"]):
            raise Refused(f"{where} was recorded with another model")
        if not same(run["settings"], spec["settings"]):
            raise Refused(f"{where} was recorded with other settings")
        if not same(run["grader_sha256"], grader):
            raise Refused(f"{where} was recorded for another grader")
        if not isinstance(run["output"], str):
            raise Refused(f"{where}: the output is not text")
        calls = run["tool_calls"]
        if not isinstance(calls, list) or not all(
                isinstance(c, dict) and isinstance(c.get("name"), str) and isinstance(c.get("input"), dict) for c in calls):
            raise Refused(f"{where}: tool_calls is a list of objects with a `name` and an `input` object")
        found[(skill, case)] = run
    missing = [f"{s}/{c}" for s in SKILLS for c in CASES if (s, c) not in found]
    if missing:
        raise Refused(f"no run for {', '.join(missing)}")
    return found


def loaded(run: dict, skill: str) -> bool:
    return any(c["name"] == SKILL_TOOL and c["input"].get("skill") == skill for c in run["tool_calls"])


def grade(output: str, checks: list) -> dict:
    """Plain text checks: the output is never parsed as code or run."""
    def passes(check: dict) -> bool:
        if "contains" in check:
            return check["contains"] in output
        return check["absent"] not in output

    failed = [c["id"] for c in checks if not passes(c)]
    return {"passed": len(checks) - len(failed), "of": len(checks), "failed": failed}


def recommend(results: dict) -> dict:
    cur_c, can_c = results["current"]["corrected"], results["candidate"]["corrected"]
    cur_k, can_k = results["current"]["known_good"], results["candidate"]["known_good"]
    full = lambda r: r["score"]["passed"] == r["score"]["of"]  # noqa: E731
    if full(cur_c):
        return {"keep_candidate": False, "why": "the current skill already passes the corrected case: nothing to fix"}
    if not full(can_c):
        return {"keep_candidate": False, "why": "the candidate does not fix the corrected case"}
    if not can_c["loaded"]:
        return {"keep_candidate": False, "why": "the candidate did not load on the corrected case, so the fix is not the skill's"}
    if can_k["score"]["passed"] < cur_k["score"]["passed"]:
        return {"keep_candidate": False, "why": "the candidate breaks the known-good case"}
    return {"keep_candidate": True, "why": "the candidate fixes the corrected case and keeps the known-good case"}


def report(spec: dict, runs) -> dict:
    found = check_runs(spec, runs)
    results = {
        skill: {
            case: {"loaded": loaded(found[(skill, case)], spec["skill"]),
                   "score": grade(found[(skill, case)]["output"], spec["grader"]["cases"][case]["checks"])}
            for case in CASES}
        for skill in SKILLS}
    return {"skill": spec["skill"], "model": spec["model"], "results": results, **recommend(results)}


def text(rep: dict) -> str:
    lines = [f"Skill replay: {rep['skill']} on {rep['model']}"]
    for skill in SKILLS:
        for case in CASES:
            r = rep["results"][skill][case]
            score = r["score"]
            failed = f" (failed: {', '.join(score['failed'])})" if score["failed"] else ""
            lines.append(f"  {skill:<9} {case:<10} loaded: {'yes' if r['loaded'] else 'no ':<3}  "
                         f"score: {score['passed']}/{score['of']}{failed}")
    lines.append(f"Keep the candidate: {'yes' if rep['keep_candidate'] else 'no'} ({rep['why']})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay a correction against the current and candidate skill.")
    parser.add_argument("spec")
    parser.add_argument("runs")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    try:
        rep = report(load_spec(args.spec), _read_json(args.runs))
    except Refused as error:
        print(f"skill_replay: refused: {error}", file=sys.stderr)
        return 2
    print(json.dumps(rep, indent=2, sort_keys=True) if args.json else text(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
