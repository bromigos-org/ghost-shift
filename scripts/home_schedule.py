#!/usr/bin/env python3
"""A scheduled job's steps at home on the lab's forge (docs/schedules.md,
"On the lab forge"), in the job `Work` of their workflow files:

    home_schedule.py prepare    schedule.yml: what the job may read, and what comes next
    home_schedule.py scanned    schedule-scanned.yml: a security job's scan is done, and its model is next
    home_schedule.py file       schedule-file.yml and schedule-report.yml: what the run asks for, written down

They run the same scripts as the jobs of .github/workflows/schedule.yml, each
as a program of its own, with the same names in its environment (LEDGERS,
PREPARE, OBSERVE, TICKETS, FILE below; a test holds them to that file). What
GitHub carries between jobs as outputs and artifacts goes here from step to step as
files of the run's chain: `state`, one archive of prepare's outputs, its
snapshot and what the lab answered; and to the room `work`
(docs/security.md, "What a room run is given, and what it leaves").

prepare ends in one of four ways:
  * GitHub's allowance is spent: the chain is over, with a receipt that says
    nothing was asked.
  * a doctor: `report` is next, at home. Its checks are code and need no
    model, so it reports when no room answers too.
  * a security job: `scan` is next, in the room of the scanners, then
    `scanned`, at home, and `model` as below (docs/security-ghost.md).
  * any other job: `model` is next, in the room, and then `file`.

The programs never see the forge's own token, or its address as GitHub's. The
broker's reads go by this step's grant (AGENT_STEP_GRANT_FILE), reads and
writes on the forge by the passes `Open` left. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import room_work  # noqa: E402
from agentlib import brokerclient, config, filingreceipt, handoff, ledgerstore, runtime, schedules  # noqa: E402

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
# Of this job's own environment. Not the API's address, GITHUB_TOKEN or anything of ACTIONS_: a client of GitHub's would take the forge for it.
KEPT = ("PATH", "LANG", "LC_ALL", "TZ", "HOME", "RUNNER_TEMP", "GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SERVER_URL", "GITHUB_REPOSITORY",
        "GITHUB_REPOSITORY_OWNER", "GITHUB_STEP_SUMMARY", "RUN_START", "RUN_STEP", "RUN_TRY", "AGENT_BROKER_URL", "AGENTS_ENABLED",
        "AGENT_ACCOUNT_COUNT", "FORGE_READ_PASS_FILE", "FORGE_WRITE_PASS_FILE",
        "FORGE_RECORDS_PASS_FILE", "LEDGER_PASS_FILE")
READ_SCOPES = "metadata=read,contents=read,issues=read,pull-requests=read,checks=read,statuses=read,actions=read"

# {the name a program reads: where it comes from}, as the steps' `env:` in schedule.yml has it. `prepare.x` and `observe.x`: that job's
# output; `vars.X`: the repository's variable. What is not a job's output there (a token, a job's result) is given where it is used.
LEDGERS = {"LEDGERS_WAIT_SECONDS": "240", "LEDGERS_MOST_SECONDS": "480"}      # as long as there: the store took up to 419 s for them (2026-12-27)
PREPARE = {"DOCTOR_MODE": "vars.DOCTOR_MODE", "AGENT_LANE_AMD64": "vars.AGENT_LANE_AMD64", "AGENT_SCANNER": "vars.AGENT_SCANNER"}
OBSERVE = {"LAB_READ": "prepare.lab_read", "TRACKER_READ": "prepare.tracker_read", "ADMIN_READ": "prepare.admin_read", "OUTSIDE_USERS_READ": "prepare.outside_users",
           "PAYING_COUNT_READ": "prepare.paying_count", "ADMIN_READS": "prepare.admin_reads", "TRACES_READ": "prepare.traces_read", "TRACE_SCORES": "prepare.trace_scores",
           "SCHEDULE_AUDIENCE": "prepare.audience", "MEETING_READ": "prepare.meeting_read", "MEETING_CALLS": "prepare.meeting_calls", "WRAPPED": "prepare.wrapped",
           "WRAPPED_CALLS": "prepare.wrapped_calls", "GOOGLE_READS": "prepare.google_reads", "GOOGLE_ACCOUNTS": "prepare.google_accounts",
           "FEEDBACK_READ": "prepare.feedback_read"}
TICKETS = {"IN_SHA256": "prepare.in_sha256", "TARGETS": "prepare.targets", "SCHEDULE_MODEL": "prepare.model", "MEETING_RECORD_SHA256": "observe.meeting_sha256",
           "WRAPPED": "prepare.wrapped", "ADMIN_WHY": "observe.admin_why", "DOCTOR_MODE": "vars.DOCTOR_MODE", "PREPARE_SKIPPED": "prepare.skipped"}
MODEL = {"SCHEDULE_MODEL": "prepare.model", "WRAPPED": "prepare.wrapped", "QUIET_PREVIOUS": "prepare.quiet_previous", "QUIET_WRITTEN_AT": "prepare.quiet_written_at",
         "MEETING_RECORD_SHA256": "observe.meeting_sha256"}
FILE = {"TODAY": "prepare.today", "PREPARE_SKIPPED": "prepare.skipped"}
# What a security job's scan found, in that archive; and the most of it (schedule.py MAX_SCAN_FILE_BYTES).
FINDINGS, MOST_FINDINGS = "scan-findings.json", 16 * 1024 * 1024
# The archive one step leaves the next: a file each, and the most it may hold.
STATE = {"state.json": 4 * 1024 * 1024, "schedule-in.tar": 512 * 1024 * 1024, "sealed-observe.json": 64 * 1024 * 1024, FINDINGS: MOST_FINDINGS}
MOST_STATE = 600 * 1024 * 1024
LAST_TRY = "3"                      # broker/runchain.py: "three tries in all"
# What the model's step leaves (scripts/room_work.py), and the most of each: the answer is a stranger's text, as at GitHub.
ANSWER, MOST_ANSWER = "schedule-out.tar", 8 * 1024 * 1024
# {what prepare says of a job: whether filing reads the snapshot again}, as schedule.yml's step "Fetch what the prepare job collected" has it.
AGAIN = {"kind": ("doctor", "security", "retro"), "window": ("true",), "citations": ("true",), "carry": ("true",)}


class Stop(Exception):
    """Why this step can't go on, for the job's log: its run fails, and the broker starts it again."""


def temp(*parts: str) -> str:
    return os.path.join(os.environ["RUNNER_TEMP"], *parts)


# ------------------------------------------------------------------ programs

def outputs_of(path: str) -> dict:
    """A step's outputs from the file it wrote them to, one line or a block each (agentlib/runtime.py `set_output`)."""
    out: dict = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as handle:
        lines = iter(handle.read().split("\n"))
    for line in lines:
        block = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)<<(OUT_[0-9a-f]{32})", line)
        if block:
            held = []
            for more in lines:
                if more == block[2]:
                    break
                held.append(more)
            else:
                raise Stop("a program's outputs end in the middle of one")
            out[block[1]] = "\n".join(held)
        elif line:
            name, equals, value = line.partition("=")
            if not equals:
                raise Stop("a program left an output that is not one")
            out[name] = value
    return out


