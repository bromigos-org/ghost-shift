"""The scheduled jobs' model comparison, run by the system itself
(docs/schedules.md, "The model comparison"; ticket 328, control#1233).

A model trial (agentlib/trial.py) runs one job's real input on each model it
names and has two judges of different families score the answers blind. On
30 November eight were started by hand within 12 seconds and jammed the lab's
model for everyone. This keeps the comparison going without a person and
without that:

  - **One at a time, by the tick.** The planner starts at most one trial a
    tick, only when no other trial is running (they share one concurrency
    group too), after the jobs that are due have had their turn.
  - **The lab only when it is idle.** Every trial runs the lab's model (an
    arm, and one of the two judges), so it starts only when nothing else is
    on the lab: no scheduled run on the lab's model in progress or started
    this tick, no trial in progress, and no lab-written work run in flight.
  - **Subscription models within the spent-plan rules.** Claude is an arm
    only when the schedules' Claude order (`schedule_claude_account`) finds
    an account where one more run leaves coding clear; GPT (the gateway's
    model, the ChatGPT plan) only while the plan's limit is not hit
    (`gpt_until`). A trial needs at least two arms, else it waits.
  - **The next job.** Of the jobs a trial can run (`eligible`: those with
    a rubric of their own, agentlib/trial.py RUBRICS), the one
    compared longest ago (never first), once every `every_days`.
  - **What it leaves.** The trial's last job writes one line per model to
    the Runs ledger (`result_line`: job, model, family, the blind label,
    the judges' overall mean, seconds, tokens) and the answers, blinded and
    by label only, to the Model trials ledger (`briefs_comment`). The key
    (which label was which model) is only on the Runs lines, never beside
    the briefs. The planner reads the Runs lines into the learned route
    table (agentlib/labroute.py `learn`, its `jobs`), and the
    `model-comparison` job's page shows the table per job and the briefs
    (`page_data`, `fills`).

Nothing here changes which model a job runs on: the table and the page say
which jobs the lab does as well as a paid model; a person decides. Standard
library only.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone

from . import trial

__all__ = ["TITLE", "BODY", "MONTHS", "FILE", "FAMILY", "PLAN", "result_line", "briefs_comment", "results", "briefs", "from_trial",
           "eligible", "next_job", "arms", "learn", "verdict", "page_data", "fills", "words"]

# The ledger of the blinded answers (one comment per trial), apart from the key.
TITLE = "Model trials"
BODY = ("The model comparison's answers, blinded and by label only (docs/schedules.md, \"The model comparison\"). "
        "Which label was which model is in the Runs ledger, never here.")
MONTHS = 2
# What the prepare job of a page that shows the comparison writes beside the snapshot.
FILE = "_comparison.json"
# A trial's arm and the family the learned route table counts it under (agentlib/labroute.py).
FAMILY = {"local": "lab", "gateway": "gpt", "frontier": "claude"}
# Who pays for each arm, in words.
PLAN = {"lab": "the lab's GPUs", "gpt": "the ChatGPT plan", "claude": "a Claude plan"}
# The page's briefs: at most this many characters each, and this many trials.
MAX_BRIEF = 900
MAX_BRIEF_TRIALS = 2
# A family matches another on a job when its mean is within this of the other's, over at least MIN_TRIALS trials.
MATCH = 0.5
MIN_TRIALS = 2
# Never these: a job whose data stays in the lab, an owners-only one, and kinds whose run is not a plain prompt.
_KINDS = ("digest",)
_SKIP_ATTRS = ("lab_only", "renders", "turn_renders", "judge", "option_sets")
OWN_ID = "model-comparison"

_RESULT = re.compile(r"<!-- agent-model-trial job=(?P<job>[a-z0-9][a-z0-9-]{0,48}) model=(?P<model>local|gateway|frontier) "
                     r"family=(?P<family>lab|gpt|claude) label=(?P<label>[ABC]) run=(?P<run>[0-9]{1,15}) ok=(?P<ok>[01]) "
                     r"score=(?P<score>-|[0-9](?:\.[0-9]{1,2})?) seconds=(?P<seconds>[0-9]{1,6}(?:\.[0-9])?) tokens=(?P<tokens>[0-9]{1,10}) -->")
_BRIEFS = re.compile(r"<!-- agent-model-trial-briefs job=(?P<job>[a-z0-9][a-z0-9-]{0,48}) run=(?P<run>[0-9]{1,15}) -->")
_BRIEF_HEAD = re.compile(r"(?m)^### Answer (?P<label>[ABC])\n")
_TOKEN_KEYS = ("input_tokens", "output_tokens", "prompt_tokens", "completion_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def _time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _tokens(usage) -> int:
    if not isinstance(usage, dict):
        return 0
    total = 0
    for key in _TOKEN_KEYS:
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            total += value
    return min(total, 9_999_999_999)


# ---------------------------------------------------------------- the lines

def result_line(job: str, model: str, label: str, run: int, ok: bool, score: float | None, seconds: float, tokens: int) -> str:
    """One model's result in one trial, for the Runs ledger: the marker, then the same in words."""
    family = FAMILY[model]
    score_text = "-" if score is None else f"{max(0.0, min(5.0, float(score))):.2f}".rstrip("0").rstrip(".")
    seconds = max(0.0, min(999999.0, round(float(seconds or 0), 1)))
    marker = (f"<!-- agent-model-trial job={job} model={model} family={family} label={label} run={int(run)} ok={1 if ok else 0} "
              f"score={score_text} seconds={seconds:g} tokens={int(tokens)} -->")
    words = (f"Model trial of `{job}`: {PLAN[family]} ({model}) " + ("answered" if ok else "did not answer")
             + (f", scored {score_text} of 5 by the judges" if score is not None else ", not scored")
             + f", in {seconds:g} s and {int(tokens)} tokens.")
    if not _RESULT.fullmatch(marker):
        raise ValueError("not a model trial line")
    return marker + "\n" + words


