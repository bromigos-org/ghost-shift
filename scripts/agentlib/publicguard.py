"""What may reach a public repository (docs/security.md, "What may reach a
public repository").

Anything the system publishes in a public repository (an agent's commits,
its branch name, its pull request's title and body, its notes, and an issue
the tick files there) is first held to the business's own private words:
`public_guard.terms` and `public_guard.patterns` in business.yml, plus
private network addresses, which are refused for every business, plus
references to the business's private repositories (`name#12`,
`org/name`). Deterministic, no model.

A hit names where in business.yml it came from (`public_guard.terms[3]`),
never the word itself: the reason is recorded, and may be shown, where
anyone could read it.
"""

from __future__ import annotations

import re

__all__ = ["find", "GENERIC"]

# Refused whatever business.yml says: an address on a private network maps
# somebody's network for anyone who reads it.
GENERIC = {
    "a private network address": re.compile(r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.])"),
}


def _term(term: str) -> re.Pattern:
    """A word or phrase, any case, as a whole word; a space in it also
    matches `-`, `_` or nothing (`Blue Harbor`, `blue-harbor`, `blueharbor`)."""
    parts = [re.escape(part) for part in term.split()]
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s_-]?".join(parts) + r"(?![A-Za-z0-9])", re.IGNORECASE)


def _ref(org: str, name: str) -> re.Pattern:
    """A reference to a private repository: `name#12`, `org/name`, or a
    file in it as a read source names one, `name:path` (agentlib/task.py
    `agent-may-read:`)."""
    return re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(name)}#\d+|(?<![A-Za-z0-9_.-]){re.escape(org)}/{re.escape(name)}(?![A-Za-z0-9_.-])"
                      rf"|(?<![A-Za-z0-9_./-]){re.escape(name)}:(?=[A-Za-z0-9_.][A-Za-z0-9_.+-]*/|[A-Za-z0-9_+-]+\.[A-Za-z0-9]+\b)", re.IGNORECASE)


def find(cfg, *texts: str, private_repos=()) -> str:
    """What in `texts` may not be published in a public repository, as
    where it is written down (never the text it matched), or ''."""
    text = "\n".join(t for t in texts if isinstance(t, str))
    if not text:
        return ""
    for label, pattern in GENERIC.items():
        if pattern.search(text):
            return label
    for number, term in enumerate(getattr(cfg, "public_terms", ()) or ()):
        if _term(term).search(text):
            return f"a private term (business.yml `public_guard.terms[{number}]`)"
    for number, pattern in enumerate(getattr(cfg, "public_patterns", ()) or ()):
        if re.search(pattern, text):
            return f"a private term (business.yml `public_guard.patterns[{number}]`)"
    org = getattr(cfg, "org", "") or ""
    for name in sorted(set(private_repos)):
        if name and _ref(org, name).search(text):
            return "a reference to a private repository"
    return ""
