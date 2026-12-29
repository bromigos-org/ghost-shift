"""Main-model switches a keep-unless-task-changed rule would have prevented,
and the cache they re-billed (ticket 2523; the measurement before ticket 2213's
routing change). Log-only: it reads ledger lines it is given and decides
nothing; routing and cross-family review never read it.

A *switch* is a start (a Runs ledger `kind=start` line naming its `model=`)
whose model differs from the start before it on the same ticket (repo,
issue and subject), that earlier start read from the whole ledger given,
inside the window or before it. Only switches whose own start falls inside
the window are counted. Each is:

  * `avoidable`    both starts carry the task hash (`task=`, markers.task_hash
                   of the ticket's title and body) and it is the same: the
                   rule "keep the main model unless the task changed" would
                   have kept the earlier model;
  * `task_changed` both carry it and it differs: the rule allows the switch;
  * `unknown`      either start has no task hash: not counted either way.

The re-billing estimate follows each switch's start to the work run it
became (its `dispatched` line: same repo, issue, epoch and Act run id,
`run=`) and that run's `spent` line on the Accounts ledger:

  * `cache_write`  the switched-to runs' cache writes: what they wrote to a
                   model's cache, an upper bound of what keeping the model
                   could have saved (a new run writes some cache anyway);
  * `excess`       each run's cache writes over the median cache writes of
                   the window's same-model follow-up starts on a ticket (a
                   start after another start with the same model) whose run
                   reported cache writes, summed:
                   the part a switch added over a start that kept its model.

A switch whose run has no dispatched or spent line, or whose spent line
reports no cache writes (Codex reports none), is counted under
`no_tokens`, never as zero cost.

Standard library only."""

from __future__ import annotations

import statistics
from datetime import datetime

__all__ = ["KINDS", "report", "words"]

KINDS = ("avoidable", "task_changed", "unknown")


def _ticket(entry: dict) -> tuple:
    return (entry["repo"], entry["issue"], entry.get("subject") or "")


def _work_runs(entries: list[dict]) -> dict:
    """{id(start): the work run it became}. Act writes a start line and,
    once GitHub names the run, its `dispatched` line, both with its own run
    id as `run=` (scripts/act.py, `runtime.run_id()` on both). So a start
    takes the dispatched line with the same repo, issue, subject, epoch and
    `run=`. A start with no such line (its dispatch failed, or no `run=`),
    or one sharing that key with another start, has none."""
    starts, works = {}, {}
    for entry in entries:
        if not entry["run"]:
            continue
        key = _ticket(entry) + (entry["epoch"], entry["run"])
        if entry["kind"] == "start":
            starts.setdefault(key, []).append(entry)
        elif entry["kind"] == "dispatched" and entry["work"]:
            works.setdefault(key, entry["work"])
    return {id(mine[0]): works[key] for key, mine in starts.items() if len(mine) == 1 and key in works}


def report(entries: list[dict], spent: list[dict], since: datetime, until: datetime) -> dict:
    """`entries`: markers.run_entries of the Runs ledger, oldest first;
    `spent`: markers.spent_entries of the Accounts ledger. The window is
    [since, until)."""
    if since >= until:
        raise ValueError("the window's start must come before its end")
    works = _work_runs(entries)
    cache_by_run = {}
    for line in spent:
        if not line.get("trial") and "cache_write" in line["tokens"]:
            cache_by_run[line["run"]] = cache_by_run.get(line["run"], 0) + line["tokens"]["cache_write"]
    last: dict = {}
    switches, same_model, followups, starts = [], [], 0, 0
    for entry in entries:
        if entry["kind"] != "start" or not entry["model"] or entry["trial"]:
            continue
        key = _ticket(entry)
        before = last.get(key)
        last[key] = entry
        inside = entry["at"] is not None and since <= entry["at"] < until
        if not inside:
            continue
        starts += 1
        if before is None:
            continue
        work = works.get(id(entry))
        tokens = cache_by_run.get(work) if work else None
        if before["model"] == entry["model"]:
            followups += 1
            if tokens is not None:
                same_model.append(tokens)
            continue
        if not entry["task"] or not before["task"]:
            kind = "unknown"
        else:
            kind = "avoidable" if entry["task"] == before["task"] else "task_changed"
        switches.append({"repo": entry["repo"], "issue": entry["issue"], "subject": entry.get("subject") or "",
                         "from": before["model"], "to": entry["model"], "kind": kind, "why": entry["why"],
                         "at": entry["at"].strftime("%Y-%m-%dT%H:%M:%SZ"), "work": work, "cache_write": tokens})
    median = int(statistics.median(same_model)) if same_model else None
    totals = {}
    for kind in KINDS:
        mine = [s for s in switches if s["kind"] == kind]
        known = [s["cache_write"] for s in mine if s["cache_write"] is not None]
        totals[kind] = {"switches": len(mine), "with_tokens": len(known), "no_tokens": len(mine) - len(known),
                        "cache_write": sum(known),
                        "excess": sum(max(0, t - median) for t in known) if median is not None else None}
    why = {}
    for s in switches:
        if s["kind"] == "avoidable":
            why[s["why"] or "none"] = why.get(s["why"] or "none", 0) + 1
    return {"since": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "until": until.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "starts": starts, "same_model_followups": followups,
            "same_model_followups_with_tokens": len(same_model), "same_model_median_cache_write": median,
            "totals": totals, "avoidable_by_why": dict(sorted(why.items())), "switches": switches}


def words(result: dict) -> str:
    lines = [f"Main-model switches, {result['since']} to {result['until']} (log-only; routing does not read this)",
             f"Starts naming a model in the window: {result['starts']}"]
    for kind in KINDS:
        row = result["totals"][kind]
        excess = "n/a (no same-model follow-up with tokens)" if row["excess"] is None else f"{row['excess']:,}"
        lines.append(f"{kind}: {row['switches']} switches; cache writes {row['cache_write']:,} tokens over {row['with_tokens']} runs, "
                     f"{row['no_tokens']} with no tokens; over the same-model median: {excess}")
    median = result["same_model_median_cache_write"]
    lines.append(f"Same-model follow-up starts: {result['same_model_followups']}, {result['same_model_followups_with_tokens']} with cache writes, "
                 + "their median " + ("n/a" if median is None else f"{median:,}"))
    if result["avoidable_by_why"]:
        lines.append("Avoidable switches by why the start chose its writer: "
                     + ", ".join(f"{k} {v}" for k, v in result["avoidable_by_why"].items()))
    return "\n".join(lines)
