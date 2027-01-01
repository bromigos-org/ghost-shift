"""Review rules that earn their place (docs/how-it-works.md, "Review rules learned from findings").

Rules the gate reviewer learned from its own findings live in git, in
`review-rules.yml` at the control repository's root, each with a state:

- `candidate`: on trial. The reviewer is shown it and raises it when a
  change does what it describes, under its heading, so its record is kept;
- `active`: proven. The reviewer checks every change for it, like a
  numbered check of its rubric;
- `disabled`: retired. Kept for its record; never shown.

Each rule names the heading its findings start with, so the Reviews ledger
says how it did (agentlib/findingrecord.py): a **catch** when the writer
fixed what it said and the next review approved plainly, a **false hold**
when a rule approved the change with the finding still there, or it was a
follow-up. The weekly retro lists each rule's record, and proposes:

- **promotion** of a candidate with PROMOTE_CATCHES catches or more and at
  most a third as many false holds;
- **disabling** an active rule with DISABLE_HOLDS false holds or more and no
  catch;
- **a new candidate** for a heading the gate gave NEW_GIVEN times or more,
  with a catch, that no rule and no numbered check of the rubric covers.

The file is on the stricter path (agentlib/controlpaths.py CONTROL_GATED):
each change of state is a pull request two model families reviewed, never
the learner's own write. Standard library only.
"""

from __future__ import annotations

import os
import re

from . import miniyaml

__all__ = ["FILE", "STATES", "load", "parse", "prompt_text", "report", "PROMOTE_CATCHES", "DISABLE_HOLDS", "NEW_GIVEN"]

FILE = "review-rules.yml"
STATES = ("candidate", "active", "disabled")
PROMOTE_CATCHES = 3
DISABLE_HOLDS = 3
NEW_GIVEN = 3
MAX_RULES = 40
MAX_RULE_CHARS = 600
_ID = re.compile(r"[a-z][a-z0-9-]{1,48}")
_HEADING = re.compile(r"[A-Z][^\n:]{2,79}")
_DAY = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")
# The rubric's own numbered checks that already name a heading
# (prompts/review.md), and the design judge's: never proposed as new rules.
RUBRIC_HEADINGS = ("Stand-in more generous than the real thing", "Fix without a failing reproduction", "Swallowed error")
NOT_RULES = ("Design judge", "Medium severity on unchanged lines", "High severity on unchanged lines")


class RulesError(ValueError):
    pass


def parse(text: str) -> list[dict]:
    """The rules of a `review-rules.yml` text, in file order: [{id, state,
    heading, rule, since, evidence}]. RulesError for anything else: a rule
    file the reviewer cannot trust is no rule file."""
    try:
        data = miniyaml.loads(text or "")
    except miniyaml.YamlError as error:
        raise RulesError(f"review-rules.yml does not parse: {error}") from error
    if not isinstance(data, dict) or set(data) - {"rules"}:
        raise RulesError("review-rules.yml holds one key, `rules`")
    rules = data.get("rules") or {}
    if not isinstance(rules, dict) or len(rules) > MAX_RULES:
        raise RulesError(f"`rules` is a mapping of at most {MAX_RULES} rules by id")
    out, headings = [], set()
    for rule_id, rule in rules.items():
        if not _ID.fullmatch(str(rule_id)) or not isinstance(rule, dict):
            raise RulesError(f"rule `{rule_id}`: an id of lower-case words and dashes, with its fields under it")
        extra = set(rule) - {"state", "heading", "rule", "since", "evidence"}
        if extra:
            raise RulesError(f"rule `{rule_id}`: unknown field `{sorted(extra)[0]}`")
        state, heading, words, since = rule.get("state"), rule.get("heading"), rule.get("rule"), str(rule.get("since") or "")
        evidence = rule.get("evidence") or []
        if state not in STATES:
            raise RulesError(f"rule `{rule_id}`: state is one of {', '.join(STATES)}")
        if not isinstance(heading, str) or not _HEADING.fullmatch(heading) or heading.lower() in headings:
            raise RulesError(f"rule `{rule_id}`: a heading of its own, a capitalised phrase with no colon, at most 80 characters")
        if not isinstance(words, str) or not 20 <= len(words) <= MAX_RULE_CHARS:
            raise RulesError(f"rule `{rule_id}`: `rule` is 20 to {MAX_RULE_CHARS} characters")
        if not _DAY.fullmatch(since):
            raise RulesError(f"rule `{rule_id}`: `since` is the day it got its state, YYYY-MM-DD")
        if not isinstance(evidence, list) or not all(isinstance(e, str) and 1 <= len(e) <= 200 for e in evidence) or len(evidence) > 12:
            raise RulesError(f"rule `{rule_id}`: `evidence` is a list of at most 12 short lines")
        if state == "active" and not evidence:
            raise RulesError(f"rule `{rule_id}`: an active rule names the evidence it was promoted on")
        headings.add(heading.lower())
        out.append({"id": rule_id, "state": state, "heading": heading, "rule": " ".join(words.split()), "since": since, "evidence": list(evidence)})
    return out


