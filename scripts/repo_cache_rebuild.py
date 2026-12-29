#!/usr/bin/env python3
"""work.yml's finish job: rebuild the repository's caches that changed
(docs/caches.md, "A repository's caches in a run"; ticket 613, part 3).

    REPO_CACHE=<the cachelookup job's output> CACHE_RUNNER=<the lane> \
        python3 scripts/repo_cache_rebuild.py

A key the prepare job worked out from the run's lock files that the broker
does not keep (the announcement's `missing`) means the repository's sandbox
description changed since its caches were built: its lock files or its
toolchain (or they were never built). This step starts cache.yml for that
repository, ecosystem, folder and architecture, so the next run finds the
rebuilt store. Once per key a day: before it dispatches, it writes an
`agent-cache-build` line on the Runs ledger, and a key with such a line in
the last 24 hours is not sent again (two runs of the same repository, or a
build that failed and is tried again the next day).

It never fails the job: a ledger or a dispatch that fails is a line in the
log. It holds this workflow's own token (issues and actions on this
repository) and reads nothing of the target repository.

Standard library only.
"""

from __future__ import annotations

import os
import re
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, controlreads, ledgerread, ledgerwrite, markers, planner, repocache, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

CACHE_WORKFLOW = "cache.yml"
ONCE_IN = timedelta(hours=24)
_RUNNER_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")


def to_build(data: dict, sent: set) -> list:
    """The announcement's missing keys not sent in the last day, each once."""
    out, seen = [], set(sent)
    for entry in data["missing"]:
        if entry["key"] in seen:
            continue
        seen.add(entry["key"])
        out.append(entry)
    return out


def rebuild(control, cfg, text: str, runner: str, ref: str, now, run: int) -> list:
    """Dispatch cache.yml for each key to build; the entries sent."""
    data = repocache.read_announcement(text)
    if data is None or not data["missing"]:
        return []
    if not _RUNNER_RE.fullmatch(runner or ""):
        print("The repository's changed caches are not rebuilt: no lane runner label.")
        return []
    comments = runtime.ledger_comments(control, cfg, planner.RUNS_TITLE, since=now - ONCE_IN)
    sent = {line["key"] for line in markers.cache_build_entries(comments, ACTIONS_BOT)
            if line["repo"] == data["repo"] and line["at"] is not None and line["at"] >= now - ONCE_IN}
    wanted = to_build(data, sent)
    if not wanted:
        print(f"The repository's changed caches ({data['repo']}): every missing key was sent in the last day.")
        return []
    done = []
    for entry in wanted:
        # The line first: a second run of the repository reads it and does not send the key again.
        ledgerwrite.append(control, cfg, planner.RUNS_TITLE,
                           markers.cache_build_line(data["repo"], entry["ecosystem"], entry["dir"], entry["arch"], entry["key"], run))
        try:
            control.dispatch(cfg.org, cfg.control_repo, CACHE_WORKFLOW, ref,
                             {"repo": data["repo"], "ecosystem": entry["ecosystem"], "dir": entry["dir"], "arch": entry["arch"], "runner": runner})
        except GitHubError as error:
            print(f"::warning::cache.yml could not be started for {data['repo']} {entry['ecosystem']} {entry['arch']} ({error.status}); "
                  "it is tried again after a day.")
            continue
        print(f"Started cache.yml: {data['repo']} {entry['ecosystem']} in {entry['dir']} for {entry['arch']} (key {entry['key'][:12]}).")
        done.append(entry)
    return done


def main() -> int:
    text = os.environ.get("REPO_CACHE", "")
    if not text:
        print("No repository caches were announced: nothing to rebuild.")
        return 0
    ledgerread.remember(os.environ.get("LEDGERS_FILE", ""), runtime.run_id(), job="ledgers_publish", sha256=os.environ.get("LEDGERS_SHA256", ""))
    try:
        cfg = config.load()
        control = controlreads.from_env()
        rebuild(control, cfg, text, os.environ.get("CACHE_RUNNER", ""), os.environ.get("GITHUB_REF_NAME", "") or "main", runtime.now(), runtime.run_id())
    except (GitHubError, OSError, ValueError, config.ConfigError) as error:
        print(f"::warning::The repository's changed caches could not be rebuilt ({getattr(error, 'status', type(error).__name__)}); the next run asks again.")
    finally:
        ledgerread.forget()
    return 0


if __name__ == "__main__":
    sys.exit(main())
