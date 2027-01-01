"""Reconcile a claimed cascade baseline directly against ledger evidence."""

from __future__ import annotations

import json
from datetime import datetime

from . import markers
from .cascadebaseline import (
    SIZE,
    TOKEN_FIELDS,
    EvidenceError,
    Ledgers,
    by_ticket,
    merge_order,
    merge_record,
    ref,
    run_record,
    start_key,
    ticket,
)


def _equal(claim, expected) -> bool:
    # Compare JSON types as well as values (True is not a count of one).
    return json.dumps(claim, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _cohort(ledgers: Ledgers, since: datetime, until: datetime) -> list[dict]:
    candidates = []
    for starts in by_ticket(ledgers.starts).values():
        first = min(starts, key=lambda line: (line["at"], line["run"], line["epoch"]))
        if first["mode"] == "new" and first["why"] == "lane:quick" and since <= first["at"] < until:
            candidates.append(first)
    if len(candidates) < SIZE:
        raise EvidenceError(f"eligible cohort has {len(candidates)} tickets, needs {SIZE}")
    return sorted(candidates, key=lambda line: (line["at"], ticket(line)))[:SIZE]


def _audit_ticket(first: dict, dispatches: list[dict], spending: list[dict],
                  merges: list[dict], until: datetime) -> dict:
    name = ref(ticket(first))
    matching = {d["work"]: d["at"] for d in dispatches if start_key(d) == start_key(first)
                and first["at"] <= d["at"] < until}
    if len(matching) != 1:
        raise EvidenceError(f"{name}: expected one dispatch for the initial start, found {len(matching)}")
    initial, began = next(iter(matching.items()))
    dispatched = {d["work"]: d["at"] for d in dispatches}
    spent = {s["run"]: s for s in spending}

    def time_of(run: int) -> datetime | None:
        if run in dispatched:
            return dispatched[run]
        if run in spent:
            return spent[run]["at"]
        return None

    valid, rejected = [], []
    for merge in merges:
        merged_at = merge["at"]
        at = time_of(merge["work"])
        if merged_at < began or merged_at >= until:
            rejected.append((merge, "outside eligible window"))
        elif merge["explicit_work"] and (at is None or at < began or at > merged_at):
            rejected.append((merge, "unresolved work run"))
        else:
            valid.append(merge)
    final = min(valid, key=merge_order, default=None)

    def cost(run: int, at: datetime) -> dict:
        entry = spent.get(run)
        return run_record(run, entry if entry and at <= entry["at"] < until else None)

    corrections = []
    for run in (dispatched.keys() | spent.keys()) - {initial}:
        at = time_of(run)
        if at is not None and began <= at < until and (final is None or at <= final["at"]):
            corrections.append((at, run))
    return {
        "ticket": name,
        "initial": cost(initial, began),
        "corrections": [cost(run, at) for at, run in sorted(corrections)],
        "final_pass": final is not None,
        "merge": merge_record(final) if final else None,
        "rejected_merges": [{**merge_record(merge), "reason": reason}
                            for merge, reason in sorted(rejected, key=lambda pair: merge_order(pair[0]))],
    }


def _cost_totals(records: list[dict]) -> dict:
    known = [record["tokens"] for record in records if record["tokens"] is not None]
    return {"runs": len(records), "missing_costs": len(records) - len(known),
            **{field: sum(tokens[field] for tokens in known) for field in TOKEN_FIELDS}}


def differences(claim, ledgers: Ledgers, since: datetime, until: datetime) -> list[str]:
    """Rebuild the expected rows and totals without calling the reporter."""
    if not isinstance(claim, dict):
        return ["report must be an object"]
    if claim.get("since") != markers.iso(since) or claim.get("until") != markers.iso(until):
        return ["report window differs from the supplied window"]

    cohort = _cohort(ledgers, since, until)
    refs = [ref(ticket(start)) for start in cohort]
    rows = claim.get("tickets")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return ["report must contain a cohort of ticket rows"]
    if [row.get("ticket") for row in rows] != refs:
        return ["cohort differs from the eligible tickets in the Runs ledger"]

    dispatches, spending, merges = map(by_ticket, (ledgers.dispatches, ledgers.spending, ledgers.merges))
    expected = []
    problems = []
    for row, first in zip(rows, cohort):
        key = ticket(first)
        calculated = _audit_ticket(first, dispatches.get(key, []), spending.get(key, []), merges.get(key, []), until)
        expected.append(calculated)
        if not _equal(row, calculated):
            fields = sorted(field for field in row.keys() | calculated.keys()
                            if field not in row or field not in calculated or not _equal(row[field], calculated[field]))
            problems.append(f'{calculated["ticket"]}: ticket row differs from the ledgers ({", ".join(fields)})')

    totals = claim.get("totals")
    if not isinstance(totals, dict):
        return problems + ["report must contain totals"]
    passed = len([row for row in expected if row["merge"] is not None])
    expected_totals = {
        "initial": _cost_totals([row["initial"] for row in expected]),
        "corrections": _cost_totals([run for row in expected for run in row["corrections"]]),
        "passed": passed,
        "pass_rate": passed / len(refs),
    }
    for field, value in expected_totals.items():
        if not _equal(totals.get(field), value):
            problems.append(f"totals.{field} differs from the ledgers")
    return problems