def base(words: dict) -> dict:
    """What every program of this run gets. The actor is what the grant proved: a step the broker started for the tick's own start."""
    env = {name: os.environ[name] for name in KEPT if os.environ.get(name)}
    number = os.environ.get("GITHUB_RUN_NUMBER") or os.environ.get("GITHUB_RUN_ID", "")
    env.update({"AGENT_RUN_PLACE": "forge", "AGENT_STEP_GRANT_FILE": temp("chain", "take.json"), "GITHUB_ACTOR": runtime.ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": runtime.ACTIONS_BOT,
                "GITHUB_WORKFLOW_REF": f"{os.environ.get('GITHUB_REPOSITORY', '')}/.forgejo/workflows/schedule.yml@refs/heads/main",
                # A page of the forge's names a run by its number in the repository.
                "RUN_URL": f"{os.environ.get('GITHUB_SERVER_URL', '').rstrip('/')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{number}",
                "IN_SCHEDULE": str(words.get("schedule") or ""), "IN_ACCOUNT": str(words.get("account") or ""), "SCHEDULE_FALLBACK": str(words.get("fallback") or ""),
                "IN_EVENTS": str(words.get("events") or ""), "TRIAL": "", "LEDGERS_FILE": temp("ledgers.json")})
    return env


def named(table: dict, state: dict) -> dict:
    """The environment a table asks for, from the jobs' outputs."""
    out = {}
    for name, source in table.items():
        job, _, key = source.partition(".")
        out[name] = os.environ.get(key, "") if job == "vars" else str((state.get(job) or {}).get(key) or "")
    return out


