"""What the reviewer keeps finding in a repository (docs/how-it-works.md,
"Repeated findings").

A reviewer's reason often starts with a heading, the words before its
first colon: "Stand-in more generous than the real thing: ...", "Fix
without a failing reproduction: ...", "Design judge, blocking: ...". Over
30 days of the `Reviews` ledger the same few headings come back again and
again for one repository (THROUGHPUT.md, 2026-12-01: "Stand-in more
generous than the real thing" 57 times). The writer of the next run there
is shown the top five, the heading and how often, and never a finding's
body: the body names someone else's code and is the reviewer's own text.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import markers

DAYS = 30
TOP = 5
# A tag the reviewer starts with ([prior], [new, medium], ...), then a
# heading: a capital letter, 4 to 70 characters with no colon, full stop
# or semicolon, then ": ".
_TAG = re.compile(r"^\s*(?:[-*]\s*)?\[[^\]]{1,30}\]\s*")
_HEADING = re.compile(r"^([A-Z][^:.;`\n]{3,69}):\s")


_PASSED = re.compile(r"^\s*(?:[-*]\s*)?\[(ok|pass|fixed)\]", re.I)


def passed(reason: str) -> bool:
    """Does this reason say something checks out (`[ok]`, `[pass]`, `[fixed]`)? It is no finding then."""
    return bool(_PASSED.match(str(reason or "")))


def heading(reason: str) -> str:
    """The heading a reason starts with, after its tag, or ''. A reason that
    says something checks out (`[ok]`, `[pass]`, `[fixed]`) is no finding."""
    if passed(reason):
        return ""
    text = _TAG.sub("", str(reason or ""), count=1)
    found = _HEADING.match(text)
    return " ".join(found.group(1).split()) if found else ""


def top(entries: list[markers.ReviewEntry], repo: str, now: datetime, days: int = DAYS, n: int = TOP) -> list[tuple[str, int]]:
    """The `n` headings the reviewer gave most often in `repo` in the last
    `days` days, with how often: each verdict line counts a heading once.
    Ties go to the heading seen most recently."""
    since = now - timedelta(days=days)
    counts: dict[str, int] = {}
    last: dict[str, datetime] = {}
    for entry in entries:
        if entry.repo != repo or entry.at is None or entry.at < since:
            continue
        # A verdict that found something: a request for changes, or an
        # approval with risk above low; never a check's refusal.
        if not (entry.verdict == "request_changes" or (entry.verdict == "approve" and entry.risk != "low")) or entry.error in markers.PRE_GATE_ERRORS:
            continue
        for found in {heading(reason) for reason in entry.reasons} - {""}:
            counts[found] = counts.get(found, 0) + 1
            last[found] = max(last.get(found, entry.at), entry.at)
    ranked = sorted(counts, key=lambda h: (-counts[h], -last[h].timestamp(), h))
    return [(h, counts[h]) for h in ranked[:n] if counts[h] >= 2]


def lines(found: list[tuple[str, int]]) -> str:
    return "\n".join(f"- {h} ({count} times)" for h, count in found)
