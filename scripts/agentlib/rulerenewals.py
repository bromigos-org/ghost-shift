"""Reading a shift doctor rule's renew-by deadline.

The shift doctor stores each tracked rule's `added_on` and `renew_by` as
`date.isoformat()` writes them, YYYY-MM-DD (agentlib/doctor.py
`check_renewals`), and the weekly report (scripts/rule_renewal_report.py)
reads them back. A deadline is read over its whole string: exactly four
digits, a dash, two digits, a dash, two digits, and a real calendar day.

Checking only the length, or the first ten characters, is not enough:
`date.fromisoformat` on Python 3.11 and later also reads ISO 8601's basic and
week forms, so "20260214xx" and "2026-W07-6" both came back as 14 February
2026. Anything else (trailing text, spaces, a time, other digits than ASCII,
a day that does not exist, a value that is not a string) is not a deadline:
the caller names the entry as unreadable rather than reporting it.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import date

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def deadline(text) -> date | None:
    """The day `text` names when the whole of it is YYYY-MM-DD and a real
    calendar day, else None."""
    if not isinstance(text, str) or not _DAY.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None
