#!/usr/bin/env python3
"""The replay suite's cases from real tickets (ticket 717; agentlib/replaycases.py).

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

Scores one experiment ticket of this repository (agentlib/experiments.py) as the `experiments` job does, and prints its scorecard: exit 0
when it would be kept, 1 when dropped. By hand; the job writes the ledger.

    GH_TOKEN=... REVIEW_GATEWAY_KEY=... python3 scripts/replay.py outcomes

Replays the `outcome` set (ticket 2310; data/outcome-cases.json): each merged
change a later change reverted within 14 days, as it merged, asked of
today's gate with today's prompts/review.md. Prints how many it sends back;
the `experiments` job reports the same line.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, defects, experiments, firstpasspilot, ghosttrials, markers, measures, planner, planwatch, prompts, replaycases, runtime, sizecheck, standins, verdict  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402


def read_cases(cfg, gh, now, days: int) -> list[dict]:
    """The cases a replay can ask about. One with no base or no commit to
    compare is none: a merged regression case whose last commit no gate line
    names. They were picked all the same and then fell out one by one, so on
    2026-12-27 an experiment of eight places was decided on two cases."""
    run_comments = runtime.ledger_comments(gh, cfg, planner.RUNS_TITLE, now)
    review_comments = runtime.ledger_comments(gh, cfg, planner.REVIEWS_TITLE, now)
    found = replaycases.cases(markers.merged_entries(run_comments, ACTIONS_BOT), markers.ledger_entries(review_comments, ACTIONS_BOT),
                              markers.run_entries(run_comments, ACTIONS_BOT), markers.contracts(review_comments, ACTIONS_BOT), now, days)
    return [case for case in found if all(replaycases.expected(case)[:2])]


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


def gate_alone(cfg, text: str, found: dict, key: str) -> tuple[str, str, str]:
    """The gate on a replayed case, with the pre-filter's notes: asked for once
    a case and kept with what the case shows (`found`), so that two rubrics
    are compared on the same notes. Never the lab's first pass: it reads by a
    prompt of its own, so it says nothing of a rubric. On 2026-12-26 and 27 it
    ran out its 420 s in 14 of 19 questions here, and its word was dropped."""
    import review as reviewing

    if "notes" not in found:
        found["notes"] = reviewing.ask_prefilter(cfg, reviewing.final_prompt(text), key)
    # review.py `gate_review` from there on, for a change Claude wrote; tests/test_experiments.py holds the two to the same questions.
    # Not an argument of it: that file is a reviewer's own, whose changes a person reads (agentlib/judgment.yml).
    reviewing.LAST_TOKENS.clear()
    prompt = reviewing.final_prompt(text, found["notes"])
    status, note, answer = reviewing.ask_gate(cfg, prompt, key, models=reviewing.gate_models(cfg, "claude"))
    status, answer, error = reviewing.checked_answer(status, answer)
    if error:
        first = reviewing.LAST_MODEL
        status, note, answer = reviewing.ask_gate(cfg, prompt + reviewing.REASK_LINE, key, models=(first,) if first else ())
        reviewing.LAST_MODEL = first
        status, answer, _error = reviewing.checked_answer(status, answer)
    return status, note, answer


def ask_gate(cfg, case: dict, found: dict, template: str, key: str) -> str:
    """The gate's verdict on one case with `template` as its rubric:
    approve, request_changes or unavailable."""
    import review as reviewing

    real = prompts.load_template
    prompts.load_template = lambda name: template if name == "review.md" else real(name)
    try:
        text = reviewing.build_prompt(cfg, case["repo"], f"Replay of {case['id']}.", f"#{case['issue']}", "", "", found["title"], found["body"],
                                      found["diff"], [], changed=found["changed"])
        status, note, answer = gate_alone(cfg, text, found, key)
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


def experiment_inputs(cfg, control, gh, now, issues: list[dict], ledger: list[dict], today: str, most: int = experiments.MAX_PER_RUN,
                      parts: dict | None = None) -> list[dict]:
    """What the experiments job scores this run (its `_experiments.json`):
    the open experiment tickets of this repository whose version has no
    ledger line yet, oldest first, at most `most`; each with today's target,
    the candidate (None when the text to find moved on) and the cases to
    replay, each with what the gate is shown for it. One that an earlier run
    could not finish (`parts`, experiments.parts) keeps its cases and has the
    answers it got (`had`), while today's rubric is still the one they were
    given with. One the gate kept silent on comes after the others."""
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
    due.sort(key=lambda d: bool(((parts or {}).get((d[0], d[2])) or {}).get("silent")))
    every = read_cases(cfg, control, now, replaycases.DAYS)
    out = []
    for number, found, version in due[:most]:
        cases, before = [], (parts or {}).get((number, version)) or {}
        if before.get("rubric") != experiments.rubric_id(today):
            before = {}
        for case in [c for c in every if c["id"] in (before.get("cases") or ())] or experiments.pick(every, found["set"]):
            shown = materials(gh, cfg.org, case)
            if shown is not None:
                cases.append({**case, "shown": shown})
        out.append({"repo": cfg.control_repo, "issue": number, "version": version, "experiment": found, "today": today, "had": before.get("answers") or {},
                    "silent": before.get("silent") or {},
                    "candidate": experiments.apply(today, found), "cases": cases})
    return out


def measure_inputs(cfg, control, gh, now, issues: list[dict], ledger: list[dict], most: int = 1, parts: dict | None = None) -> list[dict]:
    """What the experiments job measures this run (`_experiments.json`
    `measures`): the open tickets of this repository with a `## Measure`
    block whose version has no ledger line yet, oldest first, at most
    `most`; each with its cases and what the gate was shown for each (a
    case GitHub cannot give is left out, and the scorecard counts only
    what was replayed), and what an unfinished run already found (`had`)."""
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
    due.sort(key=lambda d: bool(((parts or {}).get((d[0], d[2])) or {}).get("silent")))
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
        before = (parts or {}).get((number, version)) or {}
        if before.get("rubric") != experiments.rubric_id(standins.PROMPT):
            before = {}
        out.append({"repo": cfg.control_repo, "issue": number, "version": version, "measure": found, "cases": cases,
                    "had": before.get("answers") or {}, "silent": before.get("silent") or {}})
    return out


def outcome_inputs(cfg, gh, path: str = "") -> list[dict]:
    """The `outcome` cases (replaycases.outcome_cases, from the checked-in
    replaycases.OUTCOME_FILE), each with what the gate is shown for it: the
    change as it merged. [] when the file is missing, unreadable or another
    company's; a case GitHub cannot give is left out."""
    try:
        with open(path or os.path.join(config.repo_root(), replaycases.OUTCOME_FILE), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    out = []
    for case in replaycases.outcome_cases(data, cfg.org):
        shown = materials(gh, cfg.org, case)
        if shown is not None:
            out.append({**case, "shown": {**shown, "diff": shown["diff"][:MAX_DIFF_CHARS]}})
    return out


def _always() -> bool:
    return True


def score_outcomes(cfg, items: list[dict], key: str, ask=ask_gate, template: str | None = None, more=_always) -> dict:
    """Each outcome case asked of today's gate with today's rubric:
    replaycases.score_outcomes, with `line` (the report's sentence) and
    `verdicts` ({case id: verdict}). A case `more` has no time for is not
    among them."""
    today = template if template is not None else prompts.load_template("review.md")
    cases = [c for c in items if isinstance(c, dict) and isinstance(c.get("shown"), dict) and c.get("set") == "outcome"]
    verdicts = {}
    for case in cases:
        if not more():
            break
        verdicts[case["id"]] = ask(cfg, case, case["shown"], today, key)
    scored = replaycases.score_outcomes([c for c in cases if c["id"] in verdicts], verdicts)
    return {**scored, "verdicts": verdicts, "line": replaycases.outcome_line(scored)}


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


def score_measure(cfg, item: dict, key: str, ask=ask_standins, workers: int = 4, more=_always) -> dict:
    """One measure replayed: {kind: measure, repo, issue, version, outcome,
    why, card, numbers}. A finding counts as caught when the check keeps a
    `standin` hit on it; an approved change as a false hit when it keeps any
    hit at all. A case the model did not answer is asked again in the next
    runs (`unanswered`). When `more` ends before the last case: `unfinished`,
    with what was found."""
    from concurrent.futures import ThreadPoolExecutor

    found = item["measure"]
    cases = [c for c in item.get("cases") or [] if isinstance(c, dict) and isinstance(c.get("shown"), dict) and c.get("set") in ("findings", "approved")]
    had = item.get("had") if isinstance(item.get("had"), dict) else {}
    silent = item.get("silent") if isinstance(item.get("silent"), dict) else {}
    # Both sets decide a measure: each needs an answer before any case is given up.
    sets = [{c["id"] for c in cases if c["set"] == name} for name in ("findings", "approved")]

    def given_up(known) -> set:
        return set.intersection(*(experiments.heard_out(silent, set(known), own) for own in sets))

    before = given_up(had)

    def one(case):
        if isinstance(had.get(case["id"]), str):
            return True, had[case["id"]]
        if case["id"] in before:
            return True, None
        if not more():
            return False, None
        hits = ask(cfg, case, case["shown"], key)
        return True, None if hits is None else ", ".join(sorted({h["kind"] for h in hits}))

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        answers = list(pool.map(one, cases))
    known = {case["id"]: kinds for case, (_asked, kinds) in zip(cases, answers) if kinds is not None}
    if not all(asked for asked, _kinds in answers):
        return {"kind": "measure", **unfinished(item, standins.PROMPT, [], known, len(cases), silent)}
    missed = [case["id"] for case in cases if case["id"] not in known and case["id"] not in before]
    if missed:
        news = len(known) > len([c for c in cases if isinstance(had.get(c["id"]), str)])
        silent = {**silent, **({i: silent.get(i, 0) + 1 for i in missed} if news else {})}
        # A set with no case at all is not the model's silence: measures.decide says so.
        if set(missed) - given_up(known) and all(sets):
            return {"kind": "measure", **unanswered(item, standins.PROMPT, [], known, len(cases), silent, news)}
    results = {}
    for case in cases:
        if case["id"] not in known:
            continue
        kinds = known[case["id"]]
        flagged = "standin" in kinds.split(", ") if case["set"] == "findings" else bool(kinds)
        results[case["id"]] = {"set": case["set"], "flagged": flagged, "kinds": kinds}
    outcome, why, numbers = measures.decide(found, results)
    return {"kind": "measure", "repo": item["repo"], "issue": item["issue"], "version": item["version"], "outcome": outcome, "why": why,
            "numbers": numbers, "card": measures.scorecard(item["repo"], item["issue"], found, outcome, why, results)}


def defect_inputs(cfg, control, gh, now, ledger: list[dict], most: int = defects.PER_DAY) -> list[dict]:
    """What the experiments job plants today (`_defects.json`;
    agentlib/defects.py): the replay suite's newest regression cases not
    planted in lately, each with what the gate was shown for it and one
    defect planted in its diff by code. None when today's are in the
    ledger already. A case GitHub cannot give, or with no line a defect
    takes, is skipped for the next."""
    out = []
    picked = defects.due(read_cases(cfg, control, now, replaycases.DAYS), ledger, now, most=most * 3)
    for case in picked:
        shown = materials(gh, cfg.org, case)
        if shown is None:
            continue
        found = defects.plant(shown["diff"], defects.seed(case["id"], now.strftime("%Y-%m-%d")))
        if found is None:
            continue
        diff, planted = found
        out.append({**case, "shown": {**shown, "diff": diff[:MEASURE_DIFF_CHARS]}, "planted": planted})
        if len(out) >= most:
            break
    return out


def ask_reviewer(cfg, case: dict, found: dict, reviewer: str, key: str) -> tuple[str, list]:
    """(verdict, reasons) of one reviewer on a case as a review asks it:
    the gate (`gate_review`, with its pre-filter, and its first pass once that
    one's word sends a change back: firstpasspilot.ready) or the second reviewer (`gateway_second`). Verdict approve, request_changes
    or unavailable."""
    import review as reviewing

    text = reviewing.build_prompt(cfg, case["repo"], f"Replay of {case['id']}.", f"#{case['issue']}", "", "", found["title"], found["body"],
                                  found["diff"], [], changed=found["changed"])
    if reviewer.startswith(defects.TRIAL):
        # A model on trial: the gate's own request and rubric, this model alone, no pre-filter and no fallback.
        reviewing.LAST_MODEL = ""
        status, note, answer = reviewing.ask_gate(cfg, reviewing.final_prompt(text), key, (reviewer[len(defects.TRIAL):],))
    elif reviewer == "second":
        answer, engine = reviewing.gateway_second(cfg, text, key, "")
        status, note = engine.get("status") or "error", engine.get("note") or ""
    elif firstpasspilot.ready(cfg.org, getattr(cfg, "review_first_pass_model", "")):
        status, note, answer = reviewing.gate_review(cfg, text, key)
    else:
        status, note, answer = gate_alone(cfg, text, found, key)
    if status != "ok":
        return "unavailable", []
    result = verdict.evaluate(answer, status, note, changed=found["changed"])
    if result["verdict"] not in ("approve", "request_changes"):
        return "unavailable", []
    return result["verdict"], list(result.get("reasons") or [])


def plan_inputs(cfg, control, gh, now) -> list[dict]:
    """The reviewed plans the experiments job asks the second opinion about
    now (agentlib/planwatch.py): each with its ticket and the plan from its
    receipt there. One whose plan is not on its ticket is left out."""
    if not getattr(cfg, "review_plan_second_model", ""):
        return []
    found = planwatch.plans(sizecheck.lines(runtime.ledger_comments(control, cfg, sizecheck.TITLE, now, months=2), ACTIONS_BOT))
    asked = planwatch.seconds(runtime.ledger_comments(control, cfg, defects.TITLE, now, months=3), ACTIONS_BOT)
    out = []
    for plan in planwatch.due(found, asked, now, most=planwatch.PER_RUN * 3):
        try:
            issue = gh.issue(cfg.org, plan["repo"], plan["issue"]) or {}
            receipt = planwatch.receipt(gh.paginate(f"repos/{cfg.org}/{plan['repo']}/issues/{plan['issue']}/comments", {"per_page": 100}, max_pages=3) or [],
                                        plan["done_when"], (cfg.bot_login, ACTIONS_BOT))
        except Exception:  # noqa: BLE001 - a ticket that cannot be read is asked about next time
            continue
        if receipt is None:
            continue
        out.append({"key": plan["key"], "plan": receipt, "ticket": {"repo": plan["repo"], "issue": plan["issue"], "title": issue.get("title") or "",
                                                                  "text": str(issue.get("body") or "")[:8000],
                                                                  "limits": {"max_changed_lines": cfg.limit("max_changed_lines")}}})
        if len(out) >= planwatch.PER_RUN:
            break
    return out


def ask_plans(cfg, items, key: str, more=_always) -> list[dict]:
    """The second opinion on each plan: [{key, model, verdict}], with the
    lead's own prompt. No answer in shape, or no time (`more`): no line, so it is asked again."""
    import review as reviewing

    model, out = getattr(cfg, "review_plan_second_model", ""), []
    if not model:
        return out
    with open(os.path.join(config.repo_root(), "lead", "prompts", "plan-review.md"), encoding="utf-8") as handle:
        rules = handle.read()
    for item in (items if isinstance(items, list) else [])[:planwatch.PER_RUN]:
        if not more():
            break
        if not isinstance(item, dict) or not isinstance(item.get("ticket"), dict) or not isinstance(item.get("plan"), dict) or not planwatch.parse_key(item.get("key")):
            continue
        tag = prompts.new_tag()
        text = (prompts.block("TICKET", json.dumps(item["ticket"], ensure_ascii=True), tag) + "\n" + prompts.block("PLAN", json.dumps(item["plan"], ensure_ascii=True), tag)
                + "\nNow answer with the one JSON object.\n")
        status, _note, answer = reviewing.ask_gate(cfg, text, key, (model,), instructions=rules)
        said = planwatch.read_verdict(answer) if status == "ok" else None
        if said:
            out.append({"key": item["key"], "model": model, "verdict": said})
    return out


def score_defects(cfg, items: list[dict], key: str, ask=ask_reviewer, more=_always) -> list[dict]:
    """Each planted change asked of each reviewer the business has (the
    gate; the second reviewer where `review.second_models` names one):
    [{case, planted, reviewer, status}], judged by code (defects.judge).
    When `more` says the time is up, what was asked until then."""
    reviewers = ("gate", "second") if getattr(cfg, "review_second_models", ()) else ("gate",)
    reviewers += tuple(defects.TRIAL + model for model in getattr(cfg, "review_trial_models", ()) or ())
    out = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("shown"), dict) or not isinstance(item.get("planted"), dict):
            continue
        for reviewer in reviewers:
            if not more():
                return out
            said, reasons = ask(cfg, item, item["shown"], reviewer, key)
            out.append({"case": item["id"], "planted": item["planted"], "reviewer": reviewer, "status": defects.judge(said, reasons, item["planted"])})
    return out


