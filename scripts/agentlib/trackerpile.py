"""Which of the tracker's open tickets look alike (docs/lead.md, "Look-alike
tickets"), by the words of their titles. It closes nothing: the same words are
often other work, so the lead reads each group (agentlib/leadproof.py).
Standard library only."""

from __future__ import annotations

import math
import re

from . import schedroute

__all__ = ["ALIKE", "base", "alike"]

ALIKE = 0.5                    # how much of two titles' weight is shared words, the rare ones counting most
_BUILDER = re.compile(r"\Abuilder:\s*", re.I)
_REF_AT_END = re.compile(r"\s*\(([A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8})\)\s*\Z")


def base(title: str) -> str:
    """The title without what copying added: a leading "Builder:", and references at its end."""
    text = " ".join(str(title or "").split())
    while (found := _REF_AT_END.search(text)) is not None:
        text = text[:found.start()]
    return _BUILDER.sub("", text).casefold().rstrip(" .")


def _number(row: dict) -> int:
    return int(str(row["ref"]).rpartition("-")[2])


def alike(rows: list, least: float = ALIKE) -> list[list[dict]]:
    """Groups of items whose titles share most of their weight in words, the
    oldest first in each: the first of a group is alike to every other."""
    words = {row["ref"]: schedroute.words(base(row["title"])) for row in rows}
    seen: dict = {}
    for ref, found in words.items():
        for word in found:
            seen.setdefault(word, set()).add(ref)
    weight = {word: math.log(1 + len(rows) / len(refs)) ** 2 for word, refs in seen.items()}
    size = {ref: math.sqrt(sum(weight[w] for w in found)) for ref, found in words.items()}
    by_ref, taken, groups = {row["ref"]: row for row in rows}, set(), []
    for row in sorted(rows, key=_number):
        ref = row["ref"]
        if ref in taken or not words[ref]:
            continue
        shared: dict = {}
        for word in words[ref]:
            for other in seen[word]:
                if other != ref and other not in taken:
                    shared[other] = shared.get(other, 0) + weight[word]
        near = [other for other, common in shared.items() if words[other] == words[ref]
                or min(len(words[other]), len(words[ref])) >= 2 and common / (size[ref] * size[other]) >= least]
        if near:
            taken.update([ref, *near])
            groups.append(sorted((by_ref[r] for r in [ref, *near]), key=_number))
    return groups
