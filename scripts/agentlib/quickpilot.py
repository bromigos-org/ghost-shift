"""The cost report for a supplied pilot cohort of quick tickets on the lab
first (ticket 1657, after ticket 1552; agentlib/quicktrial.py;
docs/how-it-works.md "Quick tickets on the lab first").

The opt-in pilot runs 30 quick, low-risk tickets on the lab's model first,
each handing off to a fresh Claude or GPT start when the lab's attempt fails.
Whether lab-first pays depends on what the hand-offs cost, so this report
counts every start a ticket took, by kind:

- a lab start: a start line whose family is `lab`;
- a fallback start: any other start (Claude, GPT, or another family), the
  hand-offs after a lab attempt among them;

and the tickets that merged. Starts per merge is all starts, of both kinds,
on every ticket of the cohort, merged or not, over the merged tickets: a
ticket that took three starts and never merged still costs three starts.
The baseline is the same calculation (`tally`) on the baseline's tickets.

It only reads the Runs ledger and decides nothing: no routing reads it.
Standard library only.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

__all__ = ["PILOT_TICKETS", "BASELINE_DAYS", "LAB", "parse_cohort", "tally", "baseline_keys", "report", "words"]

# The pilot's size.
PILOT_TICKETS = 30
# The baseline when none is supplied: the quick tickets first started in the
# 30 days before the cohort's first start (as quicktrial.BASELINE_DAYS).
BASELINE_DAYS = 30
LAB = "lab"
QUICK_WHY = "lane:quick"
_REF = re.compile(r"\A(?:[A-Za-z0-9_.-]+/)?([A-Za-z0-9_.-]{1,100})#([0-9]{1,9})\Z")


def parse_cohort(data) -> list:
    """A cohort file's tickets, in order and once each, as (repo, issue): a
    JSON list of "repo#7" (or "org/repo#7") strings or {"repo", "issue"}
    objects, or an object with such a list under "tickets". Anything else
    is a ValueError naming the entry."""
    if isinstance(data, dict):
        data = data.get("tickets")
    if not isinstance(data, list):
        raise ValueError("the cohort is not a list of tickets (or an object with a 'tickets' list)")
    out: list = []
    for entry in data:
        if isinstance(entry, str) and _REF.match(entry.strip()):
            match = _REF.match(entry.strip())
            key = (match.group(1), int(match.group(2)))
        elif isinstance(entry, dict) and isinstance(entry.get("repo"), str) and entry["repo"].strip() and type(entry.get("issue")) is int and entry["issue"] > 0:
            key = (entry["repo"].strip().rsplit("/", 1)[-1], entry["issue"])
        else:
            raise ValueError(f"not a ticket: {json.dumps(entry)[:80]}")
        if key[1] <= 0:
            raise ValueError(f"not a ticket: {json.dumps(entry)[:80]}")
        if key not in out:
            out.append(key)
    return out


def _starts(run_lines: list) -> list:
    """The start lines that count: a start with a time, never a scheduled
    job's comparison trial (as quicktrial.measure)."""
    return [e for e in run_lines if e.get("kind") == "start" and e.get("at") is not None and not e.get("trial")]


def tally(keys: list, run_lines: list, merged_lines: list) -> dict:
    """One calculation for the cohort and for the baseline: for each ticket
    (repo, issue) in `keys`, its lab starts, fallback starts and whether it
    merged, and in total {tickets, started, lab_starts, fallback_starts,
    starts, merged, starts_per_merge, tickets_detail}. `starts` is lab plus
    fallback starts on every ticket, merged or not; starts per merge is
    None while nothing merged."""
    starts = _starts(run_lines)
    merged = {(m.get("repo"), m.get("issue")) for m in merged_lines if m.get("at") is not None}
    detail = []
    for key in keys:
        mine = [e for e in starts if (e.get("repo"), e.get("issue")) == key]
        lab = sum(1 for e in mine if e.get("family") == LAB)
        detail.append({"repo": key[0], "issue": key[1], "lab_starts": lab, "fallback_starts": len(mine) - lab, "merged": key in merged})
    lab_total = sum(d["lab_starts"] for d in detail)
    fallback_total = sum(d["fallback_starts"] for d in detail)
    merges = sum(1 for d in detail if d["merged"])
    total = lab_total + fallback_total
    return {"tickets": len(detail), "started": sum(1 for d in detail if d["lab_starts"] or d["fallback_starts"]),
            "lab_starts": lab_total, "fallback_starts": fallback_total, "starts": total, "merged": merges,
            "starts_per_merge": round(total / merges, 2) if merges else None, "tickets_detail": detail}


def baseline_keys(cohort: list, run_lines: list, days: int = BASELINE_DAYS) -> list:
    """The baseline when none is supplied: the quick lane's tickets
    (`why=lane:quick` on their first quick start) first started in the
    `days` before the cohort's first start, the cohort's own tickets left
    out. Empty when no cohort ticket has started."""
    starts = _starts(run_lines)
    began = [e["at"] for e in starts if (e.get("repo"), e.get("issue")) in set(cohort)]
    if not began:
        return []
    until: datetime = min(began)
    since = until - timedelta(days=days)
    first: dict = {}
    for e in sorted(starts, key=lambda e: e["at"]):
        if e.get("why") == QUICK_WHY:
            first.setdefault((e.get("repo"), e.get("issue")), e["at"])
    return sorted((k for k, at in first.items() if since <= at < until and k not in set(cohort)), key=lambda k: first[k])


def report(cohort: list, run_lines: list, merged_lines: list, baseline: list | None = None) -> dict:
    """The pilot's report: {"pilot": tally, "baseline": tally, "baseline_from",
    "wanted", "change_pct"}. `baseline` is the supplied baseline's tickets;
    None takes `baseline_keys`. `change_pct` is the pilot's starts per merge
    over the baseline's, in percent, or None when either has no merge."""
    supplied = baseline is not None
    pilot = tally(cohort, run_lines, merged_lines)
    base = tally(baseline if supplied else baseline_keys(cohort, run_lines), run_lines, merged_lines)
    ours, theirs = pilot["starts_per_merge"], base["starts_per_merge"]
    change = round((ours / theirs - 1) * 100, 1) if ours is not None and theirs else None
    return {"pilot": pilot, "baseline": base, "baseline_from": "supplied" if supplied else f"quick tickets of the {BASELINE_DAYS} days before",
            "wanted": PILOT_TICKETS, "change_pct": change}


def words(result: dict) -> str:
    """The report as text: a line for the pilot, one for the baseline, one
    comparing them, then one line per pilot ticket."""
    def line(name: str, t: dict) -> str:
        spm = "no merge yet" if t["starts_per_merge"] is None else f"{t['starts_per_merge']} starts per merge"
        return (f"{name}: {t['tickets']} tickets ({t['started']} started), {t['lab_starts']} lab starts, "
                f"{t['fallback_starts']} fallback starts, {t['starts']} starts in all, {t['merged']} merged; {spm}")
    pilot = result["pilot"]
    out = [line(f"Pilot ({pilot['tickets']} of {result['wanted']} tickets)", pilot),
           line(f"Baseline ({result['baseline_from']})", result["baseline"])]
    if result["change_pct"] is None:
        out.append("Against the baseline: not comparable until both have a merge.")
    else:
        out.append(f"Against the baseline: starts per merge {result['change_pct']:+}%.")
    for d in pilot["tickets_detail"]:
        out.append(f"- {d['repo']}#{d['issue']}: {d['lab_starts']} lab, {d['fallback_starts']} fallback, {'merged' if d['merged'] else 'not merged'}")
    return "\n".join(out)
