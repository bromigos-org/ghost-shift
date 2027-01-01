"""How long the tick's job has left before GitHub cuts it (tick.yml
`timeout-minutes`, counted from the job's start, which its first step writes
down as JOB_BEGAN), for the steps after Act: each takes no more than what is
left once the steps after it have theirs, and says what it left out, rather
than being cut with the rest of the round.

2026-12-24, run 51521668939: Plan 511 s, Act 410 s, the items 152 s, the
Status issue 62 s, the trackers' updates 157 s: 1,506 s, and GitHub cancelled
the job at 1,500 with only the last step lost. With a Plan of 628 s or an Act
of 462 s (both seen that night) the telling itself would have been cut, and
nobody would have heard of it. The job had 25 minutes until December 2026, and
has 30 since. broker/ticks.py HANDOVER_SECONDS is built on them and goes up with them.

Standard library only.
"""

from __future__ import annotations

import os
import re
import time

# tick.yml's `timeout-minutes` for the job (scripts/act.py JOB_MINUTES).
JOB_MINUTES = 30

# What each step after Act leaves for the steps after it, in seconds, from the round's step times
# (2026-12-24, run 51521668939): after the items, the Status issue (62 s) and the short ones up to the
# trackers' updates (about 40 s together), and a minimum for the updates; after the Status issue, the short
# ones and that minimum; after the updates, the last step (removing the plan, 1 s) and a margin.
AFTER = {"create": 150, "status": 80, "report": 20}


def left(now: float | None = None) -> float | None:
    """Seconds until GitHub cuts the job, or None when its start is not known (then nothing is shortened, as before)."""
    began = os.environ.get("JOB_BEGAN", "")
    if not re.fullmatch(r"[0-9]{10}", began):
        return None
    return int(began) + JOB_MINUTES * 60 - (time.time() if now is None else now)


def budget(step: str, own: float, now: float | None = None) -> float:
    """This step's seconds: its own limit, or less where the job's end leaves less once the steps after it have theirs
    (AFTER); 0 when nothing is left for it."""
    there = left(now)
    if there is None:
        return own
    return max(0.0, min(own, there - AFTER[step]))
