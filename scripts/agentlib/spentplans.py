"""A review no model could give because the plans of all that may read the
change are spent (docs/how-it-works.md, "A review waits for its reviewers'
reset").

On 2026-12-23 the ChatGPT plan was out for three more days and the Copilot
plan's month was used up. Thirteen finished changes had no reviewer left, and
each was started again every hour or so: a slot, the checks and a paid gate
review every time, for the same answer.

The gate's job says so in one phrase of its note (`words`), which reaches the
Reviews ledger with the line's `error=plans_spent` (`code`):

    plans spent (lists 1a2b3c4d5e6f): chatgpt until 2026-12-26T21:59:35Z, copilot

`lists` is the fingerprint of the configured reviewers (`lists_digest`): when
they change, the review is asked for again. The planner reads the phrase back
(`read`) and holds that commit until the first of those plans resets (`hold`).
A model that failed for any other reason is no spent plan, and then nothing
here applies: the review is retried as before.

Standard library only; plain functions, no clock of their own.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from . import approvals, copilot, geminiapi

__all__ = ["CODE", "LIMIT_REACHED", "NAMES", "plan_of", "limit_note", "words", "read", "code", "ours", "Hold", "hold", "TURN", "waits", "said", "plain"]

# The ledger line's `error=`, and the cause a start taken back for it names (agentlib/failcause.py).
CODE = "plans_spent"
NAMES = {"chatgpt": "the ChatGPT plan", "copilot": "the Copilot plan", "copilot-daily": "the Copilot plan's budget for a day",
         "gemini": "the paid Gemini API's budget"}

LIMIT_REACHED = "its plan's usage limit was reached; skipped until it resets"
AT_REST = "the gateway rests its route"
# With no reset known: an hour after the last try, then two, then four, never more than six.
FIRST, MOST = timedelta(hours=1), timedelta(hours=6)

_ISO = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
_PLAN = rf"(?:chatgpt|copilot-daily|copilot|gemini)(?: until {_ISO}| at rest)?"
_WORDS = re.compile(rf"plans spent \(lists ([0-9a-f]{{12}}|none)\): ({_PLAN}(?:, {_PLAN})*)")
_AT = re.compile(rf"\(at ({_ISO})\)")


def _iso(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def plan_of(model: str) -> str:
    """The plan a gateway route spends (a key of NAMES), or '' for one on no plan (the lab's own)."""
    if copilot.is_copilot(model):
        return "copilot-daily" if model.endswith("-daily") else "copilot"
    if geminiapi.is_paid(model):
        return "gemini"
    return "chatgpt" if approvals.model_family(model or "") == "gpt" else ""


def limit_note(reset: float | None = None, resting: bool = False) -> str:
    """What a review's note says of a ChatGPT route whose plan is spent.
    `reset`: the time the answer named (unix seconds). `resting`: the
    gateway's own answer while it rests the route, which can also follow
    another fault."""
    if reset is not None:
        return f"{LIMIT_REACHED} (at {_iso(datetime.fromtimestamp(int(reset), timezone.utc))})"
    return LIMIT_REACHED + (f" ({AT_REST})" if resting else "")


def _spent(model: str, note: str) -> tuple | None:
    """(plan, its named reset or None, whether only the gateway rests it), or None: this model failed for another reason."""
    plan = plan_of(model)
    if plan == "chatgpt" and LIMIT_REACHED in note:
        named = _AT.search(note)
        return plan, _time(named.group(1)) if named else None, AT_REST in note
    if plan.startswith("copilot") and copilot.ALLOWANCE_SPENT in note or plan == "gemini" and geminiapi.BUDGET_SPENT in note:
        return plan, None, False
    return None


def words(cfg, asked) -> str:
    """The phrase, from each model asked and its note ([(model, note)]); ''
    when one of them failed for any other reason, or none was asked."""
    plans: dict = {}
    for model, note in asked:
        found = _spent(model, note or "")
        if found is None:
            return ""
        plan, reset, resting = found
        before = plans.get(plan)
        if before is not None:
            reset = min((r for r in (reset, before[0]) if r is not None), default=None)
            resting = resting and before[1]
        plans[plan] = (reset, resting)
    if not plans:
        return ""
    return (f"plans spent (lists {getattr(cfg, 'review_lists', '') or 'none'}): "
            + ", ".join(plan + (f" until {_iso(reset)}" if reset is not None else " at rest" if resting else "") for plan, (reset, resting) in plans.items()))


def read(text: str) -> dict | None:
    """The phrase in a note, read back: {"lists", "plans": {plan: (its named reset or None, at rest)}}, or None."""
    found = _WORDS.search(str(text or ""))
    if not found:
        return None
    plans = {}
    for part in found.group(2).split(", "):
        name, _, rest = part.partition(" ")
        plans[name] = (_time(rest.removeprefix("until ")) if rest.startswith("until ") else None, rest == "at rest")
    return {"lists": found.group(1), "plans": plans}


def code(note: str) -> str:
    """The error code of a review nobody gave, from its note."""
    return CODE if read(note) else "engine"


def ours(entry) -> bool:
    """Is this Reviews line such a review? It counts as no try, no stop and no failure."""
    return getattr(entry, "verdict", "") == "unavailable" and getattr(entry, "error", "") == CODE


class Hold(NamedTuple):
    until: datetime | None      # None: it may be asked for again now
    plans: tuple = ()           # the plans waited for (keys of NAMES)
    known: bool = False         # `until` is a plan's reset, not a guess
    second: bool = False        # it is the second reviewer's place that nobody could fill


def _of_the_calendar(plan: str, at: datetime) -> datetime | None:
    """Copilot's allowance comes back at 00:00 UTC on the first of a month (docs/copilot.md), a day's budget at the next 00:00.
    So, no sooner, does the paid Gemini API's: its routes' budgets are a month's (`budget_duration: 1mo`) and so is
    Google's spend cap (docs/gemini.md). Until 2026-12-24 it had no reset here, so an hour's guess, then two, released
    kept work whose other plans waited for 26 December: on the night of 23 December 81 runs on 48 tickets were
    started again, each spending a run, the checks and often a fix round, for the same answer."""
    day = at.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if plan in ("copilot", "gemini"):
        return (day.replace(day=1) + timedelta(days=32)).replace(day=1)
    return day + timedelta(days=1) if plan == "copilot-daily" else None


def hold(lines, lists: str, chatgpt: datetime | None, answered, now: datetime, retry: timedelta) -> Hold | None:
    """Whether a commit's review waits for a plan. `lines`: the Reviews
    ledger's unanswered lines for it, oldest first. `lists`: today's
    `lists_digest`. `chatgpt`: the ChatGPT plan's reset as the round knows
    it, or None. `answered(plan, since)`: has that plan answered anything
    since? `retry`: `review.review_retry_minutes`, the shortest pause.

    None: the last line is no such review, so the retry goes as before."""
    last = lines[-1] if lines else None
    if last is None or not ours(last) or last.at is None:
        return None
    found = read(" ".join(last.reasons))
    if found is None:
        return None
    plans, second = tuple(found["plans"]), getattr(last, "engine", "") == "second"
    if now - last.at < retry:
        first = Hold(last.at + retry, plans, second=second)
    else:
        first = Hold(None, plans, second=second)
    if found["lists"] != (lists or "none") or any(answered(plan, last.at) for plan in plans):
        return first
    resets, unknown, rests = [], False, False
    for plan, (named, resting) in found["plans"].items():
        reset = named or _of_the_calendar(plan, last.at) or (chatgpt if plan == "chatgpt" else None)
        if reset is None:
            unknown, rests = True, rests or resting
        else:
            resets.append(reset)
    until, known = min(resets, default=None), bool(resets)
    if unknown:
        tries, seen = 0, set()
        for entry in reversed(lines):
            if not ours(entry):
                break
            if (entry.run or id(entry)) not in seen:
                seen.add(entry.run or id(entry))
                tries += 1
        # A route the gateway only rests may have failed for another reason: its first pause is the ordinary one.
        guess = last.at + min(MOST, (min(retry, FIRST) if rests else FIRST) * 2 ** min(10, max(0, tries - 1)))
        if until is None or guess < until:
            until, known = guess, False
    if until <= now:
        return first
    return Hold(max(until, first.until or until), plans, known, second)


WAITS = "its reviewers' plans are out: "
SECOND = "a second company's review"
# The same wait once the plans may answer again, while the reviews that piled up go in turns (agentlib/reviewpile.py).
TURN = f"it waits its turn for {SECOND}: "
_AT_WAIT, _SPENT = re.compile(_ISO), re.compile(r"on a spent plan \(([^)]*)\)")


def plain(why, clock) -> str:
    """The same for people, from the ticket's line: who has to read it, until when, and which plans are used up.
    `clock`: a time as they read it. The time comes first, since a screen may cut the end off."""
    why = str(why or "")
    if why.startswith(TURN):
        return f"Waiting its turn for {SECOND}: many finished changes waited for the same reviewers, and they go a few at a time."
    at, named = _AT_WAIT.search(why), _SPENT.search(why)
    plans = named.group(1) if named else NAMES["chatgpt"]        # the older line names that plan alone
    if plans.count(" and ") > 1:
        plans = plans.split(" and ")[0] + " and others"        # all their names would be cut off mid-sentence
    return ("Waiting for " + (SECOND if SECOND in why else "a reviewer") + (f", until {clock(_time(at.group(0)))}" if at else "")
            + f": {plans} {'are' if ' and ' in plans else 'is'} used up.")


def waits(why) -> bool:
    """Is this wait's reason a review held for its reviewers' plans?"""
    return str(why or "").startswith((WAITS, TURN))


def said(held: Hold) -> str:
    """The ticket's line for a review that waits."""
    names = " and ".join(NAMES[plan] for plan in held.plans)
    when = _iso(held.until)
    who = (f"it waits for {SECOND}, and every model that may give it is" if held.second
           else "every model that may review these commits is")
    return (f"{WAITS}{who} on a spent plan ({names}); the review waits "
            + (f"for the first reset, at {when}" if held.known else f"until {when}, no reset being known") + ", or until one of them answers again")
