#!/usr/bin/env python3
"""The private agent job's entry point for the Linux installer and its smoke
check on the lab's disposable VM (ticket 4609, control#5436; the playbook is the
lab-infra repository's, lab-infra#1681). docs/installer-smoke.md says how a job
uses it.

    python3 scripts/installer_smoke.py run --playbook PLAYBOOK --inventory INVENTORY \
        --installer NAME --smoke NAME [--limit HOST] [--result FILE]
    python3 scripts/installer_smoke.py read --rc N LOG

`run` starts `ansible-playbook` with the installer and the smoke check as
extra vars (one JSON document, so a name can never add a variable of its
own), streams Ansible's output into the run log as it comes, and reads it:
which task belongs to which step (a task whose name says "install" is the
installer's, one that says "smoke" the smoke check's), and how each ended.
It then says in one line which step failed (a GitHub error annotation, so
the run's page shows it), writes the job summary, the step outputs
`outcome`, `failed_step`, `exit_code` and, with --result, the same as JSON.

It exits with Ansible's own status, so the job fails exactly when Ansible
did. One addition: Ansible saying 0 when the installer or the smoke check
never ran (no host matched them, every task of one was skipped) is not a
pass, and exits 1; nor is an installer or smoke task that failed and a
rescue block caught.

`read` reads a saved ansible-playbook log and the status it ended with, and
says the same; it changes nothing. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
VAR = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

# The default callback's lines (ansible-core 2.21.7, recorded in
# tests/fixtures/installer_smoke/; lib/ansible/plugins/callback/default.py).
TASK = re.compile(r"^TASK \[(?P<name>.*)\] \**\s*$")
PLAY = re.compile(r"^PLAY \[.*\] \**\s*$")
RECAP = re.compile(r"^PLAY RECAP \**\s*$")
FATAL = re.compile(r"^(?:fatal|failed): \[(?P<host>[^\]]+)\](?: \(item=.*\))?: (?P<kind>FAILED|UNREACHABLE)! ")
DONE = re.compile(r"^(?:ok|changed): \[[^\]]+\]")
SKIP = re.compile(r"^skipping: \[[^\]]+\]")
IGNORING = "...ignoring"

STEPS = ("installer", "smoke")
WORDS = {"installer": "Installer step", "smoke": "Smoke check"}


def step_of(task: str, patterns: dict) -> str:
    """The step a task belongs to by its name, or '' for any other task."""
    for step in STEPS:
        if re.search(patterns[step], task, re.IGNORECASE):
            return step
    return ""


class Reader:
    """Reads ansible-playbook's default output a line at a time."""

    def __init__(self, patterns: dict | None = None):
        self.patterns = patterns or {"installer": "install", "smoke": "smoke"}
        self.tasks: list[dict] = []
        self.current: dict | None = None

    def feed(self, line: str) -> None:
        line = line.rstrip("\r\n")
        found = TASK.match(line)
        if found:
            name = found.group("name")
            self.current = {"name": name, "step": step_of(name, self.patterns), "ran": False, "skipped": False,
                            "failed": False, "unreachable": False, "ignored": False}
            self.tasks.append(self.current)
            return
        if PLAY.match(line) or RECAP.match(line):
            self.current = None
            return
        if self.current is None:
            return
        found = FATAL.match(line)
        if found:
            self.current["unreachable" if found.group("kind") == "UNREACHABLE" else "failed"] = True
        elif line.strip() == IGNORING and self.current["failed"]:
            # The play went on: the task failed, but ignore_errors let it be.
            self.current["failed"], self.current["ignored"], self.current["ran"] = False, True, True
        elif DONE.match(line):
            self.current["ran"] = True
        elif SKIP.match(line):
            self.current["skipped"] = True

    def step_state(self, step: str) -> str:
        """passed, failed, unreachable, ignored (it failed and the playbook
        let it: ignore_errors) or not run."""
        mine = [task for task in self.tasks if task["step"] == step]
        if any(task["unreachable"] for task in mine):
            return "unreachable"
        if any(task["failed"] for task in mine):
            return "failed"
        if any(task["ignored"] for task in mine):
            return "ignored"
        if any(task["ran"] for task in mine):
            return "passed"
        return "not run"

    def result(self, rc: int) -> dict:
        """What happened, and the status the job ends with."""
        steps = {step: self.step_state(step) for step in STEPS}
        bad = next((task for task in self.tasks if task["failed"] or task["unreachable"]), None)
        failed_step, exit_code = "", rc
        if bad is not None:
            failed_step = bad["step"] or "other"
            what = WORDS.get(bad["step"], "Step")
            how = "could not reach the VM" if bad["unreachable"] else "failed"
            line = f"{what} {how}: task \"{bad['name']}\" (ansible-playbook exit {rc})"
        elif rc != 0:
            failed_step = "ansible"
            line = f"Ansible failed before any step ran (ansible-playbook exit {rc})"
        else:
            missing = [step for step in STEPS if steps[step] not in ("passed", "ignored")]
            ignored = [WORDS[step].lower() for step in STEPS if steps[step] == "ignored"]
            if missing:
                failed_step, exit_code = missing[0], 1
                line = f"{WORDS[missing[0]]} did not run, though ansible-playbook exited 0"
            elif ignored:
                line = f"Ansible passed: the playbook ignored a failure of the {' and the '.join(ignored)}"
            else:
                line = "Installer step and smoke check passed"
        if bad is not None and rc == 0 and bad["step"]:
            # The installer or the smoke check failed and a rescue block let the
            # play end green: still a failed step, never a pass.
            exit_code = 1
        return {"outcome": "passed" if exit_code == 0 else "failed", "failed_step": failed_step, "exit_code": exit_code,
                "ansible_exit": rc, "line": line, "steps": steps,
                "tasks": [{"name": task["name"], "step": task["step"], "state": task_state(task)} for task in self.tasks]}


