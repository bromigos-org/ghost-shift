"""A new skill that repeats one already there (docs/how-it-works.md, "Where
a skill came from"): the gate is told, so it can ask for the two to be one.

A skill or knowledge file (agentlib/provenance.py `is_knowledge`) a ghost
adds that says, for the most part, what a skill on the default branch says
already is a second copy that drifts: the next run loads one or the other,
and a fix to one never reaches the other. The verify job compares each new
skill file with the default branch's: by runs of SHINGLE words, the share of
the new file's that the old one has too. At REPEATS or more, the pair goes
to the gate as a fact and the two names in its FILE NAMES block. It decides
nothing: the reviewer judges whether the copy is warranted. Standard
library only.
"""

from __future__ import annotations

import re

__all__ = ["shingles", "share", "repeats", "SHINGLE", "REPEATS", "MAX_COMPARED"]

SHINGLE = 5
REPEATS = 0.6
MAX_COMPARED = 200
MIN_WORDS = 30
_WORD = re.compile(r"[a-z0-9]+")


def shingles(text: str) -> set:
    """The runs of SHINGLE words of a text, lower case, punctuation and the
    front matter's layout aside; empty for a text under MIN_WORDS words."""
    words = _WORD.findall(str(text or "").lower())
    if len(words) < MIN_WORDS:
        return set()
    return {" ".join(words[n:n + SHINGLE]) for n in range(len(words) - SHINGLE + 1)}


def share(new: set, old: set) -> float:
    """How much of the new text's shingles the old text has too (0 to 1)."""
    return len(new & old) / len(new) if new else 0.0


def repeats(new_text: str, existing: dict) -> tuple[str, float] | None:
    """The existing skill (path -> text, at most MAX_COMPARED) the new text
    repeats most, with the share, when it is REPEATS or more; else None."""
    mine = shingles(new_text)
    if not mine:
        return None
    best = None
    for path, text in sorted(existing.items())[:MAX_COMPARED]:
        found = share(mine, shingles(text))
        if found >= REPEATS and (best is None or found > best[1]):
            best = (path, round(found, 2))
    return best
