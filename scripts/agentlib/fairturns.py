"""Fair turns at the tracker's ready places (ticket 7803; docs/lead.md,
"Grooming the backlog").

Grooming promotes decision-ready items into the tracker's ready places
(`open_at_once`) in one order, best first (`groom.order_key`, or
`workorder.Order.key`). Among items equally urgent that order falls back to
age, so one repository with older work took every free place: two
repositories with 32 startable tickets each and 32 places, and the older one
had all 32 while the other waited however long its queue stood.

Now equally urgent items take turns by repository, the way Kueue's fair
sharing lends a cohort's unused quota and takes it back when the owner needs
it (https://kueue.sigs.k8s.io/docs/concepts/fair_sharing/):

  * only a run of items with the same place in the order (the same `tier`:
    the whole sort key but its age tail) is rotated; a more urgent item, one
    other items wait on, or anything the order puts first stays where it is;
  * within a run, the repository whose last promotion by the lead is oldest
    goes first (one never promoted before all), then the next, round robin,
    so turns carry from one tick to the next;
  * a repository with no item left in the run lends its turns: the others
    simply come up more often, and one alone fills every place;
  * an exempt item (a person's pick, an alarm's fix, the round's few, an
    owner's ask past its time) is never moved and splits the run around it;
  * a repository with a short window (`ahead`: its held tickets leave it
    fewer places than a fair turn, and every promotion before it shrinks
    them) takes those few places first, then joins the turns; several such
    repositories take those first places in turns as well.

It decides nothing else: every cap (`per_tick`, `per_day`, `open_at_once`, a
repository's own held places) is checked afterwards, item by item, as before.
"""

from __future__ import annotations

from typing import Callable, Iterable


def last_turns(lines: Iterable[dict]) -> dict:
    """{repository: (when, position)} of the newest line of the lead's own
    promotions per repository (a tracker's ticket lines; those a member's
    hand-over names, `by`, are not the lead's turns). `position` breaks a tie
    between lines written at the same moment, in the ledger's own order."""
    out: dict = {}
    for position, line in enumerate(lines):
        repo, at = line.get("repo"), line.get("at")
        if line.get("by") or not repo or at is None:
            continue
        mark = (at, position)
        if repo not in out or mark > out[repo]:
            out[repo] = mark
    return out


def rotate(rows: list, tier: Callable, repo: Callable, last: dict, exempt: Callable = lambda _row: False, ahead: dict | None = None) -> list:
    """`rows` (already sorted best first) with each run of equal `tier`
    interleaved by `repo`: the repository served longest ago (`last`, from
    `last_turns`; never served is longest) first, then round robin, each
    repository's own items kept in their order. Exempt rows keep their
    position and end the run before them. `ahead` ({repository: n}): up to
    n of that repository's rows, over all runs, go first in their run,
    before the turns, and in turns among the repositories that have such a
    window. Same rows, no row twice."""
    out: list = []
    run: list = []
    left = dict(ahead or {})

    def flush() -> None:
        if not run:
            return
        buckets: dict = {}
        for row in run:
            buckets.setdefault(repo(row), []).append(row)
        first = {name: index for index, name in reversed(list(enumerate(repo(row) for row in run)))}
        order = sorted(buckets, key=lambda name: (name in last, last.get(name, ()), first[name]))
        # Short windows take their places in turns too: one promotion shrinks every held repository's window, so served one
        # after the other the first would take all of them and the next none (review of control#100374, round 1).
        while any(left.get(name, 0) > 0 and buckets[name] for name in order):
            for name in order:
                if left.get(name, 0) > 0 and buckets[name]:
                    left[name] -= 1
                    out.append(buckets[name].pop(0))
        while any(buckets.values()):
            for name in order:
                if buckets[name]:
                    out.append(buckets[name].pop(0))
        run.clear()

    for row in rows:
        if exempt(row):
            flush()
            out.append(row)
            continue
        if run and tier(run[0]) != tier(row):
            flush()
        run.append(row)
    flush()
    return out
