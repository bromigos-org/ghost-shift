"""Measures: a check before the gate scored on the cases it is for, by the
experiments job (docs/schedules.md, "The experiments"; agentlib/experiments.py
scores rubric changes, this scores checks).

A ticket in this repository asks for one with a block in its text:

    ## Measure

    ```json
    {"measure": "standins", "findings": 64, "approved": 20,
     "should": "<one line: what it should show>"}
    ```

`standins` (agentlib/standins.py): the Reviews ledger's gate
verdicts that asked for changes with a "Stand-in more generous than the real
thing" finding (the newest `findings` of them) and its approvals at low risk
(the newest `approved`), each replayed through the stand-in check on the
change the gate saw. It passes when the check flags a stand-in on at least
half of the findings it could replay and nothing at all on the approved
changes. The experiments job writes its line in the `Experiments` ledger
(`kept` for passed, `dropped` for failed, so a version is scored once) and
the scorecard on the ticket, which stays open for a person.

`scope` (agentlib/scopejudge.py) also names `owner`:

    {"measure": "scope", "findings": 40, "approved": 20, "owner": 30,
     "should": "<one line>"}

Its cases are the gate's requests for changes with an out-of-scope finding
(SCOPE_WORDS in a reason; the newest `findings`), its approvals at low risk
(the newest `approved`), and the owner's own decisions on pull requests (the
newest `owner`: a merge says the judge should not veto it, a close without a
merge that it should), each replayed through the scope judge. It passes when
the judge agrees with the owner on at least 80% of those decisions and flags
no more than 5% of the approved changes (scopejudge.passed); how many gate
findings it caught is shown beside them. Until a `scope` line passed, the
judge is advisory (scopejudge.holds).

Code decides; no model reads the outcome. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

from . import markers, prompts, scopejudge

__all__ = ["MEASURES", "MAX_FINDINGS", "MAX_APPROVED", "MAX_OWNER", "STANDIN_WORDS", "SCOPE_WORDS", "parse", "fingerprint", "standin_cases",
           "scope_cases", "owner_cases", "decide", "scorecard"]

MEASURES = ("standins", "scope")
MAX_FINDINGS = 64
MAX_APPROVED = 20
MAX_OWNER = 40
STANDIN_WORDS = "Stand-in more generous than the real thing"
# The gate has no fixed heading for its check 2 ("No unrelated changes", prompts/review.md): a reason counts as an
# out-of-scope finding when it says so in one of these words, or leads with the scope judge's own headings.
SCOPE_WORDS = re.compile(r"unrelated change|drive-by|out of scope|outside (?:the |what the )?(?:ticket|issue)|not asked for|did not ask for"
                         r"|beyond (?:the |what the )?(?:ticket|issue)|scope creep|test was disabled|disabled or skipped", re.I)
_SHA = re.compile(r"[0-9a-f]{40}")
_HEADING = re.compile(r"^(?:#{2,3}\s*)?Measure:?\s*$", re.M | re.I)


def parse(text: str) -> dict | None:
    """The measure a ticket's text carries, strict, or None: a heading
    `## Measure`, then one JSON object with exactly measure, findings,
    approved and should, and for `scope` also owner."""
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
    if not isinstance(data, dict) or data.get("measure") not in MEASURES:
        return None
    sizes = (("findings", MAX_FINDINGS), ("approved", MAX_APPROVED)) + ((("owner", MAX_OWNER),) if data["measure"] == "scope" else ())
    if set(data) != {"measure", "should", *(key for key, _most in sizes)}:
        return None
    for key, most in sizes:
        if isinstance(data[key], bool) or not isinstance(data[key], int) or not 1 <= data[key] <= most:
            return None
    if not isinstance(data["should"], str) or not 1 <= len(data["should"].strip()) <= 300:
        return None
    return {"measure": data["measure"], **{key: data[key] for key, _most in sizes}, "should": " ".join(data["should"].split())}


def fingerprint(measure: dict) -> str:
    """The measure's version: a changed measure is scored again."""
    raw = json.dumps({k: measure[k] for k in ("measure", "findings", "approved", "owner") if k in measure}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _case(entry: markers.ReviewEntry, set_: str) -> dict:
    return {"id": f"{entry.repo}#{entry.issue}@{entry.sha[:12]}", "set": set_, "repo": entry.repo, "issue": entry.issue, "base": entry.base,
            "commit": entry.sha}


def standin_cases(entries: list, findings: int, approved: int) -> tuple[list[dict], list[dict]]:
    """(the gate's requests for changes with a stand-in finding, its
    approvals at low risk), newest first, each commit once, at most
    `findings` and `approved`: the gate's own verdicts only (never a check
    before it, never the second reviewer), with the base it reviewed against."""
    return _gate_cases(entries, findings, approved, lambda reason: STANDIN_WORDS in reason)


def scope_cases(entries: list, findings: int, approved: int) -> tuple[list[dict], list[dict]]:
    """(the gate's requests for changes with an out-of-scope finding, its
    approvals at low risk): as standin_cases, the finding read by
    SCOPE_WORDS."""
    return _gate_cases(entries, findings, approved, lambda reason: bool(SCOPE_WORDS.search(reason)))


def _gate_cases(entries: list, findings: int, approved: int, finding) -> tuple[list[dict], list[dict]]:
    flagged, clean, seen = [], [], set()
    for entry in sorted(entries, key=lambda e: e.at or markers.parse_time("1970-01-01T00:00:00Z"), reverse=True):
        if entry.engine not in ("gate", "") or entry.error or not re.fullmatch(r"[0-9a-f]{40}", entry.sha or "") \
                or not re.fullmatch(r"[0-9a-f]{40}", entry.base or ""):
            continue
        key = (entry.repo, entry.issue, entry.sha)
        if key in seen:
            continue
        if entry.verdict == "request_changes" and any(finding(str(r)) for r in entry.reasons or []) and len(flagged) < findings:
            seen.add(key)
            flagged.append(_case(entry, "findings"))
        elif entry.verdict == "approve" and entry.risk == "low" and not entry.by and len(clean) < approved:
            seen.add(key)
            clean.append(_case(entry, "approved"))
    return flagged, clean


def owner_cases(decisions: list, owners, most: int) -> list[dict]:
    """The owner's own decisions on pull requests, newest first, each commit
    once, at most `most`: {repo, issue, pull, commit, base, decision: merged
    | closed, by, at} records whose `by` is one of `owners` (any case). A
    merge is a case the judge should pass, a close without a merge one it
    should veto. A record of any other shape, or anyone else's, is left out."""
    owners = {str(o).lower() for o in owners or [] if isinstance(o, str) and o}
    out, seen = [], set()
    good = [d for d in decisions or [] if isinstance(d, dict) and isinstance(d.get("at"), str)]
    for d in sorted(good, key=lambda d: d["at"], reverse=True):
        if len(out) >= most:
            break
        if d.get("decision") not in ("merged", "closed") or str(d.get("by") or "").lower() not in owners:
            continue
        if not all(isinstance(d.get(k), str) and _SHA.fullmatch(d[k]) for k in ("commit", "base")):
            continue
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", str(d.get("repo") or "")):
            continue
        if any(isinstance(d.get(k), bool) or not isinstance(d.get(k), int) or d[k] < 0 for k in ("issue", "pull")):
            continue
        key = (d["repo"], d["commit"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"id": f"{d['repo']}!{d['pull']}@{d['commit'][:12]}", "set": "owner", "repo": d["repo"], "issue": d["issue"], "pull": d["pull"],
                    "base": d["base"], "commit": d["commit"], "wanted": "pass" if d["decision"] == "merged" else "veto"})
    return out


def decide(found: dict, results: dict) -> tuple[str, str, dict]:
    """(kept | dropped, why, numbers) from {case id: {"set", "flagged"}} of
    the cases that could be replayed: kept when the check flags a stand-in
    on at least half of the findings and nothing on the approved changes.
    A `scope` measure is decided by _decide_scope."""
    if found.get("measure") == "scope":
        return _decide_scope(found, results)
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


def _decide_scope(found: dict, results: dict) -> tuple[str, str, dict]:
    """The scope judge's: an owner case agrees when the judge vetoes exactly
    the changes the owner closed; kept when it agrees on at least 80% of
    them and flags no more than 5% of the approved changes
    (scopejudge.passed)."""
    findings = [r for r in results.values() if r.get("set") == "findings"]
    approved = [r for r in results.values() if r.get("set") == "approved"]
    owner = [r for r in results.values() if r.get("set") == "owner" and r.get("wanted") in ("pass", "veto")]
    caught = sum(1 for r in findings if r["flagged"])
    false = sum(1 for r in approved if r["flagged"])
    agreed = sum(1 for r in owner if bool(r["flagged"]) == (r["wanted"] == "veto"))
    numbers = {"measure": found["measure"], "findings": len(findings), "caught": caught, "approved": len(approved), "false_hits": false,
               "owner": len(owner), "agreed": agreed, "asked": {"findings": found["findings"], "approved": found["approved"], "owner": found["owner"]}}
    if not owner or not approved:
        return "dropped", f"too few cases could be replayed to say ({len(owner)} owner decision(s), {len(approved)} approval(s))", numbers
    said = (f"it agreed with the owner on {agreed} of {len(owner)} decisions ({_pct(agreed, len(owner))}) and flagged {false} of "
            f"{len(approved)} approved changes ({_pct(false, len(approved))}); it caught {caught} of {len(findings)} recorded out-of-scope findings")
    if not scopejudge.passed(numbers):
        bar = f"it needs at least {_pct(scopejudge.AGREE_AT_LEAST, 1)} agreement and at most {_pct(scopejudge.FALSE_AT_MOST, 1)} false vetoes"
        return "dropped", f"{said}: {bar}", numbers
    return "kept", said, numbers


def _pct(part: float, whole: float) -> str:
    return f"{round(100 * part / whole)}%" if whole else "-"


def scorecard(repo: str, issue: int, found: dict, outcome: str, why: str, results: dict) -> str:
    """The comment on the measure's ticket, and its part of the digest."""
    rows = "\n".join(f"| {case} | {r['set']}{_wanted(r)} | {'flagged' if r['flagged'] else '-'} | {prompts.one_line(r.get('kinds') or '', 80)} |"
                     for case, r in sorted(results.items(), key=lambda kv: (kv[1]["set"], kv[0])))
    return (f"### Measure {repo}#{int(issue)}: {'passed' if outcome == 'kept' else 'not passed'}\n\n"
            f"It should: {prompts.one_line(found['should'], 300)}. Measure `{found['measure']}`.\n\n"
            f"**{'Passed' if outcome == 'kept' else 'Not passed'}**: {why}.\n\n"
            + (_scope_numbers(results) if found.get("measure") == "scope" else "") +
            "| Case | Set | The check | Kinds |\n| --- | --- | --- | --- |\n" + rows + "\n")


def _scope_numbers(results: dict) -> str:
    """The scope judge's two numbers, said on their own lines of the card."""
    owner = [r for r in results.values() if r.get("set") == "owner" and r.get("wanted") in ("pass", "veto")]
    approved = [r for r in results.values() if r.get("set") == "approved"]
    agreed = sum(1 for r in owner if bool(r["flagged"]) == (r["wanted"] == "veto"))
    false = sum(1 for r in approved if r["flagged"])
    return (f"Agreement with the owner: {agreed} of {len(owner)} ({_pct(agreed, len(owner))}; at least {_pct(scopejudge.AGREE_AT_LEAST, 1)}).\n"
            f"False vetoes on approved changes: {false} of {len(approved)} ({_pct(false, len(approved))}; at most {_pct(scopejudge.FALSE_AT_MOST, 1)}).\n\n")


def _wanted(result: dict) -> str:
    """An owner case's decision beside its set: what the judge should have said."""
    return {"pass": " (merged)", "veto": " (closed)"}.get(result.get("wanted"), "") if result.get("set") == "owner" else ""