def program(env: dict, *argv: str, must: bool = True, enough: str = "", call=subprocess.run) -> dict:
    """Runs one of the scripts beside this file; its outputs. Its log is this step's. `enough`: a file that says its work was done, whatever it ended with."""
    out = temp(f"outputs-{len([n for n in os.listdir(temp()) if n.startswith('outputs-')])}")
    print(f"::group::{' '.join(argv[:3])}", flush=True)
    try:
        done = call([sys.executable, os.path.join(SCRIPTS, argv[0]), *argv[1:]], env={**env, "GITHUB_OUTPUT": out}, stdin=subprocess.DEVNULL)
    finally:
        print("::endgroup::", flush=True)
    if done.returncode and enough and os.path.isfile(enough):
        return outputs_of(out)
    if done.returncode and must:
        raise Stop(f"{argv[0]} {argv[1] if len(argv) > 1 else ''} ended with {done.returncode}")
    if done.returncode:
        print(f"::warning::{argv[0]} ended with {done.returncode}; this step goes on without it", flush=True)
        return {}
    return outputs_of(out)


def moved_to(producer: str) -> None:
    """What the last program sealed, where the programs after it look for that job's (agentlib/sealed.py)."""
    source = temp("sealed-out", "sealed.json")
    if os.path.exists(source):
        os.makedirs(temp(f"sealed-{producer}"), mode=0o700, exist_ok=True)
        os.replace(source, temp(f"sealed-{producer}", "sealed.json"))


def chain(*argv: str) -> None:
    import run_chain
    if run_chain.main(list(argv)):
        raise Stop(f"the run's chain did not take `{argv[0]}`")


def taken() -> dict:
    with open(temp("chain", "take.json"), encoding="utf-8") as handle:
        return json.load(handle)


AWAY = "away"          # `github_token`: the broker said that GitHub itself doesn't answer
AGAIN_SECONDS = 20


def github_token(env: dict, scopes: str, repositories: str = "") -> str:
    """A token of the scheduled jobs' own App, or "" (no such App, or no answer): what needs it says so. A GitHub that doesn't
    answer is asked once more, and then `github_away` keeps this step from asking again."""
    if os.path.exists(temp("github-away")):
        return ""
    for wait in (AGAIN_SECONDS, 0):
        found = program(env, "schedule_github.py", "token", "--scopes", scopes, *(("--repositories", repositories) if repositories else ()), must=False)
        if found.get("token") or found.get("github") != AWAY:
            return found.get("token", "")
        time.sleep(wait)
    print("::warning::GitHub doesn't answer: this step goes on with what lives on the forge", flush=True)
    with open(temp("github-away"), "w", encoding="ascii"):
        pass
    return ""


def github_away() -> bool:
    return os.path.exists(temp("github-away"))


def spent(env: dict, *argv: str) -> dict:
    return program(env, "github_spend.py", *argv, must=False)


# ------------------------------------------------------------------- prepare

def prepare() -> int:
    words = taken()["words"]
    env = base(words)
    ledgers = temp("ledgers.json")
    program({**env, **LEDGERS, "GITHUB_JOB": "ledgers", "IMPROVING_READ": "1" if words.get("schedule") == "shift-doctor" else ""}, "ledgers_fetch.py", "fetch", ledgers, "--quiet", str(ledgerstore.LONG_QUIET), must=False)
    program(env, "schedule_github.py", "ticket", must=False)
    moved_to("ledgers")
    state = {"schema": 1, "words": words, "prepare": {}, "observe": {}}
    token = github_token(env, READ_SCOPES)
    if not token and not github_away():
        # A repository on GitHub is read with this token alone, and nobody said GitHub is away: the App or the broker is at fault, and
        # a digest of the forge alone would hide that. The next try asks again, after the broker's own pause.
        raise Stop("the scheduled jobs' own App gave no token to read GitHub with")
    done = program({**env, **named(PREPARE, state), "GH_TOKEN": token, "AGENTS_STATUS_PAGE": "on"}, "schedule.py", "prepare")
    state["prepare"] = {**done, "github_spend": spent(env, "output").get("spend", "")}
    if done.get("skipped") == "allowance":
        chain("end", "over", "--why", filingreceipt.said(int(env["GITHUB_RUN_ID"]), 0))
        return 0
    moved_to("prepare")
    if done.get("scan") == "true":
        chain("ask", "scan", "scan", "--file", f"work={scan_work(done.get('scan_set', ''))}", "--file", f"state={packed(state)}")
        return 0
    if done.get("observe") == "true":
        # The lab's numbers. A read that failed is said in them; this program itself failing is no reason to say nothing.
        state["observe"] = program({**env, **named(OBSERVE, state)}, "doctor.py", "observe", must=False)
        moved_to("observe")
    if done.get("kind") == "doctor":
        chain("ask", "report", "report", "--file", f"state={packed(state)}")
        return 0
    return ask_model(words, state, env)


