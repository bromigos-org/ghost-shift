"""What a scheduled run on the lab forge wrote for the tick, and whether the
tick took it up (docs/schedules.md, "Nothing a run asks for is lost").

A run asks the tick for things (tickets, updates, comments, acts) in blocks in
its digest issue. A digest where the tick doesn't look would be lost without
an error. So the step that files ends its chain with a receipt, one line the
session store keeps, which no model's text is in:

    run 812 asked 3 in forge issues 100431 100432
    run 812 asked 0

`asked` is what the run meant to ask, posted or not. The tick reads the
receipts with the chains (`Filed`): it opens an issue it has not listed by the
side and number the receipt gives, and says by name what nobody took up within
an hour.

Standard library only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import markers

__all__ = ["SIDES", "OVERDUE", "FILE", "MAX_FILE_BYTES", "Receipt", "asked", "said", "read", "Run", "runs_of", "Filed"]

SIDES = ("github", "forge")
OVERDUE = timedelta(hours=1)
# The chains, as scripts/lead_tick.py leaves them beside the lead's file and scripts/plan.py reads them.
FILE, MAX_FILE_BYTES = "scheduled-runs.json", 4 * 1024 * 1024
MAX_SAID = 200                     # sessions/runchain.py WHY_RE
_RECEIPT_RE = re.compile(r"run ([1-9][0-9]{0,14}) asked ([0-9]{1,5})(?: in (github|forge) issues((?: [1-9][0-9]{0,9}){1,20}))?")
FILING = ("file", "report")          # runchain.py CHAINS: the newest first
# A start's name is GitHub's name of such a run (forgestarts.py `run_name`): "schedule shift-doctor (late)".
_JOB_RE = re.compile(r"schedule ([a-z0-9][a-z0-9-]{0,48})(?= |\Z)")
_ASKS_RE = re.compile(r"<!-- agent-(tracker-request|tracker-update|tracker-comment|system-report|admin-request|act-request) "
                      r"schedule=([a-z0-9][a-z0-9-]{0,48}) run=([0-9]{1,15})\n(\[[^\n]*\])\nagent-\1 -->")


@dataclass(frozen=True)
class Receipt:
    run: int
    asked: int
    side: str = ""
    issues: tuple = ()


def asked(text: str, schedule: str, run: int) -> int:
    """How many things the blocks of this text ask for, of this run of this job."""
    count = 0
    for _kind, job, by, entries in _ASKS_RE.findall((text or "").replace("\r\n", "\n")):
        if job == schedule and int(by) == int(run):
            try:
                count += len(json.loads(entries))
            except ValueError:
                continue
    return count


def said(run: int, count: int, side: str = "", issues=()) -> str:
    """The receipt's line; ValueError for what is not one."""
    line = f"run {int(run)} asked {int(count)}" + (f" in {side} issues " + " ".join(str(int(n)) for n in issues) if issues else "")
    if len(line) > MAX_SAID or read(line) is None:
        raise ValueError("not a receipt")
    return line


def read(line) -> Receipt | None:
    found = _RECEIPT_RE.fullmatch(line) if isinstance(line, str) else None
    if found is None:
        return None
    return Receipt(int(found.group(1)), int(found.group(2)), found.group(3) or "", tuple(int(n) for n in (found.group(4) or "").split()))


@dataclass(frozen=True)
class Run:
    """One scheduled run on the forge, as its chain says it."""
    start: str
    schedule: str
    begun: datetime
    # When its filing step ended, whatever it left; None while it goes on.
    ended: datetime | None
    receipt: Receipt | None
    # The run of the filing step's newest try, 0 before it has one.
    filing: int = 0


def runs_of(chains) -> list[Run]:
    """The scheduled runs of a chain listing (sessions/runchain.py `show`), oldest first."""
    out = []
    for chain in chains if isinstance(chains, list) else ():
        if not isinstance(chain, dict) or chain.get("kind") != "schedule" or not _JOB_RE.match(str(chain.get("name") or "")):
            continue
        begun = markers.parse_time(chain["created_at"]) if chain.get("created_at") else None
        if begun is None:
            continue
        # Two steps write down what a run asks for: `file`, and `report` for what needed no model. When `report` can't
        # be done, `file` comes after it, and the one that left a receipt says what was written.
        filing = [s for name in FILING for s in chain.get("steps") or () if isinstance(s, dict) and s.get("step") == name]
        if not filing and chain.get("state") == "over":
            continue                 # its first step found nothing to do and closed it: every failure goes to one of them
        step = next((s for s in filing if read(s.get("why"))), filing[0] if filing else {})
        over = markers.parse_time(chain["over_at"]) if chain.get("over_at") else None
        number = str(step.get("run") or "")
        out.append(Run(str(chain.get("start") or ""), _JOB_RE.match(chain["name"]).group(1), begun, over, read(step.get("why")),
                       int(number) if number.isdigit() else 0))
    return sorted(out, key=lambda r: (r.begun, r.start))


class Filed:
    """What the tick on the forge knows of its scheduled runs' digests.

    `chains`: the listing, or None when it could not be read. `clients`: {side:
    a client with github.py's `issue`}, `authors`: {side: the engine's account
    there}. `earlier`: a function that lists the digests the scheduled runs at
    GitHub filed since a time, for the days after the switch, and `ran`: whether
    a run number there is a run of that job (planner.run_ok's words)."""

    def __init__(self, chains, clients: dict, authors: dict, earlier=None, ran=None):
        self.runs = runs_of(chains)
        self.known = isinstance(chains, list)
        self.clients, self.authors, self.earlier, self.ran = clients, authors, earlier, ran

    def of(self, schedule: str, run: int) -> Run | None:
        """The run of this job that this number is: what its receipt says, or, before there is one, its filing step's own."""
        return next((r for r in self.runs if r.schedule == schedule and int(run) == (r.receipt.run if r.receipt else r.filing)), None)
