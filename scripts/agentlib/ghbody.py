"""What GitHub takes in one issue body or comment (docs/schedules.md,
"A digest past GitHub's size").

GitHub refuses an issue body or a comment over 65,536 characters (422,
"body is too long"). On 2026-12-11 a 35-minute founders' call's wrap-up
failed that way: its footer alone (the carry-forward block, the tracker's
request, the system reports) was over the limit, and nothing was filed, not
even the tracker's items. Every body a schedule writes is held under BUDGET
here, counted in UTF-8 bytes: never fewer than its characters however GitHub
counts them, with room left for the lines a poster adds around a part.

Text is cut into pieces at a line's end (before a `## ` heading where one
is near), never inside a machine block's line; a request block too large for
one body is rendered again with fewer entries (`split`), never cut.

Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["GITHUB_MAX", "BUDGET", "TooLong", "size", "fits", "laid_out", "prefix", "pieces", "split", "pack", "lines_within"]

GITHUB_MAX = 65536
BUDGET = 60000                       # the lab forge's too: the account broker takes 60,000 characters (broker/forgewrites.py MAX_TEXT)


class TooLong(ValueError):
    """The system's own marks alone are past what one body takes. They are never cut: whoever posts asks for them in parts."""


def size(text: str) -> int:
    """A body's size as held against BUDGET: its UTF-8 bytes."""
    return len((text or "").encode("utf-8"))


def fits(text: str, budget: int = BUDGET) -> bool:
    return size(text) <= budget


def _marked(text: str) -> tuple[str, str]:
    """(what the system reads in a body, the rest): its HTML comments, over as many lines as each has, with the lines they stand in.
    One pass, however long a line is."""
    marks, prose, done, at = [], [], 0, 0
    while (start := text.find("<!--", at)) >= 0 and (close := text.find("-->", start + 4)) >= 0:
        line = text.rfind("\n", done, start) + 1 or done
        end = text.find("\n", close)
        end = len(text) if end < 0 else end
        at = close + 3
        while (more := text.find("<!--", at, end)) >= 0 and (close := text.find("-->", more + 4)) >= 0:       # another one in its last line
            at = close + 3
            if close > end:
                end = text.find("\n", close)
                end = len(text) if end < 0 else end
        prose.append(text[done:line])
        marks.append(text[line:end])
        done = at = end
    return "\n".join(marks), "".join([*prose, text[done:]])


def laid_out(text: str, budget: int = BUDGET) -> tuple[str, list[str]]:
    """The last measure of a whole body, just before it is posted, whatever was added to it: (the body, the pieces that go on in
    comments below it), each within `budget`. What the system reads (`_marked`) stays whole and in the body, for no reader looks
    for it in a comment; the rest is cut at a line's end. TooLong when the marks alone don't fit."""
    if fits(text, budget):
        return text, []
    marks, prose = _marked(text)
    note = f"_Continued below: at most {GITHUB_MAX} characters go in one body._"
    room = budget - size(marks) - size(note) - 8
    if marks and room < 0:
        raise TooLong(f"the system's own marks alone are {size(marks)} bytes, and a body takes {budget}: they are never cut")
    prose = re.sub(r"\n{3,}", "\n\n", prose).strip("\n")
    head = prefix(prose, room)
    rest = prose[len(head):].strip("\n")
    if not rest:                      # only blank lines were too many
        note = ""
    # Room in each for the line that says which body it goes on from.
    return "\n\n".join(part for part in (head.strip("\n"), note, marks) if part), pieces(rest, budget - 600) if rest else []


def _head(text: str, room: int) -> str:
    """The longest start of `text` within `room` bytes (never half a character)."""
    return text.encode("utf-8")[:max(0, room)].decode("utf-8", "ignore")


def prefix(text: str, room: int) -> str:
    """The longest start of `text` within `room` bytes that ends at a line's
    end (before a `## ` heading when one is in its second half); inside a
    line only when no line end is in its second half."""
    if size(text) <= room:
        return text
    head = _head(text, room)
    for mark in ("\n## ", "\n"):
        at = head.rfind(mark)
        if at >= len(head) // 2:
            return head[:at + 1]
    return head


def pieces(text: str, budget: int = BUDGET) -> list[str]:
    """`text` in pieces, each within `budget` bytes, cut as `prefix` cuts:
    joined, they are `text` again."""
    out, rest = [], text or ""
    while rest:
        piece = prefix(rest, budget) or rest[:1]
        out.append(piece)
        rest = rest[len(piece):]
    return out


def split(render, entries: list, budget: int) -> list[list[str]]:
    """A request section in bodies within `budget`: `render(entries)` gives
    its lines (a heading, a line per entry, its machine block); one too large
    is rendered again for each half of its entries, so every block stays
    whole JSON. One entry alone past `budget` stays as it is (the poster
    says GitHub refused it)."""
    lines = render(entries)
    if size("\n".join(lines)) <= budget or len(entries) <= 1:
        return [lines]
    half = len(entries) // 2
    return split(render, entries[:half], budget) + split(render, entries[half:], budget)


def pack(units: list[list[str]], budget: int) -> list[list[str]]:
    """Units of lines (each within `budget`) packed into as few bodies as
    they fill, in order, each body within `budget`."""
    out: list[list[str]] = []
    for unit in units:
        if out and size("\n".join(out[-1] + unit)) <= budget:
            out[-1] = out[-1] + unit
        else:
            out.append(list(unit))
    return out


def lines_within(lines: list[str], budget: int, more: str) -> str:
    """One body of `lines` within `budget`: the first lines that fit, then
    `more` (formatted with `n`, how many lines were left out)."""
    text = "\n".join(lines)
    if size(text) <= budget:
        return text
    kept: list[str] = []
    room = budget - size(more.format(n=len(lines))) - 1
    for line in lines:
        if size("\n".join(kept + [line])) > room:
            break
        kept.append(line)
    return "\n".join(kept + [more.format(n=len(lines) - len(kept))])
