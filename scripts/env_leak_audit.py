#!/usr/bin/env python3
"""Which past runs printed a sensitive value in a step's env block
(docs/security.md, "Nothing sensitive in a step's env").

Until 2026-12-09 a broker ticket, a call's record, a tracker snapshot, the
business's numbers, an owners-only digest and the desk's call records went
from one job to another as job outputs, and GitHub printed each in the env
block of the step that took it. This lists, for one repository, the runs
whose logs hold such a block: by run id and name only, never a value. It
deletes nothing: what to do with the logs is each company's decision.

    GH_TOKEN=<a token that reads the repository's Actions> \\
        python3 scripts/env_leak_audit.py <owner>/<repo> [--out FILE]

How it decides, at the least cost to the shared API quota:
  * a ticket (ACCOUNT_TICKET, GATE_TICKET): from the jobs API alone (step
    names and conclusions): the exchange step, or the gate's step in a run
    with a gate ticket job, ran;
  * content: only in runs where a job that hands content on ran (a
    schedule's observe or keep job, the desk's records job), the logs of
    the jobs that take it are read line by line in memory, and only the NAMES of
    env lines with a non-empty value are kept (MEETING_RECORD,
    TRACKER_SNAPSHOT, ADMIN_NUMBERS, GOOGLE_DATA, FEEDBACK_WINDOW,
    LAB_NUMBERS, TRACES_COSTS, DESK_NOTES, OWNERS_DIGEST, DESK_RECORD_0..6).
Nothing of a log is printed or written. The API quota is shared with every
other job that uses the token: it makes at most 60 requests a minute, checks
the quota every 50 runs and waits for the reset below 1,500 left, and keeps
what it found in --out after every batch, so a second start goes on from there.
Uses the `gh` CLI (which reads GH_TOKEN).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import os
import time

WORKFLOWS = ("schedule.yml", "desk.yml", "work.yml", "review.yml", "bench.yml")
TICKET_STEPS = {"Exchange this job's ticket at the account broker", "Exchange the trial's second ticket for the gateway's key"}
GATE_STEP = "Ask the pre-filter and the gate reviewer"
HANDS_ON = {"Get the lab's numbers", "Keep the digest in the session store", "Read the call records"}
CONTENT_STEPS = {"Run Claude with read-only tools", "Decide which tickets to file", "Get the lab's numbers",
                 "Keep the digest in the session store", "Put the call records on the machine"}
CONTENT = ("MEETING_RECORD", "TRACKER_SNAPSHOT", "ADMIN_NUMBERS", "GOOGLE_DATA", "FEEDBACK_WINDOW", "LAB_NUMBERS", "TRACES_COSTS",
           "DESK_NOTES", "OWNERS_DIGEST") + tuple(f"DESK_RECORD_{n}" for n in range(7))
# A log line of an env block: "<timestamp>   NAME: value", with a value.
LINE = re.compile(r"^\S+\s+(" + "|".join(CONTENT) + r"): \S")
LOW_QUOTA = 1500           # left for everyone else on the token
PER_MINUTE = 60
BATCH = 50
_last = [0.0]


def _pace() -> None:
    wait = _last[0] + 60.0 / PER_MINUTE - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.monotonic()


def api(path: str, raw: bool = False):
    """JSON, or with `raw` the bytes (a job's log); None when it is gone."""
    # gh refuses to write a log's terminal escapes unless told it may; an
    # older gh has no such flag and writes them anyway.
    flags = [["--allow-escape-sequences"], []] if raw else [[]]
    for _ in range(3):
        for flag in flags:
            _pace()
            done = subprocess.run(["gh", "api", *flag, path], capture_output=True)
            error = done.stderr.decode("utf-8", "replace")
            if done.returncode == 0:
                return done.stdout if raw else json.loads(done.stdout)
            if "404" in error or "410" in error:
                return None
            if "unknown flag" not in error:
                break
        time.sleep(5)
    return None


def names_in_log(log: bytes) -> set:
    """The content names with a value in any env block of a job's log."""
    found = set()
    for line in log.decode("utf-8", "replace").splitlines():
        match = LINE.match(line)
        if match:
            found.add(match.group(1))
    return found


def wait_for_quota() -> None:
    while True:
        limits = api("rate_limit")            # costs no quota
        core = (limits or {}).get("resources", {}).get("core", {})
        if core.get("remaining", 0) >= LOW_QUOTA:
            return
        pause = max(60, core.get("reset", time.time() + 600) - time.time() + 30)
        print(f"# the API quota is low ({core.get('remaining')}); waiting {int(pause)} s", file=sys.stderr, flush=True)
        time.sleep(pause)


def save(result: dict, out: str) -> None:
    if out:
        with open(out + ".part", "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=1)
        os.replace(out + ".part", out)


def ran(job: dict) -> set:
    return {s["name"] for s in job.get("steps") or [] if s.get("conclusion") not in (None, "skipped")}


def audit(repo: str, out: str = "") -> dict:
    result = {}
    if out and os.path.exists(out):
        with open(out, encoding="utf-8") as handle:
            result = json.load(handle)
    for workflow in WORKFLOWS:
        kept = result.get(workflow, {})
        if kept.get("complete"):
            continue
        wait_for_quota()
        runs, page = [], 1
        while True:
            data = api(f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=100&page={page}")
            if not data or not data.get("workflow_runs"):
                break
            runs += [(r["id"], r.get("display_title") or r.get("name") or "") for r in data["workflow_runs"]]
            page += 1
        tickets, content, seen = kept.get("ticket_runs", []), kept.get("content_runs", {}), set(kept.get("seen", []))

        def one(item):
            run, title = item
            jobs, page = [], 1
            while True:
                data = api(f"repos/{repo}/actions/runs/{run}/jobs?filter=all&per_page=100&page={page}")
                if not data:
                    break
                jobs += data["jobs"]
                if len(data["jobs"]) < 100:
                    break
                page += 1
            gate = any(j["name"].startswith("Ticket (review-gate)") for j in jobs)
            ticket = any(ran(j) & TICKET_STEPS or (gate and GATE_STEP in ran(j)) for j in jobs)
            names = set()
            if any(ran(j) & HANDS_ON for j in jobs):
                for job in jobs:
                    if ran(job) & CONTENT_STEPS:
                        names |= names_in_log(api(f"repos/{repo}/actions/jobs/{job['id']}/logs", raw=True) or b"")
            return run, title, ticket, names

        todo = [item for item in runs if item[0] not in seen]
        for start in range(0, len(todo), BATCH):
            wait_for_quota()
            print(f"# {workflow}: {len(seen)}/{len(runs)}", file=sys.stderr, flush=True)
            for run, title, ticket, names in map(one, todo[start:start + BATCH]):
                seen.add(run)
                if ticket:
                    tickets.append({"run": run, "title": title})
                if names:
                    content[str(run)] = {"title": title, "names": sorted(names)}
            result[workflow] = {"runs": len(runs), "ticket_runs": tickets, "content_runs": content, "seen": sorted(seen)}
            save(result, out)
        result[workflow] = {"runs": len(runs), "ticket_runs": tickets, "content_runs": content, "complete": True}
        save(result, out)
        print(f"# {workflow}: {len(runs)} runs; a ticket in an env block: {len(tickets)}; content in an env block: {len(content)}",
              file=sys.stderr, flush=True)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="List the runs whose logs hold a sensitive value in an env block (names only).")
    parser.add_argument("repo", help="<owner>/<repo>")
    parser.add_argument("--out", help="keep the JSON here (after every batch; a second start goes on from it) instead of printing it")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        print("usage: env_leak_audit.py <owner>/<repo>", file=sys.stderr)
        return 2
    result = audit(args.repo, args.out or "")
    if not args.out:
        print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