def unanswered(item: dict, prompt: str, cases: list, answers: dict, of: int, silent: dict, news: bool) -> dict:
    """The record of one whose questions were all asked, and some got no verdict: not judged, so `part` as well. With no `news` (nothing
    answered, nothing counted) its line is not written again (`same`)."""
    row = unfinished(item, prompt, cases, answers, of, silent)
    why = f"no verdict came for {of - len(answers)} of its {of} cases, so it is not judged; the next run asks them again"
    return {**row, "why": why, "card": f"### {item['repo']}#{int(item['issue'])}: not judged\n\n{why}.\n", **({} if news else {"same": True})}


def unfinished(item: dict, prompt: str, cases: list, answers: dict, of: int, silent: dict | None = None) -> dict:
    """The record of an experiment or a measure whose run had no room for all its cases: `part`, neither kept nor dropped, with the
    answers it has, so that the next run asks only the rest (experiments.parts)."""
    why = f"{len(answers)} of its {of} cases have their answers; the next run asks the rest"
    return {"repo": item["repo"], "issue": item["issue"], "version": item["version"], "outcome": "part", "why": why,
            "numbers": {"rubric": experiments.rubric_id(prompt), "cases": cases, "answers": answers, **({"silent": silent} if silent else {})},
            "card": f"### {item['repo']}#{int(item['issue'])}: not finished\n\n{why}.\n"}


