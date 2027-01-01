"""Lists that are sent, written or read a part at a time: whole, or said.

A list cut at a fixed number, the rest dropped without a word, loses work
that nobody misses: 53 of the shift doctor's 499 orders to close a ticket
never reached the tick (control#6081), and the same was found on 2026-12-24 in
the line channels' posts, links and the reports about the agent system. So:

* what a call or a block takes only so much of goes in as many of them as it
  needs (`batches`);
* what is bounded all the same goes through `first`, which says "cut N of M"
  in the run's log and keeps it for the tick's status feed, where the shift
  doctor's check `lists_cut` reads it.

Standard library only.
"""

from __future__ import annotations

import json
import threading

__all__ = ["batches", "first", "cut", "cuts"]

MAX_CUTS = 50
_lock = threading.Lock()
_cuts: dict = {}


def batches(items, most: int, most_bytes: int = 0) -> list[list]:
    """`items` in order, in lists of at most `most` and, as JSON, of about
    `most_bytes` (one larger than that by itself stands alone)."""
    out, size = [], 0
    for item in items:
        length = len(json.dumps(item, separators=(",", ":"), ensure_ascii=True)) + 1 if most_bytes else 0
        if not out or len(out[-1]) >= most or (most_bytes and size + length > most_bytes):
            out.append([])
            size = 0
        out[-1].append(item)
        size += length
    return out


def cut(what: str, kept: int, of: int) -> None:
    """Say that of `of` things only `kept` go on, in a few plain words."""
    what = " ".join(str(what).split())[:120]
    print(f"::warning::Cut {what}: {int(kept)} of {int(of)}.", flush=True)
    with _lock:
        if what in _cuts or len(_cuts) < MAX_CUTS:
            before = _cuts.get(what) or (0, 0)
            _cuts[what] = max(before, (int(kept), int(of)), key=lambda pair: pair[1] - pair[0])


def first(what: str, items: list, most: int) -> list:
    """The first `most`; more than that is said (`cut`)."""
    if len(items) > most:
        cut(what, most, len(items))
    return items[:most]


def cuts(clear: bool = False) -> list[dict]:
    """What this process cut: [{what, kept, of}], the most lost first."""
    with _lock:
        found = [{"what": what, "kept": kept, "of": of} for what, (kept, of) in _cuts.items()]
        if clear:
            _cuts.clear()
    return sorted(found, key=lambda c: (c["kept"] - c["of"], c["what"]))
