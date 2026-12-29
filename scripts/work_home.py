#!/usr/bin/env python3
"""A work run's five steps at home on the lab's forge (docs/security.md, "A
work run's steps at home"):

    work_home.py prepare | verify | judge | decide | finish

Each is the second job (`Work`) of its own workflow file. It runs the same
commands of work.py as work.yml does at GitHub, with the same names in their
environment. What GitHub keeps between jobs as outputs and artifacts is here:

    notes     {job: {output: value}} of the steps before, a file beside `work`,
              or the words of a step that ended the chain early
    take.json the chain as the account broker has it: words, steps, files, runs

What a model wrote comes in as a tar with a few names, read as bytes: never
unpacked whole, never run. This job holds no identity token. Which passes it
has is its row's in home_files.py.

A step may be begun again after a fall, three times in all, so whatever ends it
(`ask`, `end`, `wait`) comes last. A command that fails ends the job; the
broker starts the step again, and on the third try the failure goes on to
`finish`, which tells the ticket. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_chain  # noqa: E402
from agentlib import brokerclient, handoff, ledgerstore, ledgerwrite, projects, runtime  # noqa: E402

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
TRIES = 3
# What a planner's start may say, by the names work.py reads (IN_<NAME>); `nonce` and `lab` are asked for apart.
INPUTS = ("repo", "issue", "subject", "mode", "pr", "attempt", "reason", "runner", "account", "family", "model", "effort", "sandbox", "arch", "shell", "tries",
          "timeout_minutes", "review_runner", "epoch", "task_hash", "session_anchor", "create_acts", "google_accounts", "prior")
SETTINGS = ("AGENTS_ENABLED", "AGENT_ACCOUNT_COUNT", "AGENT_BOT_USER_ID", "AGENT_LANE_AMD64")
PURPOSE = {"gpt": "author-gpt", "lab": "author-local"}
MB = 1024 * 1024
# What is taken of a room step's result: {its path in the archive: the most bytes of it}.
DONE = {"done.json": 16 * 1024}
AGENT, TESTS = {**DONE, "answer/agent-out.tar": 80 * MB}, {**DONE, "answer/tests-out.tar": 80 * MB}
GATE, SECOND = {**DONE, "answer/gate.json": 16 * MB}, {**DONE, "answer/answer.txt": 16 * MB, "answer/engine.json": 16 * MB}
MAX_WORDS = 11 * 1024               # of `notes` in the chain's own words (the broker takes 12 KiB of them)
LAB_WAIT, LAB_MOST = 600, 75 * 60   # one wait for the lab's checks, and how long in all, as at GitHub (lab_check.py: 45 for a runner, 30 more)
# Of this job's environment, what no command sees: what the forge gave the job for itself, and what the chain's scripts alone read.
HIDDEN = re.compile(r"ACTIONS_.*|FORGEJO_TOKEN|GITEA_TOKEN|GITHUB_TOKEN|FORGE_GIT_TOKEN|GITHUB_(?:OUTPUT|ENV|PATH|STATE|STEP_SUMMARY)")


class Stop(Exception):
    """Why this step can't be done, for the job's log."""


def take(archive: str, allowed: dict, folder: str) -> dict:
    """{name: path} of the files `allowed` names in an UNTRUSTED archive, each written under its last name into a new folder.
    Only a plain file, once, within its size; nothing else of the archive is looked at."""
    os.makedirs(folder, mode=0o700)
    found: dict = {}
    try:
        with tarfile.open(archive, "r:") as tar:
            for member in tar:
                name = member.name.removeprefix("./")
                if not member.isreg() or name not in allowed or name in found:
                    continue
                if member.size > allowed[name]:
                    handoff.too_large(name, member.size, allowed[name])
                    continue
                path = os.path.join(folder, os.path.basename(name))
                with tar.extractfile(member) as source, open(path, "xb") as target:
                    shutil.copyfileobj(source, target, MB)
                if os.path.getsize(path) == member.size:
                    found[name] = path
    except (tarfile.TarError, OSError, EOFError):
        pass
    return found


def outputs(path: str) -> dict:
    """What a command wrote to GITHUB_OUTPUT (agentlib/runtime.py `set_output`), as GitHub reads it."""
    out: dict = {}
    try:
        with open(path, encoding="utf-8", newline="\n") as handle:
            lines = handle.read().split("\n")
    except OSError:
        return out
    at = 0
    while at < len(lines):
        line, at = lines[at], at + 1
        name, _, end = line.partition("<<")
        if end and "=" not in name:
            stop = lines.index(end, at) if end in lines[at:] else len(lines)
            out[name], at = "\n".join(lines[at:stop]), stop + 1
        elif "=" in line:
            name, _, value = line.partition("=")
            out[name] = value
    return out


def writer(steps: dict) -> str:
    return "agent-lab" if "agent-lab" in steps else "agent"


class Home:
    """One step: its chain, its files, and its way to the commands. `call`: subprocess.run, or a test's; `chain`: run_chain.main."""

    def __init__(self, step: str, env=None, call=subprocess.run, chain=run_chain.main):
        self.step, self.env, self.call, self.chain = step, dict(os.environ if env is None else env), call, chain
        self.temp = self.env.get("RUNNER_TEMP", "")
        if not self.temp or not os.path.isdir(self.temp):
            raise Stop("RUNNER_TEMP is not a folder: this runs in a workflow's job alone.")
        with open(self.env.get("RUN_CHAIN_FILE") or self.path("chain", "take.json"), encoding="utf-8") as handle:
            self.took = json.load(handle)
        words, self.steps = self.took.get("words"), self.took.get("steps")
        if self.took.get("kind") != "work" or not isinstance(words, dict) or not all(isinstance(v, str) for v in words.values()) or not isinstance(self.steps, dict):
            raise Stop("this is no chain of a work run.")
        self.words, self.inputs = words, {f"IN_{name.upper()}": words.get(name, "") for name in INPUTS}
        self.last = self.env.get("RUN_TRY") == str(TRIES)
        self.notes: dict = {}
        self.ran = 0

    def path(self, *parts: str) -> str:
        return os.path.join(self.temp, *parts)

    # ---- the commands

    def page(self) -> str:
        """This run's page. The runner's own GITHUB_SERVER_URL is the forge's address inside the lab; the event says the one a person opens."""
        repository = self.env.get("GITHUB_REPOSITORY", "")
        try:
            with open(self.env.get("GITHUB_EVENT_PATH", ""), encoding="utf-8") as handle:
                at = json.load(handle)["repository"]["html_url"]
        except (OSError, ValueError, KeyError, TypeError):
            at = ""
        if not isinstance(at, str) or not at.startswith("https://") or not at.endswith(f"/{repository}"):
            at = f"{self.env.get('GITHUB_SERVER_URL', '')}/{repository}"
        return f"{at}/actions/runs/{self.env.get('GITHUB_RUN_NUMBER', '')}"

    def environment(self, more: dict) -> dict:
        """The same names a job at GitHub has. Who started it is the broker's word, checked by the workflow file: the engine."""
        out = {name: value for name, value in self.env.items() if not HIDDEN.fullmatch(name)}
        out.update(self.inputs)
        out.update({"AGENT_RUN_PLACE": "forge", "GITHUB_ACTOR": runtime.ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": runtime.ACTIONS_BOT, "IN_LAB": self.words.get("lab", ""), "IN_MACHINE": self.took.get("machine") or "",
                    # What a next round must say as this chain began (sessions/chainrows.py `_about`), an empty word among them.
                    "RUN_TICKET": json.dumps({k: self.words[k] for k in ("repo", "issue", "subject", "lab") if k in self.words}, sort_keys=True),
                    "RUN_CHAIN_FILE": self.env.get("RUN_CHAIN_FILE") or self.path("chain", "take.json"),
                    "RUN_URL": self.page()})
        out.update({name: "" if value is None else str(value) for name, value in more.items()})
        return out

    def run(self, script: str, *argv: str, clone: bool = False, **more) -> tuple:
        """(its exit code, its outputs)."""
        self.ran += 1
        said = self.path(f"said-{self.ran}")
        env = self.environment({**more, "GITHUB_OUTPUT": said})
        if clone:
            with open(self.path("clone", "token"), encoding="ascii") as handle:
                env["FORGE_GIT_TOKEN"] = handle.read()
        code = self.call([sys.executable, os.path.join(SCRIPTS, script), *argv], env=env, stdin=subprocess.DEVNULL).returncode
        return code, outputs(said)

    def must(self, job: str, script: str, *argv: str, **more) -> dict:
        """A command the run can't go on without: its outputs, noted. Failed: this job fails and is begun again; on its last try the chain ends."""
        code, said = self.run(script, *argv, **more)
        self.note(job, **said, result="failure" if code else "success")
        if code and not self.last:
            raise Stop(f"{script} {argv[0]} ended with {code}. This step is begun again by itself.")
        if code:
            self.over(f"{argv[0]} failed {TRIES} times")
        return said

    def ledgers(self, job: str, only: str, base: dict | None = None) -> dict:
        """The ledgers from the session store, by this run's pass for reading them (ledgers_fetch.py). None fetched: the commands say what they miss, and stop.
        `base`: what this step's earlier fetch gave; this one asks only for the lines since."""
        path = self.path("ledgers", f"{job}.json")
        begun = {"LEDGERS_BASE": base["LEDGERS_FILE"], "LEDGERS_BASE_SHA256": base["LEDGERS_SHA256"]} if base else {}
        _code, said = self.run("ledgers_fetch.py", "fetch", path, "--only", only, GITHUB_JOB=job, **begun)
        return {"LEDGERS_FILE": path, "LEDGERS_SHA256": said.get("out_sha256", "")}

    # ---- the chain

    def chained(self, *argv: str) -> int:
        code = self.chain(list(argv))
        if code not in (0, run_chain.WAITED_LONG, run_chain.NOT_LAB):
            raise Stop(f"the account broker did not take `{argv[0]}`.")
        return code

    def has(self, step: str, name: str) -> bool:
        way = "out" if name in ("out", "session") else "in"
        found = ((self.steps.get(step) or {}).get("files") or {}).get(way) or {}
        return bool((found.get(name) or {}).get("kept"))

    def get(self, step: str, name: str, *place: str) -> str:
        path = self.path(*(place or ("got", f"{step}-{name}")))
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        self.chained("get", f"{step}/{name}", path)
        return path

    @property
    def writer(self) -> str:
        """The step that wrote in this chain: the writer's own, or the one in a pod that may read the lab."""
        return writer(self.steps)

    def result(self, step: str, allowed: dict) -> tuple:
        """(its command's exit code or None, {name: path}) of a room step's result. None: it has none, or one that isn't about what was sent."""
        if not self.has(step, "out"):
            return None, {}
        found = take(self.get(step, "out"), allowed, self.path("taken", step))
        try:
            with open(found.pop("done.json"), encoding="utf-8") as handle:
                done = json.load(handle)
            sent = self.steps[step]["files"]["in"]["work"]["sha256"]
            code = done["code"] if set(done) == {"schema", "command", "work_sha256", "code"} and done["schema"] == 1 and done["work_sha256"] == sent else None
        except (KeyError, OSError, ValueError, TypeError, RecursionError):
            code = None
        if type(code) is not int:
            print(f"::warning::What the step `{step}` left is not an answer to what it was sent.", flush=True)
            return None, {}
        return code, found

    def note(self, job: str, **values) -> None:
        self.notes.setdefault(job, {}).update(values)

    def said(self, job: str, name: str) -> str:
        return str(self.notes.get(job, {}).get(name) or "")

    def recall(self, *steps: str) -> None:
        """The notes of the newest of these steps that has any."""
        for step in steps:
            if self.has(step, "notes"):
                with open(self.get(step, "notes"), encoding="utf-8") as handle:
                    self.notes = json.load(handle)
                return

    def noted(self) -> str:
        path = self.path("notes.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self.notes, handle, sort_keys=True)
        return path

    def work(self, name: str, area: str, command: str, env: dict) -> str:
        """The file `work` of a room step: `area` with its `control/` beside it, and what is to be run."""
        root = self.path(f"work-{name}")
        os.makedirs(root, mode=0o700)
        shutil.move(os.path.join(area, "control"), os.path.join(root, "control"))
        shutil.move(area, os.path.join(root, "area"))
        with open(os.path.join(root, "step.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "command": command, "env": {key: value for key, value in env.items() if value}}, handle, sort_keys=True)
        path = self.path(f"work-{name}.tar")
        # The same bytes on every try: an ask made again has to be the ask before.
        subprocess.run(["tar", "--sort=name", "--mtime=@0", "--owner=0", "--group=0", "--numeric-owner", "-cf", path, "-C", root, "."], check=True)
        shutil.rmtree(root)
        return path

    def unpacked(self, archive: str, name: str) -> str:
        """An archive of ours, whole."""
        folder = self.path(f"area-{name}")
        handoff.unpack(archive, folder)
        return folder

    def handed(self) -> dict:
        """What every command in the room is told: the start's words, and the settings."""
        return {**self.inputs, **{name: self.env.get(name, "") for name in SETTINGS}}

    def over(self, why: str) -> None:
        """On to `finish`, with what is known. Large outputs stay out of it when a file has them already."""
        words = self.notes
        if len(json.dumps(words)) > MAX_WORDS:
            words = {job: {k: v for k, v in said.items() if len(str(v)) <= 1000} for job, said in words.items()}
        path = self.path("words.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"notes": words}, handle, sort_keys=True)
        # A broker that takes no words yet: `finish` goes by the notes of the last file, and by this reason.
        if self.chain(["end", "stop", "--why", why, "--words", path]) != 0:
            self.chained("end", "stop", "--why", why)
        raise SystemExit(0)

    # ---- the lab's checks

    def lab(self, sha: str) -> dict:
        """{state, failed} of the lab's checks on this commit, started when they aren't there. While they go, this step waits without a runner."""
        waited = self.took.get("waited_seconds")
        waited = waited if type(waited) is int else 0
        _code, said = self.run("lab_check.py", "look", VERIFIED_HEAD=sha)
        if said.get("state") in ("green", "red") or waited >= LAB_MOST:
            return {"state": said.get("state") or "late", "failed": said.get("failed", "")}
        repository = f"{self.env['GITHUB_REPOSITORY'].split('/', 1)[0]}/{self.words['repo']}@{sha}"
        if self.chained("wait", str(LAB_WAIT), "--for", repository) == run_chain.WAITED_LONG:
            return {"state": "late", "failed": ""}
        raise SystemExit(0)


# ---------------------------------------------------------------- the five steps

def prepare(home: Home) -> None:
    """The clone and the prompt, packed for the writer."""
    flight = home.must("prepare", "work.py", "preflight")
    ledgers = home.ledgers("ledgers", "runs,reviews,plane,linear,tracker,grants,lead,ghost_tickets,choices,unstick,split,trials")
    if flight.get("prior_run"):
        earlier(home, flight)
    said = home.must("prepare", "work.py", "prepare", clone=True, **ledgers)
    if said.get("status") != "ready":
        home.over(f"not started: {said.get('status') or 'unknown'}")
    lab = home.words.get("lab") == "yes"
    if lab != bool(said.get("lab_read")):
        # The start said one thing and the ticket's label says another now. The planner reads the ticket again.
        lab_changed(home)
    step = "agent-lab" if lab else "agent"
    files = ["--file", f"notes={home.noted()}"]
    if said.get("session_sha256"):
        files += ["--file", f"before={home.path('agent-session-in.tar')}"]
    env = {**home.handed(), "BASE_SHA": said.get("base_sha", ""), "REVIEW_ONLY": said.get("review_only", ""), "SESSION_WHY": said.get("session_why", ""),
           **({"LAB_READ_ROLE": said["lab_read"]} if lab else {})}
    work = home.work(step, home.unpacked(home.path("agent-in.tar"), "agent"), step, env)
    words = {"repository": f"{home.env['GITHUB_REPOSITORY'].split('/', 1)[0]}/{home.words['repo']}"}
    if home.words.get("issue") not in (None, "", "0"):
        words["issue"] = int(home.words["issue"])
    if home.words.get("session_anchor"):
        words["session_anchor"] = home.words["session_anchor"]
    if home.words.get("create_acts") not in (None, "", "0"):
        words["acts"] = int(home.words["create_acts"])
    if home.words.get("google_accounts"):
        words["google"] = home.words["google_accounts"].split(",")
    with open(home.path("ask.json"), "w", encoding="utf-8") as handle:
        json.dump(words, handle, sort_keys=True)
    asked = home.chained("ask", step, PURPOSE.get(home.words.get("family", ""), "author"), "--account", home.words["account"], "--words", home.path("ask.json"),
                         "--file", f"work={work}", *files)
    if asked == run_chain.NOT_LAB:
        lab_changed(home)       # the broker read the label itself, a moment later: never the plain writer instead


def lab_changed(home: Home) -> None:
    home.note("prepare", status="lab_changed")
    home.over("the ticket's label for the lab changed while this run was starting")


def earlier(home: Home, flight: dict) -> None:
    """The round before's commits and session, where work.py looks for them. Gone: `prepare` finds none, and says so."""
    chain = home.path("chain", "earlier.json")
    if home.chain(["earlier", flight["prior_run"], chain]) != 0:
        return
    before = dict(home.env, RUN_CHAIN_FILE=chain)
    with open(chain, encoding="utf-8") as handle:
        wrote_it = writer(json.load(handle).get("steps") or {})
    os.makedirs(home.path("prior"), exist_ok=True)
    if home.chain(["get", f"{wrote_it}/out", home.path("prior", "out.tar")], before) == 0:
        found = take(home.path("prior", "out.tar"), AGENT, home.path("taken", "prior"))
        if "answer/agent-out.tar" in found:
            os.replace(found["answer/agent-out.tar"], home.path("prior", "agent-out.tar"))
    if flight.get("prior_session"):
        os.makedirs(home.path("prior-session"), exist_ok=True)
        home.chain(["get", f"{wrote_it}/session", home.path("prior-session", "agent-session-kept.tar")], before)


def wrote(home: Home) -> str:
    """The writer's archive, or '': what `agent` left, noted as GitHub says it of a job."""
    code, found = home.result(home.writer, AGENT)
    archive, run = found.get("answer/agent-out.tar", ""), str((home.steps.get(home.writer) or {}).get("run") or "")
    home.note("agent", result="success" if code == 0 else "failure", out_id=run if archive else "", session_id=run if home.has(home.writer, "session") else "")
    return archive


def verify(home: Home) -> None:
    """Whether the writer's commits may go on, and the reviewer's prompt."""
    home.recall(home.writer)
    archive = wrote(home)
    if home.said("agent", "result") != "success" or not archive:
        home.over("the writer left nothing to check")
    prepared = home.notes["prepare"]
    ledgers = home.ledgers("ledgers", "runs,reviews,plane,linear,tracker,grants,lead,ghost_tickets,choices,unstick,split,trials")
    said = home.must("verify", "work.py", "verify", clone=True, **ledgers, HANDOFF_TAR=archive, PREPARE_STATUS=prepared.get("status"), BASE_SHA=prepared.get("base_sha"),
                     LEAD_SCOPE=prepared.get("lead_scope"), SCOPE_DIGEST=prepared.get("scope_digest"), ROUND_CONTRACT=prepared.get("round_contract"),
                     VOUCHED=prepared.get("vouched"), ITEM_TASK=prepared.get("item_task"), PREPARE_TESTS=prepared.get("tests"), GRANTED=prepared.get("granted"),
                     REFUSAL_LATER="true")      # this step writes nothing: `finish` records it
    if said.get("state") != "review":
        home.over(f"the check of the commits says {said.get('state') or 'nothing'}")
    if said.get("copied") in ("found", "down"):         # nobody reviews it, as at GitHub: `finish` tells the writer, or keeps the commits
        home.over("part of it is the same as private code" if said["copied"] == "found" else "it could not be compared with the private code")
    review = home.path("review-in.tar")
    if said.get("tests") != "yes":
        ask_gate(home, review)
        return
    env = {**home.handed(), "VERIFIED_HEAD": said.get("head_sha", ""), "QA_ROWS": said.get("qa", "")}
    before = home.path("before")
    handoff.unpack(home.get(home.writer, "work"), before)
    area = os.path.join(before, "area")
    shutil.move(os.path.join(before, "control"), os.path.join(area, "control"))
    home.chained("ask", "tests", "tests", "--file", f"work={home.work('tests', area, 'tests', env)}", "--file", f"commits={archive}", "--file", f"review={review}",
                 "--file", f"notes={home.noted()}")


def ask_gate(home: Home, review: str, tests: str = "") -> None:
    area = home.unpacked(review, "gate")
    if tests:
        shutil.copyfile(tests, os.path.join(area, "tests-out.tar"))
    work = home.work("gate", area, "work-gate", {**home.handed(), "SECOND": home.said("verify", "second")})
    home.chained("ask", "gate", "review-gate", "--account", home.words["account"], "--file", f"work={work}", "--file", f"notes={home.noted()}")


def judge(home: Home) -> None:
    """The tests, then the lab's checks: red ends the run, and the writer hears why."""
    home.recall("tests")
    code, found = home.result("tests", TESTS)
    home.note("tests", result="success" if code == 0 else "failure")
    if code != 0:
        home.over("the tests are red")
    if home.said("verify", "lab_checks") == "yes":
        home.note("lab", **home.lab(home.said("verify", "head_sha")))
        if home.said("lab", "state") == "red":
            home.over("the lab's checks are red")
    ask_gate(home, home.get("tests", "review"), found.get("answer/tests-out.tar", ""))


def gate_answer(home: Home) -> dict:
    """The gate's answer where work.py looks for it: an archive of this job's own making, with its hash."""
    code, found = home.result("gate", GATE)
    if code != 0 or "answer/gate.json" not in found:
        return {"GATE_RESULT": "failure" if "gate" in home.steps else "skipped"}
    folder = home.path("gate")
    os.makedirs(folder)
    shutil.move(found["answer/gate.json"], os.path.join(folder, "gate.json"))
    handoff.pack(folder, home.path("gate-out.tar"))
    return {"GATE_RESULT": "success", "GATE_TAR": home.path("gate-out.tar"), "GATE_SHA256": handoff.sha256(home.path("gate-out.tar"))}


def decide(home: Home) -> None:
    """Whether a second reviewer has to look. It records nothing: `finish` does, with the same rule."""
    home.recall("gate")
    answer = gate_answer(home)
    said = home.must("decide", "work.py", "asks-second", **answer, SECOND=home.said("verify", "second"))
    if said.get("second") != "yes":
        home.over("one review was enough")
    before = home.path("before")
    handoff.unpack(home.get("gate", "work"), before)
    # Of what the gate was given, the prompt alone, as at GitHub.
    area = home.path("second-in")
    os.makedirs(area)
    shutil.move(os.path.join(before, "control"), os.path.join(area, "control"))
    shutil.move(os.path.join(before, "area", "prompt.md"), os.path.join(area, "prompt.md"))
    home.chained("ask", "second-review", "second-review", "--account", home.words["account"], "--file", f"work={home.work('second', area, 'second', home.handed())}",
                 "--file", f"notes={home.noted()}")


def finish(home: Home) -> None:
    """Record, publish, and tell the ticket; or begin the next round."""
    home.recall("second-review", "gate", "tests", home.writer)
    last = (home.steps.get("finish") or {}).get("words")
    for job, said in ((last or {}).get("notes") or {}).items():
        home.note(job, **said)
    failed = (home.took.get("failed") or {}).get("step", "")
    if failed in ("prepare", "verify"):
        home.note(failed, result="failure")
    archive = wrote(home) if home.writer in home.steps else ""
    said = home.said
    lab = {"state": said("lab", "state"), "failed": said("lab", "failed")}
    if said("verify", "state") == "review" and said("verify", "lab_checks") == "yes" and lab["state"] not in ("green", "red") and said("tests", "result") != "failure" \
            and said("verify", "copied") not in ("found", "down"):
        lab = home.lab(said("verify", "head_sha"))      # before anything is written: this step may be begun again after it
    if home.has(home.writer, "session"):
        home.get(home.writer, "session", "kept-session", "agent-session-kept.tar")
    every = "runs,reviews,accounts,plane,linear,tracker,grants,lead,ghost_tickets,choices,unstick,split,trials"
    ledgers = home.ledgers("ledgers", every)
    common = {**ledgers, "AGENT_LEDGER_PATIENCE": "40", "SCOPE_DIGEST": said("prepare", "scope_digest"), "LAB_STATE": lab["state"], "LAB_FAILED": lab["failed"],
              "VERIFIED_HEAD": said("verify", "head_sha"), "VERIFIED_BASE": said("verify", "base_tip")}
    if said("verify", "engine_change") == "yes":
        code, _told = home.run("work.py", "engine-change", **common)
        if code:
            raise Stop("which engine files the commits hold could not be recorded. This step is begun again by itself.")
    if said("verify", "state") == "refused" and said("verify", "refused_head"):
        code, _told = home.run("work.py", "refusal", **common, VERIFY_REASON=said("verify", "reason"), REFUSED_HEAD=said("verify", "refused_head"), REFUSED_BASE=said("verify", "refused_base"))
        if code:
            raise Stop("the refusal of the commits could not be recorded. This step is begun again by itself.")
    if said("verify", "result") == "success" and said("verify", "state") == "review":
        _code, found = home.result("tests", TESTS) if "tests" in home.steps else (None, {})
        tests = said("tests", "result") or ("failure" if "tests" in home.steps else "skipped")
        code, judged = home.run("work.py", "review", **common, TESTS_RESULT=tests, TESTS_TAR=found.get("answer/tests-out.tar", ""), **gate_answer(home),
                                SECOND=said("verify", "second"), COPIED=said("verify", "copied"), COPIES=said("verify", "copies"))
        home.note("review", **judged, result="failure" if code else "success")
    second, claude = "skipped", ""
    if "second-review" in home.steps:
        code, found = home.result("second-review", SECOND)
        second = "success" if code == 0 else "failure"
        if code == 0:
            folder = home.path("second")
            os.makedirs(folder)
            for path in found.values():
                shutil.move(path, os.path.join(folder, os.path.basename(path)))
            claude = home.path("review-out.tar")
            handoff.pack(folder, claude)
    # Read once more: what the review just wrote is in them (at GitHub they are read beside it, and its line comes from the ledger's newest comments), and `finish` takes only a file of this name (work.py LEDGERS_JOBS).
    ledgers = home.ledgers("ledgers_publish", every, base=ledgers)
    common.update(ledgers)
    env = {**common, "HANDOFF_TAR": archive, "HANDOFF_SHA256": said("verify", "handoff_sha256"), "CLAUDE_TAR": claude, "CLAUDE_RESULT": second,
           "PREPARE_STATUS": said("prepare", "status"), "PREPARE_MEGABYTES": said("prepare", "megabytes"), "BASE_SHA": said("prepare", "base_sha"),
           "LEAD_SCOPE": said("prepare", "lead_scope"), "VOUCHED": said("prepare", "vouched"), "ITEM_TASK": said("prepare", "item_task"), "GRANTED": said("prepare", "granted"),
           "CALL": said("prepare", "call"), "SUBJECT": said("prepare", "subject"), "STARTED": said("prepare", "started"), "STARTED_ISO": said("prepare", "started_iso"),
           "AGENT_RESULT": said("agent", "result") or "skipped", "AGENT_OUT_ID": said("agent", "out_id"), "AGENT_SESSION_ID": said("agent", "session_id"),
           "ROUND_TEST_EDITS": said("verify", "round_test_edits"), "VERIFY_RESULT": said("verify", "result") or "skipped", "VERIFY_STATE": said("verify", "state"),
           "VERIFY_CLAIM": said("verify", "claim"), "VERIFY_REASON": said("verify", "reason"), "VERIFY_CAUSE": said("verify", "cause"), "VERIFY_RESET": said("verify", "reset"),
           "COPIED": said("verify", "copied"),
           "SIZE_FILES": said("verify", "size_files"), "VERIFICATION": said("verify", "verification"), "REVIEW_RESULT": said("review", "result") or "skipped",
           "REVIEW_STATE": said("review", "state"), "REVIEW_CAUSE": said("review", "cause"), "REVIEW_RESET": said("review", "reset"), "REVIEW_TOOL": said("review", "tool"),
           "REVIEW_UNSAID": said("review", "unsaid"),
           "REVIEW_STRIKES": said("review", "strikes"), "SECOND_STRIKES": said("review", "second_strikes"), "REVIEW_WAITED": said("review", "waited"), "PLAN_WINDOWS": said("review", "plan_windows"),
           "CHANGED_PATHS_SHA256": said("verify", "paths_sha256"), "CHANGED_PATHS_COUNT": said("verify", "paths_count"), "ADDRESSED": said("verify", "addressed"),
           "LAB_PR_FILE": home.path("lab-pr", "lab-pr.json"), "NEXT_START_FILE": home.path("next.json"),
           # The branch a writer pushed its unfinished work to is named by the run it was, the room's.
           "AGENT_RUN_ID": str((home.steps.get(home.writer) or {}).get("run") or "")}
    code, done = home.run("work.py", "finish", clone=True, **env)
    # From here on this step is never begun again by its own doing: the ticket was told, and would be told twice.
    if done.get("lab_pr_sha256"):
        home.run("lab_pr.py", env["LAB_PR_FILE"], LAB_PR_SHA256=done["lab_pr_sha256"])
    keep = done.get("keep") == "true"
    if keep:
        home.run("work.py", "kept", **ledgers, KEPT_ID=env["AGENT_OUT_ID"], KEPT_SESSION_ID=env["AGENT_SESSION_ID"] if done.get("keep_session") == "true" else "")
    onward = ["--next", env["NEXT_START_FILE"]] if os.path.isfile(env["NEXT_START_FILE"]) else []
    # What the ticket was just told is kept for its next attempt: the broker keeps the writer's result past a day only when
    # asked. One that takes no such ask gets the end alone, or the chain would never be over.
    if not keep or home.chain(["end", "over", *onward, "--keep"]) != 0:
        home.chained("end", "over", *onward)
    if code:
        raise Stop("the run could not be recorded whole (the log above says what); its chain is over.")
    lost = ledgerwrite.lost()
    if lost:                                # said last, as at GitHub (scripts/ledger_lost.py): nothing this step still had to do is lost with the line
        raise Stop(f"lines of the {' and '.join(ledgerstore.LEDGERS[name] for name in lost)} ledger were not all written (the log above says which, and why). "
                   "Everything else this run did stands, and its chain is over.")


STEPS = {"prepare": prepare, "verify": verify, "judge": judge, "decide": decide, "finish": finish}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in STEPS:
        print("usage: work_home.py " + "|".join(STEPS))
        return 2
    try:
        STEPS[argv[0]](Home(argv[0]))
        return 0
    except (Stop, brokerclient.NoToken, projects.ProjectsError) as stop:
        print(f"::error::{stop}", flush=True)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"::error::{type(error).__name__}: {str(error)[:200]}", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
