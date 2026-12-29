"""Which of the engine's runs on the lab's forge wait for a runner
(docs/how-it-works.md, "Runs on the lab's forge").

A start on the forge is a chain of runs, one for each step. The broker's list
of chains (agentlib/forgestarts.py) says which chain is open, not what its
step does: at work, or in line for a machine. The forge's own list of runs
does. `read` asks it for every run of the control repository that isn't over,
`settle` gives each open chain the state and the time of the step it is in, as
GitHub says a run's: `queued` when every job of it that is left waits for a
runner, and `updated_at`, when that last changed.

Measured on Forgejo 15.0.13 (22 December 2026):

* the list's `updated` moves with every change of a job, so it is since when a
  run waits; no other list is needed for it;
* a run waits (`waiting`) also when an earlier job of it is over, and while
  another run holds its concurrency group: the forge doesn't tell the two;
* a run of a fork's pull request that waits for somebody's yes is `waiting`
  too, with `need_approval`. It waits for a person, not for a runner, and is
  left out here.

What isn't said is never a wait: a chain whose step isn't in the list (between
two steps, or the list wasn't read) stays at work, and holds its place.

Standard library only.
"""

from __future__ import annotations

import json

from . import brokerclient, forgestarts
from .forgechecks import ForgeChecks
from .forgeread import ForgeError, _utc

__all__ = ["UNFINISHED", "unfinished", "read", "settle"]

UNFINISHED = ("waiting", "running", "blocked")          # each its own question: the forge takes one state at a time
MOST = 500                  # runs of one state; more than that is not read, and nothing is said


def unfinished(ask, owner: str, repo: str) -> list[dict]:
    """The repository's runs that aren't over, newest first: {id, status, updated_at, created_at, place}, `status` queued or
    in_progress. `ask`: as forgeread.py takes it. A ForgeError when that isn't known whole.

    One that moves from one state to another between two questions may be in both answers (the newer counts) or in none."""
    gh, found = ForgeChecks(ask, owner), {}
    path = f"repos/{owner}/{repo}/actions/runs"
    for state in UNFINISHED:
        rows, whole = [], True
        for page, whole in gh._newest(path, status=state):
            rows += page
            if len(rows) >= MOST:
                break
        if not whole:
            raise ForgeError(0, path, f"more than {MOST} are {state}")
        for row in rows:
            made, changed = _utc(row.get("created")), _utc(row.get("updated"))
            if row.get("status") != state or not made or not changed or not isinstance(row.get("need_approval"), bool):
                raise ForgeError(0, path, "a run out of shape")
            known = found.get(row["id"])
            if not row["need_approval"] and (known is None or changed >= known["updated_at"]):
                found[row["id"]] = {"id": row["id"], "status": "in_progress" if state == "running" else "queued", "updated_at": changed, "created_at": made, "place": "forge"}
    return sorted(found.values(), key=lambda run: run["id"], reverse=True)


def read(broker: str, identity, owner: str, repo: str) -> list[dict] | None:
    """`unfinished`, through the account broker; None when nobody could say."""
    def ask(path: str, params: dict) -> tuple:
        status, found = brokerclient.post(broker, forgestarts.READ_ROUTE, lambda: forgestarts._fresh(identity), {"schema": 1, "path": path, "params": params},
                                          max_bytes=forgestarts.MAX_SHOW_BYTES, wait_for=forgestarts.QUICK_SECONDS)
        said = found.get("status") if status == 200 and found.get("schema") == 1 else None
        if type(said) is not int or "answer" not in found:
            raise ForgeError(status, path, "the broker did not say what the forge has")
        return said, {"X-Total-Count": str(found["total"])} if found.get("total") else {}, json.dumps(found["answer"]).encode("utf-8")
    try:
        return unfinished(ask, owner, repo)
    except (brokerclient.NoToken, OSError, ForgeError):
        return None


def settle(runs: list[dict], unfinished: list[dict] | None) -> list[dict]:
    """The runs, those of the forge that are open (`forgestarts.as_run`) with the state and the time of the step they are in."""
    now = {step["id"]: step for step in unfinished or ()}
    out = []
    for run in runs:
        steps = [now[number] for number in run.get("forge_ids") or () if number in now] if run.get("forge_start") and run.get("status") != "completed" else []
        if steps:
            # One step at a time. If ever two, the one at work counts: what is at work holds a machine.
            step = min(steps, key=lambda step: (step["status"] == "queued", -step["id"]))
            run = {**run, "status": step["status"], "updated_at": step["updated_at"]}
        out.append(run)
    return out
