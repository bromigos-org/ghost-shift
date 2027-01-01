#!/usr/bin/env python3
"""work.yml's `labcheck` job, and the last look before publish: the lab
forge's checks on the commits that go to review (docs/how-it-works.md, "The
full suite before review"; control#2863; agentlib/labchecks.py).

    python3 scripts/lab_check.py wait    -> outputs `state`, `failed`
    python3 scripts/lab_check.py look    -> the same, asked once

It asks the account broker (`POST /v1/forge/checks`, with an identity token
signed for this job, a fresh one each time, or on the forge the step's grant), which has the lab forge
start the checks on exactly VERIFIED_HEAD and says how they stand. `state`:

  * `green`: every check projects.yml names for the repository passed;
  * `red`: one ran and failed (`failed`: their names);
  * `late`: neither, when the wait ended: no runner took one in
    WAIT_MINUTES, they ran RUN_MINUTES more without an end, one was cancelled
    or skipped twice, the forge does not hold the commit, or nobody answered.

`late` is never green: the review goes ahead, so its capacity is not idle, and
the finish job holds an approval until a later look says green (work.py). It
never fails the run; a job that dies says nothing, which is `late` too.

It holds no GitHub token and nothing of the repository. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, labchecks, projects  # noqa: E402

WAIT_MINUTES = 45       # for a runner to take every check (the coordinator's rule, 2026-12-16)
RUN_MINUTES = 30        # and this much more from when all of them have one
ASK_SECONDS = 60
SETTLE_SECONDS = 180    # just started: no status at all is not yet a word about them
MAX_ANSWER_BYTES = 64 * 1024


def ask(broker: str, repo: str, issue: int, sha: str, again: bool = False, answer=brokerclient.answer) -> dict | None:
    """The broker's answer, or None when there is none worth reading."""
    try:
        token = brokerclient.bearer(broker)
    except brokerclient.NoToken as error:
        print(f"No identity token: {error}.")
        return None
    body = json.dumps({"repo": repo, "issue": issue, "sha": sha, "again": again}, separators=(",", ":")).encode("ascii")
    request = urllib.request.Request(f"{broker}/v1/forge/checks", data=body, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-lab-check"})
    try:
        status, found = answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=30)
    except OSError as error:
        print(f"The account broker did not answer ({type(error).__name__}).")
        return None
    if status != 200 or not isinstance(found, dict) or not isinstance(found.get("checks"), list):
        print(f"The account broker answered {status}.")
        return None
    return found


def wait(required, asking, once: bool = False, clock=time.monotonic, sleep=time.sleep) -> tuple:
    """(`green` | `red` | `late`, the failed names, why). `asking(again)` is
    one ask. The clock for a runner stops once every check has one."""
    begun, all_started, again, restarted = clock(), None, False, False
    while True:
        found = asking(again)
        again = False
        if found is not None:
            if found.get("candidate") == "absent":
                return "late", [], "the lab forge does not hold these commits"
            state, failed = labchecks.judge(required, found["checks"])
            if state in ("green", "red"):
                return state, failed, "every check passed" if state == "green" else "failed: " + ", ".join(failed)
            if state == "stopped" and not once:
                if restarted:
                    return "late", [], "a check was cancelled or skipped twice"
                again = restarted = True
                print("A check was cancelled or skipped: starting them once more.")
            all_started = (all_started or clock()) if state == "running" else None
        else:
            state = "unanswered"
        if once:
            return "late", [], f"not green yet ({state})"
        now = clock()
        if all_started is not None:
            if now - all_started > RUN_MINUTES * 60:
                return "late", [], f"they have run {RUN_MINUTES} minutes without an end"
        elif now - begun > WAIT_MINUTES * 60:
            return "late", [], f"no runner took every check in {WAIT_MINUTES} minutes"
        sleep(ASK_SECONDS)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv not in (["wait"], ["look"]):
        print(__doc__)
        return 2
    env = os.environ
    repo, issue, sha = env.get("IN_REPO", ""), env.get("IN_ISSUE", ""), env.get("VERIFIED_HEAD", "")
    broker = env.get("AGENT_BROKER_URL", "").rstrip("/")
    state, failed, why = "late", [], ""
    try:
        registry = projects.load()
        required = [name for name, _command in (registry.lab_checks(repo) if registry is not None else ())]
        if not required:
            why = "projects.yml names no lab check for this repository"
        elif not re.fullmatch(r"[1-9][0-9]{0,8}", issue) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            why = "no issue, or no commit, to check"
        elif not brokerclient.BROKER_URL_RE.fullmatch(broker):
            why = "repository variable AGENT_BROKER_URL is not an address like http://host:port"
        else:
            begun = time.monotonic()
            state, failed, why = wait(required, lambda again: ask(broker, repo, int(issue), sha, again), once=argv == ["look"])
            why += f" ({int(time.monotonic() - begun) // 60} min)"
    except (OSError, ValueError, projects.ProjectsError) as error:
        why = f"they could not be read ({type(error).__name__})"
    print(f"The lab's checks on {sha[:12]}: {state}; {why}.")
    if state == "late":
        print("The review goes ahead; an approval is held until they are green.")
    out = env.get("GITHUB_OUTPUT", "")
    if out:
        with open(out, "a", encoding="utf-8") as handle:
            handle.write(f"state={state}\nfailed={json.dumps(failed)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
