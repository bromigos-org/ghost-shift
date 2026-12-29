"""The loop guard's live measure (GS-886): whether stopping a lab run at its
first confirmed loop costs live work anything.

The b2 bench (pages/loop-guard-bench.json) found that `stop_first` lost no
passes and used about 28% fewer tokens on the lab's model, but only 17 of
its 30 cases could be scored. So the live runs are watched too: each week,
the lab runs since the switch (their Accounts ledger `lab spent` lines say
`loop_guard=1`) against the lab runs of the same length of time before it
(lines with no loop guard). A run passed when its change merged: a Runs
ledger `merged` line for that work run, or, for a merged line that names no
work run, for its ticket after the run. A run counts once it merged or is
SETTLE_DAYS old. Tokens are input plus output.

A regression is a pass rate more than PASS_DROP lower, or a median run more
than TOKEN_RISE dearer, with at least MIN_RUNS runs on each side: the shift
doctor's `loop_guard` check files it as a ticket. Code decides; standard
library only.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median

__all__ = ["WINDOW_DAYS", "SETTLE_DAYS", "MIN_RUNS", "PASS_DROP", "TOKEN_RISE", "MODE", "lab_runs", "compare"]

WINDOW_DAYS = 28        # each side of the switch
SETTLE_DAYS = 3         # a run that has not merged counts as not passed once this old
MIN_RUNS = 10           # fewer on either side: numbers only, no verdict
PASS_DROP = 0.10        # ten points of pass rate
TOKEN_RISE = 0.10       # a tenth more tokens for the median run
MODE = "stop_first"     # the mode being watched; runs with no mode are "before"


def lab_runs(spent: list, merged: list) -> list[dict]:
    """The lab's runs from the Accounts ledger's spent lines
    (markers.spent_entries), trial repositories left out, each with whether
    it merged (markers.merged_entries): {run, repo, issue, at, tokens, mode,
    merged}. `mode` is the run's loop guard, None for a run from before the
    layer had one."""
    by_work = {m["work"] for m in merged if m.get("work")}
    by_ticket: dict = {}
    for m in merged:
        if not m.get("work") and m.get("at"):
            by_ticket.setdefault((str(m.get("repo") or "").lower(), m.get("issue")), []).append(m["at"])
    out, seen = [], set()
    for line in spent:
        if line.get("family") != "lab" or line.get("trial") or not line.get("at") or line.get("run") in seen:
            continue
        seen.add(line.get("run"))
        tokens = line.get("tokens") or {}
        at = line["at"]
        done = line["run"] in by_work or any(when >= at for when in by_ticket.get((str(line.get("repo") or "").lower(), line.get("issue")), []))
        out.append({"run": line["run"], "repo": line.get("repo"), "issue": line.get("issue"), "at": at,
                    "tokens": int(tokens.get("input") or 0) + int(tokens.get("output") or 0), "mode": line.get("loop_guard"), "merged": done})
    return sorted(out, key=lambda r: r["at"])


def _side(runs: list) -> dict:
    tokens = [r["tokens"] for r in runs]
    passed = sum(1 for r in runs if r["merged"])
    return {"runs": len(runs), "passed": passed, "pass_rate": round(passed / len(runs), 3) if runs else None,
            "tokens_median": median(tokens) if tokens else None, "tokens_total": sum(tokens)}


def compare(runs: list, now: datetime) -> dict | None:
    """The switch's before and after: {switch_at, before, after, regression:
    [what got worse, in words], enough: both sides have MIN_RUNS}. None
    before the first run with the watched mode."""
    first = next((r["at"] for r in runs if r["mode"] == MODE), None)
    if first is None:
        return None
    settled = [r for r in runs if r["merged"] or r["at"] <= now - timedelta(days=SETTLE_DAYS)]
    after_from = max(first, now - timedelta(days=WINDOW_DAYS))
    after = [r for r in settled if r["mode"] == MODE and r["at"] >= after_from]
    before = [r for r in settled if r["mode"] is None and first - timedelta(days=WINDOW_DAYS) <= r["at"] < first]
    b, a = _side(before), _side(after)
    enough = b["runs"] >= MIN_RUNS and a["runs"] >= MIN_RUNS
    worse = []
    if enough:
        if a["pass_rate"] < b["pass_rate"] - PASS_DROP:
            worse.append(f"the pass rate fell from {b['pass_rate']:.0%} to {a['pass_rate']:.0%}")
        if b["tokens_median"] and a["tokens_median"] > b["tokens_median"] * (1 + TOKEN_RISE):
            worse.append(f"the median run's tokens rose from {b['tokens_median']:,.0f} to {a['tokens_median']:,.0f}")
    return {"switch_at": first, "before": b, "after": a, "enough": enough, "regression": worse}
