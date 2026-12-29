"""The day a due date said in a call means (docs/meetings.md, "The founders'
own items"): "by Friday", "tomorrow", "end of next week", "December 4th",
counted from the day of the call. Words only, in a fixed list, never a model:
what it does not know is None, and the caller says which day it took instead.

- A weekday is the next one after the call ("Friday" said on a Friday is a
  week later); "next Friday" is the one of the week after.
- "This week" and "end of the week" are that week's Friday (the next one from
  a Friday on), "next week" the Friday after; "end of the month" its last day.
- "The next call" is that call's day when the record has one.
- A day without a year is the next one there is; a day before the call is None.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

__all__ = ["day_of"]

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY = r"(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?"
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?"
_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10}
_FRIDAY = 4


def _made(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _next_of(called: date, month: int, day: int) -> date | None:
    """That day of the year, this year's or, when it is past, next year's."""
    found = _made(called.year, month, day)
    if found is not None and found < called:
        # Far behind is next year's ("January 5" said in December); a few weeks behind is a slip, no day at all.
        return _made(called.year + 1, month, day) if (called - found).days > 90 else None
    return found


def _friday(called: date) -> date:
    return called + timedelta(days=(_FRIDAY - called.weekday()) % 7 or 7)


def day_of(said: str | None, called: date, next_call: date | None = None) -> date | None:
    """The day `said` means, on or after the call's, or None."""
    words = " ".join(re.sub(r"[,;()\"']", " ", (said or "").lower()).split())
    if not words:
        return None
    found = _read(words, called, next_call)
    return found if found is not None and called <= found <= called + timedelta(days=366) else None


def _read(words: str, called: date, next_call: date | None) -> date | None:
    match = re.search(r"\b(20[0-9]{2})-([0-9]{2})-([0-9]{2})\b", words)
    if match:
        return _made(*(int(n) for n in match.groups()))
    match = re.search(rf"\b{_MONTH} ([0-9]{{1,2}})(?:st|nd|rd|th)?\b(?: (20[0-9]{{2}})\b)?", words)
    if match:
        month, day, year = _MONTHS.index(match.group(1)[:3]) + 1, int(match.group(2)), match.group(3)
        return _made(int(year), month, day) if year else _next_of(called, month, day)
    match = re.search(rf"\b([0-9]{{1,2}})(?:st|nd|rd|th)?(?: of)? {_MONTH}(?: (20[0-9]{{2}})\b)?", words)
    if match:
        month, day, year = _MONTHS.index(match.group(2)[:3]) + 1, int(match.group(1)), match.group(3)
        return _made(int(year), month, day) if year else _next_of(called, month, day)
    match = re.search(r"(?<![0-9/])([0-9]{1,2})/([0-9]{1,2})(?![0-9/])", words)
    if match:
        return _next_of(called, int(match.group(1)), int(match.group(2)))
    if re.search(r"\bday after tomorrow\b", words):
        return called + timedelta(days=2)
    if re.search(r"\b(today|tonight|right away|straight away|end of (?:the )?day|eod|this (?:morning|afternoon|evening))\b", words):
        return called
    if re.search(r"\btomorrow\b", words):
        return called + timedelta(days=1)
    if re.search(r"\b(next|following) (?:founders'? )?(?:call|meeting|sync)\b", words):
        return next_call
    match = re.search(r"\b(?:in|within) (?:the next )?([0-9]{1,2}|" + "|".join(_NUMBERS) + r")(?: more)? (day|week)s?\b", words)
    if match:
        count = _NUMBERS.get(match.group(1)) or int(match.group(1))
        return called + timedelta(days=count * (7 if match.group(2) == "week" else 1))
    match = re.search(rf"\b(next |a week (?:from |on )?)?{_WEEKDAY}\b", words)
    if match:
        wanted = _DAYS.index(match.group(2)[:3])
        if match.group(1):
            return called - timedelta(days=called.weekday()) + timedelta(days=7 + wanted) if match.group(1) == "next " else None
        return called + timedelta(days=(wanted - called.weekday()) % 7 or 7)
    if re.search(r"\bnext week\b", words):
        return called - timedelta(days=called.weekday()) + timedelta(days=7 + _FRIDAY)
    if re.search(r"\b(this week|end of (?:the |this )?week|eow)\b", words):
        return _friday(called)
    if re.search(r"\b(this month|end of (?:the |this )?month|eom)\b", words):
        first = date(called.year + called.month // 12, called.month % 12 + 1, 1)
        return first - timedelta(days=1)
    return None
