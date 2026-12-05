"""Measures: a check before the gate scored on the cases it is for, by the
experiments job (docs/schedules.md, "The experiments"; agentlib/experiments.py
scores rubric changes, this scores checks).

A ticket in this repository asks for one with a block in its text:

    ## Measure

    ```json
    {"measure": "standins", "findings": 64, "approved": 20,
     "should": "<one line: what it should show>"}
    ```

`standins` (agentlib/standins.py; the related change): the Reviews ledger's gate
verdicts that asked for changes with a "Stand-in more generous than the real
thing" finding (the newest `findings` of them) and its approvals at low risk
(the newest `approved`), each replayed through the stand-in check on the
change the gate saw. It passes when the check flags a stand-in on at least
half of the findings it could replay and nothing at all on the approved
changes. The experiments job writes its line in the `Experiments` ledger
(`kept` for passed, `dropped` for failed, so a version is scored once) and
the scorecard on the ticket, which stays open for a person.

Code decides; no model reads the outcome. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

from . import markers, prompts

__all__ = ["MEASURES", "MAX_FINDINGS", "MAX_APPROVED", "STANDIN_WORDS", "parse", "fingerprint", "standin_cases", "decide", "scorecard"]

MEASURES = ("standins",)
MAX_FINDINGS = 64
MAX_APPROVED = 20
STANDIN_WORDS = "Stand-in more generous than the real thing"
_HEADING = re.compile(r"^(?:#{2,3}\s*)?Measure:?\s*$", re.M | re.I)


def parse(text: str) -> dict | None:
    """The measure a ticket's text carries, strict, or None: a heading
    `## Measure`, then one JSON object with exactly measure, findings,
    approved and should."""
    text = str(text or "")
    found = _HEADING.search(text)
    if not found:
        return None
    start = text.find("{", found.end())
    if start < 0 or start - found.end() > 200:
        return None
    try:
        data, _end = json.JSONDecoder().raw_decode(text[start:start + 4000])
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"measure", "findings", "approved", "should"} or data["measure"] not in MEASURES:
        return None
    for key, most in (("findings", MAX_FINDINGS), ("approved", MAX_APPROVED)):
        if isinstance(data[key], bool) or not isinstance(data[key], int) or not 1 <= data[key] <= most:
            return None
    if not isinstance(data["should"], str) or not 1 <= len(data["should"].strip()) <= 300:
        return None
    return {"measure": data["measure"], "findings": data["findings"], "approved": data["approved"], "should": " ".join(data["should"].split())}


def fingerprint(measure: dict) -> str:
    """The measure's version: a changed measure is scored again."""
    raw = json.dumps({k: measure[k] for k in ("measure", "findings", "approved")}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _case(entry: markers.ReviewEntry, set_: str) -> dict:
    return {"id": f"{entry.repo}#{entry.issue}@{entry.sha[:12]}", "set": set_, "repo": entry.repo, "issue": entry.issue, "base": entry.base,
            "commit": entry.sha}


def standin_cases(entries: list, findings: int, approved: int) -> tuple[list[dict], list[dict]]:
    """(the gate's requests for changes with a stand-in finding, its
    approvals at low risk), newest first, each commit once, at most
    `findings` and `approved`: the gate's own verdicts only (never a check
    before it, never the second reviewer), with the base it reviewed against."""
    flagged, clean, seen = [], [], set()
    for entry in sorted(entries, key=lambda e: e.at or markers.parse_time("1970-01-01T00:00:00Z"), reverse=True):
        if entry.engine not in ("gate", "") or entry.error or not re.fullmatch(r"[0-9a-f]{40}", entry.sha or "") \
                or not re.fullmatch(r"[0-9a-f]{40}", entry.base or ""):
            continue
        key = (entry.repo, entry.issue, entry.sha)
        if key in seen:
            continue
        if entry.verdict == "request_changes" and any(STANDIN_WORDS in str(r) for r in entry.reasons or []) and len(flagged) < findings:
            seen.add(key)
            flagged.append(_case(entry, "findings"))
        elif entry.verdict == "approve" and entry.risk == "low" and not entry.by and len(clean) < approved:
            seen.add(key)
            clean.append(_case(entry, "approved"))
    return flagged, clean


def decide(found: dict, results: dict) -> tuple[str, str, dict]:
    """(kept | dropped, why, numbers) from {case id: {"set", "flagged"}} of
    the cases that could be replayed: kept when the check flags a stand-in
    on at least half of the findings and nothing on the approved changes."""
    findings = [r for r in results.values() if r["set"] == "findings"]
    approved = [r for r in results.values() if r["set"] == "approved"]
    caught = sum(1 for r in findings if r["flagged"])
    false = sum(1 for r in approved if r["flagged"])
    numbers = {"measure": found["measure"], "findings": len(findings), "caught": caught, "approved": len(approved), "false_hits": false,
               "asked": {"findings": found["findings"], "approved": found["approved"]}}
    if not findings or not approved:
        return "dropped", "too few cases could be replayed to say (" + f"{len(findings)} finding(s), {len(approved)} approval(s))", numbers
    if caught * 2 < len(findings):
        return "dropped", f"it flagged {caught} of {len(findings)} recorded stand-in findings, fewer than half", numbers
    if false:
        return "dropped", f"it flagged {false} of {len(approved)} approved changes, where it should flag none", numbers
    return "kept", f"it flagged {caught} of {len(findings)} recorded stand-in findings and none of {len(approved)} approved changes", numbers


def scorecard(repo: str, issue: int, found: dict, outcome: str, why: str, results: dict) -> str:
    """The comment on the measure's ticket, and its part of the digest."""
    rows = "\n".join(f"| {case} | {r['set']} | {'flagged' if r['flagged'] else '-'} | {prompts.one_line(r.get('kinds') or '', 80)} |"
                     for case, r in sorted(results.items(), key=lambda kv: (kv[1]["set"], kv[0])))
    return (f"### Measure {repo}#{int(issue)}: {'passed' if outcome == 'kept' else 'not passed'}\n\n"
            f"It should: {prompts.one_line(found['should'], 300)}. Measure `{found['measure']}`.\n\n"
            f"**{'Passed' if outcome == 'kept' else 'Not passed'}**: {why}.\n\n"
            "| Case | Set | The check | Kinds |\n| --- | --- | --- | --- |\n" + rows + "\n")
