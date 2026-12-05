"""Scout ideas as scored experiments (the related change; docs/schedules.md, "The
experiments").

An idea from a scout that changes how the reviewer judges comes as a small
experiment, not an opinion: the exact change to one prompt, and the replay
set it should improve. In the ticket's text:

    ## Experiment

    ```json
    {"target": "prompts/review.md", "find": "<exact text>", "replace": "<new text>",
     "set": "capability", "should": "<one line: what it should do better>"}
    ```

The `experiments` job (scripts/schedule.py, kind `experiments`) replays the
cases (agentlib/replaycases.py) with today's prompt and with the change, and
keeps it only when it gets more of its set right and is no worse anywhere
(`decide`). Its line in the `Experiments` ledger here says kept or dropped,
with the numbers; the ticket gets the scorecard, a dropped one is closed,
and the planner starts an experiment ticket only once its line says kept.

Only what the replay suite can score is a target today: the gate's rubric.
Code decides; no model reads the outcome. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

from . import markers, prompts, replaycases

__all__ = ["SCORABLE", "SETS", "TITLE", "BODY", "MONTHS", "parse", "section", "fingerprint", "apply", "pick", "decide", "scorecard", "comment", "lines",
           "kept_for", "MAX_CASES", "MAX_PER_RUN", "FILE"]

SCORABLE = ("prompts/review.md",)
SETS = ("regression", "capability", "all")
TITLE = "Experiments"
BODY = ("Scored experiments (docs/schedules.md, \"The experiments\"): one comment per experiment ticket and version, written by the "
        "experiments job after it replayed the cases. Written by the job only. Do not edit.")
MONTHS = 3
FILE = "_experiments.json"
MAX_CASES = 8           # cases replayed per experiment: each is asked twice
MAX_PER_RUN = 2         # experiments scored in one run
MAX_TEXT = 4000         # the find and the replace, each
_HEADING = re.compile(r"^(?:#{2,3}\s*)?Experiment:?\s*$", re.M | re.I)
_LINE = re.compile(r"\A<!-- agent-experiment repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) version=([0-9a-f]{16}) outcome=(kept|dropped) "
                   r"run=([0-9]{1,15}) -->\n```json\n([^\n]{2,20000})\n```")
_EDIT_SLACK_SECONDS = 2


def parse(text: str) -> dict | None:
    """The experiment a ticket's text carries, strict, or None: a heading
    `## Experiment`, then one fenced JSON object with exactly target, find,
    replace, set and should; a target the suite can score; find and
    replace different, each at most MAX_TEXT characters (an empty find
    adds the replace at the end)."""
    text = str(text or "")
    found = _HEADING.search(text)
    if not found:
        return None
    # The first JSON object after the heading, fenced or not: a tracker that
    # keeps text as HTML may hand the block back without its fence.
    start = text.find("{", found.end())
    if start < 0 or start - found.end() > 200:
        return None
    try:
        data, _end = json.JSONDecoder().raw_decode(text[start:start + 20000])
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"target", "find", "replace", "set", "should"}:
        return None
    if data["target"] not in SCORABLE or data["set"] not in SETS:
        return None
    if not all(isinstance(data[k], str) for k in ("find", "replace", "should")) or not data["replace"].strip() or data["find"] == data["replace"]:
        return None
    if len(data["find"]) > MAX_TEXT or len(data["replace"]) > MAX_TEXT or not 1 <= len(data["should"].strip()) <= 300:
        return None
    return {"target": data["target"], "find": data["find"], "replace": data["replace"], "set": data["set"], "should": " ".join(data["should"].split())}


def section(experiment: dict) -> dict:
    """The experiment as a section of a ticket's document
    (agentlib/ticketstyle.py `document`): its heading, and its JSON on one
    line, which survives a tracker that keeps text as HTML."""
    return {"heading": "Experiment", "text": json.dumps({k: experiment[k] for k in ("target", "find", "replace", "set", "should")}, ensure_ascii=True)}


def fingerprint(experiment: dict) -> str:
    """The experiment's version: a changed change is scored again."""
    raw = json.dumps({k: experiment[k] for k in ("target", "find", "replace", "set")}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def apply(today: str, experiment: dict) -> str | None:
    """Today's target with the change made, or None when the text to find
    is not in it exactly once (the target moved on: the experiment says
    so and is not scored). An empty `find` adds `replace` at the end, as a
    paragraph of its own: a scout that reads only the web cannot quote
    today's rubric, but it can add a rule to it."""
    if experiment["find"] == "":
        return today.rstrip("\n") + "\n\n" + experiment["replace"].strip() + "\n"
    if today.count(experiment["find"]) != 1:
        return None
    return today.replace(experiment["find"], experiment["replace"])


def pick(cases: list[dict], set_: str, most: int = MAX_CASES) -> list[dict]:
    """The cases to replay: the experiment's set first, then the other set
    (a change must not break what works), newest first, at most `most`."""
    if set_ == "all":
        return cases[:most]
    own = [c for c in cases if c["set"] == set_]
    other = [c for c in cases if c["set"] != set_]
    first = own[: max(1, (most * 3) // 4)] if own else []
    return first + other[: most - len(first)]


def decide(cases: list[dict], baseline: dict, candidate: dict, set_: str) -> tuple[str, str]:
    """(kept | dropped, why), from the two judges' verdicts by case id.
    Kept only when the change gets more of its set right than today's
    prompt, is no worse on all of them (replaycases.compare), and gets
    none of the other set wrong that today's prompt gets right."""
    own = [c for c in cases if set_ == "all" or c["set"] == set_]
    before, after = replaycases.score(own, baseline), replaycases.score(own, candidate)
    whole_before, whole_after = replaycases.score(cases, baseline), replaycases.score(cases, candidate)
    worse, words = replaycases.compare(whole_before, whole_after)
    if not own or not after["answered"]:
        return "dropped", f"no case of its set ({set_}) could be replayed, so nothing shows it helps"
    if worse:
        return "dropped", f"it scores worse on the replayed cases ({words})"
    for other in sorted({c["set"] for c in cases} - ({set_} if set_ != "all" else set())):
        theirs = [c for c in cases if c["set"] == other]
        lost = replaycases.score(theirs, baseline)["right"] - replaycases.score(theirs, candidate)["right"]
        if lost > 0:
            return "dropped", f"it gets {lost} {other} case(s) wrong that today's prompt gets right"
    if after["right"] <= before["right"]:
        return "dropped", (f"it gets no more of its set ({set_}) right: {after['right']} of {after['answered']} against today's "
                           f"{before['right']} of {before['answered']}")
    return "kept", (f"it gets more of its set ({set_}) right, {after['right']} of {after['answered']} against today's {before['right']} of "
                    f"{before['answered']}, and is no worse on the rest ({words})")


def scorecard(repo: str, issue: int, experiment: dict, outcome: str, why: str, cases: list[dict], baseline: dict, candidate: dict) -> str:
    """The comment on the experiment's ticket, and its part of the digest."""
    rows = "\n".join(f"| {c['id']} | {c['set']} | {replaycases.expected(c)[2]} | {baseline.get(c['id'], '-')} | {candidate.get(c['id'], '-')} |"
                     for c in cases)
    return (f"### Experiment {repo}#{int(issue)}: {outcome}\n\n"
            f"It should: {prompts.one_line(experiment['should'], 300)}. Target `{experiment['target']}`, set `{experiment['set']}`.\n\n"
            f"**{'Kept' if outcome == 'kept' else 'Dropped'}**: {why}.\n\n"
            "| Case | Set | Expected | Today | With the change |\n| --- | --- | --- | --- | --- |\n" + rows + "\n")


def _escaped(data) -> str:
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040").replace("--", "-\\u002d")


def comment(repo: str, issue: int, version: str, outcome: str, run: int, numbers: dict) -> str:
    """One line of the Experiments ledger."""
    if outcome not in ("kept", "dropped") or not re.fullmatch(r"[0-9a-f]{16}", version or "") or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo or ""):
        raise ValueError("bad Experiments ledger line")
    return f"<!-- agent-experiment repo={repo} issue={int(issue)} version={version} outcome={outcome} run={int(run)} -->\n```json\n{_escaped(numbers)}\n```"


def _edited(entry: dict) -> bool:
    created, updated = entry.get("created_at"), entry.get("updated_at")
    if not updated or updated == created:
        return False
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


def lines(comments: list, author: str) -> list[dict]:
    """Every well-formed line `author` wrote and never edited, oldest first,
    each (repo, issue, version) once (the first): {repo, issue, version,
    outcome, run, at, numbers}. Whether the run that wrote it checks out is
    the caller's to ask."""
    out, seen = [], set()
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or _edited(entry):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        try:
            numbers = json.loads(match.group(6))
            at = markers.parse_time(entry["created_at"])
        except (ValueError, KeyError, TypeError):
            continue
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "version": match.group(3), "outcome": match.group(4),
                    "run": int(match.group(5)), "at": at, "numbers": numbers if isinstance(numbers, dict) else {}})
    out.sort(key=lambda line: line["at"])
    kept = []
    for line in out:
        key = (line["repo"], line["issue"], line["version"])
        if key not in seen:
            seen.add(key)
            kept.append(line)
    return kept


def kept_for(ledger: list[dict], repo: str, issue: int, version: str) -> str:
    """This experiment version's outcome on the ledger: kept, dropped, or ''
    (not scored yet)."""
    line = next((l for l in ledger if l["repo"] == repo and l["issue"] == issue and l["version"] == version), None)
    return line["outcome"] if line else ""