def load(root: str | None = None) -> list[dict]:
    """The control repository's rules ([] when it has no file)."""
    if root is None:
        from . import config
        root = config.repo_root()
    try:
        with open(os.path.join(root, FILE), encoding="utf-8") as handle:
            return parse(handle.read())
    except FileNotFoundError:
        return []


def prompt_text(rules: list[dict]) -> str:
    """The rubric's section of learned rules: the active ones as checks, the
    candidates as notes on trial; '' when there are none to show."""
    active = [r for r in rules if r["state"] == "active"]
    trial = [r for r in rules if r["state"] == "candidate"]
    if not active and not trial:
        return ""
    lines = ["", "## Rules learned from earlier reviews", ""]
    if active:
        lines += ["Check each of these like the numbered checks above. Start a reason under one with its heading and a colon, and cite `path:line`; "
                  "whether it holds the change is decided as for any point (Verdict and risk, below)."]
        lines += [f"- {r['heading']}: {r['rule']}" for r in active]
        lines.append("")
    if trial:
        lines += ["On trial: raise one of these when the change does what it describes, as any other point, classed as Verdict and risk says; "
                  "do not go looking for it beyond the checks above. Start the reason with its heading and a colon, so its record is kept."]
        lines += [f"- {r['heading']}: {r['rule']}" for r in trial]
        lines.append("")
    return "\n".join(lines) + "\n"


def report(rules: list[dict], rows: list[dict]) -> dict:
    """Each rule's record and what the retro proposes (findingrecord.record
    rows: {heading, catches, holds, given}): {rules: [{id, state, heading,
    given, catches, holds, proposal}], new: [rows]}. `proposal` is `promote`,
    `disable` or None."""
    by_heading = {r["heading"].lower(): r for r in rows}
    out = []
    for rule in rules:
        row = by_heading.get(rule["heading"].lower(), {"given": 0, "catches": 0, "holds": 0})
        proposal = None
        if rule["state"] == "candidate" and row["catches"] >= PROMOTE_CATCHES and row["holds"] * 3 <= row["catches"]:
            proposal = "promote"
        elif rule["state"] == "active" and row["holds"] >= DISABLE_HOLDS and row["catches"] == 0:
            proposal = "disable"
        out.append({"id": rule["id"], "state": rule["state"], "heading": rule["heading"], "given": row["given"], "catches": row["catches"],
                    "holds": row["holds"], "proposal": proposal})
    known = {r["heading"].lower() for r in rules} | {h.lower() for h in RUBRIC_HEADINGS}
    new = [r for r in rows if r["given"] >= NEW_GIVEN and r["catches"] >= 1 and r["heading"].lower() not in known
           and not r["heading"].startswith(NOT_RULES)]
    return {"rules": out, "new": new[:5]}
