"""Tokens per review, this week against the week before.

The gate's Reviews ledger line names the tokens its answers took (`input=`,
`output=`, `cached=`, from the gateway's own usage) and, once decision records
are routed, how many records it was shown (`records=`). The weekly retro shows
the two weeks side by side, and the reviews with routed records against those
without, so a change to what the gate is shown (routing the decision records,
a shorter brief) is measured by what it saved, not guessed. Measuring only:
nothing decides from these numbers. Standard library only.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median

__all__ = ["WEEK_DAYS", "report", "render"]

WEEK_DAYS = 7


def _row(entries: list) -> dict:
    """{reviews, measured, input_mean, input_median, output_mean, cached_share}
    of `entries`; the means over those whose line names their tokens."""
    measured = [e for e in entries if isinstance(getattr(e, "tokens", None), dict) and "input" in e.tokens]
    inputs = [e.tokens["input"] for e in measured]
    outputs = [e.tokens.get("output", 0) for e in measured]
    cached = sum(e.tokens.get("cached", 0) for e in measured)
    return {"reviews": len(entries), "measured": len(measured),
            "input_mean": round(sum(inputs) / len(inputs)) if inputs else 0,
            "input_median": round(median(inputs)) if inputs else 0,
            "output_mean": round(sum(outputs) / len(outputs)) if outputs else 0,
            "cached_share": round(cached / sum(inputs), 2) if inputs and sum(inputs) else 0.0}


def report(review_entries: list, now: datetime) -> dict:
    """{this_week, last_week, routed, unrouted}: each a `_row`. The weeks are
    the last WEEK_DAYS days and the WEEK_DAYS before them; routed and unrouted
    split the two weeks together by whether the line says how many decision
    records the gate was shown. Only the gate's verdicts count (a line with
    no gate model, the tests' word or a failure, took no tokens)."""
    def within(entry, start, end):
        at = getattr(entry, "at", None)
        return at is not None and start <= at < end
    gate = [e for e in review_entries if getattr(e, "engine", "") in ("gate", "") and getattr(e, "model", "")]
    week = timedelta(days=WEEK_DAYS)
    this = [e for e in gate if within(e, now - week, now + timedelta(seconds=1))]
    last = [e for e in gate if within(e, now - 2 * week, now - week)]
    both = this + last
    return {"days": WEEK_DAYS, "this_week": _row(this), "last_week": _row(last),
            "routed": _row([e for e in both if getattr(e, "records", None) is not None]),
            "unrouted": _row([e for e in both if getattr(e, "records", None) is None])}


def render(numbers: dict) -> list[str]:
    """The retro's lines for `report`'s numbers; [] when no review of the two
    weeks names its tokens."""
    if not numbers or not (numbers["this_week"]["measured"] or numbers["last_week"]["measured"]):
        return []

    def say(label: str, row: dict) -> str:
        if not row["measured"]:
            return f"- {label}: {row['reviews']} review(s), none with its tokens on record"
        return (f"- {label}: {row['measured']} of {row['reviews']} review(s) measured, {row['input_mean']:,} input tokens on average "
                f"(median {row['input_median']:,}, {int(row['cached_share'] * 100)}% from the cache), {row['output_mean']:,} output")
    lines = [f"Tokens per gate review (the gateway's own counts; the {numbers['days']} days to now against the {numbers['days']} before):",
             say("This week", numbers["this_week"]), say("The week before", numbers["last_week"])]
    if numbers["routed"]["measured"]:
        lines += [say("Shown only the decision records that apply", numbers["routed"]), say("Shown every record in force", numbers["unrouted"])]
    return lines + [""]