def score_experiment(cfg, item: dict, key: str, ask=ask_gate, more=_always, heard: bool = False) -> dict:
    """One experiment replayed: {repo, issue, version, outcome, why, card,
    numbers, effects}. Each case is asked twice, with today's rubric and
    with the change. No verdict for either is no judgment: the case is asked
    again in the next runs (`unanswered`), and left out only once the gate has
    kept silent on it in experiments.SILENT_RUNS runs while it answered others
    (`heard`: it answered something else in this run). A change whose text copies what only the cases have
    (experiments.copied) is dropped before any case is asked. When `more`
    ends before the last case: `unfinished`, for half its cases decide
    nothing. What an earlier run answered (`had`) is not asked again."""
    found, cases = item["experiment"], [c for c in item.get("cases") or [] if isinstance(c, dict) and isinstance(c.get("shown"), dict)]
    base, cand = {}, {}
    removal = experiments.removes(found)
    copies = experiments.copied(found, cases, item.get("today") or "")
    if item.get("candidate") is None:
        outcome, why, scored = "dropped", "the text it changes is not in today's prompt exactly once, so it could not be applied", []
    elif copies:
        names = ", ".join(f"`{prompts.one_line(t, 60)}`" for t in copies[:5])
        outcome, why, scored = "dropped", (f"its text copies a replay case's details that today's rubric does not have ({names}), so a better "
                                           "score could come from remembering those cases; it was not replayed"), []
    else:
        had = item.get("had") if isinstance(item.get("had"), dict) else {}
        for case in cases:
            if isinstance(had.get(case["id"]), list) and len(had[case["id"]]) == 2:
                base[case["id"]], cand[case["id"]] = had[case["id"]]
        silent = item.get("silent") if isinstance(item.get("silent"), dict) else {}
        ids, own = [c["id"] for c in cases], {c["id"] for c in cases if found["set"] in ("all", c["set"])}
        missed, before_now = [], experiments.heard_out(silent, set(base), own)
        for case in [c for c in cases if c["id"] not in base and c["id"] not in before_now]:
            if not more():
                return unfinished(item, item["today"], ids, {i: [base[i], cand[i]] for i in base}, len(cases), silent)
            before = ask(cfg, case, case["shown"], item["today"], key)
            # A gate that gave no answer leaves the case out: its other question would be for nothing.
            after = ask(cfg, case, case["shown"], item["candidate"], key) if before != "unavailable" else before
            heard = heard or before != "unavailable"
            if before != "unavailable" and after != "unavailable":
                base[case["id"]], cand[case["id"]] = before, after
            else:
                missed.append(case["id"])
        if missed and heard:
            silent = {**silent, **{i: silent.get(i, 0) + 1 for i in missed}}
        # A set with no case at all is not the gate's silence: experiments.decide says so.
        if own and set(missed) - experiments.heard_out(silent, set(base), own):
            return unanswered(item, item["today"], ids, {i: [base[i], cand[i]] for i in base}, len(cases), silent, heard)
        scored = [c for c in cases if c["id"] in base]
        outcome, why = experiments.decide(scored, base, cand, found["set"], removal=removal)
    plain = [{k: v for k, v in c.items() if k != "shown"} for c in scored]
    numbers = {"set": found["set"], "target": found["target"], "cases": len(plain),
               "today": replaycases.score(plain, base), "change": replaycases.score(plain, cand)}
    for part in ("today", "change"):
        numbers[part].pop("wrong", None)
    # How the two did on the same cases: what a paired test needs, and no case by name.
    numbers["four"] = ghosttrials.counts(plain, base, cand)
    # Whether the change did anything: how many cases it changed, a removal or not, how many copies; still no case by name.
    effect = experiments.effects(plain, base, cand)
    numbers.update({"changed": sum(1 for e in effect.values() if e != "none"), "removal": removal, "copied": len(copies)})
    return {"repo": item["repo"], "issue": item["issue"], "version": item["version"], "outcome": outcome, "why": why, "numbers": numbers,
            "effects": effect,
            "card": experiments.scorecard(item["repo"], item["issue"], found, outcome, why, plain, base, cand)}


