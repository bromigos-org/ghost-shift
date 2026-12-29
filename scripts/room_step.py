#!/usr/bin/env python3
"""A room run's work on the lab's forge, after its claim (docs/security.md,
"What a room run is given, and what it leaves").

    room_step.py FILE          FILE: the step this workflow file is (`gate`, `second-review`)

The step before (room/claim.py) left $RUNNER_TEMP/claim.json and
$RUNNER_TEMP/in/<name>; the workflow unpacked in/work, whose hash the broker
named, to $RUNNER_TEMP/work, and this script came out of it. `work` holds:

    control/      this engine's code and its business.yml, at the home run's own commit
    area/         what the command finds in its folder
    step.json     {"schema": 1, "command": "<a word of COMMANDS>", "env": {"NAME": "text"}}

What runs is the row of COMMANDS that word names, and nothing step.json says
beyond it: no path, no argument, and only the names the row lists. The command
gets an environment made here from nothing, and one credential of the claim:
it can't take the forge for GitHub, or send the forge's token anywhere by
mistake. That is no wall. The command runs as the same user as this script and
could read what the job can. So a row is this engine's own code, and a model
behind it has no tools; one that has them needs a sandbox of its own.

It leaves $RUNNER_TEMP/out.tar for `run_chain.py put`: `answer/`, the files the
command left, and `done.json`, which names the hash of the `work` they answer.
A command that failed still leaves one, with what there is: the home run reads
that as no answer. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agentlib import brokerclient, config, handoff, runtime, verdict  # noqa: E402

MAX_STEP_BYTES = 64 * 1024
MAX_VALUE = 4000
MAX_ANSWER_FILE = 16 * 1024 * 1024
# From this job's own environment. Never the forge's token, address or event: a script that finds them would take the forge for GitHub.
KEPT = ("PATH", "LANG", "LC_ALL", "TZ", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")
_INPUTS = ("AGENTS_ENABLED", "AGENT_ACCOUNT_COUNT", "AGENT_BOT_USER_ID", "AGENT_LANE_AMD64")


class Stop(Exception):
    """Why this step can't be done, for the job's log."""


@dataclass(frozen=True)
class Command:
    files: tuple                    # the workflow files of the room that may run it
    argv: tuple                     # control/scripts/<first>, then its fixed arguments
    area: str                       # where `area/` goes, under the command's own RUNNER_TEMP
    names: tuple                    # what step.json may set
    credential: str                 # the claim's field this command needs
    env: str                        # the name the command reads it by
    leaves: str                     # the archive it leaves, under its RUNNER_TEMP
    answers: tuple                  # the files taken from that archive
    given: tuple = ()               # of `answers`, those `area/` may bring along; any other there was not made by this command
    fixed: tuple = ()               # more names, set in code
    extra: tuple = ()               # (a file of `area/`, the name that gives its path)
    most: int = 64 * 1024 * 1024    # of `work`
    left: int = 64 * 1024 * 1024    # of the archive the command leaves: a larger one is none, as for the job that reads it at GitHub


COMMANDS = {
    # A work run's gate (work.py `gate`), on the archive its verify step made.
    "work-gate": Command(("gate",), ("work.py", "gate"), "review-area", _INPUTS + ("SECOND",) + tuple("IN_" + name for name in (
        "REPO", "ISSUE", "SUBJECT", "MODE", "PR", "ATTEMPT", "REASON", "RUNNER", "ACCOUNT", "FAMILY", "MODEL", "EFFORT", "SANDBOX", "ARCH", "SHELL", "TRIES",
        "TIMEOUT_MINUTES", "REVIEW_RUNNER", "EPOCH", "TASK_HASH", "SESSION_ANCHOR", "CREATE_ACTS", "GOOGLE_ACCOUNTS", "PRIOR")),
        "gateway_key", "REVIEW_GATEWAY_KEY", "gate-out.tar", ("gate.json",), extra=(("tests-out.tar", "TESTS_TAR"),)),
    # A pull request's gate (review.py `gate`), on what its read step fetched.
    "review-gate": Command(("gate",), ("review.py", "gate"), "agent-review", _INPUTS + tuple("IN_" + name for name in (
        "REPO", "PR", "SHA", "ACCOUNT", "TASK_HASH", "EPOCH", "AUTHOR_FAMILY", "SUBJECT")),
        "gateway_key", "REVIEW_GATEWAY_KEY", "gate-hand/gate-out.tar",
        ("meta.json", "engine.json", "answer.txt", "judge.json", "user-session-record.json", "gate-answer.json"), given=("meta.json",)),
    # The second reader of either: Claude, on one of the company's accounts, with no tools.
    "second": Command(("second-review",), ("review.py", "claude"), "review-area", _INPUTS, "token", "CLAUDE_CODE_OAUTH_TOKEN", "review-out.tar",
                      ("answer.txt", "engine.json"), fixed=(("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", "1"),), left=verdict.MAX_INPUT + 1024 * 1024),       # review.py `claude_answer`
}


def _object(path: str, most: int) -> dict:
    try:
        with open(path, "rb") as handle:
            raw = handle.read(most + 1)
        found = json.loads(raw) if len(raw) <= most else None
    except (OSError, ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        raise Stop(f"{os.path.basename(path)} is not there, or is not one object of at most {most} bytes.")
    return found


def plain(folder: str) -> None:
    """Only files and folders: nothing in `work` may point out of it."""
    def unread(error):
        raise Stop("`work` holds a folder that can't be listed.") from error
    for here, folders, files in os.walk(folder, onerror=unread):
        for name in folders + files:
            found = os.lstat(os.path.join(here, name))
            if not stat.S_ISDIR(found.st_mode) and (not stat.S_ISREG(found.st_mode) or found.st_nlink != 1):
                raise Stop("`work` holds something else than files and folders.")


def step_of(file: str, found: dict) -> tuple:
    """(the command's row, the names step.json sets)."""
    command, env = COMMANDS.get(found.get("command")) if isinstance(found.get("command"), str) else None, found.get("env")
    if set(found) != {"schema", "command", "env"} or found["schema"] != 1 or command is None or not isinstance(env, dict):
        raise Stop("step.json is not in the form this engine knows: this run and the one that asked for it are of two versions, or it was not ours.")
    if file not in command.files:
        raise Stop(f"step.json asks for `{found['command']}`, which this workflow file never runs.")
    wrong = sorted(set(env) - set(command.names))
    if wrong:
        raise Stop(f"step.json sets {len(wrong)} name(s) this command does not take.")
    if not all(isinstance(value, str) and len(value) <= MAX_VALUE and "\x00" not in value for value in env.values()):
        raise Stop("step.json sets a name to something else than a text of at most "
                   f"{MAX_VALUE} characters.")
    return command, env


def credential_of(claim_file: str, command: Command) -> str:
    """The one credential the command needs. What stays in the file is the chain's own part, which `run_chain.py put` reads."""
    claim = _object(claim_file, 1024 * 1024)
    value, chain = claim.get(command.credential), claim.get("chain")
    if not isinstance(chain, dict):
        raise Stop("the claim has no chain: this is not a step of one.")
    with open(os.open(claim_file + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        json.dump({"chain": chain}, handle)
    os.replace(claim_file + ".new", claim_file)
    if not isinstance(value, str) or not brokerclient.TOKEN_RE.fullmatch(value):
        raise Stop(f"the claim has no usable `{command.credential}`: the row this run was started for has another purpose than its command.")
    brokerclient.mask(value)
    return value


def environment(command: Command, given: dict, secret: str, own: str, control: str, env) -> dict:
    """Made from nothing. The repository and the actor are what the claim proved: this run is a step the broker started for the control
    repository `business.yml` names. The commands' own checks of them so still hold the code and its settings together."""
    cfg = config.load(os.path.join(control, "business.yml"))
    out = {name: env[name] for name in KEPT if env.get(name)}
    out.update(given)
    out.update(dict(command.fixed))
    out.update({"RUNNER_TEMP": own, "HOME": os.path.join(own, "home"), "GITHUB_OUTPUT": os.path.join(own, "outputs"),
                "GITHUB_REPOSITORY": f"{cfg.org}/{cfg.control_repo}", "GITHUB_ACTOR": runtime.ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": runtime.ACTIONS_BOT,
                "AGENT_RUN_PLACE": "forge", command.env: secret})
    for name, variable in command.extra:
        if os.path.isfile(os.path.join(own, command.area, name)):
            out[variable] = os.path.join(own, command.area, name)
    return out


def run(file: str, env=None, call=subprocess.run) -> int:
    env = os.environ if env is None else env
    temp = env.get("RUNNER_TEMP", "")
    if not temp or not os.path.isdir(temp):
        raise Stop("RUNNER_TEMP is not a folder: this runs in a workflow's job alone.")
    sent, work, own = os.path.join(temp, "in", "work"), os.path.join(temp, "work"), os.path.join(temp, "own")
    plain(work)
    found = _object(os.path.join(work, "step.json"), MAX_STEP_BYTES)
    command, given = step_of(file, found)
    if os.path.getsize(sent) > command.most:
        raise Stop(f"`work` is larger than the {command.most} bytes this command takes.")
    digest = handoff.sha256(sent)
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise Stop("in/work can't be read.")
    os.makedirs(own, mode=0o700)
    os.makedirs(os.path.join(own, "home"), mode=0o700)
    area, control = os.path.join(own, command.area), os.path.join(work, "control")
    if not os.path.isdir(os.path.join(work, "area")):
        raise Stop("`work` has no area/.")
    if any(os.path.lexists(os.path.join(work, "area", name)) for name in set(command.answers) - set(command.given)):
        raise Stop("`area/` brings an answer along that only this step may give.")
    shutil.move(os.path.join(work, "area"), area)
    secret = credential_of(os.path.join(temp, "claim.json"), command)
    program = os.path.join(control, "scripts", command.argv[0])
    done = call([sys.executable, program, *command.argv[1:]], env=environment(command, given, secret, own, control, env), cwd=own, stdin=subprocess.DEVNULL)
    if done.returncode:
        print(f"::warning::the command ended with {done.returncode}; what it left goes on, and the home run reads it as no answer.", flush=True)
    out = tempfile.mkdtemp(prefix="out-", dir=temp)          # new after the command ended: nothing it wrote is in here
    taken = handoff.take(os.path.join(own, command.leaves), os.path.join(out, "answer"), {name: MAX_ANSWER_FILE for name in command.answers}, command.left)
    os.makedirs(os.path.join(out, "answer"), exist_ok=True)
    with open(os.path.join(out, "done.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "command": found["command"], "work_sha256": digest, "code": done.returncode}, handle)
    packed = os.path.join(temp, "out.tar")
    if os.path.lexists(packed):
        raise Stop("out.tar was there before this step made it.")
    handoff.pack(out, packed)
    shutil.rmtree(own, ignore_errors=True)
    print(f"Left {len(taken)} file(s) for the home run: {', '.join(sorted(taken)) or 'none'}.", flush=True)
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in {file for command in COMMANDS.values() for file in command.files}:
        print("usage: room_step.py gate|second-review")
        return 2
    try:
        return run(argv[0])
    except Stop as stop:
        print(f"::error::{stop}", flush=True)
    except (config.ConfigError, OSError, subprocess.SubprocessError) as error:
        print(f"::error::{type(error).__name__}: {str(error)[:200]}", flush=True)
    return 1


if __name__ == "__main__":
    os.environ["AGENT_RUN_PLACE"] = "forge"         # as room_work.py
    sys.exit(main())
