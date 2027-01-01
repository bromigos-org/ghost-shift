"""How much of one ticket's writer work went into its first attempt and how
much into corrections (ticket 4047, control#6404; the Dossier "What the ghost
fleet produces", docs/dossiers/fleet-tokens-and-waste.md, "First attempt and
corrections").

Read only, from records the system already writes, and nothing estimated:

- **Which run is which**, from the Runs ledger. The work run the ticket's
  earliest dispatched start became (its `dispatched` line, `work=`) is the
  first attempt. Every later run is a correction, named by the event that
  started it: a fix round (the round's own `agent-writer` line, round 2 and
  up, written by the round's run), a start for red checks (`mode=fix`), a
  clean restart (`mode=restart`) or a start again (`mode=new`, after an
  attempt that did not merge).
- **Output tokens**, from the Accounts ledger's `spent` line of each run
  (its `output=`).
- **Active time**, from the run record each run leaves on its ticket
  ("Agent run (...) for #N: started ..., took 46m 12s ..., [Run](.../runs/<id>)"):
  the writer's time from the model's start to the record, without the time
  the run waited for a runner before it.

A measurement a run has no record of is unknown, never zero: a part with
one such run shows its total as unknown, beside the sum of the runs that
were recorded and how many were not (`render`). A run the records name but
cannot place (a hand-over to another account, a rebase round, both of which
are written by the run before it) is listed as unplaced and counted in
neither part.

`reconcile` checks the split against the ledgers' own count: the runs and
the output the Accounts ledger holds for the ticket (runcredit.ticket_total,
the writer's lines only) must be the first attempt's, the corrections' and
the unplaced runs' together. It changes no routing, budget or review: it is
a report. Standard library only.
"""

from __future__ import annotations

import re

from . import markers, runcredit

__all__ = ["split", "reconcile", "render", "record_seconds", "EVENTS"]

# The event that started a run, in words.
EVENTS = {"first": "first attempt", "round": "fix round", "fix": "start for red checks", "restart": "clean restart", "new": "start again"}
# A run record's first words (scripts/work.py, "7. The run record"; agentlib/feed.py `_RUN_RECORD`).
_RECORD = re.compile(r"\AAgent run \((?:fix|new work)\) for #([0-9]{1,9}): started [0-9A-Za-z:-]{1,30}, "
                     r"took (?:([0-9]{1,5})m ([0-9]{1,2})s|unknown) \(limit [0-9]{1,5} min\)")
# The record's link to its own run, at the end of its first paragraph.
_RUN_LINK = re.compile(r"\[Run\]\(https://[^\s)]{1,200}/actions/runs/([0-9]{1,15})\)")


def record_seconds(comments: list[dict], author: str, issue: int) -> dict[int, int | None]:
    """{work run: the seconds its run record says it took, or None when it
    says `unknown`} from the run records by `author` on ticket `issue`
    (its issue's comments, and its pull requests' for a fix run). A record
    without its run's link names no run and is skipped. When two records
    name one run and disagree, the run's time is unknown."""
    out: dict[int, int | None] = {}
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        first = str(comment.get("body") or "").split("\n\n", 1)[0]
        found, link = _RECORD.match(first), _RUN_LINK.search(first)
        if not found or not link or int(found.group(1)) != int(issue):
            continue
        run = int(link.group(1))
        seconds = int(found.group(2)) * 60 + int(found.group(3)) if found.group(2) else None
        out[run] = seconds if run not in out or out[run] == seconds else None
    return out


def _spent(accounts: list[dict], author: str, repo: str, issue: int) -> tuple[dict[int, dict], list[str]]:
    """{run: its spent line} for the ticket. The same line written twice
    counts once; two lines for one run that disagree leave its usage
    unknown, and say so."""
    lines: dict[int, dict] = {}
    problems: list[str] = []
    conflicting: set[int] = set()
    for line in markers.spent_entries(accounts, author):
        if line["repo"] != repo or line["issue"] != int(issue) or not line["run"]:
            continue
        held = lines.get(line["run"])
        if held is not None and (held["tokens"] != line["tokens"] or held["family"] != line["family"]):
            conflicting.add(line["run"])
        lines.setdefault(line["run"], line)
    for run in sorted(conflicting):
        problems.append(f"run {run} has two spent lines that disagree; its usage is unknown")
        lines[run] = {**lines[run], "tokens": {}}
    return lines, problems


def _part(runs: list[dict]) -> dict:
    """A part's totals: each measurement's sum, or None when any run lacks it,
    with the recorded sum and the count of runs that lack it beside it."""
    out: dict = {"runs": runs}
    for key in ("output", "active_s"):
        known = [r[key] for r in runs if r[key] is not None]
        out[f"{key}_recorded"] = sum(known)
        out[f"{key}_missing"] = len(runs) - len(known)
        out[key] = sum(known) if len(known) == len(runs) else None
    return out