def scan_work(which: str) -> str:
    """`work` for the scanners: the repositories and what else is to be looked at, with this engine's code beside it. No credential is in it."""
    folder, path, given = temp("scan-work"), temp("scan-work.tar"), temp("schedule-scan-in.tar")
    os.makedirs(folder, mode=0o700)
    handoff.unpack(given, os.path.join(folder, "area"))
    os.remove(given)
    shutil.rmtree(os.path.join(folder, "area", "control"))
    held = temp("scan-control")
    handoff.unpack(temp("schedule-in.tar"), held)
    os.replace(os.path.join(held, "control"), os.path.join(folder, "control"))
    shutil.rmtree(held)
    with open(os.path.join(folder, "step.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "command": "scan", "env": {"SCAN_SET": which}}, handle)
    handoff.pack(folder, path)
    shutil.rmtree(folder)
    return path


def scanned() -> int:
    """Between the scanners and the model: what they left, held to what they were given, goes on to both steps that read it. A scan that
    left nothing usable goes on as one that failed; the digest says so."""
    took = taken()
    words, steps = took["words"], took.get("steps") or {}
    state = unpacked("scan")
    os.replace(temp("doctor-tar", "schedule-in.tar"), temp("schedule-in.tar"))
    result, found = left(steps, "scan", "scan", "findings.json", MOST_FINDINGS)
    state["scan"] = {"result": result, "sha256": handoff.sha256(found) if found else ""}
    if found:
        os.replace(found, temp(FINDINGS))
    return ask_model(words, state, base(words))


def ask_model(words: dict, state: dict, env: dict) -> int:
    """The room's step: the prompt and its snapshot in `work`, what the lab answered in `observed`, and `state` for the step after it."""
    said = state["prepare"]
    if said.get("purpose") not in ("schedule", "schedule-local"):
        raise Stop("prepare named no model this job may ask")
    row = {"session_anchor": str(words.get("session_anchor") or said.get("session_anchor") or ""), "google": json.loads(said.get("google_accounts") or "[]")}
    asked = temp("ask.json")
    with open(asked, "w", encoding="utf-8") as handle:
        json.dump({name: value for name, value in row.items() if value}, handle)
    files = ["--file", f"work={work(env, state)}"]
    if os.path.exists(temp("sealed-observe", "sealed.json")):
        shutil.copyfile(temp("sealed-observe", "sealed.json"), temp("observed"))
        files += ["--file", f"observed={temp('observed')}"]
    if os.path.exists(temp(FINDINGS)):
        files += ["--file", f"scan={temp(FINDINGS)}"]
    if not any(said.get(name) in values for name, values in AGAIN.items()):
        os.remove(temp("schedule-in.tar"))
    chain("ask", "model", said["purpose"], "--account", str(words.get("account") or ""), "--words", asked, *files, "--file", f"state={packed(state)}")
    return 0


def minutes_there(control: str, name: str) -> str:
    """How long the room may take over this job, by the settings and the job's own file that go into it (schedules.minutes_of), never more than a room has."""
    cfg = config.load(os.path.join(control, "business.yml"))
    job = next((job for job in schedules.load_all(os.path.join(control, "schedules")) if job.id == name), None)
    return str(min(schedules.minutes_of(cfg, job), room_work.MAX_MINUTES))


def work(env: dict, state: dict) -> str:
    """`work`, as the room takes it: this engine's code and settings, what the job may read, and which command with which names."""
    folder, path = temp("work"), temp("work.tar")
    os.makedirs(folder, mode=0o700)
    handoff.unpack(temp("schedule-in.tar"), os.path.join(folder, "area"))
    os.replace(os.path.join(folder, "area", "control"), os.path.join(folder, "control"))
    names = {**{name: env.get(name, "") for name in ("AGENTS_ENABLED", "AGENT_ACCOUNT_COUNT", "IN_SCHEDULE", "IN_ACCOUNT", "IN_EVENTS", "SCHEDULE_FALLBACK", "RUN_URL")}, **named(MODEL, state),
             "IN_TIMEOUT_MINUTES": minutes_there(os.path.join(folder, "control"), env.get("IN_SCHEDULE", "")), **scan_of(state)}
    with open(os.path.join(folder, "step.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "command": "schedule", "env": {name: value for name, value in names.items() if value}}, handle, sort_keys=True)
    handoff.pack(folder, path)
    shutil.rmtree(folder)
    return path


def packed(state: dict) -> str:
    """`state`, the archive the next step reads: this step's outputs, its snapshot, and what the lab answered."""
    folder, path = temp("state-next"), temp("state.tar")          # `state` is where this step's own was unpacked
    os.makedirs(folder, mode=0o700)
    with open(os.path.join(folder, "state.json"), "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    if os.path.exists(temp("schedule-in.tar")):
        os.replace(temp("schedule-in.tar"), os.path.join(folder, "schedule-in.tar"))
    if os.path.exists(temp("sealed-observe", "sealed.json")):
        os.replace(temp("sealed-observe", "sealed.json"), os.path.join(folder, "sealed-observe.json"))
    if os.path.exists(temp(FINDINGS)):
        shutil.copyfile(temp(FINDINGS), os.path.join(folder, FINDINGS))      # it goes to the model as well (`ask_model`)
    handoff.pack(folder, path)
    shutil.rmtree(folder)
    return path


def scan_of(state: dict) -> dict:
    """What GitHub's jobs say of the scan before them: whether it finished, and its findings' hash."""
    scan = state.get("scan") or {}
    return {"SCAN_RESULT": str(scan.get("result") or "skipped"), "SCAN_SHA256": str(scan.get("sha256") or "")}


def unpacked(step: str) -> dict:
    """The state `step` was given, with its files where the programs look for them. {} when prepare left none."""
    chain("get", f"{step}/state", temp("state.tar"))
    found = handoff.take(temp("state.tar"), temp("state"), STATE, MOST_STATE)
    with open(found["state.json"], encoding="utf-8") as handle:
        state = json.load(handle)
    if state.get("schema") != 1:
        raise Stop("the state prepare left is another version's")
    if "schedule-in.tar" in found:
        os.makedirs(temp("doctor-tar"))
        os.replace(found["schedule-in.tar"], temp("doctor-tar", "schedule-in.tar"))
    if "sealed-observe.json" in found:
        os.makedirs(temp("sealed-observe"), mode=0o700)
        os.replace(found["sealed-observe.json"], temp("sealed-observe", "sealed.json"))
    if FINDINGS in found:
        os.makedirs(temp("scan-fetched"))
        os.replace(found[FINDINGS], temp("scan-fetched", "findings.json"))
    return state


# ---------------------------------------------------------------------- file

def given_state(steps: dict) -> dict:
    """What prepare left, from whichever step it asked for."""
    for step in ("report", "model", "scan"):
        files = ((steps.get(step) or {}).get("files") or {}).get("in") or {}
        if (files.get("state") or {}).get("kept"):
            return unpacked(step)
    print("::warning::prepare never came to what it leaves: this run has nothing to file but that", flush=True)
    return {"schema": 1, "prepare": {}, "observe": {}}


def left(steps: dict, step: str, command: str, name: str, most: int) -> tuple:
    """(whether a room step did its work, in GitHub's words for a job; the one file it left, or "")."""
    row = steps.get(step) or {}
    given = ((row.get("files") or {}).get("in") or {}).get("work") or {}
    if not (((row.get("files") or {}).get("out") or {}).get("out") or {}).get("kept"):
        return ("failure" if row else "skipped"), ""
    chain("get", f"{step}/out", temp(f"{step}-out.tar"))
    os.makedirs(temp(f"left-{step}", "answer"))
    may = {"done.json": 4096, f"answer/{name}": most}
    found = handoff.take(temp(f"{step}-out.tar"), temp(f"left-{step}"), may, 2 * sum(may.values()))
    try:
        with open(found["done.json"], encoding="utf-8") as handle:
            done = json.load(handle)
        fits = done["schema"] == 1 and done["command"] == command and done["work_sha256"] == given.get("sha256")
    except (KeyError, TypeError, ValueError):
        fits = False
    if not fits:
        print(f"::warning::the step `{step}` left something that is no answer to what it was given", flush=True)
        return "failure", ""
    if done["code"] != 0 or f"answer/{name}" not in found:
        print(f"::warning::the step `{step}` ended with {str(done['code'])[:10]}", flush=True)
        return "failure", ""
    return "success", found[f"answer/{name}"]


def answered(steps: dict) -> str:
    """Whether the model's step did its work; its answer is then where the programs look for it."""
    result, found = left(steps, "model", "schedule", ANSWER, MOST_ANSWER)
    if found:
        os.makedirs(temp("out"))
        os.replace(found, temp("out", "schedule-out.tar"))
    return result


def file() -> int:
    took = taken()
    env = base(took["words"])
    if took.get("failed"):
        failed = took["failed"]
        print(f"::warning::the step `{failed.get('step')}` failed: {str(failed.get('why') or '')[:200]}", flush=True)
    state = given_state(took.get("steps") or {})
    if state["prepare"].get("scan") == "true" and not state.get("scan"):
        state["scan"] = {"result": "failure"}           # it never came to an end, so neither step after it began
    result, doctor = answered(took.get("steps") or {}), state["prepare"].get("kind") == "doctor"
    env["LEDGERS_FILE"] = ""
    program(env, "schedule_github.py", "ticket", must=False)
    moved_to("ledgers")
    token = github_token(env, "metadata=read,issues=read,actions=read")
    planned = program({**env, **named(TICKETS, state), "GH_TOKEN": token, "HANDOFF_TAR": temp("out", "schedule-out.tar"), "MODEL_RESULT": result, **scan_of(state)},
                      # Its last try goes on without a plan, as at GitHub: the digest then says that our own code failed, and that the job had no result.
                      "schedule.py", "tickets", must=doctor or env.get("RUN_TRY") != LAST_TRY)
    # Only on GitHub, and only in the repositories the plan names: nothing here writes to one that lives on the forge but the engine's own records.
    write = github_token(env, "issues=write", planned["repos"]) if planned.get("repos") else ""
    rerun = github_token(env, "actions=write,pull-requests=write", planned["rerun_repos"]) if planned.get("rerun_repos") else ""
    filed = program({**env, **named(FILE, state), "GH_TOKEN": token, "WRITE_TOKEN": write, "RERUN_TOKEN": rerun, "VARIABLE_TOKEN": ""}, "schedule.py", "file",
                    # A model that did not answer: its run is filed as failed and the program ends so. Filed is filed: another try would find the same.
                    enough="" if doctor else temp("schedule-file", "receipt.txt"))
    moved_to("file")
    if state["prepare"].get("keep") == "true" and filed.get("sealed_sha256"):
        program(env, "doctor.py", "keep")
    if filed.get("unfiled"):
        # Before the chain's end, so this step is begun again: what is there is found by its key, what is missing is posted.
        raise Stop(f"{filed['unfiled']} thing(s) could not be filed: the log above names them")
    spent({**env, "SPEND_PREPARE": state["prepare"].get("github_spend", "")}, "write", "file")
    chain("end", "over", "--why", receipt())
    # As at GitHub, a line of the Runs or Accounts ledger that is written nowhere fails the run after everything else. The chain is over
    # by then, so nothing is started again for it.
    lost = program(env, "ledger_lost.py", "out").get("lost", "")
    if lost:
        program({**env, "LOST": lost}, "ledger_lost.py", "fail")
    return 0


def receipt() -> str:
    """The line the filing program left: how many requests it wrote, and in which issues (agentlib/filingreceipt.py)."""
    try:
        with open(temp("schedule-file", "receipt.txt"), encoding="ascii") as handle:
            line = handle.read(400).strip()
    except (OSError, UnicodeDecodeError):
        line = ""
    if filingreceipt.read(line) is None:
        raise Stop("the filing program left no receipt: nobody could tell whether its requests are taken up")
    return line


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    commands = {"prepare": prepare, "scanned": scanned, "file": file}
    if len(argv) != 1 or argv[0] not in commands:
        print("usage: home_schedule.py prepare|scanned|file")
        return 2
    try:
        return commands[argv[0]]()
    except Stop as stop:
        print(f"::error::{stop}", flush=True)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, brokerclient.NoToken) as error:
        print(f"::error::{type(error).__name__}: {str(error)[:200]}", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
