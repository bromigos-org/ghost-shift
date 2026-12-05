"""A model trial (docs/schedules.md, "A model trial"): one scheduled job's
real input, its prompt on each model named, judged blind.

The answers are labelled A, B, C in an order nobody chooses (`shuffle`), with
the key kept apart; two judges of different families each score every answer
against the job's rubric (`RUBRICS`, written before any answer was seen), and
code tallies the scores, where the judges disagree, and whether a judge
scored its own family's answer higher than the other judge did. Nothing a
trial produces is filed: it goes to the run's short-lived artifact.

Standard library only. It decides nothing about any job; a person reads the
tally and decides.
"""

from __future__ import annotations

import json
import re
import secrets

__all__ = ["MODELS", "CRITERIA", "RUBRICS", "parse_models", "shuffle", "judge_prompt", "parse_scores", "tally", "family", "blind"]

MODELS = ("local", "gateway", "frontier")
# Each criterion scored 1 (worst) to 5 (best); `invented` is scored so that 5
# means nothing was made up.
CRITERIA = ("found", "correct", "invented", "act")
LABELS = ("A", "B", "C")
DISAGREE = 2   # judges this far apart on a criterion disagree

_COMMON = {
    "invented": "5 if every claim is supported by the files the job read; 1 if it states things the files do not support (an issue, a number, a "
                "failure, a date that is not there).",
    "act": "5 if the person it is for would act on it as written, today, without checking it first; 1 if they would ignore it or have to redo it.",
}
# What each criterion means for each job, written before any answer was read.
RUBRICS = {
    "mission-control": {"found": "5 if it says what moved, what is stuck and what waits on the owner, with nothing important in the files left out.",
                        "correct": "5 if every status and count matches the files; 1 if it misstates what is done, stuck or waiting."},
    "founders-brief": {"found": "5 if it gives the founders what moved, what was decided and what waits on them, the most important first.",
                       "correct": "5 if every item matches the files and the tracker; 1 if it misstates a decision, an owner or a date."},
    "roadmap-planner": {"found": "5 if its proposals follow from the goals and the tracker's real gaps, the most valuable first.",
                        "correct": "5 if each proposed ticket is well-formed, not already open or done, and worth filing; 1 if they duplicate or "
                                   "contradict the tracker."},
    "ci-doctor": {"found": "5 if it names each repository whose CI is really failing and the real cause from the logs; 1 if it misses or misnames them.",
                  "correct": "5 if each proposed fix ticket targets the real cause and would make the check pass; 1 if a ghost would fix the wrong thing."},
    "ui-review": {"found": "5 if it finds the real gaps between the screen's renders and its design docs and the scout's ideas.",
                  "correct": "5 if each proposed change is small, specific and right for that screen; 1 if it is vague, wrong or already done."},
    "docs-keeper": {"found": "5 if it names features merged without docs, stale docs and old screenshots that really are so.",
                    "correct": "5 if each proposed item names the exact file and what to change; 1 if it is vague or about something that is fine."},
    "stale-triage": {"found": "5 if it picks the issues and pull requests that really went quiet, and none that are moving.",
                     "correct": "5 if each recommendation (close, nudge, hand off, start) is right for that item; 1 if it would close live work."},
    "tool-coverage": {"found": "5 if it picks the apps people really use that the desktop does not yet theme or configure.",
                      "correct": "5 if each proposal is well-formed, not already covered, and worth a ghost's run; 1 if already done or not real."},
}


def family(model_name: str) -> str:
    """A model's family, for the judges' self-favour check."""
    name = (model_name or "").lower()
    if name.startswith(("gpt", "o1", "o3", "o4", "chatgpt")):
        return "gpt"
    if name.startswith(("claude", "opus", "sonnet", "haiku", "fable")) or name in ("frontier", ""):
        return "claude"
    return "local"


def parse_models(text: str) -> list[str]:
    """The models a trial compares, in the order given; ValueError otherwise."""
    models = [m.strip() for m in (text or "").split(",") if m.strip()]
    if not models or len(set(models)) != len(models) or any(m not in MODELS for m in models):
        raise ValueError(f"a trial names models from {', '.join(MODELS)}, each once")
    return models


