#!/usr/bin/env python3
"""What a run spent of GitHub's allowances, by job (docs/shift-doctor.md,
"GitHub spend by consumer"; agentlib/ghspend.py).

    python3 scripts/github_spend.py output                         # a job's last step
    CONTROL_TOKEN=... python3 scripts/github_spend.py write <job>  # the run's last job's last step

`output`: sums what this job's processes spent (their notes in
RUNNER_TEMP, agentlib/runtime.py `report_github_calls`) into the step
output `spend`, which the job hands on as its output `github_spend`.

`write`: the run's one line in this repository's `GitHub spend` ledger,
with the workflow's own token: this job's own spend as `<job>`, and each
earlier job's output from the environment (`SPEND_<JOB>`, the job's id in
capitals). A schedule's run names its schedule (IN_SCHEDULE).

A measurement: both print what they did and never fail the step.
"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, forgewrite, ghspend, homes, jobclients, ledgerwrite, prompts, runtime  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

_JOB = re.compile(r"[a-z][a-z0-9_]{0,39}")


def warn(message: str) -> None:
    print(f"::warning::{prompts.one_line(message, 400)}", flush=True)


def own() -> dict:
    temp = os.environ.get("RUNNER_TEMP") or ""
    return ghspend.read_file(os.path.join(temp, ghspend.FILE)) if temp else {}


def output() -> int:
    text = ghspend.job_text(own())
    runtime.set_output("spend", text)
    print(f"This job's GitHub calls, by allowance (limit:counted:free): {text or 'none'}.")
    return 0


def jobs_from_env(job: str, environ=os.environ) -> dict:
    """{job: its spend text}: this job's own, and each `SPEND_<JOB>` set."""
    found = {}
    for name, value in environ.items():
        if name.startswith("SPEND_") and value.strip():
            other = name[len("SPEND_"):].lower()
            if _JOB.fullmatch(other) and other != job:
                found[other] = value.strip()
    mine = ghspend.job_text(own())
    if mine:
        found[job] = mine
    return found


def _mint(broker: str) -> str:
    return brokerclient.identity_token(broker)


def _control(cfg, workflow: str):
    """The control repository for this step's line. The tick on the lab's forge holds no run's pass: it asks by its own identity."""
    if workflow == "tick" and brokerclient.on_forge():
        return homes.by_home(runtime.github_from_env("CONTROL_TOKEN"), cfg, _mint, writer=lambda broker: forgewrite.ForgeWrite(broker, _mint))
    return jobclients.control(cfg)


def write(job: str) -> int:
    try:
        if not _JOB.fullmatch(job):
            warn("no line for GitHub's spend: the job's name is not one")
            return 0
        workflow = os.path.basename(runtime.env("GITHUB_WORKFLOW_REF").split("@", 1)[0])
        workflow = workflow[:-4] if workflow.endswith(".yml") else ""
        schedule = runtime.env("IN_SCHEDULE") if workflow == "schedule" else ""
        attempt = int(runtime.env("GITHUB_RUN_ATTEMPT") or "1") if (runtime.env("GITHUB_RUN_ATTEMPT") or "1").isdigit() else 1
        text = ghspend.line(runtime.run_id(), attempt, workflow, schedule, jobs_from_env(job), runtime.now())
        if not text:
            print("No GitHub spend to write down for this run (no job counted a call, or this is not a run that writes one).")
            return 0
        cfg = config.load()
        runtime.require_control_repo(cfg)
        control = _control(cfg, workflow)
        # Where the line goes, a comment, the session store or both, is the library's (docs/sessions.md, "The store as the ledgers' record").
        ledgerwrite.identify(_mint)
        kept = ledgerwrite.append(control, cfg, ghspend.TITLE, text)
        where = " in the session store alone" if isinstance(kept, dict) and kept.get("key") else ""
        print(f"Written down in {runtime.ledger_title(ghspend.TITLE, runtime.now())}{where}: {text.splitlines()[-1]}")
    except runtime.Stop:
        warn("this run's GitHub spend was not written down: the step could not run (see above)")
    except ledgerwrite.NotWritten as error:
        warn(f"this run's GitHub spend was not written down: {error}")
    except GitHubError as error:
        warn(f"this run's GitHub spend was not written down: GitHub answered {error.status} {error.message}")
    except Exception as error:  # noqa: BLE001 - a measurement never fails the run
        warn(f"this run's GitHub spend was not written down: {type(error).__name__}")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["output"]:
        return output()
    if len(argv) == 2 and argv[0] == "write":
        return write(argv[1])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
