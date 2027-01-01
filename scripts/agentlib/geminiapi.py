"""Google's Gemini API on the business's own Google Cloud project, paid tier,
behind the lab's model gateway (docs/gemini.md).

The gateway serves four routes on the paid key (lab-infra
helm/litellm-wrapper `geminiPaid`): Gemini 4 Carbon, Neon and Hydrogen, and
Gemini 3.5 Flash-Lite. Paid by the token, so the engine uses them where they
add a reviewer family or a context the plans lack, after the subscriptions,
never as anything's first or only model:

    is_paid(model)              is this one of the paid Gemini routes?
    usable(cfg, models)         the models without them while the switch is off
    context_tokens(model)       how much input a route takes (1M), or 0
    refusal(code, body)         why a paid route's HTTP error means "not there"
    status_words(status)        the same for a local-path run's gateway status
    usd_line(...)               the month's spend against the cap, in words
    thresholds_passed(...)      which of the cap's thresholds the month passed

`business.yml` `gemini.on` is the one switch: off (or no `gemini` block),
config.parse takes every paid Gemini route out of every list, so nothing asks
one. The cap (`gemini.monthly_cap_usd`) is held three times: the gateway's
own per-route monthly budgets add up to `fallback_pct` of it (it stops asking
them there, and the caller's next model answers), the shift doctor's
`gemini_budget` check raises a notice at `warn_pct` and `fallback_pct`, and
Google's project spend cap is the backstop. Never a personal Google sign-in.

Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["ROUTES", "PRICES", "is_paid", "usable", "context_tokens", "refusal", "status_words", "usd_line", "thresholds_passed"]

# The gateway's paid Gemini routes and how much input each takes
# (aistudio.google.com/docs/models, read 2026-12-16: 1M tokens each).
ROUTES = {
    "gemini-4-carbon": 1_048_576,
    "gemini-4-neon": 1_048_576,
    "gemini-4-neon-second": 1_048_576,
    "gemini-4-hydrogen": 1_048_576,
    "gemini-3.5-flash-lite": 1_048_576,
}
# Google's paid tier, dollars per million tokens: input, output
# (aistudio.google.com/docs/pricing, read 2026-12-16). For words and tests;
# the gateway's routes carry the same prices and do the counting.
PRICES = {
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-neon-second": (3.00, 15.00),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
}

# What the gateway or Google says when the month's budget, the project's spend
# cap or its quota is spent: LiteLLM's "No deployments available - crossed
# budget" (the route's monthly budget), Google's RESOURCE_EXHAUSTED and
# billing words.
_SPENT = re.compile(r"crossed budget|budget|quota|resource.?exhausted|billing|spend.?cap|payment|insufficient", re.I)
_KEY = re.compile(r"api.?key|unauthori[sz]ed|authenticat|permission.?denied|forbidden|not enabled|access denied", re.I)


# The words of a refusal for a spent budget (agentlib/spentplans.py reads them back).
BUDGET_SPENT = "the paid Gemini API's monthly budget or quota is spent (the gateway's cap, or Google's)"


def is_paid(model: str) -> bool:
    """One of the gateway's paid Gemini routes (never a `copilot-gemini-…`
    one, which is the Copilot plan's)."""
    return isinstance(model, str) and model in ROUTES


def usable(cfg, models) -> tuple:
    """`models` without the paid Gemini routes while the switch is off."""
    if getattr(cfg, "gemini_on", False):
        return tuple(models)
    return tuple(m for m in models if not is_paid(m))


def context_tokens(model: str) -> int:
    """The input a paid route takes, in tokens; 0 for any other model."""
    return ROUTES.get(model, 0) if isinstance(model, str) else 0


def refusal(code: int, body: str = "") -> str:
    """Why a paid Gemini route's HTTP error means it is not there for now
    (the caller asks the next model), in words for the run's record; '' for
    an error about the request itself."""
    text = body or ""
    if code == 402 or (code in (400, 403, 429) or code >= 500) and _SPENT.search(text):
        return BUDGET_SPENT
    if code == 401 or (code in (400, 403) or code >= 500) and _KEY.search(text):
        return "the gateway holds no working paid Gemini key (the switch is off in the lab, or the key was refused)"
    if code == 403:
        return "the paid Gemini route refused the call (the key may not list it)"
    if code == 429:
        return "Google's rate limit answered"
    return ""


def status_words(status: str) -> str:
    """refusal() for a local-path run's `gateway_status` (`http_<code>`)."""
    found = re.fullmatch(r"http_([0-9]{3})", status or "")
    return refusal(int(found.group(1))) if found else ""


def usd_line(used: float, cap: float, engine: float | None = None) -> str:
    """"About $41.20 of the $100 monthly cap spent on the paid Gemini API
    this month (41%) …" """
    share = used / cap if cap else 0.0
    mine = f", ${engine:,.2f} of it through the engine's keys" if engine is not None else ""
    return (f"About ${used:,.2f} of the ${cap:,.0f} monthly cap spent on the paid Gemini API this month ({share * 100:.0f}%){mine}; "
            "an estimate from Google's published per-token prices, which the gateway's routes carry. Google's billing page is the truth.")


def thresholds_passed(used: float, cap: float, warn_pct: int, fallback_pct: int) -> tuple:
    """The thresholds (shares of the cap) the month's spend reached, lowest
    first: the warning, the fallback and the cap itself."""
    if not cap:
        return ()
    return tuple(t for t in (warn_pct / 100, fallback_pct / 100, 1.0) if used >= t * cap)