def task_state(task: dict) -> str:
    for key in ("unreachable", "failed", "ignored"):
        if task[key]:
            return key
    return "ran" if task["ran"] else ("skipped" if task["skipped"] else "no result")


def summary(result: dict, installer: str = "", smoke: str = "") -> str:
    """The job summary, in Markdown."""
    rows = ["## Installer smoke", "", result["line"], ""]
    if installer or smoke:
        rows += [f"Installer: `{installer}`, smoke check: `{smoke}`", ""]
    rows += ["| Step | Result |", "| --- | --- |"]
    rows += [f"| {WORDS[step]} | {result['steps'][step]} |" for step in STEPS]
    rows += ["", f"ansible-playbook exited {result['ansible_exit']}; the job exits {result['exit_code']}.", ""]
    return "\n".join(rows)


def report(result: dict, installer: str = "", smoke: str = "", result_file: str = "") -> None:
    """Say it in the log, the job summary, the step outputs and the result file."""
    if result["exit_code"]:
        title = "Installer smoke failed"
        print(f"::error title={title}::{result['line']}")
    else:
        print(f"::notice title=Installer smoke passed::{result['line']}")
    for step in STEPS:
        print(f"{WORDS[step]}: {result['steps'][step]}")
    print(result["line"])
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(summary(result, installer, smoke))
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            for key in ("outcome", "failed_step", "exit_code"):
                handle.write(f"{key}={result[key]}\n")
    if result_file:
        with open(result_file, "w", encoding="utf-8") as handle:
            json.dump({**result, "installer": installer, "smoke": smoke}, handle, indent=2)
            handle.write("\n")


def command(args) -> list[str]:
    extra = {args.installer_var: args.installer, args.smoke_var: args.smoke}
    cmd = [args.ansible, args.playbook, "-i", args.inventory, "-e", json.dumps(extra)]
    if args.limit:
        cmd += ["--limit", args.limit]
    return cmd


def refused(args) -> str:
    """Why the arguments cannot start a run, or ''."""
    for label, value in (("installer", args.installer), ("smoke check", args.smoke)):
        if not NAME.match(value or ""):
            return f"The {label} name {value!r} is not a plain name (letters, digits, . _ + -; at most 64)."
    for label, value in (("--installer-var", args.installer_var), ("--smoke-var", args.smoke_var)):
        if not VAR.match(value):
            return f"{label} {value!r} is not an Ansible variable name."
    if args.installer_var == args.smoke_var:
        return "--installer-var and --smoke-var must differ."
    if args.limit and not NAME.match(args.limit):
        return f"--limit {args.limit!r} is not a plain host name."
    if not os.path.isfile(args.playbook):
        return f"There is no playbook at {args.playbook}."
    return ""


def run(args) -> int:
    why = refused(args)
    if why:
        print(f"::error title=Installer smoke not started::{why}")
        return 2
    patterns = {"installer": args.installer_task, "smoke": args.smoke_task}
    reader = Reader(patterns)
    env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_FORCE_COLOR": "0", "ANSIBLE_STDOUT_CALLBACK": "default",
           "PYTHONUNBUFFERED": "1"}
    print(f"Installer smoke: installer {args.installer}, smoke check {args.smoke}, playbook {args.playbook}", flush=True)
    try:
        process = subprocess.Popen(command(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   errors="replace", env=env)
    except OSError as error:
        print(f"::error title=Installer smoke not started::{args.ansible} could not start ({type(error).__name__}: {error.strerror}).")
        return 127
    assert process.stdout is not None
    for line in process.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        reader.feed(line)
    rc = process.wait()
    result = reader.result(rc)
    report(result, args.installer, args.smoke, args.result)
    return result["exit_code"]


def read(args) -> int:
    reader = Reader({"installer": args.installer_task, "smoke": args.smoke_task})
    with open(args.log, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            reader.feed(line)
    result = reader.result(args.rc)
    report(result, result_file=args.result)
    return result["exit_code"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run and report the installer and smoke check on the disposable VM.")
    sub = parser.add_subparsers(dest="what", required=True)
    for name in ("run", "read"):
        one = sub.add_parser(name)
        one.add_argument("--installer-task", default="install", help="a regular expression: the installer's task names")
        one.add_argument("--smoke-task", default="smoke", help="a regular expression: the smoke check's task names")
        one.add_argument("--result", default="", help="write the result here as JSON")
        if name == "run":
            one.add_argument("--playbook", required=True)
            one.add_argument("--inventory", required=True)
            one.add_argument("--installer", required=True)
            one.add_argument("--smoke", required=True)
            one.add_argument("--limit", default="")
            one.add_argument("--installer-var", default="installer")
            one.add_argument("--smoke-var", default="smoke_check")
            one.add_argument("--ansible", default="ansible-playbook")
        else:
            one.add_argument("--rc", type=int, required=True, help="the status ansible-playbook exited with")
            one.add_argument("log")
    args = parser.parse_args(argv)
    return run(args) if args.what == "run" else read(args)


if __name__ == "__main__":
    sys.exit(main())
