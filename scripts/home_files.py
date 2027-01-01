#!/usr/bin/env python3
"""The workflow files of a chain's home steps on the lab's forge
(docs/security.md, "A home run's file").

    home_files.py make         writes .forgejo/workflows/<file> for every row of FILES
    home_files.py open FILE    the job `Open` of FILE: asks for the passes its row names and leaves them for `Work`

A run at home has two jobs. `Open` holds the identity token and sees nothing a
model wrote; `Work` does the step, holds no identity, and takes what `Open`
left as its first act, before a checkout. These two parts are the same text in
every file, so the text is here once. What differs is a row: which step of
which chain it is, its minutes, its passes, and the commands of `Work`.

A test holds every file to what `make` writes: change the row, then run `make`.
Standard library only, besides the configuration's readers in `open`.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FOLDER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".forgejo", "workflows")
# One pod for one job, that reaches the account broker and the forge (lab-infra docs/business-lanes.md, "The engine's own jobs
# on the forge"): `Open` can have a small one. No Docker there, so no `container:`, and Python and git are the image's own.
OPEN_ON, WORK_ON = "engine-open", "engine-home"
# In the file, never a setting: a run leaves its passes there. It is the same broker for every control repository with chains.
BROKER = "http://agent-broker.agent-broker.svc.cluster.local:8080"
# The forge's account that starts a chain's runs.
STARTER = "forge-engine"
CLONE_ROUTE = "/v1/forge/clone"         # broker/forgeclone.py; a row says `clone` only once the broker has it
PASS_ROUTE = "/v1/sessions/ledger/pass"
MOST = 5                # passes one run may be left (broker/runchain.py MAX_HELD)
PATIENCE = 120
# The forge signs one run's tokens of one second byte for byte alike, and the broker takes each once (broker/forgeid.py).
APART = 1.1


@dataclass(frozen=True)
class Pass:
    """One pass `Open` asks for. `scope`: `chain`, the ticket or pull request this chain began with, as the store has it;
    `moved`, every repository that lives on the forge; `control`, the control repository; '' for the run's own ledger lines, and for reading its control repository's ledgers."""
    name: str
    kinds: tuple
    scope: str = "chain"
    env: tuple = ()             # the names the commands find the pass's file by


@dataclass(frozen=True)
class Home:
    chain: str                  # broker/runchain.py CHAINS
    step: str
    title: str
    minutes: int
    run: tuple                  # (a title, its command) each, after the checkout
    passes: tuple = ()
    clone: bool = False         # a token that clones the chain's repository, in $RUNNER_TEMP/clone/token
    settings: tuple = ("AGENTS_ENABLED", "AGENT_ACCOUNT_COUNT")      # repository variables, by name


LEDGERS = Pass("ledgers", ("ledger_read",), "", ("LEDGER_READ_PASS_FILE",))
_READS = Pass("reads", ("forge_read",), "moved", ("FORGE_READ_PASS_FILE",))
# What files reads tickets alone, as `schedule: file` does at GitHub (docs/security.md, "What each job may reach").
_TICKETS = Pass("tickets", ("forge_tickets",), "moved", ("FORGE_READ_PASS_FILE", "FORGE_WRITE_PASS_FILE"))
_RECORDS = Pass("records", ("forge_issue",), "control", ("FORGE_RECORDS_PASS_FILE",))
_LINES = Pass("ledger", ("ledger",), "", ("LEDGER_PASS_FILE",))
_SCHEDULE = ("AGENTS_ENABLED", "AGENT_ACCOUNT_COUNT", "DOCTOR_MODE", "AGENT_LANE_AMD64", "AGENT_SCANNER")

_WORK = ("AGENTS_ENABLED", "AGENT_ACCOUNT_COUNT", "AGENT_BOT_USER_ID", "AGENT_LANE_AMD64")
# {the workflow file: its row}. A step's file and name are the chain's own (broker/runchain.py CHAINS).
FILES: dict = {
    # A pull request's review (scripts/review_chain.py). Only its first and its last step reach the reviewed repository.
    "review.yml": Home("review", "read", "Review", 30, (("Read the change and ask the gate", "python3 scripts/review_chain.py read"),),
                       passes=(Pass("reads", ("forge_tickets", "forge_pulls", "forge_code"), env=("FORGE_READ_PASS_FILE",)), LEDGERS)),
    "review-decide.yml": Home("review", "decide", "Review decision", 15, (("Judge the gate's words", "python3 scripts/review_chain.py decide"),)),
    "review-report.yml": Home("review", "report", "Review report", 30, (("Settle the review and write the verdict", "python3 scripts/review_chain.py report"),),
                              passes=(Pass("forge", ("forge_tickets", "forge_pulls", "forge_code", "forge_issue"), env=("FORGE_WRITE_PASS_FILE", "FORGE_READ_PASS_FILE")),
                                      Pass("verdict", ("verdict",), env=("VERDICT_PASS_FILE",)), Pass("ledger", ("ledger",), "", ("LEDGER_PASS_FILE",)), LEDGERS)),
    # A work run (scripts/work_home.py). The model writes, tests and reviews in the room, between these.
    "work.yml": Home("work", "prepare", "Work", 60, (("Prepare the writer's work", "python3 scripts/work_home.py prepare"),),
                     (Pass("read", ("forge_read", "forge_log"), env=("FORGE_READ_PASS_FILE",)), Pass("reads", ("ledger_read",), scope="", env=("LEDGER_READ_PASS_FILE",))), clone=True, settings=_WORK),
    "work-verify.yml": Home("work", "verify", "Work, verify", 60, (("Check what the writer left", "python3 scripts/work_home.py verify"),),
                            (Pass("verify", ("forge_tickets", "forge_pulls", "forge_code"), env=("FORGE_VERIFY_PASS_FILE",)),
                             Pass("reads", ("ledger_read",), scope="", env=("LEDGER_READ_PASS_FILE",))), clone=True, settings=_WORK),
    "work-judge.yml": Home("work", "judge", "Work, judge", 30, (("The tests and the lab's checks", "python3 scripts/work_home.py judge"),), settings=_WORK),
    "work-decide.yml": Home("work", "decide", "Work, decide", 30, (("Is a second review needed", "python3 scripts/work_home.py decide"),), settings=_WORK),
    "work-finish.yml": Home("work", "finish", "Work, finish", 60, (("Record, publish and tell the ticket", "python3 scripts/work_home.py finish"),),
                            (Pass("write", ("forge_tickets", "forge_pulls", "forge_issue"), env=("FORGE_WRITE_PASS_FILE",)),
                             Pass("verdict", ("verdict",), env=("VERDICT_PASS_FILE",)), Pass("ledger", ("ledger",), scope="", env=("LEDGER_PASS_FILE",)), Pass("reads", ("ledger_read",), scope="", env=("LEDGER_READ_PASS_FILE",))), clone=True, settings=_WORK),
    # A scheduled job (docs/schedules.md, "On the lab forge"). What it reads of the repositories on the forge, and files there, goes by its
    # first pass. The engine's own records are written with a second one, which is the control repository's alone.
    "schedule.yml": Home("schedule", "prepare", "Schedule", 45, (("Take the snapshot, and say what comes next", "python3 scripts/home_schedule.py prepare"),),
                         passes=(_READS,), settings=_SCHEDULE),
    # Between a security job's scan and its model: it reads what the scan left, and nothing anywhere else.
    "schedule-scanned.yml": Home("schedule", "scanned", "Schedule scanned", 20, (("Hand what the scan found to the model", "python3 scripts/home_schedule.py scanned"),)),
    "schedule-file.yml": Home("schedule", "file", "Schedule filing", 30, (("File what the run asks for", "python3 scripts/home_schedule.py file"),),
                              passes=(_TICKETS, _RECORDS, _LINES), settings=_SCHEDULE),
    "schedule-report.yml": Home("schedule", "report", "Schedule report", 30, (("File what the checks found", "python3 scripts/home_schedule.py file"),),
                                passes=(_TICKETS, _RECORDS, _LINES), settings=_SCHEDULE),
}

TAKE = '''python3 -I - <<'TAKE'
import json, os, time, urllib.error, urllib.request
env, temp = os.environ, os.environ["RUNNER_TEMP"]
ask = {"schema": 1, "start": env["RUN_START"], "step": env["RUN_STEP"], "try": env["RUN_TRY"], "run_id": env["GITHUB_RUN_ID"],
       "run_attempt": env["GITHUB_RUN_ATTEMPT"], "job_token": env["ACTIONS_RUNTIME_TOKEN"]}
call = urllib.request.Request(env["AGENT_BROKER_URL"] + "/v1/chain/take", json.dumps(ask).encode(), {"Content-Type": "application/json"})
straight = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for wait in (2, 5, 10, 20, 30, 30, 30, 30, 0):
    try:
        with straight.open(call, timeout=30) as answer:
            took = json.load(answer)
        break
    except urllib.error.HTTPError as error:
        if error.code not in (502, 503, 504):
            raise SystemExit(f"::error::The account broker gave this run no chain ({error.code}). A new try is started by itself.")
    except OSError:
        pass
    time.sleep(wait)
else:
    raise SystemExit("::error::The account broker did not answer. A new try is started by itself.")
def keep(path, text):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        handle.write(text)
missing = [name for name in env["RUN_NEEDS"].split() if not took["held"].get(name)]
if missing:
    raise SystemExit(f"::error::This run was left no {', '.join(missing)}. A new try is started by itself.")
places = {"clone": "clone/token", "ledger": "ledger-pass/pass"}
for name, value in took.pop("held").items():
    print(f"::add-mask::{value}", flush=True)
    keep(os.path.join(temp, places.get(name, f"ledger-pass-{name}/pass")), value)
print(f"::add-mask::{took['grant']}", flush=True)
keep(os.path.join(temp, "chain", "take.json"), json.dumps(took))
TAKE'''

CHECKOUT = '''set -euo pipefail
git config --global --add safe.directory "$PWD"
git init -q .
auth="Authorization: Basic $(printf 'forge:%s' "$TOKEN" | base64 -w0)"
git -c "http.extraHeader=$auth" fetch -q --no-tags --depth 1 "${FORGE_INTERNAL_URL:-$GITHUB_SERVER_URL}/$GITHUB_REPOSITORY.git" "$GITHUB_SHA"
git checkout -q --detach "$GITHUB_SHA"'''


def place(name: str) -> str:
    """Where `Work` finds a pass of this name."""
    return f"$RUNNER_TEMP/ledger-pass{'' if name == 'ledger' else '-' + name}/pass"


def _block(text: str, by: int) -> str:
    return "".join(" " * by + line + "\n" if line else "\n" for line in text.split("\n"))


def text_of(file: str) -> str:
    """The workflow file of a row."""
    row = FILES[file]
    names = [one.name for one in row.passes] + ["clone"] * row.clone
    if len(set(names)) != len(names) or len(names) > MOST or (not row.clone and "clone" in names):
        raise ValueError(f"{file}: at most {MOST} passes, each of its own name, and `clone` is the clone token's")
    exports = "".join(f'export {name}="{place(one.name)}"\n' for one in row.passes for name in one.env)
    settings = "".join(f"  {name}: ${{{{ vars.{name} }}}}\n" for name in row.settings)
    needs = " ".join([one.name for one in row.passes if one.scope == "chain" or one.kinds == ("ledger_read",)] + ["clone"] * row.clone)      # the others may have nothing to be for
    checkout = "      - name: Check out this repository's own code\n        env:\n          TOKEN: ${{ github.token }}\n        run: |\n" + _block(CHECKOUT, 10)
    steps = "".join(f"\n      - name: {title}\n        run: |\n" + _block("set -euo pipefail\n" + exports + command.strip("\n"), 10) for title, command in row.run)
    return f'''# Made by scripts/home_files.py: change its row there, then run `python3 scripts/home_files.py make`.
# {row.title}: the step `{row.step}` of a chain `{row.chain}` (broker/runchain.py). The account broker alone starts it.
name: {row.title}
run-name: ${{{{ inputs.start }}}} ${{{{ inputs.step }}}} ${{{{ inputs.try }}}}

on:
  workflow_dispatch:
    inputs:
      start: {{description: The start line's id, required: true, type: string}}
      step: {{description: Which step of it this is, required: true, type: string}}
      try: {{description: Its how-manieth try, required: true, type: string}}

env:
  RUN_START: ${{{{ inputs.start }}}}
  RUN_STEP: ${{{{ inputs.step }}}}
  RUN_TRY: ${{{{ inputs.try }}}}
  AGENT_BROKER_URL: {BROKER}
  AGENT_RUN_PLACE: forge
{settings}
jobs:
  open:
    name: Open
    if: vars.AGENTS_ENABLED == 'true' && github.actor == '{STARTER}'
    runs-on: {OPEN_ON}
    enable-openid-connect: true
    timeout-minutes: 9
    steps:
{checkout}
      - name: Leave this run's passes for the next job
        run: python3 scripts/home_files.py open {file}

  work:
    name: Work
    needs: open
    runs-on: {WORK_ON}
    timeout-minutes: {row.minutes}
    steps:
      - name: Take this run's chain, once
        env:
          RUN_NEEDS: "{needs}"
        run: |
{_block(TAKE, 10)}
{checkout}{steps}'''


def make() -> int:
    os.makedirs(FOLDER, exist_ok=True)
    for file in FILES:
        with open(os.path.join(FOLDER, file), "w", encoding="utf-8") as handle:
            handle.write(text_of(file))
        print(file)
    return 0


# ------------------------------------------------------------------ the job `Open`

def _ask(broker: str, route: str, body: dict | None) -> tuple:
    from agentlib import brokerclient
    time.sleep(APART)
    try:
        return brokerclient.post(broker, route, lambda: brokerclient.identity_token(broker), body, wait_for=PATIENCE)
    except brokerclient.NoToken as error:
        raise SystemExit(f"::error::{error}") from None


def passes(row: Home, broker: str) -> dict:
    """{name: value} of what the row names. SystemExit when the broker gives one not: the run fails, and is tried again. One
    nothing needs (no repository on the forge, no ledger in the store) is left out, and the command says it has none."""
    import ledger_pass
    from agentlib import brokerclient, config
    held = {}
    for one in row.passes:
        if one.kinds == ("ledger",):
            if not config.load().ledger_sources:
                continue                                        # no ledger is written to the store yet
            scope = None
        elif one.kinds == ("ledger_read",):
            scope = None                                        # the ledgers of its own control repository, by the run alone
        elif one.scope == "chain":
            scope = "chain"
        else:
            repos = ledger_pass.moved(None if one.scope == "moved" else config.load().control_repo)
            if not repos:
                continue                                        # none of it lives on the forge
            scope = {"repos": repos, "issue": None, "pull": None, "subject": None}
        status, answer = _ask(broker, PASS_ROUTE, {"schema": 1, "kinds": list(one.kinds), "scope": scope})
        value = answer.get("pass")
        if status != 200 or not isinstance(value, str) or not brokerclient.PASS_RE.fullmatch(value):
            raise SystemExit(f"::error::The account broker gave no pass `{one.name}` ({', '.join(one.kinds)}): {status}.")
        held[one.name] = value
    if row.clone:
        status, answer = _ask(broker, CLONE_ROUTE, {"schema": 1})
        if status == 409:
            raise SystemExit("::error::This run's repository doesn't live on the lab's forge, so nothing can be cloned from there.")
        value = answer.get("token")
        if status != 200 or not isinstance(value, str) or not value:
            raise SystemExit(f"::error::The account broker gave no token to clone with: {status}.")
        held["clone"] = value
    for value in held.values():
        brokerclient.mask(value)
    return held


def open_(file: str) -> int:
    import run_chain
    row = FILES[file]
    if os.environ.get("RUN_STEP") != row.step:
        raise SystemExit(f"::error::{file} is the step `{row.step}`, and this run was started for another.")
    path, held = os.path.join(os.environ["RUNNER_TEMP"], "hold.json"), passes(row, run_chain.broker_url(os.environ))
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        json.dump(held, handle)
    try:
        time.sleep(APART)
        return run_chain.main(["open", path])
    finally:
        os.unlink(path)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["make"]:
        return make()
    if len(argv) == 2 and argv[0] == "open" and argv[1] in FILES:
        return open_(argv[1])
    print("usage: home_files.py make | open FILE")
    return 2


if __name__ == "__main__":
    sys.exit(main())
