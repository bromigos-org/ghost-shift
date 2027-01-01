"""A ticket on the lab's forge that changed, or got its start label, while
nobody was told how it read (docs/lead.md, "A ticket changed while nobody was
told"): how it read when it was labelled, held against how it reads now.

    same    the same words: line ends, spaces, empty lines and ticked boxes
            apart. The tick starts it again itself; nobody has to judge.
    small   a few words differ. VECTOR says whether it still asks for the
            same; he is shown each place, before and after.
    other   anything more, or a word in it that can lead somewhere (a path, an
            address, a mention, a command, a line the engine reads as a
            switch). A person's, always: whoever changed it is not known, and
            such a text could be written to talk a model into it.

Standard library only.
"""

from __future__ import annotations

import difflib
import re

__all__ = ["compare", "WORDS", "PLACES", "PLACE_CHARS", "AGAIN_A_DAY"]

WORDS = 25              # most words that may differ on either side, in all
PLACES = 6              # most places; the feed carries six lines of findings to the lead
PLACE_CHARS = 180       # and each fits one of them whole, or it is not small
MOST = 3000             # words between the first and the last change: the time it takes goes with the square of it
AROUND = 4              # words shown on either side of a change
AGAIN_A_DAY = 2         # how often the tick starts one again this way in a day: a broker that is still away tells of no label either
_BOX = re.compile(r"(?m)^(\s*[-*+] )\[[ xX]\] ")
# In a changed word: a path, an address, code, markup, a mention, a number of a ticket, a setting, a variable.
_LEADS = re.compile(r"[/\\`<>@#$=|{}\[\]()~^*_]|\w[.:]\w")
# In a line that changed: one the engine reads as a switch or an order (`waits on:`, `read:`, `agent-may-edit:`, `Repository:`).
_SWITCH = re.compile(r"(?i)^\W*(?:agent-[\w-]+|waits?[ -]on|blocked[ -]by|depends[ -]on|read|repository|closes|fixes|part of|done when)\b.{0,3}:")
_ODD = re.compile(r"[^\S \n\t\r]|[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u200b-\u200f\u2028-\u202f\u2060-\u206f\ufeff]")


def _lines(text: str) -> list:
    text = _BOX.sub(r"\1[ ] ", text.replace("\r\n", "\n").replace("\r", "\n"))
    return [line for line in (" ".join(row.split()) for row in text.split("\n")) if line]


def _changes(a: list, b: list) -> list | None:
    """The places where they differ, [(start, end, start, end)]; None when what lies between the first and the last is too long to look at."""
    head = next((n for n, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    tail = next((n for n, (x, y) in enumerate(zip(a[head:][::-1], b[head:][::-1])) if x != y), min(len(a), len(b)) - head)
    x, y = a[head:len(a) - tail], b[head:len(b) - tail]
    if max(len(x), len(y)) > MOST:
        return None
    return [(i + head, j + head, k + head, m + head) for tag, i, j, k, m in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes() if tag != "equal"]


def compare(before: str, now: str) -> tuple:
    """(`same`, `small` or `other`, the places as they read before and now)."""
    a, b = _lines(before), _lines(now)
    if a == b:
        return "same", []
    changed = [line for i, j, k, m in _changes(a, b) or () for line in a[i:j] + b[k:m]]
    if not changed or any(_SWITCH.search(line) or _ODD.search(line) for line in changed) or _ODD.search(now):
        return "other", []
    # A line break moved is a change of its own: kept as a word.
    old, new = (" \n ".join(lines).split(" ") for lines in (a, b))
    places, gone, come, found = [], 0, 0, _changes(old, new)
    if found is None:
        return "other", []
    for i, j, k, m in found:
        gone, come = gone + j - i, come + m - k
        if any(_LEADS.search(word) for word in old[i:j] + new[k:m]):
            return "other", []
        show = lambda words, start, end: " ".join(  # noqa: E731
            [*words[max(0, start - AROUND):start], "[", *words[start:end], "]", *words[end:end + AROUND]]).replace("\n", "/")
        places.append(f"before: {show(old, i, j)} -- now: {show(new, k, m)}")
    if gone > WORDS or come > WORDS or len(places) > PLACES or any(len(place) > PLACE_CHARS for place in places):
        return "other", []
    return "small", places