# --- a trial a ghost asked for (agentlib/ghosttrials.py) ---------------------------

TRIALS_PER_RUN = 1              # a trial of 20 cases is 40 answers: the next one gets a run of its own
TRIAL_AGAIN = timedelta(hours=1)    # a model that could not serve is asked again after this


def trial_inputs(cfg, control, gh, now, ledger: list[dict], today: str) -> list[dict]:
    """The requests the experiments job scores this run (its `_trials.json`),
    oldest first: each with the two rubrics or models and its cases."""
    due = ghosttrials.due(ledger, now)[:TRIALS_PER_RUN]
    every = read_cases(cfg, control, now, replaycases.DAYS) if due else []
    out = []
    for line in due:
        request, cases = line["data"], []
        for case in experiments.pick(every, request["set"], request["cases"]):
            shown = materials(gh, cfg.org, case)
            if shown is not None:
                cases.append({**case, "shown": shown})
        out.append({"key": line["key"], "request": request, "today": today, "cases": cases})
    return out


def trial_sides(cfg, request: dict, today: str) -> tuple | None:
    """((model, rubric) today, (model, rubric) on trial), each model asked
    alone: a fallback's answer would compare two models by accident. None
    when the text to change isn't in today's rubric exactly once, or the
    company has no such seat."""
    import review as reviewing

    if request["kind"] == "prompt":
        changed = experiments.apply(today, request)
        return None if changed is None else ((cfg.review_gate_model, today), (cfg.review_gate_model, changed))
    seats = (cfg.review_gate_model,) if request["against"] == "gate" else reviewing.second_models(cfg, cfg.review_gate_model)
    return ((seats[0], today), (request["model"], today)) if seats and seats[0] else None


