"""The monthly Claude API credit a plan includes, as the owner confirmed it
(ticket 1355, the rest of control#1269).

The signed-in allowance is not something the engine can read: only the owner
can confirm it. So the status says only what a confirmed setting says, and
never treats an estimate as confirmed:

- `configured`: the owner confirmed a positive monthly credit; the amount and
  its currency are reported ("100 USD").
- `none`: the owner confirmed the plan includes no API credit (an amount of 0).
- `unverified`: no confirmation is configured, or the setting does not say
  that the owner confirmed it (`verified_by: owner`, exactly) and when.

The setting is a mapping (any `collections.abc.Mapping`) the caller reads
from its configuration; the amount has no upper limit:

    {"amount": 100, "currency": "USD", "verified_by": "owner", "verified_on": "2026-12-16"}

A setting in any other shape (an unknown key, a negative or fractional-cent
amount, a supplied currency that is not three capital letters, a positive
amount with no currency, a supplied verified_by that is not text (None too),
a supplied date that is not a date or its exact YYYY-MM-DD text (None and ""
too), any padded text) is refused with CreditSettingError, never shown as verified. This reads
and decides nothing else: overflow routing (agentlib/overflow.py) is unchanged.
The `agents status` command line that prints it belongs to the desktop
OS's repository, not this one (docs/cli.md, "Which command runs what here").
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

CONFIGURED = "configured"
NONE = "none"
UNVERIFIED = "unverified"
OWNER = "owner"  # the one verified_by value that confirms the allowance

KEYS = frozenset({"amount", "currency", "verified_by", "verified_on"})
# Matched with fullmatch: `$` alone would let a trailing newline through.
_CURRENCY = re.compile(r"[A-Z]{3}")
_AMOUNT = re.compile(r"[0-9]+(\.[0-9]{1,2})?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class CreditSettingError(ValueError):
    """The credit setting is malformed; nothing in it counts as confirmed."""


@dataclass(frozen=True)
class CreditStatus:
    state: str
    amount: Decimal | None = None
    currency: str = ""

    def words(self) -> str:
        """`100 USD`, `none` or `unverified`: what a status line prints."""
        if self.state == CONFIGURED:
            return f"{self.amount} {self.currency}"
        return self.state


def _amount(value) -> Decimal:
    # bool is an int in Python; a float carries binary rounding. Neither is an amount.
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise CreditSettingError("amount must be a whole number or a decimal string")
    if isinstance(value, int):
        # Decimal(int) never goes through str(), so no digit limit applies
        # (Python refuses str() of an int past sys.get_int_max_str_digits()).
        if value < 0:
            raise CreditSettingError("amount must be 0 or more, with at most two decimals")
        return Decimal(value)
    # The whole text, exactly: no padding, no trailing newline.
    if not _AMOUNT.fullmatch(value):
        raise CreditSettingError("amount must be 0 or more, with at most two decimals")
    return Decimal(value)


def _verified_on(value) -> date:
    # A supplied date is a date, or its exact ISO text: None, "" or padding is refused.
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise CreditSettingError("verified_on must be a date, YYYY-MM-DD")


def status(setting) -> CreditStatus:
    """The credit's status from the configured setting (None when absent)."""
    if setting is None:
        return CreditStatus(UNVERIFIED)
    if not isinstance(setting, Mapping):
        raise CreditSettingError("the credit setting must be a mapping")
    if not setting:
        return CreditStatus(UNVERIFIED)
    extra = sorted(str(k) for k in setting if k not in KEYS)
    if extra:
        raise CreditSettingError(f"unknown key(s) in the credit setting: {', '.join(extra)}")
    if "amount" not in setting:
        raise CreditSettingError("the credit setting names no amount")
    amount = _amount(setting["amount"])
    # An omitted currency is allowed only for a zero allowance; a supplied one
    # (even false, 0 or "") must be three capital letters.
    if "currency" in setting:
        currency = setting["currency"]
        if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
            raise CreditSettingError("currency must be three capital letters, as USD")
    elif amount:
        raise CreditSettingError("a positive amount needs its currency, as USD")
    else:
        currency = ""
    # Omitted is unconfirmed; supplied is checked, whether or not the rest of
    # the confirmation is there. A supplied None is a malformed value, not an omission.
    who = setting.get("verified_by")
    if "verified_by" in setting and not isinstance(who, str):
        raise CreditSettingError("verified_by must be text, as owner")
    if "verified_on" in setting:
        _verified_on(setting["verified_on"])
    if who != OWNER or "verified_on" not in setting:
        # Only the owner's dated word, `owner` exactly, confirms it: anything
        # else is an estimate, never shown as the allowance.
        return CreditStatus(UNVERIFIED)
    if amount == 0:
        return CreditStatus(NONE)
    return CreditStatus(CONFIGURED, amount, currency)
