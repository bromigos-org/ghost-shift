#!/usr/bin/env python3
"""Fetch the answers the last tick's Plan kept for this one
(agentlib/kept.py; docs/how-it-works.md, "What Plan cost").

    CONTROL_TOKEN=... READ_TOKEN=... python3 scripts/plan_kept.py fetch "$RUNNER_TEMP/plan-kept-in.json"   # tick.yml only

The step before Plan. With this workflow's own token (this repository's
runs and artifacts, read), it looks back over tick.yml's runs before this
one that check out (this workflow file, on the default branch, started by
the schedule or a dispatch: agentlib/starts.py `run_checks_out`), newest
first, at most MOST_RUNS recent runs plus MOST_RECOVERY_RUNS older successful
runs, and none started more than a day ago (the
artifact's own life), for the newest that kept a file: its own artifact
`plan-kept`, which only that run could upload. Only a full Plan keeps one
(scripts/plan.py `KEPT_AFTER`); a tick that yielded to the pace, or missed a
ledger, has none and is passed over. It checks the artifact's digest against GitHub's, that the
file is the one file it should be, the run's own, and every answer's digest
against its body (agentlib/kept.py `Kept.load`), and writes it beside the
plan for Plan.

An artifact of any other workflow, branch or event is never looked at. The
first run that has a file decides: anything out of place in it is said
(which run, which check) and nothing is written, and no older file is tried
instead, so a tampered newest file can never be passed over for an older
one. Then Plan reads everything in full, as without it. Never a failed tick.

What it costs, with this workflow's own token (not the App's that Plan cost
measures): the repository, the runs listing, one artifact listing for each
run looked at, and the one download; printed at the end.

Two tokens, in this order (TOKENS): this workflow's own (CONTROL_TOKEN), then
the tick's read-only App token (READ_TOKEN, the step "Mint a read-only token
for the organisation", which reads Actions). The workflow's own budget is
this repository's, shared by every job that uses it; on 3 Dec 2026 it was
spent by 07:15 and 08:12 UTC, the fetch could not run, and Plan read every
run in full on the App's budget (about 1,200 calls instead of 310). So when
the first is out of its allowance, or refused for a rate limit (403 or 429),
the whole fetch is done again from the start with the second, under every
check above; any other answer is final. Either may be missing (a business
with no App has no READ_TOKEN): a missing one is passed over. The log says
which token fetched the file.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
import zipfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, kept as kept_mod, markers, prompts, runtime, starts  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError, RateLimited  # noqa: E402

TICK_WORKFLOW = "tick.yml"
ARTIFACT = "plan-kept"
FILE = "plan-kept.json"
# Ticks looked back over for one that kept its answers: a tick that yielded
# to the pace (agentlib/pace.py) keeps none, and an hour of yields between
# full Plans was measured at three in a row (2026-12-02, 03:05-03:07 UTC).
MOST_RUNS = 8
MOST_RECOVERY_RUNS = 8
# A kept file lives a day (tick.yml, `retention-days: 1`): a run started
# longer ago than that is never looked at, whatever GitHub still lists.
LIFE = timedelta(days=1)


# The tokens tried, in order: (environment variable, what the log calls it).
TOKENS = (("CONTROL_TOKEN", "this workflow's own token"), ("READ_TOKEN", "the App's read-only token"))


class Refused(Exception):
    """Why the kept answers are not used. For the log; never a token."""


def rate_limited(error: GitHubError) -> bool:
    """Refused for the token's rate limit: the client's own word for it
    (RateLimited, from GitHub's headers), or a 403 or 429 that says so."""
    return isinstance(error, RateLimited) or (error.status in (403, 429) and "rate limit" in str(error.message).lower())


def warn(message: str) -> None:
    print(f"::warning::{prompts.one_line(message, 400)}", flush=True)


def candidates(gh, cfg, branch: str, own: int, now=None) -> list:
    """tick.yml's runs before this one that check out and started within the
    kept file's life, newest first."""
    now = now or runtime.now()
    runs = [r for r in gh.workflow_runs(cfg.org, cfg.control_repo, workflow=TICK_WORKFLOW) if isinstance(r.get("id"), int) and r["id"] != own]
    ours = [r for r in runs if starts.a_tick(r) and starts.run_checks_out(r, (TICK_WORKFLOW,), branch) and within_life(r, now)]
    return sorted(ours, key=lambda r: (r.get("created_at") or "", r["id"]), reverse=True)


def within_life(run: dict, now) -> bool:
    """Started less than a day ago; a run with no start GitHub names is not."""
    try:
        started = markers.parse_time(run.get("created_at") or "")
    except (TypeError, ValueError):
        return False
    return now - started < LIFE


def document_of(gh, cfg, run: dict) -> dict | None:
    """The run's kept answers, checked whole; None when it kept none."""
    artifact = gh.run_artifact(cfg.org, cfg.control_repo, run["id"], ARTIFACT)
    if artifact is None:
        return None
    raw = gh.artifact_zip(cfg.org, cfg.control_repo, artifact["id"], kept_mod.MAX_BYTES)
    # GitHub's digest of the artifact (`sha256:<hex>`), which only the run's
    # own upload set: one that is missing, empty or not the bytes fetched is
    # refused, never taken on trust.
    said = str(artifact.get("digest") or "")
    if not said:
        raise Refused(f"GitHub names no digest for tick {run['id']}'s kept answers")
    if said != f"sha256:{hashlib.sha256(raw).hexdigest()}":
        raise Refused(f"tick {run['id']}'s kept answers do not match the digest GitHub has for them")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if archive.namelist() != [FILE]:
                raise Refused(f"tick {run['id']}'s kept answers are not the one file they should be")
            info = archive.getinfo(FILE)
            if info.file_size > kept_mod.MAX_BYTES:
                raise Refused(f"tick {run['id']}'s kept answers are too large")
            document = json.loads(archive.read(info).decode("utf-8"))
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, ValueError, RecursionError):
        raise Refused(f"tick {run['id']}'s kept answers could not be read") from None
    _kept, why = kept_mod.Kept.load(document, cfg.org, cfg.control_repo, cfg.label("state"), ACTIONS_BOT, run_id=run["id"])
    if why:
        raise Refused(f"tick {run['id']}'s kept answers are not used: {why}")
    return document


