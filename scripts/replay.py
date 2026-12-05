#!/usr/bin/env python3
"""The replay suite's cases from real tickets (the related change; agentlib/replaycases.py).

    CONTROL_TOKEN=... python3 scripts/replay.py cases [--days 30] [--json]

Reads this repository's Runs and Reviews ledgers (read only) and lists the
cases: each ticket a ghost's change was merged for, with where it started,
what the reviewers said and whether it was a regression case (merged with
no request for changes) or a capability case (merged after corrections).

    CONTROL_TOKEN=... GH_TOKEN=... REVIEW_GATEWAY_KEY=... \
        python3 scripts/replay.py score --prompt <candidate review.md> [--limit 20]

Scores a candidate gate prompt against the cases before it merges: the gate
is asked again, through the gateway as in a review, on each case's commit
(a regression case's merged commit, a capability case's first reviewed
one), once with today's prompts/review.md and once with the candidate, and
each answer is scored against the case's known outcome and against the
second reviewer where it judged the same commit. Exit 1 when the candidate
scores worse than today's prompt: the change's own check refuses it.

    CONTROL_TOKEN=... GH_TOKEN=... REVIEW_GATEWAY_KEY=... \
        python3 scripts/replay.py experiment --issue <number>

Scores one experiment ticket of this repository (agentlib/experiments.py,
the related change) as the `experiments` job does, and prints its scorecard: exit 0
when it would be kept, 1 when dropped. By hand; the job writes the ledger.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, experiments, markers, measures, planner, prompts, replaycases, runtime, standins, verdict  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402


def read_cases(cfg, gh, now, days: int) -> list[dict]:
    run_comments = runtime.ledger_comments(gh, cfg, planner.RUNS_TITLE, now)
    review_comments = runtime.ledger_comments(gh, cfg, planner.REVIEWS_TITLE, now)
    return replaycases.cases(markers.merged_entries(run_comments, ACTIONS_BOT), markers.ledger_entries(review_comments, ACTIONS_BOT),
                             markers.run_entries(run_comments, ACTIONS_BOT), markers.contracts(review_comments, ACTIONS_BOT), now, days)


MAX_DIFF_CHARS = 200_000
MEASURE_DIFF_CHARS = 60_000


def materials(gh, org: str, case: dict) -> dict | None:
    """What the gate is shown for a case: the issue, and the change from the
    base it was reviewed against to the commit (GitHub's compare, the
    patches as one diff); None when GitHub cannot give them."""
    base, commit, _wanted = replaycases.expected(case)
    if not base or not commit:
        return None
    try:
        issue = gh.issue(org, case["repo"], case["issue"]) or {}
        compared = gh.get(f"repos/{org}/{case['repo']}/compare/{base}...{commit}") or {}
    except Exception:  # noqa: BLE001 - a case that cannot be read is left out, said in the scorecard
        return None
    diff = "".join(f"diff --git a/{f.get('filename')} b/{f.get('filename')}\n{f.get('patch') or ''}\n" for f in compared.get("files") or [])
    return {"title": issue.get("title") or "", "body": issue.get("body") or "", "diff": diff[:MAX_DIFF_CHARS],
            "changed": sorted({f.get("filename") for f in compared.get("files") or [] if f.get("filename")})}


def ask_gate(cfg, case: dict, found: dict, template: str, key: str) -> str:
    """The gate's verdict on one case with `template` as its rubric:
    approve, request_changes or unavailable."""
    import review as reviewing

    real = prompts.load_template
    prompts.load_template = lambda name: template if name == "review.md" else real(name)
    try:
        text = reviewing.build_prompt(cfg, case["repo"], f"Replay of {case['id']}.", f"#{case['issue']}", "", "", found["title"], found["body"],
                                      found["diff"], [], changed=found["changed"])
        status, note, answer = reviewing.gate_review(cfg, text, key)
    finally:
        prompts.load_template = real
    if status != "ok":
        return "unavailable"
    result = verdict.evaluate(answer, status, note, changed=found["changed"])
    return result["verdict"] if result["verdict"] in ("approve", "request_changes") else "unavailable"


def score_candidate(cfg, gh, cases: list[dict], candidate: str, key: str, ask=ask_gate) -> tuple[dict, dict, list]:
    """(today's score, the candidate's, the cases left out)."""
    today = prompts.load_template("review.md")
    base_verdicts, cand_verdicts, left_out = {}, {}, []
    for case in cases:
        found = materials(gh, cfg.org, case)
        if found is None:
            left_out.append(case["id"])
            continue
        base_verdicts[case["id"]] = ask(cfg, case, found, today, key)
        cand_verdicts[case["id"]] = ask(cfg, case, found, candidate, key)
    kept = [c for c in cases if c["id"] not in left_out]
    return replaycases.score(kept, base_verdicts), replaycases.score(kept, cand_verdicts), left_out


def experiment_inputs(cfg, control, gh, now, issues: list[dict], ledger: list[dict], today: str, most: int = experiments.MAX_PER_RUN) -> list[dict]:
    """What the experiments job scores this run (its `_experiments.json`):
    the open experiment tickets of this repository whose version has no
    ledger line yet, oldest first, at most `most`; each with today's target,
    the candidate (None when the text to find moved on) and the cases to
    replay, each with what the gate is shown for it."""
    due = []
    for issue in sorted(issues, key=lambda i: i.get("number") or 0):
        found = experiments.parse(issue.get("body") or "")
        if found is None or issue.get("pull_request") or issue.get("state", "open") != "open":
            continue
        version = experiments.fingerprint(found)
        if experiments.kept_for(ledger, cfg.control_repo, int(issue["number"]), version):
            continue
        due.append((int(issue["number"]), found, version))
    if not due:
        return []
    every = read_cases(cfg, control, now, replaycases.DAYS)
    out = []
    for number, found, version in due[:most]:
        cases = []
        for case in experiments.pick(every, found["set"]):
            shown = materials(gh, cfg.org, case)
            if shown is not None:
                cases.append({**case, "shown": shown})
        out.append({"repo": cfg.control_repo, "issue": number, "version": version, "experiment": found, "today": today,
                    "candidate": experiments.apply(today, found), "cases": cases})
    return out


def measure_inputs(cfg, control, gh, now, issues: list[dict], ledger: list[dict], most: int = 1) -> list[dict]:
    """What the experiments job measures this run (`_experiments.json`
    `measures`): the open tickets of this repository with a `## Measure`
    block whose version has no ledger line yet, oldest first, at most
    `most`; each with its cases and what the gate was shown for each (a
    case GitHub cannot give is left out, and the scorecard counts only
    what was replayed)."""
    due = []
    for issue in sorted(issues, key=lambda i: i.get("number") or 0):
        found = measures.parse(issue.get("body") or "")
        if found is None or issue.get("pull_request") or issue.get("state", "open") != "open":
            continue
        version = measures.fingerprint(found)
        if experiments.kept_for(ledger, cfg.control_repo, int(issue["number"]), version):
            continue
        due.append((int(issue["number"]), found, version))
    if not due:
        return []
    entries = markers.ledger_entries(runtime.ledger_comments(control, cfg, planner.REVIEWS_TITLE, now), ACTIONS_BOT)
    out = []
    for number, found, version in due[:most]:
        flagged, clean = measures.standin_cases(entries, found["findings"], found["approved"])
        cases = []
        for case in flagged + clean:
            # `materials` reads a case's commit as replaycases.expected names it.
            shown = materials(gh, cfg.org, {**case, "set": "capability", "first_base": case["base"], "first_sha": case["commit"]})
            if shown is not None:
                # 84 cases ride in one prepared file: each diff within MEASURE_DIFF_CHARS.
                cases.append({**case, "shown": {**shown, "diff": shown["diff"][:MEASURE_DIFF_CHARS]}})
        out.append({"repo": cfg.control_repo, "issue": number, "version": version, "measure": found, "cases": cases})
    return out


def ask_standins(cfg, case: dict, found: dict, key: str) -> list[dict] | None:
    """The stand-in check's kept hits on one case, as a work run's gate job
    asks it (the same prompt the gate is shown, agentlib/standins.py), or
    None when the model did not answer."""
    import review as reviewing

    text = reviewing.build_prompt(cfg, case["repo"], f"Replay of {case['id']}.", f"#{case['issue']}", "", "", found["title"], found["body"],
                                  found["diff"], [], changed=found["changed"])
    answer = reviewing.ask_standins(cfg, reviewing.final_prompt(text), key)
    if not answer:
        return None
    return standins.parse(answer, found["changed"])


def score_measure(cfg, item: dict, key: str, ask=ask_standins, workers: int = 4) -> dict:
    """One measure replayed: {kind: measure, repo, issue, version, outcome,
    why, card, numbers}. A finding counts as caught when the check keeps a
    `standin` hit on it; an approved change as a false hit when it keeps any
    hit at all. A case the model did not answer is left out."""
    from concurrent.futures import ThreadPoolExecutor

    found = item["measure"]
    cases = [c for c in item.get("cases") or [] if isinstance(c, dict) and isinstance(c.get("shown"), dict) and c.get("set") in ("findings", "approved")]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        answers = list(pool.map(lambda c: ask(cfg, c, c["shown"], key), cases))
    results = {}
    for case, hits in zip(cases, answers):
        if hits is None:
            continue
        kinds = sorted({h["kind"] for h in hits})
        flagged = "standin" in kinds if case["set"] == "findings" else bool(hits)
        results[case["id"]] = {"set": case["set"], "flagged": flagged, "kinds": ", ".join(kinds)}
    outcome, why, numbers = measures.decide(found, results)
    return {"kind": "measure", "repo": item["repo"], "issue": item["issue"], "version": item["version"], "outcome": outcome, "why": why,
            "numbers": numbers, "card": measures.scorecard(item["repo"], item["issue"], found, outcome, why, results)}


def score_experiment(cfg, item: dict, key: str, ask=ask_gate) -> dict:
    """One experiment replayed: {repo, issue, version, outcome, why, card,
    numbers}. Each case is asked twice, with today's rubric and with the
    change; a case either answer could not be had for is left out."""
    found, cases = item["experiment"], [c for c in item.get("cases") or [] if isinstance(c, dict) and isinstance(c.get("shown"), dict)]
    base, cand = {}, {}
    if item.get("candidate") is None:
        outcome, why, scored = "dropped", "the text it changes is not in today's prompt exactly once, so it could not be applied", []
    else:
        for case in cases:
            before = ask(cfg, case, case["shown"], item["today"], key)
            after = ask(cfg, case, case["shown"], item["candidate"], key)
            if before != "unavailable" and after != "unavailable":
                base[case["id"]], cand[case["id"]] = before, after
        scored = [c for c in cases if c["id"] in base]
        outcome, why = experiments.decide(scored, base, cand, found["set"])
    plain = [{k: v for k, v in c.items() if k != "shown"} for c in scored]
    numbers = {"set": found["set"], "target": found["target"], "cases": len(plain),
               "today": replaycases.score(plain, base), "change": replaycases.score(plain, cand)}
    for part in ("today", "change"):
        numbers[part].pop("wrong", None)
    return {"repo": item["repo"], "issue": item["issue"], "version": item["version"], "outcome": outcome, "why": why, "numbers": numbers,
            "card": experiments.scorecard(item["repo"], item["issue"], found, outcome, why, plain, base, cand)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="replay.py")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("cases", help="the replay suite's cases from real tickets")
    listing.add_argument("--days", type=int, default=replaycases.DAYS)
    listing.add_argument("--json", action="store_true")
    scoring = sub.add_parser("score", help="score a candidate gate prompt against the cases")
    scoring.add_argument("--prompt", required=True, help="the candidate prompts/review.md")
    scoring.add_argument("--limit", type=int, default=20)
    scoring.add_argument("--days", type=int, default=replaycases.DAYS)
    trying = sub.add_parser("experiment", help="score one experiment ticket of this repository, by hand")
    trying.add_argument("--issue", type=int, required=True)
    args = parser.parse_args(argv)
    cfg = config.load()
    if args.command == "experiment":
        control, now = runtime.github_from_env("CONTROL_TOKEN"), runtime.now()
        issue = control.issue(cfg.org, cfg.control_repo, args.issue) or {}
        if experiments.parse(issue.get("body") or "") is None:
            print("::error::that issue carries no experiment of the shape asked for (docs/schedules.md, \"The experiments\").")
            return 2
        with open(os.path.join(config.repo_root(), "prompts", "review.md"), encoding="utf-8") as handle:
            today = handle.read()
        (item,) = experiment_inputs(cfg, control, runtime.github_from_env("GH_TOKEN"), now, [issue], [], today, most=1)
        scored = score_experiment(cfg, item, os.environ.get("REVIEW_GATEWAY_KEY", ""))
        print(scored["card"])
        return 0 if scored["outcome"] == "kept" else 1
    if args.command == "score":
        with open(args.prompt, encoding="utf-8") as handle:
            candidate = handle.read()
        cases = read_cases(cfg, runtime.github_from_env("CONTROL_TOKEN"), runtime.now(), max(1, min(args.days, 62)))[:max(1, min(args.limit, 50))]
        baseline, scored, left_out = score_candidate(cfg, runtime.github_from_env("GH_TOKEN"), cases, candidate, os.environ.get("REVIEW_GATEWAY_KEY", ""))
        worse, words = replaycases.compare(baseline, scored)
        print(f"Replayed {baseline['answered']} of {len(cases)} case(s) ({len(left_out)} could not be read): {words}.")
        if scored["wrong"]:
            print("The candidate got wrong: " + ", ".join(scored["wrong"][:20]) + ".")
        if worse:
            print("::error::the candidate scores worse than today's prompt on the replay suite: it does not go in as it is.")
            return 1
        print("The candidate scores at least as well as today's prompt.")
        return 0
    found = read_cases(cfg, runtime.github_from_env("CONTROL_TOKEN"), runtime.now(), max(1, min(args.days, 62)))
    if args.json:
        print(json.dumps({"schema": 1, "cases": found}, indent=1))
        return 0
    print(f"{len(found)} case(s): {sum(1 for c in found if c['set'] == 'regression')} regression, "
          f"{sum(1 for c in found if c['set'] == 'capability')} capability.")
    for case in found:
        print(f"- {case['id']} (#{case['pr']}, merged {case['merged_at']}): {case['set']}; gate first {case['first_gate'] or '-'}, "
              f"asked {case['gate_asked']} time(s); second {case['second'] or '-'}; contract {'on record' if case['contract'] else 'not on record'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
