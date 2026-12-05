#!/usr/bin/env python3
"""The first step of the first job of work.yml, review.yml and schedule.yml,
right after the checkout: was this run started by the planner?

    python3 scripts/start_check.py work|review|schedule [--record-hand]

A dispatch made with any workflow's own token (`actions: write`) arrives as a
run started by `github-actions[bot]`, with whatever inputs the sender chose.
The tick starts runs that way, a work run hands its work over that way, and
so could anything else that held such a token: the heartbeat's job holds
one. So a run started that way goes on only if the `Runs` ledger of this
repository holds the start line the planner wrote for exactly this dispatch:
its nonce, and a digest of all its inputs (agentlib/starts.py has the rules).
Otherwise the step fails, here, before the runner is set up, before any
token for another repository is minted, before any ticket, any model and any
file of a target repository. The jobs that would otherwise run "always"
(the last job of work.yml and of schedule.yml) do not run either: they wait
for this step's output.

A run a person in `allowed_actors` started by hand goes on without a line,
as it always did. The summary says who started it; the run ledger gets a
line that says so too (written here with `--record-hand`, where this job may
write issues; else by the run's last job).

If GitHub does not answer, the step fails as well: a start that cannot be
checked is not taken on trust.

What it sets: the step output `start`: `planned` (the planner's line was
found), `transition` (a plain line from before bindings, accepted until
agentlib/starts.py's TRANSITION_ENDS), or `hand`.

Reads: CONTROL_TOKEN (this workflow's own token: it reads the ledger, the
runs and the default branch), START_INPUTS (the run's inputs as JSON, from
the `inputs` context), and the runner's GITHUB_ACTOR, GITHUB_TRIGGERING_ACTOR,
GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT.

Standard library only, and no time zone data: it runs before the runner is
checked.
"""

from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, ledgerread, markers, prompts, runtime, starts  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

MAX_INPUT_CHARS = 20000
# The line is written a moment before the dispatch, and this step runs many
# seconds after it. Should GitHub still not show the line, it is looked for
# again, this many more times, this far apart, before the run is refused.
LOOK_AGAIN_SECONDS = (5, 10)


def read_inputs() -> dict:
    """The run's inputs, as GitHub handed them over: one JSON object of
    short values."""
    raw = os.environ.get("START_INPUTS", "")
    if not raw or len(raw) > MAX_INPUT_CHARS:
        runtime.fail("START_INPUTS is missing: the workflow passes the run's inputs to this step")
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict) or any(isinstance(value, (dict, list)) for value in data.values()):
        runtime.fail("START_INPUTS is not the run's inputs")
    return data


def run_title(workflow: str, inputs: dict) -> str:
    """This run's name, for the ledger and the summary. Made of inputs a
    person typed: only shown where it is plain text."""
    def text(name):
        return prompts.one_line(str(inputs.get(name) or ""), 120)
    if workflow == "work":
        return f"work {text('repo')}#{text('issue')} {text('mode')} a{text('account')}"
    if workflow == "review":
        return f"review {text('repo')}#{text('pr')} {text('sha')}"
    return f"schedule {text('schedule')}"


def checked(gh, cfg, workflow: str, inputs: dict, run_id: int, attempt: int, rerun_by_bot: bool, sleep=time.sleep) -> dict:
    """`starts.check`, looking once or twice more for a line that is not
    there yet. Every other refusal is final at once."""
    waits = list(LOOK_AGAIN_SECONDS)
    while True:
        try:
            return starts.check(gh, cfg, workflow, inputs, run_id, runtime.now(), attempt=attempt, rerun_by_bot=rerun_by_bot)
        except starts.NoLine:
            if not waits:
                raise
            print("The run ledger does not show a start line for this run yet. Looking again.", flush=True)
            sleep(waits.pop(0))


def main(argv=None, sleep=time.sleep) -> int:
    try:
        return _main(argv, sleep)
    finally:
        # What this process remembered of the ledgers ends with it.
        ledgerread.forget()


