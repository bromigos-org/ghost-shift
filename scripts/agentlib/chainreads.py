"""The scheduled jobs' runs on the lab forge, as the shift doctor reads them
(docs/shift-doctor.md, `silent_schedules` and `failing_schedules`).

There a scheduled run is a chain of runs, one for each step, so the forge's
list of schedule.yml says neither which job ran nor how it ended. The account
broker's `/v1/chain/show` says both. The step that prepares the doctor asks
with its own grant (`brokerclient.step_grant`); the broker holds its workflow
file to the route `chain_show`.

Standard library only.
"""

from __future__ import annotations

from . import brokerclient, filingreceipt, forgestarts
from .forgeread import ForgeError

__all__ = ["scheduled", "as_run"]

ROUTE = forgestarts.SHOW_ROUTE
MAX_PAGES = 20            # 500 chains each: some 50 days of every job this engine has


def as_run(chain) -> dict | None:
    """A scheduled chain in the shape of GitHub's run of schedule.yml, or None for what can't be understood as one.

    `id` is the number the job's digest names: the run that filed. A page of the forge's goes by another number, so there is no
    link; `chain` is the start's key, which is in the name of each of its runs. A chain its first step closed filed nothing and had
    nothing to: `skipped`. One that failed did so in its last step, which every failure goes to: `failed` is that step, `why` its reason."""
    if not isinstance(chain, dict) or chain.get("kind") != "schedule":
        return None
    run = forgestarts.as_run(chain)
    if run is None:
        return None
    filed = next(iter(filingreceipt.runs_of([chain])), None)
    number = (filed.receipt.run if filed.receipt else filed.filing) if filed else 0
    if run["conclusion"] == "success" and filed is None:
        run["conclusion"] = "skipped"
    run.update(id=number or chain["start"], html_url=None, chain=chain["start"])
    if run["conclusion"] == "failure":
        steps = [s for s in chain.get("steps") or () if isinstance(s, dict)]
        last = next((s for s in reversed(steps) if s.get("state") == "failed"), {})
        run.update(failed=str(last.get("step") or ""), why=str(chain.get("why") or last.get("why") or ""))
    return run


def _asked(broker: str, hours: int, before: str | None) -> dict:
    try:
        status, found = brokerclient.post(broker, ROUTE, brokerclient.step_grant, {"schema": 1, "hours": hours, "kind": "schedule", "before": before},
                                          max_bytes=forgestarts.MAX_SHOW_BYTES)
    except (brokerclient.NoToken, OSError) as error:
        raise ForgeError(0, ROUTE, str(error)[:200]) from None
    if status == 409 and found.get("error") == "unknown_start":
        return {}
    if status != 200 or found.get("schema") != 1 or not isinstance(found.get("chains"), list) or type(found.get("more")) is not bool:
        raise ForgeError(status, ROUTE, "the account broker did not say which scheduled runs there were")
    return found


def scheduled(broker: str, hours: int) -> tuple[list, str]:
    """(the runs of the last `hours`, newest first; since when they were read, '' for all of it). ForgeError when they can't be read,
    or one of them can't be understood: a run left out would make its job look silent."""
    if not broker:
        raise ForgeError(0, ROUTE, "this job knows no account broker")
    for _ in range(2):                          # a page's first run may have left the list since: once more from the top
        chains, before = [], None
        for _page in range(MAX_PAGES):
            found = _asked(broker, hours, before)
            if not found:
                break
            chains += found["chains"]
            if not found["more"] or not found["chains"]:
                break
            before = str(found["chains"][-1].get("start") if isinstance(found["chains"][-1], dict) else "")
        if not found:
            continue
        runs = [as_run(chain) for chain in chains]
        if None in runs:
            raise ForgeError(0, ROUTE, f"{runs.count(None)} of the scheduled runs could not be understood")
        return runs, min(run["created_at"] for run in runs) if found["more"] and runs else ""
    raise ForgeError(409, ROUTE, "the list of scheduled runs changed while it was read, twice")
