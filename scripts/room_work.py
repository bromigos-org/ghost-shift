#!/usr/bin/env python3
"""The steps in the room on the lab's forge that are no question to a reviewer
(docs/security.md, "What a room run is given, and what it leaves"):

    room_work.py work          `agent`: the writer, on the clone the home run packed
    room_work.py tests         `tests`: the repository's tests, on the commits the home run verified
    room_work.py schedule      `schedule`: a scheduled job's model, on what its first step prepared
    room_work.py scan          `scan`: a security job's scanners, on every repository it may look into

What a GitHub job does in many steps with artifacts between them, this does in
one, with the same commands of work.py (schedule.py for the last). The step before (room/claim.py) left
$RUNNER_TEMP/claim.json and $RUNNER_TEMP/in/<name>; the workflow unpacked
in/work to $RUNNER_TEMP/work: `control/`, `area/` and `step.json`, as
room_step.py has it. Beside `work`: `before`, the writer's session from the round
before (agent), `commits`, the archive the home run verified (tests), and
`observed`, what the lab answered the first step (schedule).

A writer has tools, a shell and, in its pod, root. There is no wall in here
between it and this script: the pod is the wall, one for each run. What is
taken away before it starts is what it has no use for: the account's token and
the other keys leave claim.json here and go where work.py takes them from, and
the forge's token, address and names of this job aren't in its environment, so
no script takes the forge for GitHub. What stays readable is this step's own
grant, which writes this step's result and nothing else. The home run reads
that result as untrusted, whoever wrote it.

Leaves $RUNNER_TEMP/out.tar: `done.json` and `answer/<the archive the commands
made>`, the last also for a run that failed, so that the home run hears of it
instead of a third try; and $RUNNER_TEMP/session.tar when the writer's session
is kept. Standard library only.
"""

from __future__ import annotations

import ctypes
import dataclasses
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import account_token  # noqa: E402
import room_step  # noqa: E402
from agentlib import brokerclient, config, handincheck, handoff, labread, runtime, testruntimes  # noqa: E402
from room_step import Stop  # noqa: E402

MAX_STEP_BYTES = 256 * 1024
MAX_VALUE = 32 * 1024               # `prior`, and the caches' names and hashes, are the long ones
MAX_WORK_BYTES = 512 * 1024 * 1024  # what the broker takes into a step
MAX_SCAN_BYTES = 1664 * 1024 * 1024  # and into a scan
MAX_MINUTES = 90                    # business.yml `limits.timeout_minutes`; the room's job ends at 105
KEEP_SECONDS = 180
MAX_SESSION_BYTES = 8 * 1024 * 1024  # what the broker takes of a session
BROKE = 70                          # this script's own trouble, not a command's
# Of the pod's own environment, everything but this job's names on the forge, and whatever a name says opens something.
OURS = re.compile(r"(?:GITHUB|ACTIONS|FORGEJO|GITEA|FORGE|INPUT|RUN|RUNNER|AGENT|IN|KUBERNETES|REGISTRAR)_.*|.*(?:TOKEN|SECRET|PASSWORD|API_KEY|GRANT).*", re.IGNORECASE)
KEPT = ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "RUNNER_TOOL_CACHE", "RUNNER_ARCH", "RUNNER_OS")
INPUTS = ("AGENTS_ENABLED", "AGENT_ACCOUNT_COUNT", "AGENT_BOT_USER_ID", "AGENT_LANE_AMD64") + tuple("IN_" + name for name in (
    "REPO", "ISSUE", "SUBJECT", "MODE", "PR", "ATTEMPT", "REASON", "RUNNER", "ACCOUNT", "FAMILY", "MODEL", "EFFORT", "SANDBOX", "ARCH", "SHELL", "TRIES",
    "TIMEOUT_MINUTES", "REVIEW_RUNNER", "EPOCH", "TASK_HASH", "SESSION_ANCHOR", "CREATE_ACTS", "GOOGLE_ACCOUNTS", "PRIOR"))


LAB_ROLE = "LAB_READ_ROLE"