def fetch_with(gh, cfg, path: str, words: str) -> None:
    """The fetch with one token's client. Raises what it meets: Refused, or
    GitHub's answer."""
    # The calls this step makes with the token: the repository and the runs
    # listing, then each run looked at, then the download.
    looked = []
    branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
    own = runtime.run_id()
    recent = candidates(gh, cfg, branch, own)
    recovery = [run for run in recent[MOST_RUNS:] if run.get("status") == "completed" and run.get("conclusion") == "success"]
    for run in recent[:MOST_RUNS] + recovery[:MOST_RECOVERY_RUNS]:
        looked.append(run["id"])
        document = document_of(gh, cfg, run)
        if document is None:
            print(f"Tick {run['id']} kept no answers (it ran no full Plan): looking further back.")
            continue
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(document, handle, separators=(",", ":"))
        print(f"The answers tick {run['id']} kept: {len(document['entries'])}, for Plan to ask again with their ETags "
              f"({len(looked)} {'tick' if len(looked) == 1 else 'ticks'} looked at; {2 + len(looked) + 1} calls). Fetched with {words}.")
        return
    print(f"No recent tick kept answers: Plan reads everything in full this tick ({len(looked)} looked at, at most {MOST_RUNS + MOST_RECOVERY_RUNS} "
          f"and none older than a day; {2 + len(looked)} calls, with {words}).")


def fetch(path: str) -> int:
    with contextlib.suppress(OSError):
        os.remove(path)
    try:
        cfg = config.load()
        runtime.require_control_repo(cfg)
        tokens = [(variable, words) for variable, words in TOKENS if os.environ.get(variable)]
        if not tokens:
            runtime.fail(f"neither {' nor '.join(variable for variable, _ in TOKENS)} is set: the step did not get a token")
        for n, (variable, words) in enumerate(tokens):
            try:
                fetch_with(runtime.github_from_env(variable), cfg, path, words)
                return 0
            except GitHubError as error:
                # Out of its allowance: the whole fetch again, from the
                # newest run, with the next token. Anything else is final.
                if not rate_limited(error) or n + 1 == len(tokens):
                    raise
                with contextlib.suppress(OSError):
                    os.remove(path)
                print(f"{words[0].upper()}{words[1:]} is out of its allowance (GitHub answered {error.status}): "
                      f"fetching with {tokens[n + 1][1]} instead.", flush=True)
    except Refused as error:
        warn(f"{error}: Plan reads everything in full this tick")
    except runtime.Stop:
        warn("the kept answers were not fetched: the step could not run (see above); Plan reads everything in full")
    except GitHubError as error:
        tried = " and ".join(words for variable, words in TOKENS if os.environ.get(variable))
        warn(f"the kept answers were not fetched with {tried}: GitHub answered {error.status} {error.message}; Plan reads everything in full")
    except Exception as error:  # noqa: BLE001 - never a failed tick
        warn(f"the kept answers were not fetched ({type(error).__name__}); Plan reads everything in full")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    fetch_parser = commands.add_parser("fetch", help="tick.yml: the last tick's kept answers, checked, beside the plan")
    fetch_parser.add_argument("file")
    args = parser.parse_args(argv)
    return fetch(args.file)


if __name__ == "__main__":
    sys.exit(main())