def briefs_comment(job: str, run: int, answers: dict) -> str:
    """The trial's answers for the Model trials ledger: blinded (every model's
    and maker's name masked) and by label only, each cut to MAX_BRIEF."""
    head = f"<!-- agent-model-trial-briefs job={job} run={int(run)} -->"
    if not _BRIEFS.fullmatch(head):
        raise ValueError("not a briefs line")
    parts = [head, f"The answers of a model trial of `{job}`, blinded. Which was which is in the Runs ledger."]
    for label in sorted(answers):
        if label not in trial.LABELS:
            continue
        text = trial.blind(str(answers[label] or "")).replace("<!--", "<! --").strip()
        text = re.sub(r"(?m)^### ", "#### ", text)
        parts.append(f"### Answer {label}\n" + (_cut(text, MAX_BRIEF) or "(no answer)"))
    return "\n\n".join(parts)


def results(comments: list[dict], author: str) -> list[dict]:
    """Every model trial line of the Runs ledger by `author`, oldest first:
    {job, model, family, label, run, ok, score, seconds, tokens, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        match = _RESULT.match(str(comment.get("body") or ""))
        if not match:
            continue
        at = _time(comment.get("created_at"))
        if at is None:
            continue
        out.append({"job": match["job"], "model": match["model"], "family": match["family"], "label": match["label"], "run": int(match["run"]),
                    "ok": match["ok"] == "1", "score": None if match["score"] == "-" else float(match["score"]),
                    "seconds": float(match["seconds"]), "tokens": int(match["tokens"]), "at": at})
    return sorted(out, key=lambda line: line["at"])


def briefs(comments: list[dict], author: str) -> list[dict]:
    """Every trial's blinded answers in the Model trials ledger by `author`,
    oldest first: {job, run, at, answers: {label: text}}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = str(comment.get("body") or "").replace("\r\n", "\n")
        match = _BRIEFS.match(body)
        at = _time(comment.get("created_at"))
        if not match or at is None:
            continue
        heads = list(_BRIEF_HEAD.finditer(body))
        answers = {}
        for i, head in enumerate(heads):
            end = heads[i + 1].start() if i + 1 < len(heads) else len(body)
            answers[head["label"]] = body[head.end():end].strip()
        out.append({"job": match["job"], "run": int(match["run"]), "at": at, "answers": answers})
    return sorted(out, key=lambda line: line["at"])