def ask_side(cfg, case: dict, side: tuple, key: str) -> tuple[str, dict, float | None]:
    """(verdict or unavailable, the tokens it took, when its plan resets if
    less than ghosttrials.PLAN_LEFT of it is left)."""
    import review as reviewing

    (model, template), shown = side, case["shown"]
    real = prompts.load_template
    prompts.load_template = lambda name: template if name == "review.md" else real(name)
    reviewing.LAST_TOKENS.clear()
    try:
        text = reviewing.build_prompt(cfg, case["repo"], f"Replay of {case['id']}.", f"#{case['issue']}", "", "", shown["title"], shown["body"],
                                      shown["diff"], [], changed=shown["changed"])
        status, note, answer = reviewing.ask_gate(cfg, reviewing.final_prompt(text), key, (model,))
    finally:
        prompts.load_template = real
    resets = [reviewing.SPENT.spent(model)] + [w["resets_at"] for w in reviewing.LAST_PLAN if w["utilization"] > 1 - ghosttrials.PLAN_LEFT]
    until = max((at for at in resets if at), default=None)
    said = verdict.evaluate(answer, status, note, changed=shown["changed"])["verdict"] if status == "ok" else ""
    return said if said in ("approve", "request_changes") else "unavailable", dict(reviewing.LAST_TOKENS), until