def split(repo: str, issue: int, runs: list[dict], accounts: list[dict], records: list[dict], *,
          ledger_author: str, record_author: str) -> dict:
    """One ticket's split: {ticket, first, corrections, unplaced, problems}.
    `runs` and `accounts`: the Runs and Accounts ledgers' comments (written
    by `ledger_author`); `records`: the ticket's issue and pull request
    comments, whose run records are by `record_author`. `first` and
    `corrections` each hold their runs ({run, event, round, output,
    active_s}) and their totals (`_part`); `first` is None when no
    dispatched start of the ticket is in the ledger read."""
    issue = int(issue)
    entries = [e for e in markers.run_entries(runs, ledger_author) if e["repo"] == repo and e["issue"] == issue and not e["trial"]]
    starts = {(e["epoch"], e["run"]): e for e in entries if e["kind"] == "start"}
    dispatched = sorted((e for e in entries if e["kind"] == "dispatched" and e["work"]), key=lambda e: (e["at"] is None, e["at"], e["work"]))
    rounds = {w["run"]: w["round"] for w in markers.writer_entries(runs, ledger_author)
              if w["repo"] == repo and w["issue"] == issue and w["round"] >= 2}
    spent, problems = _spent(accounts, ledger_author, repo, issue)
    took = record_seconds(records, record_author, issue)

    events: dict[int, tuple[str, int]] = {}
    for index, line in enumerate(dispatched):
        if line["work"] in events:
            continue
        mode = (starts.get((line["epoch"], line["run"])) or {}).get("mode") or "new"
        events[line["work"]] = ("first", 0) if index == 0 else (mode if mode in EVENTS else "new", 0)
    for run, round_ in rounds.items():
        if run not in events:
            events[run] = ("round", round_)
    first_run = dispatched[0]["work"] if dispatched else None

    def row(run: int) -> dict:
        event, round_ = events.get(run, ("", 0))
        tokens = (spent.get(run) or {}).get("tokens") or {}
        output = tokens.get("output")
        return {"run": run, "event": event, "round": round_, "output": output if isinstance(output, int) else None,
                "active_s": took.get(run)}

    named = set(events) | set(spent) | set(took)
    ordered = sorted(named)
    first = [row(r) for r in ordered if r == first_run]
    corrections = [row(r) for r in ordered if r in events and r != first_run]
    unplaced = [row(r) for r in ordered if r not in events]
    if first_run is None:
        problems.append("no dispatched start of this ticket is in the Runs ledger read, so its first attempt is not known")
    return {"ticket": f"{repo}#{issue}", "first": _part(first) if first else None, "corrections": _part(corrections),
            "unplaced": unplaced, "problems": problems, "_spent": spent}


def reconcile(result: dict, repo: str, issue: int) -> dict:
    """The split against the Accounts ledger's own total for the ticket
    (runcredit.ticket_total over the writer's spent lines): {runs, output,
    split_runs, split_output, agrees, problems}. Each spent line counts once
    here, as in the split; a ledger that holds one line twice is a finding
    for the running total that counts it twice, not for the split."""
    spent = list(result["_spent"].values())
    total = runcredit.ticket_total(repo, int(issue), spent, [])
    parts = ([result["first"]] if result["first"] else []) + [result["corrections"]]
    placed = [r for p in parts for r in p["runs"]] + result["unplaced"]
    counted = [r for r in placed if r["run"] in result["_spent"]]
    split_output = sum(r["output"] or 0 for r in counted)
    problems = []
    if len(counted) != total["runs"]:
        problems.append(f"the Accounts ledger holds {total['runs']} run(s) for the ticket, the split {len(counted)}")
    if split_output != total["output"]:
        problems.append(f"the Accounts ledger holds {total['output']:,} output tokens for the ticket, the split {split_output:,}")
    return {"runs": total["runs"], "output": total["output"], "split_runs": len(counted), "split_output": split_output,
            "agrees": not problems, "problems": problems}


def _tokens(part: dict) -> str:
    if part["output"] is not None:
        return f"{part['output']:,}"
    return f"unknown ({part['output_recorded']:,} recorded; {part['output_missing']} run(s) with no spent line)"


def _time(seconds: int) -> str:
    return f"{seconds // 60}m {seconds % 60}s"


def _active(part: dict) -> str:
    if part["active_s"] is not None:
        return _time(part["active_s"])
    return f"unknown ({_time(part['active_s_recorded'])} recorded; {part['active_s_missing']} run(s) with no recorded time)"


def _events(part: dict) -> str:
    named = []
    for r in part["runs"]:
        word = EVENTS.get(r["event"], r["event"])
        named.append(f"{word} {r['round']}" if r["event"] == "round" else word)
    return ", ".join(named) or "none"


def render(result: dict, reconciled: dict | None = None) -> str:
    """The split as a Markdown table for the Dossier, unknowns in words."""
    lines = [f"**{result['ticket']}**", "", "| Part | Runs | Started by | Output tokens | Active time |", "|---|---|---|---|---|"]
    for name, part in (("First attempt", result["first"]), ("Corrections", result["corrections"])):
        if part is None:
            lines.append(f"| {name} | unknown | not in the records read | unknown | unknown |")
            continue
        lines.append(f"| {name} | {len(part['runs'])} | {_events(part)} | {_tokens(part) if part['runs'] else '0'} | "
                     f"{_active(part) if part['runs'] else '0m 0s'} |")
    if result["unplaced"]:
        lines.append(f"| Not placed | {len(result['unplaced'])} | not recorded | "
                     f"{', '.join(str(r['output']) if r['output'] is not None else 'unknown' for r in result['unplaced'])} | "
                     f"{', '.join(_time(r['active_s']) if r['active_s'] is not None else 'unknown' for r in result['unplaced'])} |")
    notes = list(result["problems"]) + (list(reconciled["problems"]) if reconciled else [])
    if reconciled and reconciled["agrees"]:
        lines += ["", f"Agrees with the Accounts ledger: {reconciled['runs']} run(s), {reconciled['output']:,} output tokens."]
    for note in notes:
        lines += ["", f"Does not agree: {note}." if reconciled and note in reconciled["problems"] else f"Note: {note}."]
    return "\n".join(lines)