@dataclass(frozen=True)
class Command:
    file: str                       # the workflow file of the room that runs it, and nothing else of this script's
    names: tuple                    # what step.json may set
    leaves: str                     # the archive its commands make, in its RUNNER_TEMP
    beside: tuple                   # (a file of the step, where its commands look for it)
    area: str = "agent-area"        # what its commands call `area/`


AGENT = Command("work", INPUTS + ("BASE_SHA", "REVIEW_ONLY", "SESSION_WHY", "AGENT_MCP_CACHE", "AGENT_SANDBOX_SNAPSHOT", "AGENT_REPO_CACHE"),
                "agent-out.tar", (("before", "agent-session-in.tar"),))
COMMANDS = {
    "agent": AGENT,
    # The same writer in a pod that may read the lab (agentlib/labread.py), and the Vault role it signs in with.
    "agent-lab": dataclasses.replace(AGENT, file="work-lab", names=(*AGENT.names, LAB_ROLE)),
    "tests": Command("tests", INPUTS + ("VERIFIED_HEAD", "QA_ROWS"), "tests-out.tar", (("commits", os.path.join("out", "agent-out.tar")),)),
    "schedule": Command("schedule", ("AGENTS_ENABLED", "AGENT_ACCOUNT_COUNT", "IN_SCHEDULE", "IN_ACCOUNT", "IN_EVENTS", "IN_TIMEOUT_MINUTES", "SCHEDULE_FALLBACK", "SCHEDULE_MODEL",
                                     "MEETING_RECORD_SHA256", "WRAPPED", "QUIET_PREVIOUS", "QUIET_WRITTEN_AT", "SCAN_RESULT", "SCAN_SHA256", "RUN_URL"),
                        "schedule-out.tar", (("observed", os.path.join("sealed-observe", "sealed.json")), ("scan", os.path.join("scan-in", "findings.json"))), "schedule-area"),
    "scan": Command("scan", ("SCAN_SET",), "findings.json", (), "scan-area"),
}
# Files and nothing else, by the broker's word too (broker/runchain.py FILES_ONLY).
KEYLESS = ("tests", "scan")
# The longest each may take when no setting says so. The scan's room has a longer job than the others (scripts/room_files.py).
MINUTES = {"tests": 75, "scan": 170}
# What each command calls the model gateway's key.
GATEWAY_KEY = {"agent": "WORK_GATEWAY_KEY", "agent-lab": "WORK_GATEWAY_KEY", "schedule": "SCHEDULE_GATEWAY_KEY"}


def step_of(file: str, found: dict) -> tuple:
    name, env = found.get("command"), found.get("env")
    command = COMMANDS.get(name) if isinstance(name, str) else None
    if set(found) != {"schema", "command", "env"} or found["schema"] != 1 or command is None or command.file != file or not isinstance(env, dict):
        raise Stop("step.json is not in the form this engine knows for this workflow file: this run and the one that asked for it are of two versions.")
    if set(env) - set(command.names):
        raise Stop(f"step.json sets {len(set(env) - set(command.names))} name(s) this command does not take.")
    if not all(isinstance(value, str) and len(value) <= MAX_VALUE and "\x00" not in value for value in env.values()):
        raise Stop(f"step.json sets a name to something else than a text of at most {MAX_VALUE} characters.")
    return name, command, env


def opens(claim) -> set:
    """Every value of the claim that opens something, however deep."""
    if isinstance(claim, dict):
        return set().union(*({value} if isinstance(value, str) and value and re.search(r"(token|key|grant|password|secret)$", name) else opens(value) for name, value in claim.items()))
    return set().union(*map(opens, claim)) if isinstance(claim, list) else set()


