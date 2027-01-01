#!/usr/bin/env python3
"""The live reviewer's agreement with the owner.

    CONTROL_TOKEN=... python3 scripts/reviewer_agreement.py [--json]

Reads the records of what was decided, read only, and prints how often the
review gate agreed with the owner, overall and for each reviewer version:

  * the gate's verdicts: the control repository's Reviews ledger
    (agentlib/markers.py `ledger_entries`: only lines the workflow wrote);
  * the owner's verdicts, read from what a person did, never from what anyone
    said: a person merged the commit (a `merged` line of the Runs ledger
    `by=person` and not a trial's, as scripts/act.py `merged_line` writes it:
    approved), or a later change reverted it (the
    checked-in outcome cases, data/outcome-cases.json through
    agentlib/replaycases.py `outcome_cases`: sent back). A revert is the
    owner's later word on the same pull request and replaces its merge.

Each owner's verdict is set against the gate's last verdict on that commit
before it. A commit the gate never judged is left out, and so is the second
reviewer's verdict. A reviewer version is the gate model the ledger line
names and the version of prompts/review.md in force when the verdict was
given (git's history of that file), so a new model or a new rubric starts at
"no owner verdicts yet". The current reviewer (business.yml
`review.gate_model` and the rubric's newest commit) comes first.

Exit 0 with a figure (which may say "no owner verdicts yet"), 1 without
CONTROL_TOKEN or when a ledger cannot be read. It changes nothing; the gate
itself (scripts/review.py) does not read this figure.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, jobclients, keptverdict, markers, planner, prompts, replaycases, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

MONTHS = 3                      # the ledgers' months read
REVIEW_PROMPT_FILE = "prompts/review.md"


def _said(text: str) -> str:
    return "request_changes" if text in ("reject", "request_changes") else "approve" if text == "approve" else ""


def _gate_verdicts(review_entries) -> dict:
    """{(repo, sha): [gate entries, oldest first]} of the counted gate verdicts."""
    out: dict = {}
    for entry in review_entries:
        if getattr(entry, "engine", "") not in ("gate", "") or getattr(entry, "error", "") or not _said(getattr(entry, "verdict", "")):
            continue
        out.setdefault((entry.repo, entry.sha), []).append(entry)
    for found in out.values():
        found.sort(key=lambda e: e.at.timestamp() if e.at else 0.0)
    return out


def _last_gate(gates: dict, repo: str, sha: str, issue: int | None = None, before=None):
    found = [e for e in gates.get((repo, sha), []) if (issue is None or e.issue == issue) and (before is None or e.at is None or e.at <= before)]
    return found[-1] if found else None


def owner_verdicts(review_entries, merged_lines, outcome_data, org: str) -> list[dict]:
    """Every owner's verdict on a commit the gate judged, newest first: {id,
    repo, issue, pr, sha, owner, how, reviewer, model, at, reasons, why}.
    `review_entries`: markers.ledger_entries. `merged_lines`:
    markers.merged_entries; only a line `by=person` that is not a trial's is
    an owner's verdict. The engine writes `by` as `tick` (the merge queue
    landed what the tick queued) or `person` and nothing else
    (scripts/act.py `merged_line`), so any other value is not counted. `outcome_data`: the checked-in outcome
    file's contents, read by replaycases.outcome_cases for `org`, so a row
    that reader refuses is no verdict here either."""
    gates = _gate_verdicts(review_entries)
    out: dict = {}
    for line in merged_lines:
        by = str(line.get("by") or "")
        if line.get("trial") or by != "person":
            continue
        gate = _last_gate(gates, line["repo"], line["sha"], line["issue"], line.get("at"))
        if gate is None:
            continue
        out[f"{line['repo']}#{line['pr']}"] = {
            "id": f"{line['repo']}#{line['pr']}", "repo": line["repo"], "issue": line["issue"], "pr": line["pr"], "sha": line["sha"],
            "owner": "approve", "how": "merged by a person", "reviewer": _said(gate.verdict), "model": gate.model or "", "at": gate.at,
            "reasons": list(gate.reasons or [])[:3], "why": ""}
    for row in replaycases.outcome_cases(outcome_data, org):
        gate = _last_gate(gates, row["repo"], row["merged_sha"])
        if gate is None:
            continue
        out[row["id"]] = {
            "id": row["id"], "repo": row["repo"], "issue": row["issue"], "pr": row["pr"], "sha": row["merged_sha"], "owner": "request_changes",
            "how": f"reverted by #{row['reverted_by']}", "reviewer": _said(gate.verdict), "model": gate.model or "", "at": gate.at,
            "reasons": list(gate.reasons or [])[:3], "why": row.get("why") or ""}
    return sorted(out.values(), key=lambda v: (v["at"].timestamp() if v["at"] else 0.0, v["id"]), reverse=True)


def prompt_versions(root: str = "") -> list[tuple[datetime, str]]:
    """When prompts/review.md changed, from git: [(commit time, short id)],
    oldest first; [] when git cannot say (no history, no git), said in a
    notice. A shallow clone knows only its own commits: verdicts before the
    oldest are counted under "before <it>"."""
    try:
        done = subprocess.run(["git", "log", "--format=%H %cI", "--", REVIEW_PROMPT_FILE], cwd=root or config.repo_root(), capture_output=True,
                              text=True, timeout=60, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"::notice::the review prompt's history could not be read: {prompts.one_line(str(error), 200)}", file=sys.stderr)
        return []
    out = []
    for line in done.stdout.splitlines():
        sha, _, when = line.partition(" ")
        try:
            out.append((datetime.fromisoformat(when.strip()).astimezone(timezone.utc), sha[:12]))
        except ValueError:
            continue
    return sorted(out)


def prompt_version(versions: list[tuple[datetime, str]], at) -> str:
    """The version of prompts/review.md in force at `at`: '' when nothing is known."""
    if not versions:
        return ""
    if at is None:
        return versions[-1][1]
    known = [sha for when, sha in versions if when <= at]
    return known[-1] if known else f"before {versions[0][1]}"


def measure(verdicts: list[dict], versions: list[tuple[datetime, str]], model: str = "") -> dict:
    """{all, groups, current}: how many owner verdicts the reviewer agreed
    with, overall and for each reviewer version (gate model, prompt version),
    newest version first; `current` the group of `model` (today's gate) and
    today's prompt, with no cases yet when it has none."""
    def tally(found):
        agreed = sum(1 for v in found if v["reviewer"] == v["owner"])
        return {"cases": len(found), "agreed": agreed, "percent": round(100 * agreed / len(found)) if found else None,
                "overruled": sorted(v["id"] for v in found if v["reviewer"] != v["owner"])}

    groups: dict = {}
    newest: dict = {}
    for v in verdicts:
        key = (v["model"] or "(model not named)", prompt_version(versions, v["at"]) or "(prompt version not known)")
        groups.setdefault(key, []).append(v)
        stamp = v["at"].timestamp() if v["at"] else 0.0
        newest[key] = max(newest.get(key, 0.0), stamp)
    rows = [{"model": key[0], "prompt": key[1], **tally(found)} for key, found in sorted(groups.items(), key=lambda kv: newest[kv[0]], reverse=True)]
    today = (model or "(model not named)", versions[-1][1] if versions else "(prompt version not known)")
    current = next((r for r in rows if (r["model"], r["prompt"]) == today), {"model": today[0], "prompt": today[1], **tally([])})
    return {"all": tally(verdicts), "groups": rows, "current": current}


def lines(measured: dict) -> list[str]:
    """The figure in words, the current reviewer first."""
    def figure(row):
        if not row["cases"]:
            return "no owner verdicts yet"
        return f"agreed with the owner on {row['agreed']} of {row['cases']} ({row['percent']}%)"

    cur = measured["current"]
    out = [f"Current reviewer ({cur['model']}, {REVIEW_PROMPT_FILE} at {cur['prompt']}): {figure(cur)}.",
           f"All reviewer versions: {figure(measured['all'])}."]
    for row in measured["groups"]:
        out.append(f"- {row['model']}, prompt {row['prompt']}: {figure(row)}"
                   + (f"; overruled on {', '.join(row['overruled'][:10])}" if row["overruled"] else "") + ".")
    return out


def owner_records(control, cfg, months: int, now=None) -> tuple[list, list, object]:
    """(review entries, merged lines, outcome file contents) from the Reviews
    and Runs ledgers and the checked-in outcome cases. A ledger that cannot be
    read raises (GitHubError); an outcome file that cannot be read gives no
    reverts, said in a warning."""
    when = now or runtime.now()
    reviews = markers.ledger_entries(runtime.ledger_comments(control, cfg, planner.REVIEWS_TITLE, when, months=months), ACTIONS_BOT)
    merged = markers.merged_entries(runtime.ledger_comments(control, cfg, planner.RUNS_TITLE, when, months=months), ACTIONS_BOT)
    try:
        with open(os.path.join(config.repo_root(), replaycases.OUTCOME_FILE), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        print(f"::warning::the outcome cases were not read, so no revert is counted: {prompts.one_line(str(error), 200)}", file=sys.stderr)
        data = None
    return keptverdict.without_kept(reviews, cfg.control_repo), merged, data


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="reviewer_agreement.py",
                                     description="The review gate's agreement with the owner's verdicts, for each reviewer version (read only).")
    parser.add_argument("--json", action="store_true", help="the numbers as one JSON object")
    args = parser.parse_args(argv)
    if not os.environ.get("CONTROL_TOKEN"):
        print("::error::reviewer_agreement.py reads the Reviews and Runs ledgers: set CONTROL_TOKEN (read only). No figure without them.")
        return 1
    cfg = config.load()
    control = jobclients.control(cfg)          # the engine's own records, on GitHub or on the lab forge
    try:
        entries, merged, data = owner_records(control, cfg, MONTHS)
    except GitHubError as error:
        print(f"::error::the ledgers could not be read, so there is no figure: {prompts.one_line(str(error), 300)}")
        return 1
    verdicts = owner_verdicts(entries, merged, data, cfg.org)
    measured = measure(verdicts, prompt_versions(), cfg.review_gate_model)
    if args.json:
        print(json.dumps(measured, indent=1, sort_keys=True))
    else:
        print("\n".join(lines(measured)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