def shuffle(models: list[str]) -> dict:
    """{label: model}: the order nobody chooses."""
    order = list(models)
    for i in range(len(order) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        order[i], order[j] = order[j], order[i]
    return dict(zip(LABELS, order))


# An answer that names its own model or maker would unblind it.
_MODEL_NAMES = re.compile(r"\b(?:hive|qwen[\w.-]*|gpt[\w.-]*|chatgpt|openai|o[134](?:-[\w.-]+)?|claude[\w.-]*|anthropic|opus|sonnet|haiku|"
                          r"gemini|llama[\w.-]*|mistral[\w.-]*)\b", re.I)


def blind(text: str) -> str:
    """An answer with every model's and maker's name masked."""
    return _MODEL_NAMES.sub("[model]", text)


def judge_prompt(job_id: str, about: str, task: str, answers: dict) -> str:
    """The judges' prompt: the job, its rubric, the answers by label only."""
    rubric = {**_COMMON, **RUBRICS.get(job_id, {})}
    lines = [
        f"You judge answers to one scheduled job, `{job_id}`: {about or 'a scheduled job'}",
        "The files below are exactly what the job read. The job's own instructions follow, then its answers, labelled only by letter.",
        "Score every answer on each criterion from 1 (worst) to 5 (best), against the files, not against each other's style. Ignore length and "
        "formatting. Do not guess which model wrote which.",
        "", "## Criteria", *[f"- `{name}`: {rubric.get(name, '')}" for name in CRITERIA],
        "", "## The job's instructions", "", task.strip()[:6000], "",
    ]
    for label in sorted(answers):
        lines += [f"## Answer {label}", "", blind((answers[label] or "(no answer)").strip()[:30000]), ""]
    lines += ["## Your answer",
              "Reply with ONE fenced JSON block and nothing else after it, shaped exactly as: "
              '```json\n{"A": {"found": 1, "correct": 1, "invented": 1, "act": 1, "note": "one line"}, ...}\n```',
              f"with every label in {', '.join(sorted(answers))}."]
    return "\n".join(lines)


def parse_scores(text: str, labels) -> dict | None:
    """The judge's scores, {label: {criterion: 1..5, "note"}}, or None."""
    found = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text or "", re.S)
    for raw in reversed(found or [text or ""]):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        out = {}
        for label in labels:
            entry = data.get(label) if isinstance(data, dict) else None
            if not isinstance(entry, dict):
                break
            scores = {}
            for name in CRITERIA:
                value = entry.get(name)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 5:
                    break
                scores[name] = float(value)
            else:
                out[label] = {**scores, "note": str(entry.get("note") or "")[:300]}
                continue
            break
        if len(out) == len(list(labels)):
            return out
    return None


def tally(key: dict, judges: dict, model_names: dict | None = None) -> dict:
    """The tally of one set: per model, each judge's scores and their mean;
    where the two judges disagree; whether a judge scored its own family's
    answer higher than the other judge did. `key`: {label: model};
    `judges`: {judge model name: {label: scores} or None}; `model_names`: {model:
    its real name} (`local`: the lab's, `gateway`: the gateway's)."""
    model_names = model_names or {}
    good = {name: scores for name, scores in judges.items() if scores}
    by_model = {}
    for label, model in key.items():
        per_judge = {name: {c: scores[label][c] for c in CRITERIA} for name, scores in good.items()}
        means = {c: round(sum(s[c] for s in per_judge.values()) / len(per_judge), 2) for c in CRITERIA} if per_judge else {}
        by_model[model] = {"label": label, "by_judge": per_judge, "mean": means,
                           "overall": round(sum(means.values()) / len(means), 2) if means else None}
    disagree = []
    names = sorted(good)
    if len(names) == 2:
        a, b = names
        for label, model in key.items():
            for c in CRITERIA:
                gap = good[a][label][c] - good[b][label][c]
                if abs(gap) >= DISAGREE:
                    disagree.append({"model": model, "criterion": c, a: good[a][label][c], b: good[b][label][c]})
    self_favour = {}
    if len(names) == 2:
        for judge in names:
            other = names[1] if judge == names[0] else names[0]
            own = [label for label, model in key.items() if family(judge) == family(model_names.get(model, model))]
            if own:
                diff = [sum(good[judge][label][c] for c in CRITERIA) / len(CRITERIA) - sum(good[other][label][c] for c in CRITERIA) / len(CRITERIA)
                        for label in own]
                self_favour[judge] = round(sum(diff) / len(diff), 2)
    return {"by_model": by_model, "disagree": disagree, "self_favour": self_favour, "judged_by": names}