def keys_of(claim: dict, claim_file: str, name: str, own: str) -> dict:
    """The model's credential by the name its command reads; its grants in their files, as on GitHub. Only the chain's part stays in the claim's file."""
    claim = dict(claim)
    chain = claim.pop("chain", None)
    if not isinstance(chain, dict):
        raise Stop("the claim has no chain: this is not a step of one.")
    with open(os.open(claim_file + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        json.dump({"chain": chain}, handle)
    os.replace(claim_file + ".new", claim_file)
    if name in KEYLESS:
        return {}                   # files and nothing else, and the broker gives it nothing else
    gateway = "gateway_key" in claim and "token" not in claim
    value = claim.get("gateway_key" if gateway else "token")
    if not isinstance(value, str) or not brokerclient.TOKEN_RE.fullmatch(value):
        raise Stop("the claim has no usable key for a model: the row this run was started for has another purpose than its command.")
    brokerclient.mask(value)
    for field, keep in (("media", account_token.keep_media_grant), ("session", account_token.keep_session_grant), ("egress", account_token.keep_egress_grant)):
        block = claim.get(field)
        if isinstance(block, dict) and isinstance(block.get("grant"), str) and account_token.MEDIA_GRANT_RE.fullmatch(block["grant"]):
            brokerclient.mask(block["grant"])
        keep(block, own)
    account_token.keep_scout_key(claim, own)
    if name == "schedule":              # the business's Reddit app: schedule.py takes it, and removes the file, before a model starts
        account_token.keep_feed_credentials(claim.get("feeds"), own)
    return {GATEWAY_KEY[name] if gateway else "CLAUDE_CODE_OAUTH_TOKEN": value}


def environment(given: dict, own: str, control: str, env) -> dict:
    """The pod's own way out and tools, this step's names, and who it runs for. The repository and the actor are what the claim proved (room_step.environment)."""
    cfg = config.load(os.path.join(control, "business.yml"))
    out = {name: value for name, value in env.items() if name in KEPT or not OURS.fullmatch(name)}
    out.update(given)
    out.update({"RUNNER_TEMP": own, "GITHUB_OUTPUT": os.path.join(own, "outputs"), "GITHUB_REPOSITORY": f"{cfg.org}/{cfg.control_repo}",
                "GITHUB_ACTOR": runtime.ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": runtime.ACTIONS_BOT, "AGENT_RUN_PLACE": "forge"})
    return out


def adopt() -> None:
    """What this step's commands leave behind becomes this process's child, not init's: so it is still known as theirs."""
    try:
        ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)         # PR_SET_CHILD_SUBREAPER
    except (OSError, AttributeError):
        pass


def below(top: int) -> set:
    """{(process, its start)} of all that `top` started, and what those did, in whatever session: from /proc."""
    parents, born = {}, {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as handle:
                    fields = handle.read().rpartition(")")[2].split()
            except OSError:
                continue                # it ended meanwhile
            if fields[0] != "Z":
                parents.setdefault(int(fields[1]), []).append(int(name))
                born[int(name)] = fields[19]
    found, look = set(), [top]
    while look:
        for pid in parents.pop(look.pop(), []):
            found.add((pid, born[pid]))
            look.append(pid)
    return found


def stop(before: set, seconds: float = 20) -> None:
    """Ends all this process started since `before`: asks first, then not. The CLI of a writer has a session of its own, so the
    group of the command it ran under isn't enough."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        ends, asked = time.monotonic() + seconds, set()
        # Looked at again each time: what is asked to end may start something before it does.
        while found := below(os.getpid()) - before:
            if time.monotonic() > ends:
                break
            for pid, born in sorted(found if number == signal.SIGKILL else found - asked):
                asked.add((pid, born))
                if pid > 1 and time.monotonic() <= ends:       # one that hangs costs its own time, never all of them together
                    tell(pid, number)
            time.sleep(0.2)
        else:
            return
    print("::warning::Not all of what this step started could be stopped.", flush=True)


def tell(pid: int, number: int) -> None:
    try:
        os.kill(pid, number)
    except PermissionError:             # started with sudo, which this pod's user may use too
        try:
            subprocess.run(["sudo", "-n", "kill", f"-{int(number)}", str(pid)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass                        # the others are told all the same
    except OSError:
        pass                            # it is gone


def call(argv: list, env: dict, cwd: str, seconds: float, alone: bool = False) -> int:
    """One command: its exit code, or 124 when its time was up. Then nothing it started goes on, and with `alone` never: a
    writer whose own time limit ended it may have left some of it running."""
    adopt()
    before = below(os.getpid())
    child = subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        code = child.wait(timeout=max(seconds, 1))
    except subprocess.TimeoutExpired:
        code = 124
    if alone or code == 124:
        stop(before)
        child.poll()
    return code


def write(env: dict, keys: dict, scripts: str, own: str, seconds: float, clock=time.monotonic) -> int:
    """The writer, then its commits packed; and the workspace kept, whatever came before."""
    work, ends = [sys.executable, os.path.join(scripts, "work.py")], clock() + seconds
    code = call(["bash", os.path.join(scripts, "ensure-runner.sh")], env, own, 600)
    if not code and LAB_ROLE in env:
        # As on GitHub's lab shells: a kubeconfig and a Vault token from the pod's own account, in files. Without the first this pod isn't one.
        code = call([sys.executable, os.path.join(scripts, "agentlib", "labread.py"), "setup"], env, own, 120)
        env = {**env, labread.DIR_ENV: os.path.join(own, "lab-read")}
    # The keys are in the one command's environment that needs them: the packing after it runs what the writer left lying about.
    code = code or call([*work, "run"], {**env, "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "0", "WORK_FAMILY": env.get("IN_FAMILY", ""), **keys}, own, ends - clock(), alone=True)
    code = code or call([*work, "collect"], env, own, max(ends - clock(), 120))
    call([*work, "keep-workspace"], env, own, KEEP_SECONDS)
    return code


def test(env: dict, _keys: dict, scripts: str, own: str, seconds: float, clock=time.monotonic) -> int:
    """The verified commits on the clone, the toolchains they name, then the repository's tests."""
    work, ends = [sys.executable, os.path.join(scripts, "work.py")], clock() + seconds
    code = call(["bash", os.path.join(scripts, "ensure-runner.sh")], env, own, 600) or call([*work, "tests-checkout"], env, own, 300)
    if code:
        return code
    more = testruntimes.provide(os.path.join(own, "agent-area", "repo"), os.path.join(own, "runtimes"), env)
    return call([*work, "tests"], {**env, **more}, own, ends - clock())


def answer(env: dict, keys: dict, scripts: str, own: str, seconds: float, clock=time.monotonic) -> int:
    """A scheduled job's model. Its tools only read, and run without the credential in their environment, as on GitHub."""
    ends = clock() + seconds
    code = call(["bash", os.path.join(scripts, "ensure-runner.sh"), "--bubblewrap"], env, own, 600)
    return code or call([sys.executable, os.path.join(scripts, "schedule.py"), "run"], {**env, "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1", **keys}, own, ends - clock(), alone=True)


def scan(env: dict, _keys: dict, scripts: str, own: str, seconds: float) -> int:
    """A security job's scanners, on the repositories it was given. A tool that is missing or slow is said in the findings' file, never a failure."""
    out = os.path.join(own, "scan-out")
    code = call([sys.executable, os.path.join(scripts, "security_scan.py"), "scan", os.path.join(own, "scan-area"), out, "--set", env.get("SCAN_SET", "")], env, own, seconds, alone=True)
    if not code:
        shutil.move(os.path.join(out, "findings.json"), os.path.join(own, "findings.json"))
    return code


def run(file: str, env=None, do=None) -> int:
    env = os.environ if env is None else env
    temp = env.get("RUNNER_TEMP", "")
    if not temp or not os.path.isdir(temp):
        raise Stop("RUNNER_TEMP is not a folder: this runs in a workflow's job alone.")
    sent, work, own = os.path.join(temp, "in", "work"), os.path.join(temp, "work"), os.path.join(temp, "own")
    room_step.plain(work)
    name, command, given = step_of(file, room_step._object(os.path.join(work, "step.json"), MAX_STEP_BYTES))
    most = MAX_SCAN_BYTES if name == "scan" else MAX_WORK_BYTES
    if os.path.getsize(sent) > most:
        raise Stop(f"`work` is larger than the {most} bytes a step takes.")
    digest = handoff.sha256(sent)
    if not os.path.isdir(os.path.join(work, "area")):
        raise Stop("`work` has no area/.")
    os.makedirs(own, mode=0o700)
    area = os.path.join(own, command.area)
    shutil.move(os.path.join(work, "area"), area)
    if os.path.lexists(os.path.join(area, "control")):
        raise Stop("`area/` brings a control/ along; the engine's code is beside it.")
    # Its own copy: the scripts the workflow's last step runs (run_chain.py) stay as they were packed, unless somebody goes
    # and changes them.
    shutil.copytree(os.path.join(work, "control"), os.path.join(area, "control"))
    # The business's private words leave every copy the writer could read (agentlib/handincheck.py): this one's lists are
    # emptied (the last step reads no business.yml), and the packed archive goes, its hash taken above (nothing after
    # reads it: done.json carries the hash). work.py empties the lists in area/control's copy itself, once it has read them.
    handincheck.scrub(os.path.join(work, "control", "business.yml"))
    os.remove(sent)
    for source, target in command.beside:
        source, target = os.path.join(temp, "in", source), os.path.join(own, target)
        if os.path.isfile(source):
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            shutil.move(source, target)
    # Up to here, and without a usable key: nothing was begun, so nothing is left, and the account broker starts this step again (three tries in all).
    claim_file = os.path.join(temp, "claim.json")
    claim = room_step._object(claim_file, 1024 * 1024)
    values, keys = opens(claim), keys_of(claim, claim_file, name, own)
    writes = command.leaves == AGENT.leaves
    minutes = given.get("IN_TIMEOUT_MINUTES", "")
    seconds = 60 * (MINUTES[name] if name in MINUTES else min(int(minutes) if re.fullmatch(r"[1-9][0-9]{0,2}", minutes) else MAX_MINUTES, MAX_MINUTES))
    try:
        code = (do or (write if writes else {"tests": test, "schedule": answer, "scan": scan}[name]))(environment(given, own, os.path.join(area, "control"), env), keys, os.path.join(area, "control", "scripts"), own, seconds)
    except Exception as error:  # noqa: BLE001 - whatever went wrong, the home run hears of it: with nothing left it would only start this again
        print(f"::error::{type(error).__name__}: {str(error)[:200]}", flush=True)
        code = BROKE
    if code:
        print(f"::warning::the command ended with {code}; what it left goes on to the home run, with that number.", flush=True)
    out = tempfile.mkdtemp(prefix="out-", dir=temp)
    os.makedirs(os.path.join(out, "answer"))
    made = os.path.join(own, command.leaves)
    if os.path.isfile(made) and not os.path.islink(made):
        shutil.move(made, os.path.join(out, "answer", command.leaves))
    with open(os.path.join(out, "done.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "command": name, "work_sha256": digest, "code": code}, handle)
    handoff.pack(out, os.path.join(temp, "out.tar"))
    kept = os.path.join(own, "agent-session-kept.tar")
    try:
        if writes and may_leave(kept, values):
            shutil.move(kept, os.path.join(temp, "session.tar"))
    except OSError as error:            # the result is there and goes on, whatever became of the session
        print(f"::warning::The writer's session was not kept: {type(error).__name__}.", flush=True)
    return 0


def may_leave(kept: str, values: set) -> bool:
    """Whether the writer's session goes on to the next round. work.py kept it without the account's token and what looks
    like a credential; a grant looks like nothing, so each value of the claim is looked for here."""
    if not os.path.isfile(kept) or os.path.islink(kept) or not os.path.getsize(kept):
        return False
    if os.path.getsize(kept) > MAX_SESSION_BYTES:
        print(f"::warning::The writer's session has {os.path.getsize(kept)} bytes, more than the account broker takes: the next round starts without it.", flush=True)
        return False
    with open(kept, "rb") as handle:
        held = handle.read()
    if any(value.encode() in held for value in values):
        print("::warning::The writer's session holds a key of this run: it is not kept.", flush=True)
        return False
    return True


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in {command.file for command in COMMANDS.values()}:
        print("usage: room_work.py work|work-lab|tests|schedule|scan")
        return 2
    try:
        return run(argv[0])
    except Stop as stop:
        print(f"::error::{stop}", flush=True)
    except (config.ConfigError, OSError, subprocess.SubprocessError) as error:
        print(f"::error::{type(error).__name__}: {str(error)[:200]}", flush=True)
    return 1


if __name__ == "__main__":
    os.environ["AGENT_RUN_PLACE"] = "forge"         # the room is there and nowhere else: this process reads the configuration too, not its commands alone
    sys.exit(main())
