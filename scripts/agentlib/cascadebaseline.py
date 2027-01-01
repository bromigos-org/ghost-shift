"""Inputs and reporting for the offline cascade baseline."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import markers, runcredit
from .github import ACTIONS_BOT

SIZE = 30
TOKEN_FIELDS = ("input", "cached", "output")
USAGE_FIELDS = {"input", "output", "cache_read", "cache_write"}


class EvidenceError(ValueError):
    """The supplied evidence cannot support a complete baseline."""


def ticket(line: dict) -> tuple[str, int]:
    return line["repo"], line["issue"]


def ref(key: tuple[str, int]) -> str:
    return f"{key[0]}#{key[1]}"


def start_key(line: dict) -> tuple:
    # A start and its dispatch carry the same ticket, label epoch, and tick ID.
    return (*ticket(line), line["epoch"], line["run"])


def load_json(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def comments(paths: list[str]) -> list[dict]:
    rows = []
    for path in paths:
        data = load_json(path)
        if not isinstance(data, list):
            raise EvidenceError(f"{path}: expected a list of comments or pages")
        for page in data:
            for row in page if isinstance(page, list) else [page]:
                if (not isinstance(row, dict) or not isinstance(row.get("user"), dict)
                        or not isinstance(row["user"].get("login"), str)
                        or not isinstance(row.get("body"), str)
                        or not isinstance(row.get("created_at"), str)):
                    raise EvidenceError(f"{path}: malformed ledger comment")
                markers.parse_time(row["created_at"])
                rows.append(row)
    return rows


def merge_order(line: dict) -> tuple:
    return line["at"], line["pr"], line["sha"], line["work"]


def merge_record(line: dict) -> dict:
    return {"pr": line["pr"], "at": markers.iso(line["at"]), "work_run": line["work"] or None}


def by_ticket(lines: list[dict]) -> dict[tuple[str, int], list[dict]]:
    grouped: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for line in lines:
        grouped[ticket(line)].append(line)
    return grouped


def unique_runs(rows: list[dict], field: str) -> dict[int, dict]:
    indexed: dict[int, dict] = {}
    for row in rows:
        run = row[field]
        if indexed.setdefault(run, row) != row:
            raise EvidenceError(f"conflicting records for work run {run}")
    return indexed


@dataclass
class Ledgers:
    starts: list[dict]
    dispatches: list[dict]
    spending: list[dict]
    merges: list[dict]

    @classmethod
    def read(cls, runs: list[dict], accounts: list[dict]) -> Ledgers:
        lines = [line for line in markers.run_entries(runs, ACTIONS_BOT)
                 if line["repo"] and line["issue"] and not line["trial"]]
        spend = [line for line in markers.spent_entries(accounts, ACTIONS_BOT)
                 if line["issue"] and line["run"] and not line["trial"]]
        merges = {}
        for comment in runs:
            for line in markers.merged_entries([comment], ACTIONS_BOT):
                if not line["repo"] or not line["issue"] or line["trial"]:
                    continue
                # The shared reader returns 0 for an absent or invalid ID.
                fields = comment["body"].partition(" -->")[0].split()
                ids = [field for field in fields if field.startswith("work=")]
                line["explicit_work"] = bool(ids)
                if len(ids) > 1:
                    line["work"] = 0
                key = (*ticket(line), *merge_order(line), line["explicit_work"])
                merges[key] = line
        dispatches = unique_runs([line for line in lines if line["kind"] == "dispatched" and line["work"]], "work")
        spending = unique_runs(spend, "run")
        for run in dispatches.keys() & spending.keys():
            if ticket(dispatches[run]) != ticket(spending[run]):
                raise EvidenceError(f"conflicting tickets for work run {run}")
        return cls([line for line in lines if line["kind"] == "start"],
                   list(dispatches.values()), list(spending.values()), list(merges.values()))


def run_record(run: int, spend: dict | None) -> dict:
    tokens = None
    if spend and USAGE_FIELDS.intersection(spend["tokens"]):
        tokens = runcredit.tokens_of(spend["family"], spend["tokens"])
    return {"run": run, "tokens": tokens}


def _summarize(records: list[dict]) -> dict:
    total = {"runs": len(records), "missing_costs": 0, **dict.fromkeys(TOKEN_FIELDS, 0)}
    for record in records:
        tokens = record["tokens"]
        if tokens is None:
            total["missing_costs"] += 1
        else:
            for field in TOKEN_FIELDS:
                total[field] += tokens[field]
    return total


def _first_starts(ledgers: Ledgers, since: datetime, until: datetime) -> list[dict]:
    first: dict[tuple[str, int], dict] = {}
    for line in sorted(ledgers.starts, key=lambda line: (line["at"], ticket(line), line["run"], line["epoch"])):
        first.setdefault(ticket(line), line)
    chosen = [line for line in first.values()
              if since <= line["at"] < until and line["mode"] == "new" and line["why"] == "lane:quick"]
    if len(chosen) < SIZE:
        raise EvidenceError(f"eligible cohort has {len(chosen)} tickets, needs {SIZE}")
    return chosen[:SIZE]


def _report_ticket(start: dict, dispatches: list[dict], spending: list[dict],
                   merges: list[dict], until: datetime) -> dict:
    initial = [d for d in dispatches if start_key(d) == start_key(start)
               and start["at"] <= d["at"] < until]
    name = ref(ticket(start))
    if len(initial) != 1:
        raise EvidenceError(f"{name}: expected one dispatch for the initial start, found {len(initial)}")
    initial_run, began = initial[0]["work"], initial[0]["at"]
    costs = {s["run"]: s for s in spending}
    # In-attempt rounds may record spend without a dispatched line. Use that
    # timestamp as the evidence for those runs, and prefer dispatch when held.
    work_times = {run: row["at"] for run, row in costs.items()}
    work_times.update({d["work"]: d["at"] for d in dispatches})
    work_times = {run: at for run, at in work_times.items() if began <= at < until}

    accepted, rejected = None, []
    for merge in sorted(merges, key=merge_order):
        when = merge["at"]
        record = merge_record(merge)
        if not began <= when < until:
            rejected.append({**record, "reason": "outside eligible window"})
        elif merge["explicit_work"] and (merge["work"] not in work_times or work_times[merge["work"]] > when):
            rejected.append({**record, "reason": "unresolved work run"})
        elif accepted is None:
            accepted = merge

    last = accepted["at"] if accepted else until
    records = {}
    for run, at in sorted(work_times.items(), key=lambda pair: (pair[1], pair[0])):
        if at <= last:
            spend = costs.get(run)
            records[run] = run_record(run, spend if spend and at <= spend["at"] < until else None)
    return {"ticket": name, "initial": records.pop(initial_run), "corrections": list(records.values()),
            "final_pass": accepted is not None, "merge": merge_record(accepted) if accepted else None,
            "rejected_merges": rejected}


def report(ledgers: Ledgers, since: datetime, until: datetime) -> dict:
    cohort = _first_starts(ledgers, since, until)
    dispatches, spending, merges = map(by_ticket, (ledgers.dispatches, ledgers.spending, ledgers.merges))
    rows = []
    for start in cohort:
        key = ticket(start)
        rows.append(_report_ticket(start, dispatches.get(key, []), spending.get(key, []), merges.get(key, []), until))
    passed = sum(row["final_pass"] for row in rows)
    return {"since": markers.iso(since), "until": markers.iso(until), "tickets": rows,
            "totals": {"initial": _summarize([row["initial"] for row in rows]),
                       "corrections": _summarize([run for row in rows for run in row["corrections"]]),
                       "passed": passed, "pass_rate": passed / len(rows)}}
