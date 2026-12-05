"""The replay suite's cases, from real tickets (docs/how-it-works.md,
"The replay suite").

Every ticket a ghost's change was merged for is a case: where it started
(the commit the gate reviewed against), what it was asked (the ticket's task
hash, and whether its acceptance contract is on record), what the reviewers
said on the way (the gate's first verdict, how many times it asked for
changes, the second reviewer's verdict) and how it ended. The ledgers already
hold all of it; this module reads the cases out of them, by code.

Cases split as the research recommends (Anthropic's eval guide, Datadog's
replays): `regression` (merged with no request for changes: a change to a
prompt, a rule or a model must keep these passing) and `capability` (merged
after corrections: what a better ghost would have got right the first time).

`agreement` measures the judge we have today, the gate, against people's and
the second reviewer's real decisions: on the commits both the gate and the
second reviewer judged, how often they agreed; and of the gate's approvals
that merged, how many were later reverted. That is how far to trust a
judge's score on a replay before the replay judge exists.

Standard library only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

__all__ = ["cases", "agreement", "expected", "score", "compare", "DAYS"]

DAYS = 30


def _counted(entry) -> bool:
    return getattr(entry, "verdict", "") in ("approve", "reject", "request_changes") and not getattr(entry, "error", "")


def cases(merged_lines: list, review_entries: list, run_entries: list, contracts: list, now: datetime, days: int = DAYS) -> list[dict]:
    """The cases of the tickets merged in the last `days`, newest first."""
    now = now.astimezone(timezone.utc)
    since = now - timedelta(days=days)
    out = []
    for line in merged_lines:
        at = line.get("at")
        if at is None or at < since or line.get("trial"):
            continue
        repo, issue = line["repo"], line["issue"]
        reviews = sorted([e for e in review_entries if e.repo == repo and e.issue == issue and _counted(e) and (e.at is None or e.at <= at)],
                         key=lambda e: e.at or now)
        gates = [e for e in reviews if getattr(e, "engine", "") in ("gate", "")]
        seconds = [e for e in reviews if getattr(e, "engine", "") == "second"]
        asked = sum(1 for e in gates if e.verdict in ("reject", "request_changes"))
        task = next((e["task"] for e in reversed(run_entries) if e.get("repo") == repo and e.get("issue") == issue and e.get("kind") == "start"
                     and e.get("task") and (e.get("at") is None or e["at"] <= at)), "")
        # A merged line may carry no commit (an older line, or a test's): the case has none to replay from.
        sha = line.get("sha") or ""
        merged_review = next((e for e in reversed(gates) if sha and e.sha == sha), None)
        out.append({"id": f"{repo}#{issue}", "repo": repo, "issue": issue, "pr": line.get("pr"), "merged_sha": sha,
                    "base": (merged_review.base if merged_review is not None else "") or "", "task": task,
                    "contract": bool(task) and any(c.get("repo") == repo and c.get("issue") == issue and c.get("task") == task for c in contracts),
                    "first_gate": gates[0].verdict.replace("reject", "request_changes") if gates else "",
                    # The commit the gate first judged, and the default branch it judged it against: where a replay asks again.
                    "first_sha": gates[0].sha if gates else "", "first_base": (gates[0].base if gates else "") or "",
                    "gate_asked": asked, "second": seconds[-1].verdict.replace("reject", "request_changes") if seconds else "",
                    "set": "capability" if asked else "regression", "merged_at": at.strftime("%Y-%m-%d")})
    out.sort(key=lambda c: c["merged_at"], reverse=True)
    return out


def agreement(review_entries: list, reverted_prs: set, the_cases: list) -> dict:
    """How far to trust the gate as a judge: {both, agreed} on the commits
    both it and the second reviewer judged, and {approved, reverted} of the
    gate's approvals that merged (`reverted_prs`: `repo#pr` of the merged
    pull requests a later revert names)."""
    gate = {(e.repo, e.issue, e.sha): e.verdict for e in review_entries if getattr(e, "engine", "") in ("gate", "") and _counted(e)}
    second = {(e.repo, e.issue, e.sha): e.verdict for e in review_entries if getattr(e, "engine", "") == "second" and _counted(e)}
    both = [key for key in second if key in gate]
    same = sum(1 for key in both if (gate[key] == "approve") == (second[key] == "approve"))
    approved = [c for c in the_cases if c["first_gate"] == "approve"]
    return {"both": len(both), "agreed": same, "approved": len(approved),
            "reverted": sum(1 for c in approved if f"{c['repo']}#{c['pr']}" in reverted_prs)}


def expected(case: dict) -> tuple[str, str, str]:
    """What a replay of the gate should answer for a case: (base, commit,
    verdict). A regression case at its merged commit: approve. A capability
    case at the commit the gate first judged: request_changes (people and
    the later rounds showed it needed changes)."""
    if case["set"] == "regression":
        return case["base"], case["merged_sha"], "approve"
    return case["first_base"], case["first_sha"], "request_changes"


def score(cases_: list[dict], verdicts: dict) -> dict:
    """How a judge's replayed verdicts ({case id: approve | request_changes
    | unavailable}) score: against the cases' known outcomes (`expected`),
    and against the second reviewer where it judged the same commit
    (a regression case's merged commit)."""
    answered = [c for c in cases_ if verdicts.get(c["id"]) in ("approve", "request_changes")]
    right = [c for c in answered if verdicts[c["id"]] == expected(c)[2]]
    seconds = [c for c in answered if c["set"] == "regression" and c.get("second") in ("approve", "request_changes")]
    return {"cases": len(cases_), "answered": len(answered), "right": len(right),
            "second": len(seconds), "second_agreed": sum(1 for c in seconds if verdicts[c["id"]] == c["second"]),
            "wrong": sorted(c["id"] for c in answered if c not in right)}


def compare(baseline: dict, candidate: dict) -> tuple[bool, str]:
    """(the candidate is worse, in words): worse when it gets fewer cases
    right than the baseline, or agrees less with the second reviewer, on
    the same cases."""
    def rate(part, whole):
        return part / whole if whole else 1.0
    worse = (rate(candidate["right"], candidate["answered"]) < rate(baseline["right"], baseline["answered"])
             or rate(candidate["second_agreed"], candidate["second"]) < rate(baseline["second_agreed"], baseline["second"]))
    words = (f"baseline: {baseline['right']} of {baseline['answered']} right, agreed with the second reviewer on {baseline['second_agreed']} of "
             f"{baseline['second']}; candidate: {candidate['right']} of {candidate['answered']} right, {candidate['second_agreed']} of "
             f"{candidate['second']}")
    return worse, words
