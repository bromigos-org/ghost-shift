"""A model on trial against the two review seats (2026-12-16; docs/schedules.md,
"A model on trial").

A newer model is not better for us because its maker says so. business.yml
`review.trial_models` names it, and the experiments job, which plants one
known fault a day in each of four of our own merged changes and asks the gate
and the second seat about them (agentlib/defects.py), asks it too: the same
change, the same rubric, its answer deciding nothing. `verdicts` compares it
with each seat on the changes both answered, so neither is judged on the
other's easier days; the shift doctor's `routing_evidence` files the ticket.

It measures one thing, finding a planted one-line fault. It does not say how
often a model turns good work away, how it writes, or what it costs;
`scripts/model_bench.py` asks the first by hand, before a seat changes.

Standard library only; pure functions over the ledger's parsed lines.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from . import defects

MIN_PAIRS = 20      # planted changes both answered, before anything is said: five days of four
GAP = 0.10          # the share of faults found that one must lead the other by
DAYS = 28


def verdicts(ledger: list[dict], now: datetime, days: int = DAYS) -> list[dict]:
    """[{model, seat, pairs, found, seat_found, outcome}] for each model on
    trial and each seat; outcome `better`, `worse`, `even` or `early`."""
    since = now - timedelta(days=days)
    by: dict = {}
    for line in ledger:
        if line["at"] >= since and line["status"] != "unavailable":
            by.setdefault(line["reviewer"], {})[(line["case"], line["at"].strftime("%Y-%m-%d"))] = line["status"] == "caught"
    out = []
    for name in sorted(by):
        if not name.startswith(defects.TRIAL):
            continue
        for seat in defects.REVIEWERS:
            shared = set(by[name]) & set(by.get(seat) or {})
            if not shared:
                continue
            mine, theirs = (sum(by[who][key] for key in shared) / len(shared) for who in (name, seat))
            lead = round(mine - theirs, 4)
            out.append({"model": name[len(defects.TRIAL):], "seat": seat, "pairs": len(shared), "found": mine, "seat_found": theirs,
                        "outcome": "early" if len(shared) < MIN_PAIRS else "better" if lead >= GAP else "worse" if lead <= -GAP else "even"})
    return out


def words(row: dict) -> str:
    return (f"{row['model']} found {row['found']:.0%} of the planted faults, the {row['seat']} seat {row['seat_found']:.0%}, "
            f"on the same {row['pairs']} change(s)")


def decided(rows: list[dict]) -> list[dict]:
    """What is worth a ticket, in `routingwatch.beaten`'s shape: a model that
    clearly beat a seat, and one that has been compared enough with every
    seat and beat none, whose trial should end."""
    out = []
    for model in sorted({row["model"] for row in rows}):
        mine = [row for row in rows if row["model"] == model]
        wins = [row for row in mine if row["outcome"] == "better"]
        for row in wins:
            out.append({"kind": "trial_won", "said": words(row), "fix": "ask it our clean changes too (`python3 scripts/model_bench.py`), then "
                        f"business.yml `review.{'gate_model` or `review.gate_fallback_models' if row['seat'] == 'gate' else 'second_models'}`, "
                        "keeping it another family than the writer"})
        if not wins and mine and all(row["outcome"] in ("even", "worse") for row in mine):
            out.append({"kind": "trial_over", "said": "; ".join(words(row) for row in mine), "fix": "business.yml `review.trial_models`: take it off"})
    return out
