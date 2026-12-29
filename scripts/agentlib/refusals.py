"""Why work is sent back, by cause (docs/how-it-works.md, "Refusals by
cause"; the throughput analysis of 2026-12-12, section 1: 136 of 1,067
attempts, 13%, ended on a refusal, 82 by the gate and 33 by the tests or the
system's checks).

Every send-back in the `Reviews` ledger gets one cause:

  gate       the gate reviewer asked for changes
  second     the second reviewer did
  tests      the change's own tests were red
  standins   the stand-in check refused it
  page       the page reader found a statement nothing shows (agentlib/pagereview.py)
  size       the system's checks: over the changed-lines limit
  protected  the system's checks: a protected, gated or workflow file
  secret     the system's checks: a string shaped like a credential
  unchanged  the system's checks: the same commit sent back before
  checks     the system's checks, for any other reason

The retro counts them per repository, and a cause of the system's own that
comes back `RECURRING` times in `DAYS` days in one repository becomes a rule
in the brief of the next writer there (`brief`): the system's own words for
that cause, never a reviewer's text. What the gate and the second reviewer
find is told by its headings already (agentlib/repeats.py).

Standard library only.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta

from . import markers

__all__ = ["CAUSES", "RULES", "DAYS", "RECURRING", "cause", "measure", "brief"]

CAUSES = ("gate", "second", "tests", "standins", "page", "size", "protected", "secret", "unchanged", "checks")
DAYS = 14
RECURRING = 3
SENT_BACK = ("request_changes", "reject")
# The brief's rule for each cause of the system's own: what a writer does so
# that a change is not refused that way again.
RULES = {
    "tests": "Run this repository's own tests the way its CI runs them, and see them pass, before you stop.",
    "standins": "A stand-in (a fake, a mock, a fixture) must refuse what the real thing refuses; show the real behaviour or cite where it is defined.",
    "page": "On a page the public reads, say only what something shows: the job that does it, the record of the act, the maker's own statement.",
    "size": "Keep the change under the repository's changed-lines limit; when it cannot fit, stop and say how to split it.",
    "protected": ("Never edit a protected file (an existing test, a workflow, test configuration, a gated path); when the change needs one, "
                  "stop and name it in an `agent-may-edit:` line."),
    "secret": "Never commit a string shaped like a credential, not even in a test or an example.",
    "unchanged": "Answer every finding with a commit that changes something, or say in your note why it is wrong: an unchanged commit is refused.",
    "checks": "Read the system's checks' last refusal in the handoff before you stop: a change they refuse never reaches the reviewer.",
}
_SIZE = re.compile(r"\btoo large\b|changed lines", re.I)
_PROTECTED = re.compile(r"\bprotected\b|\bworkflow file|\bgated\b|read-only|may not (?:change|edit|touch)|closed to ghosts", re.I)
_SECRET = re.compile(r"credential|\bsecret\b|private key", re.I)


def cause(entry) -> str:
    """The cause of one ledger line that sent work back, or '' for one that
    did not (an approval, a reviewer that could not answer)."""
    if getattr(entry, "verdict", "") not in SENT_BACK:
        return ""
    error = getattr(entry, "error", "") or ""
    if error == "tests":
        return "tests"
    if error in ("standins", "page"):
        return error
    if error == "checks":
        text = " ".join(str(r) for r in getattr(entry, "reasons", None) or [])
        if markers.UNCHANGED_SENDBACK in text:
            return "unchanged"
        if _SIZE.search(text):
            return "size"
        if _SECRET.search(text):
            return "secret"
        if _PROTECTED.search(text):
            return "protected"
        return "checks"
    return "second" if getattr(entry, "engine", "") == "second" else "gate"


def _recent(entries, now: datetime, days: int):
    since = now - timedelta(days=days)
    return [e for e in entries if isinstance(getattr(e, "at", None), datetime) and e.at >= since]


def measure(entries, now: datetime, days: int = DAYS) -> dict:
    """The send-backs of the last `days` days by cause, over every repository
    and per repository, and the causes of the system's own that recur in a
    repository (at least RECURRING times), most first."""
    total: Counter = Counter()
    per: dict = {}
    for entry in _recent(entries, now, days):
        found = cause(entry)
        if found:
            total[found] += 1
            per.setdefault(getattr(entry, "repo", ""), Counter())[found] += 1
    recurring = sorted(((repo, c, n) for repo, counts in per.items() for c, n in counts.items() if c in RULES and n >= RECURRING),
                       key=lambda row: (-row[2], row[0], row[1]))
    return {"days": days, "total": sum(total.values()), "by_cause": {c: total[c] for c in CAUSES if total[c]},
            "by_repo": {repo: {c: counts[c] for c in CAUSES if counts[c]} for repo, counts in sorted(per.items())},
            "recurring": [{"repo": repo, "cause": c, "count": n} for repo, c, n in recurring]}


def brief(entries, repo: str, now: datetime, days: int = DAYS) -> list[str]:
    """The rules for the next writer in `repo`: one line for each cause of
    the system's own that sent work back there at least RECURRING times in
    `days` days, most first, with how often."""
    counts = Counter(cause(e) for e in _recent(entries, now, days) if getattr(e, "repo", "") == repo)
    found = sorted((c for c in RULES if counts[c] >= RECURRING), key=lambda c: (-counts[c], CAUSES.index(c)))
    return [f"{RULES[c]} ({counts[c]} changes here were sent back for this in {days} days.)" for c in found]
