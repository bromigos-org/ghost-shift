#!/usr/bin/env python3
"""Wake the tick now, because something it acts on just happened: the last
step of review.yml's verdict job (`review`: the tick merges an approval,
starts a fix round or asks a person) and of work.yml's record job (`work`:
a run ended; a failed one is retried, a blocked one asked). Without it both
wait for the next beat, up to `limits.tick_minutes` (docs/how-it-works.md,
"What starts a tick").

One rule keeps a burst to one tick: a tick that is already waiting to run
(queued, or held behind the running one by tick.yml's concurrency group)
will see this too, so none is started. A tick that is running may have read
what it needs before this happened, so one is started to wait behind it;
GitHub keeps at most one waiting.

It holds this workflow's own token (`actions: write`, which the job already
has) and nothing else. It starts tick.yml on the default branch with one
fixed input, `by`, from a fixed list, and passes nothing it read anywhere.
It never fails the job: a tick that could not be started is a warning, and
the next beat comes anyway.

Usage: wake_tick.py review|work
Reads CONTROL_TOKEN, AGENTS_ENABLED, GITHUB_REPOSITORY, GITHUB_REF_NAME and
GITHUB_EVENT_PATH (the default branch).
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import prompts, runtime, starts  # noqa: E402

TICK = "tick.yml"
REASONS = ("review", "work")
# A tick run in one of these states has not started reading yet: it will see
# what just happened, and no other is started.
WAITING = ("queued", "requested", "waiting", "pending")


def warn(message: str) -> None:
    print(f"::warning::{prompts.one_line(message, 400)}", flush=True)


def default_branch(gh, owner: str, repo: str) -> str:
    """The repository's default branch: from the event that started this
    run, else from GitHub."""
    try:
        with open(runtime.env("GITHUB_EVENT_PATH"), encoding="utf-8") as handle:
            branch = ((json.load(handle) or {}).get("repository") or {}).get("default_branch")
        if isinstance(branch, str) and branch:
            return branch
    except (OSError, ValueError, AttributeError):
        pass
    return gh.repo(owner, repo).get("default_branch") or ""


def wake(gh, owner: str, repo: str, ref: str, by: str) -> str:
    """Start the tick unless one is already waiting. Returns what was done,
    in words. Never raises."""
    try:
        for run in gh.workflow_runs(owner, repo, TICK):
            if run.get("status") in WAITING and starts.a_tick(run):
                return f"A tick is already waiting to run (run {run.get('id')}): it will see this. None was started."
    except Exception as error:  # noqa: BLE001
        warn(f"the tick's runs could not be listed ({type(error).__name__}); starting one anyway (its concurrency group keeps one waiting)")
    try:
        gh.dispatch(owner, repo, TICK, ref, {"by": by})
    except Exception as error:  # noqa: BLE001
        warn(f"the tick was not started ({type(error).__name__}: {error}). The next beat comes anyway")
        return "The tick was not started."
    return f"Started a tick now (by: {by})."


def main(argv: list) -> int:
    if len(argv) != 2 or argv[1] not in REASONS:
        print(f"usage: wake_tick.py {'|'.join(REASONS)}", file=sys.stderr)
        return 2
    if runtime.env("AGENTS_ENABLED") != "true":
        print("AGENTS_ENABLED is not `true`: no tick is started.")
        return 0
    here = runtime.env("GITHUB_REPOSITORY")
    if "/" not in here:
        print("GITHUB_REPOSITORY is not set: this runs only inside a workflow job.")
        return 0
    owner, repo = here.split("/", 1)
    ref = runtime.env("GITHUB_REF_NAME")
    try:
        gh = runtime.github_from_env("CONTROL_TOKEN")
        default = default_branch(gh, owner, repo)
    except (runtime.Stop, Exception) as error:  # noqa: BLE001
        warn(f"the tick could not be woken ({type(error).__name__}); the next beat comes anyway")
        return 0
    if not ref or ref != default:
        # A run of another branch has no credentials for the tick; it waits for the beat.
        print(f"This run is on `{ref or '(unknown)'}`, not the default branch `{default}`: no tick is started.")
        return 0
    print(wake(gh, owner, repo, ref, argv[1]), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
