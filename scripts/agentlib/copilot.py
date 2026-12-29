"""The owner's GitHub Copilot plan, behind the lab's model gateway
(docs/copilot.md).

The gateway serves the plan's models as `copilot-<id>` (lab-infra
helm/litellm-wrapper, "Copilot"). The plan is a monthly allowance of AI
credits billed per token and shared with the owner's own editor use, so the
engine uses it as a fallback and a second opinion only, never as the only
path for anything and never for bulk:

    is_copilot(model)          is this a Copilot route?
    usable(cfg, models)        the models without Copilot's when it is off
    refusal(code, body)        why a Copilot route's HTTP error means "not there"
    status_words(status)       the same for a local-path run's gateway status
    credits_line(...)          the month's use against the allowance, in words
    thresholds_passed(...)     which notice thresholds the month's use passed

`business.yml` `copilot.on` is the one switch: off (or no `copilot` block),
config.parse takes every Copilot model out of every list that names one, so
nothing asks it. Counting is the gateway's own (the shift doctor's `copilot`
check reads it through the account broker): LiteLLM prices each request
with GitHub's published per-token rates, and 100 credits are one dollar.

Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["PREFIX", "PLAN_CREDITS", "THRESHOLDS", "is_copilot", "usable", "refusal", "status_words", "credits_line", "thresholds_passed"]

PREFIX = "copilot-"
# Copilot Max (GitHub's plans page, 2026-12-02): 10,000 base and 10,000 flex
# credits a month. `copilot.plan_credits` in business.yml says otherwise.
PLAN_CREDITS = 20000
# The month's share of the allowance at which the doctor raises a notice:
# half, and four fifths (the coordinator's decision of 2026-12-02).
THRESHOLDS = (0.5, 0.8)

_SPENT = re.compile(r"quota|exceed|allowance|billing|payment|budget|insufficient|usage limit|premium", re.I)
# "Rate limit exceeded" says too many at once, not that the month is spent: read as spent it held a change until the next month.
_RATE = re.compile(r"rate.?limit|too many requests", re.I)
_PLAN = re.compile(r"quota|allowance|billing|payment|budget|insufficient|usage limit|premium", re.I)
_SIGNIN = re.compile(r"unauthori[sz]ed|authenticat|token (?:is )?(?:invalid|expired)|sign.?in|forbidden|not enabled|access denied", re.I)


# The words of a refusal for a spent plan (agentlib/spentplans.py reads them back).
ALLOWANCE_SPENT = "the Copilot plan's allowance is spent (or its budget refused the call)"


def is_copilot(model: str) -> bool:
    """A gateway route on the owner's Copilot plan."""
    return isinstance(model, str) and model.startswith(PREFIX)


def usable(cfg, models) -> tuple:
    """`models` without Copilot's when the switch is off; as they are when on."""
    if getattr(cfg, "copilot_on", False):
        return tuple(models)
    return tuple(m for m in models if not is_copilot(m))


def refusal(code: int, body: str = "") -> str:
    """Why a Copilot route's HTTP error means the model is not there for now
    (the caller asks the next one, as if it were not configured), in words
    for the run's record; '' for an error that is not about the plan or its
    sign-in (a 400 about the request itself, a 5xx, which the caller's own
    retries handle)."""
    text = body or ""
    # The gateway may pass GitHub's answer on as it was or wrap it (a 400 or
    # a 5xx whose message carries GitHub's words): the words decide.
    if code == 429 and _RATE.search(text) and not _PLAN.search(text):
        return "the Copilot plan's rate limit answered"
    if code == 402 or (code in (400, 403, 429) or code >= 500) and _SPENT.search(text):
        return ALLOWANCE_SPENT
    if code == 401 or (code == 403 or code >= 500) and _SIGNIN.search(text):
        return "the gateway's Copilot sign-in was refused"
    if code == 403:
        return "the Copilot route refused the call (the key may not list it, or the plan does not offer the model)"
    if code == 429:
        return "the Copilot plan's rate limit answered"
    return ""


def status_words(status: str) -> str:
    """refusal() for a local-path run's `gateway_status` (`http_<code>`)."""
    found = re.fullmatch(r"http_([0-9]{3})", status or "")
    return refusal(int(found.group(1))) if found else ""


def credits_line(used: float, plan: int, engine: float | None = None) -> str:
    """"About 10,120 of 20,000 credits this month (51%), 8,400 of them the
    engine's; an estimate from the gateway's own prices." """
    share = used / plan if plan else 0.0
    mine = f", {engine:,.0f} of them through the engine's keys" if engine is not None else ""
    return (f"About {used:,.0f} of {plan:,} Copilot credits used this month through the gateway ({share * 100:.0f}%){mine}; "
            "an estimate from GitHub's published per-token prices, not GitHub's own meter, and the owner's editor use is not in it.")


def thresholds_passed(used: float, plan: int) -> tuple:
    """The THRESHOLDS the month's use has reached, lowest first."""
    if not plan:
        return ()
    return tuple(t for t in THRESHOLDS if used >= t * plan)