def _main(argv=None, sleep=time.sleep) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    record_hand = "--record-hand" in argv
    names = [word for word in argv if word != "--record-hand"]
    if len(names) != 1 or names[0] not in starts.WORKFLOWS:
        print("usage: start_check.py work|review|schedule [--record-hand]")
        return 2
    workflow = names[0]
    try:
        # Without the time zone check: this step comes before the runner is
        # looked at, and needs none.
        cfg = config.load(need_timezone=False)
    except (config.ConfigError, OSError) as error:
        runtime.fail(f"business.yml: {error}")
    runtime.require_enabled()
    runtime.require_control_repo(cfg)
    # Who may start a run at all: a person in `allowed_actors`, or a
    # workflow's own token. (Who re-ran it is held to the same.)
    runtime.require_actor(cfg)
    inputs = read_inputs()
    gh = runtime.github_from_env("CONTROL_TOKEN")
    # The Runs ledger store-first, from the file this run's own `ledgers` job
    # handed this job (the related change, slice 4); without it, GitHub's, each issue
    # read whole once and then only its new lines, so looking again for a
    # line not there yet costs a call, not the ledger (the related change).
    ledgerread.remember(runtime.env("LEDGERS_FILE"), runtime.run_id())
    actor, rerunner = runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR")
    run_id, now = runtime.run_id(), runtime.now()
    attempt = runtime.env("GITHUB_RUN_ATTEMPT")
    attempt = int(attempt) if attempt.isdigit() else 1

    login = starts.hand_starter(cfg, actor)
    if login:
        # By hand. No line of the planner's is asked for; it is said, here
        # and in the ledger, that there is none.
        said = f"Started by hand by {login}, not by the planner."
        if record_hand:
            try:
                starts.record_hand(gh, cfg, workflow, run_title(workflow, inputs), login, run_id, now)
            except GitHubError as error:
                print(f"::warning::the run ledger was not told that {login} started this run by hand ({error.status})")
        runtime.summary(f"### Start\n\n{said}\n")
        print(said)
        runtime.set_output("start", "hand")
        return 0
    if actor != ACTIONS_BOT:
        runtime.fail(f"{actor or 'an unknown account'} may not start this workflow (allowed_actors in business.yml).")

    try:
        line = checked(gh, cfg, workflow, inputs, run_id, attempt, rerunner == ACTIONS_BOT, sleep)
    except starts.Refused as refused:
        runtime.summary(f"### Start\n\nRefused: this run was not started by the planner. {prompts.one_line(str(refused), 300)}.\n\nNothing was done: no ticket, no model, nothing of any other "
                        "repository. A person in `allowed_actors` can start it by hand; the planner starts what it decides.\n")
        runtime.fail(f"this run was started by a workflow's own token, and not by the planner: {refused}. Nothing was done.")
    except GitHubError as error:
        runtime.summary("### Start\n\nRefused: the run ledger could not be read, so this start could not be checked. Nothing was done.\n")
        runtime.fail(f"the start could not be checked ({error.status} {prompts.one_line(str(error.message), 200)}): a start that cannot be checked is not taken on trust. Nothing was done. "
                     "Re-run all jobs once GitHub answers again, or let the planner start the work again.")
    who = {"handover": "a work run that handed the work over", "round": "a work run that started its next fix round"}.get(line["kind"], "the tick")
    how = "transition" if line.get("legacy") else "planned"
    said = f"Started by the planner: {who} (run {line['run']}) wrote this start into the run ledger at {markers.iso(line['at'])}."
    if line.get("legacy"):
        said += " (A line from before starts were bound to their dispatch; accepted for runs that were under way when that began.)"
    runtime.summary(f"### Start\n\n{said}\n")
    print(said)
    runtime.set_output("start", how)
    return 0


if __name__ == "__main__":
    sys.exit(main())