def from_trial(job: str, run: int, record: dict, answers: dict) -> tuple[list[str], str]:
    """(the Runs ledger's lines, the Model trials ledger's comment) from a
    trial's `trial.json` and its answers by model. The record comes from the
    model's job and is untrusted: only the shapes it must have are taken,
    and a model the record does not name in its key is left out."""
    if not isinstance(record, dict) or record.get("job") != job:
        raise ValueError("the trial's record is for another job")
    key = record.get("key")
    if not isinstance(key, dict) or not key or any(label not in trial.LABELS or model not in trial.MODELS for label, model in key.items()) \
            or len(set(key.values())) != len(key):
        raise ValueError("the trial's key is not one label per model")
    runs = record.get("models") if isinstance(record.get("models"), dict) else {}
    by_model = ((record.get("tally") or {}).get("by_model") or {}) if isinstance(record.get("tally"), dict) else {}
    lines = []
    for label, model in sorted(key.items()):
        ran = runs.get(model) if isinstance(runs.get(model), dict) else {}
        overall = (by_model.get(model) or {}).get("overall") if isinstance(by_model.get(model), dict) else None
        score = float(overall) if isinstance(overall, (int, float)) and not isinstance(overall, bool) and 1 <= overall <= 5 else None
        seconds = ran.get("seconds")
        seconds = float(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds >= 0 else 0.0
        lines.append(result_line(job, model, label, run, ran.get("ok") is True, score, seconds, _tokens(ran.get("usage"))))
    blinded = {label: answers.get(model, "") for label, model in key.items()}
    return lines, briefs_comment(job, run, blinded)


# ------------------------------------------------------------- the planner

def eligible(schedule_list) -> list:
    """The jobs a trial can run: the ones with a rubric written for them
    before any answer was read (agentlib/trial.py RUBRICS), on, a plain
    prompt (`digest`), for the company's members, not lab-only and reading
    no pictures; never this comparison's own page job."""
    out = []
    for schedule in schedule_list:
        if schedule.id == OWN_ID or schedule.id not in trial.RUBRICS or not getattr(schedule, "enabled", True):
            continue
        if getattr(schedule, "kind", "digest") not in _KINDS or getattr(schedule, "audience", "members") != "members":
            continue
        if any(getattr(schedule, attr, None) for attr in _SKIP_ATTRS):
            continue
        out.append(schedule)
    return out


# The route table's bar is two scored trials a job (agentlib/labroute.py): a
# job with fewer is compared again after SECOND_TRIAL_DAYS, not every_days,
# so one trial is not left alone for two weeks before anything can be moved
# (2026-12-12: agent-summary and docs-keeper had one trial each).
TRIALS_TO_DECIDE = 2
SECOND_TRIAL_DAYS = 1


def next_job(schedule_list, lines: list[dict], now: datetime, every_days: int) -> tuple:
    """(the next job to compare, "") or (None, why): of the eligible jobs, the
    one due soonest: one never compared first (by id), then by its last
    trial plus `every_days`, or plus SECOND_TRIAL_DAYS while it has fewer
    than TRIALS_TO_DECIDE scored trials; none before it is due."""
    jobs = eligible(schedule_list)
    if not jobs:
        return None, "no scheduled job a trial can run"
    last, scored = {}, {}
    for line in lines:
        last[line["job"]] = max(last.get(line["job"], line["at"]), line["at"])
        if line.get("ok") and line.get("score") is not None:
            scored.setdefault(line["job"], set()).add(line["run"])
    never = datetime(1970, 1, 1, tzinfo=timezone.utc)

    def due(schedule):
        if schedule.id not in last:
            return never
        days = SECOND_TRIAL_DAYS if len(scored.get(schedule.id, ())) < TRIALS_TO_DECIDE else every_days
        return last[schedule.id] + timedelta(days=days)

    job = min(jobs, key=lambda s: (due(s), s.id))
    if due(job) > now:
        again = due(job).strftime("%Y-%m-%d")
        return None, f"every job was compared in the last {every_days} days (one with a single trial, within {SECOND_TRIAL_DAYS}); the next, `{job.id}`, from {again}"
    return job, ""


def arms(lab_busy: str, gpt_out: str, claude_out: str, have_gateway: bool) -> tuple:
    """(the models a trial compares, "") or ([], why). The lab is an arm and a
    judge, so a busy lab holds the whole trial; each paid model is an arm
    only when its plan has room."""
    if lab_busy:
        return [], f"the lab is not idle ({lab_busy})"
    models = ["local"]
    skipped = []
    if have_gateway and not gpt_out:
        models.append("gateway")
    elif have_gateway:
        skipped.append(f"GPT: {gpt_out}")
    if not claude_out:
        models.append("frontier")
    else:
        skipped.append(f"Claude: {claude_out}")
    if len(models) < 2:
        return [], "only the lab's model has room, and a trial compares two at least (" + "; ".join(skipped) + ")"
    return models, ""


# ------------------------------------------------------------- the table

def learn(lines: list[dict], now: datetime, days: int) -> dict:
    """{job: {family: {"trials", "scored", "mean", "seconds", "tokens"}}} over
    the `days` days before today's midnight (UTC), as the route table reads."""
    day = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    since = day - timedelta(days=days)
    sums: dict = {}
    for line in lines:
        if not since <= line["at"] < day:
            continue
        cell = sums.setdefault(line["job"], {}).setdefault(line["family"], {"trials": 0, "scored": 0, "score": 0.0, "seconds": 0.0, "tokens": 0})
        cell["trials"] += 1
        cell["seconds"] += line["seconds"]
        cell["tokens"] += line["tokens"]
        if line["ok"] and line["score"] is not None:
            cell["scored"] += 1
            cell["score"] += line["score"]
    out = {}
    for job in sorted(sums):
        out[job] = {}
        for family in sorted(sums[job]):
            cell = sums[job][family]
            out[job][family] = {"trials": cell["trials"], "scored": cell["scored"],
                                "mean": round(cell["score"] / cell["scored"], 2) if cell["scored"] else None,
                                "seconds": round(cell["seconds"] / cell["trials"], 1), "tokens": round(cell["tokens"] / cell["trials"])}
    return out


def verdict(cells: dict) -> tuple[str, str]:
    """(`lab`, `paid` or `unknown`, why in words) for one job's cells: does
    the lab's model do it as well as the best paid model?"""
    lab = cells.get("lab") or {}
    paid = [(family, cells[family]) for family in ("claude", "gpt") if (cells.get(family) or {}).get("scored", 0) >= MIN_TRIALS]
    if lab.get("scored", 0) < MIN_TRIALS or not paid:
        return "unknown", f"not enough scored trials yet ({MIN_TRIALS} of the lab and of a paid model)"
    family, best = max(paid, key=lambda item: item[1]["mean"])
    if lab["mean"] >= best["mean"] - MATCH:
        return "lab", f"the lab's model scores {lab['mean']} against {PLAN[family]}'s {best['mean']}: it does this job as well"
    return "paid", f"{PLAN[family]} scores {best['mean']} against the lab's {lab['mean']}: this job deserves a paid model"


def words(jobs: dict) -> str:
    """One sentence for the tick's route line."""
    if not jobs:
        return ""
    lab = sorted(job for job, cells in jobs.items() if verdict(cells)[0] == "lab")
    paid = sorted(job for job, cells in jobs.items() if verdict(cells)[0] == "paid")
    open_ = len(jobs) - len(lab) - len(paid)
    return (f"Model trials of {len(jobs)} scheduled job(s): the lab does {', '.join(lab) or 'none yet'} as well as a paid model"
            + (f"; {', '.join(paid)} deserve a paid model" if paid else "") + (f"; {open_} not decided yet" if open_ else "") + ".")


# -------------------------------------------------------------- the page

def page_data(lines: list[dict], brief_lines: list[dict], schedule_list, now: datetime, days: int, every_days: int) -> dict:
    """`_comparison.json`: what the page shows, from the two ledgers."""
    jobs = learn(lines, now + timedelta(days=1), days)
    nxt, why = next_job(schedule_list, lines, now, every_days)
    last = {}
    for line in lines:
        last[line["job"]] = line["at"]
    return {"schema": 1, "today": now.astimezone(timezone.utc).strftime("%Y-%m-%d"), "days": days,
            "jobs": {job: {"cells": cells, "verdict": list(verdict(cells)), "last": last[job].strftime("%Y-%m-%d")} for job, cells in jobs.items()},
            "waiting": [s.id for s in eligible(schedule_list) if s.id not in last],
            "next": nxt.id if nxt is not None else "", "next_why": why,
            "briefs": [{"job": b["job"], "at": b["at"].strftime("%Y-%m-%d"), "answers": b["answers"]} for b in brief_lines[-MAX_BRIEF_TRIALS:][::-1]]}


def _table_text(data: dict) -> str:
    jobs = data.get("jobs") or {}
    if not jobs:
        return f"No trial has finished yet. {data.get('next_why') or ''}".strip()
    out = []
    for job in sorted(jobs):
        entry = jobs[job]
        out.append(f"**{job}** (last compared {entry.get('last', '?')}): {entry.get('verdict', ['', ''])[1]}")
        out.append("| Model | Trials | Judges' mean (1 to 5) | Seconds | Tokens | Paid by |")
        out.append("| --- | --- | --- | --- | --- | --- |")
        for family in ("lab", "gpt", "claude"):
            cell = (entry.get("cells") or {}).get(family)
            if not cell:
                continue
            mean = "-" if cell.get("mean") is None else cell["mean"]
            out.append(f"| {family} | {cell.get('trials', 0)} | {mean} | {cell.get('seconds', 0)} | {cell.get('tokens', 0)} | {PLAN[family]} |")
        out.append("")
    return "\n".join(out).strip()


def _briefs_text(data: dict) -> str:
    shown = data.get("briefs") or []
    if not shown:
        return "No answers yet."
    out = []
    budget = 3800 // max(1, sum(len(b.get("answers") or {}) for b in shown))
    for brief in shown:
        out.append(f"**{brief.get('job')}**, {brief.get('at')}: the same input, three models, in an order nobody chose.")
        for label in sorted(brief.get("answers") or {}):
            out.append(f"*Answer {label}*: " + _cut(" ".join(str(brief["answers"][label]).split()), max(120, budget - 20)))
        out.append("")
    return "\n".join(out).strip()


def _queue_items(data: dict) -> dict:
    items = []
    for job in sorted(data.get("jobs") or {}):
        entry = data["jobs"][job]
        items.append({"text": f"{job}: {entry.get('verdict', ['', ''])[1]}", "done": entry.get("verdict", [""])[0] != "unknown",
                      "who": f"compared {entry.get('last', '?')}"})
    for job in data.get("waiting") or []:
        items.append({"text": f"{job}: not compared yet", "done": False, "who": "next" if job == data.get("next") else "waiting"})
    if data.get("next_why"):
        items.append({"text": data["next_why"], "done": False, "who": "the tick"})
    return {"items": items[:30]}


def fills(data_dir: str) -> dict:
    """The page's filled parts from `_comparison.json` in `data_dir`, by fill
    name (agentlib/pagefile.py FILLS); {} when the file is not there."""
    path = os.path.join(data_dir, FILE)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("schema") != 1:
        return {}
    return {"model_comparison.table": _table_text(data), "model_comparison.briefs": _briefs_text(data),
            "model_comparison.jobs": _queue_items(data)}


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most - 1].rsplit(" ", 1)[0] + "…"