def score_trial(cfg, item: dict, key: str, seconds: float, ask=ask_side, clock=time.monotonic, now=None) -> dict:
    """One request scored: {key, scored: its record} or {key, waits: until,
    why}. No case is begun after `seconds`: the scorecard says how many got an
    answer. The first answer shows how full the plan is; past that the trial is
    finished, unless the model stops serving. A case one side didn't answer
    is left out."""
    request, cases, began = item["request"], item.get("cases") or [], clock()
    now = now or datetime.now(timezone.utc)
    waits = lambda until, why: {"key": item["key"], "waits": markers.iso(until), "why": why}  # noqa: E731
    sides = trial_sides(cfg, request, item["today"])
    if sides is None:
        return waits(now + timedelta(days=1), "the text it changes isn't in today's prompt exactly once, or there is no such reviewer to compare with")
    if len(cases) < ghosttrials.MIN_CASES:
        return waits(now + timedelta(days=1), "too few past reviews can be replayed today")
    said, tokens, calls, asked = ({}, {}), {}, 0, 0
    for case in cases:
        if clock() - began > seconds:
            break
        asked += 1
        for side, answers in zip(sides, said):
            answers[case["id"]], used, until = ask(cfg, case, side, key)
            calls += 1
            for kind, count in used.items():
                tokens[kind] = tokens.get(kind, 0) + count
            if until is not None and (calls == 1 or answers[case["id"]] == "unavailable"):
                return waits(datetime.fromtimestamp(until, timezone.utc), f"{side[0]}'s plan has less than a tenth left")
    whole = [c for c in cases if all(answers.get(c["id"]) in ("approve", "request_changes") for answers in said)]
    if len(whole) < ghosttrials.MIN_CASES:
        return waits(now + TRIAL_AGAIN, f"only {len(whole)} of {asked} past reviews got an answer from both sides")
    return {"key": item["key"], "scored": {"counts": ghosttrials.counts(whole, *said), "outcome": ghosttrials.decide(whole, *said, request["set"]),
                                           "asked": asked, "calls": calls, "tokens": {k: v for k, v in tokens.items() if k in ghosttrials.TOKENS}}}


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
    sub.add_parser("outcomes", help="replay the merged changes later reverted, and say how many today's gate sends back")
    args = parser.parse_args(argv)
    cfg = config.load()
    if args.command == "outcomes":
        items = outcome_inputs(cfg, runtime.github_from_env("GH_TOKEN"))
        if not items:
            print("No outcome case could be read (data/outcome-cases.json, or GitHub could not give their changes).")
            return 1
        print(score_outcomes(cfg, items, os.environ.get("REVIEW_GATEWAY_KEY", ""))["line"])
        return 0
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
