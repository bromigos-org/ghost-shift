#!/usr/bin/env python3
"""The two fetches before Plan side by side (tick.yml, "Fetch the ready
tracker items and the ledgers from the lab"):

    python3 scripts/fetch_before_plan.py "$RUNNER_TEMP"

the ready items of the business's trackers (`scripts/tickets_tick.py
fetch`, 20 to 57 s in the rounds of 2026-12-24) and the ledgers' lines the
session store holds (`scripts/ledgers_fetch.py fetch`, 78 to 106 s), each
as its own process, at once, where they ran one after the other. Both ask
the account broker with the identity token GitHub signs for this job, and
neither depends on the other. Each one's lines are said after both ended,
the trackers' first, each with its seconds. Each is stopped after
MOST_SECONDS (the step's five minutes leave room for saying it); a fetch
that fails or is stopped is said, and Plan does without it as before.

Never a failed tick. Standard library only.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# Each fetch's own limit: within the step's five minutes (tick.yml timeout-minutes), with room to say what came.
MOST_SECONDS = 270


def fetches(directory: str) -> list[tuple[str, list[str]]]:
    """(what it is, its command) of each fetch, in the order their lines are said."""
    return [("The ready tracker items", [sys.executable, os.path.join(HERE, "tickets_tick.py"), "fetch", directory]),
            ("The ledgers from the lab", [sys.executable, os.path.join(HERE, "ledgers_fetch.py"), "fetch", os.path.join(directory, "ledgers.json")])]


def run(directory: str, most: float = MOST_SECONDS, out=print) -> int:
    """Both fetches at once; their lines after both ended. 0 always."""
    began, started = time.monotonic(), []
    with tempfile.TemporaryDirectory(dir=directory) as logs:
        for n, (what, command) in enumerate(fetches(directory)):
            log = open(os.path.join(logs, f"{n}.log"), "w+b")
            try:
                process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            except OSError as error:
                log.close()
                out(f"::warning::{what}: not fetched, it could not be started ({type(error).__name__})")
                continue
            started.append((what, process, log, time.monotonic()))
        for what, process, log, at in started:
            try:
                code = process.wait(timeout=max(1.0, most - (time.monotonic() - began)))
            except subprocess.TimeoutExpired:
                # Only this step's own child, never anything else: it started it, and it has not ended.
                if process.pid > 1 and process.poll() is None:
                    process.kill()
                code = process.wait()
                out(f"::warning::{what}: stopped after {round(most)} s; Plan does without it this tick")
            seconds = time.monotonic() - at
            log.seek(0)
            said = log.read().decode("utf-8", "replace").rstrip("\n")
            log.close()
            out(f"{what} ({seconds:.0f} s{'' if code == 0 else f', exit {code}'}):")
            if said:
                out(said)
    out(f"Both fetched side by side in {time.monotonic() - began:.0f} s.")
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: fetch_before_plan.py DIR")
        return 0
    return run(argv[0])


if __name__ == "__main__":
    sys.exit(main())
