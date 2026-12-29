#!/usr/bin/env python3
"""Writes room/room.json: the workflows of the room, the repository on the lab's
forge where models run (docs/security.md, "A model's run on the forge").

    room_files.py              writes it
    room_files.py --check      exits 1 when the file is another one

They are JSON, which is YAML as it stands, because the lab's Job that brings
them there reads them without a YAML parser. It takes none that breaks its
rules (lab-infra helm/forgejo/files/room.py, `workflow_faults`): a gate for the
engine alone, and behind it one job whose first step is the claim, word for
word. FIRST, GROUP and the labels are that file's; tests/test_room_files.py
holds them to it where lab-infra is at hand, and the lab's Job always does.

Standard library only.
"""

from __future__ import annotations

import json
import os
import sys

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "room", "room.json")
ENGINE = "forge-engine"
GATE_LABEL, MODEL_LABEL, LAB_LABEL, SCAN_LABEL = "ghost-gate", "ghost-run", "ghost-lab", "ghost-scan"
# The machines a run gets when its start named that kind (broker/runchain.py ARM64). Every other run's are amd64.
ARM64, ARM64_LABEL = "arm64", "ghost-run-arm64"
BROKER = "http://agent-broker.agent-broker.svc.cluster.local:8080"
INPUTS = {"start": "The start line's id", "step": "Which step of it this is", "try": "Its how-manieth try"}
FIRST = """set -euo pipefail
mkdir "$RUNNER_TEMP/room"
curl -fsS --retry 5 --retry-all-errors -H "Authorization: token $FORGE_TOKEN" -o "$RUNNER_TEMP/room.tar.gz" "$GITHUB_SERVER_URL/api/v1/repos/$GITHUB_REPOSITORY/archive/$GITHUB_SHA.tar.gz"
tar -xzf "$RUNNER_TEMP/room.tar.gz" -C "$RUNNER_TEMP/room" --strip-components=1
python3 -I "$RUNNER_TEMP/room/{script}"
"""
FIRST_ENV = {"FORGE_TOKEN": "${{ github.token }}", "AGENT_RUN_PLACE": "forge", "AGENT_BROKER_URL": BROKER,
             **{"RUN_" + name.upper(): "${{ inputs." + name + " }}" for name in INPUTS}}
# A group for each step of each start, where a new try ends the old one; everybody but the engine shares one.
GROUP = {"group": "${{ github.actor == '" + ENGINE + "' && format('chain-{0}-{1}', inputs.start, inputs.step) || 'others' }}", "cancel-in-progress": True}
UNPACK = """set -euo pipefail
mkdir -m 700 "$RUNNER_TEMP/work"
tar --no-same-owner -xf "$RUNNER_TEMP/in/work" -C "$RUNNER_TEMP/work"
"""
WHICH = {name: value for name, value in FIRST_ENV.items() if name.startswith(("RUN_", "AGENT_BROKER"))}


def workflow(name: str, job: str, step: str, minutes: int, ask: str, does: str, session: bool = False, runner: str = MODEL_LABEL) -> dict:
    """`step`: the chain's name for it, under which its result is kept. `ask`: what runs after the claim, in this engine's code as the home run packed it."""
    leave = 'set -euo pipefail\nexport RUN_CHAIN_FILE="$RUNNER_TEMP/claim.json"\n'
    if session:
        # First, for with `out` the step is over. A session that can't be kept costs the next round its memory, nothing else:
        # so it has a short time, and the result has the rest of the job's.
        leave += f"""[ ! -f "$RUNNER_TEMP/session.tar" ] || timeout 180 python3 "$RUNNER_TEMP/work/control/scripts/run_chain.py" put {step}/session "$RUNNER_TEMP/session.tar" || echo "::warning::The writer's session was not kept."
"""
    leave += f'python3 "$RUNNER_TEMP/work/control/scripts/run_chain.py" put {step}/out "$RUNNER_TEMP/out.tar"\n'
    return {
        "name": name,
        "run-name": f"{name.lower()} ${{{{ inputs.start }}}} ${{{{ inputs.step }}}} ${{{{ inputs.try }}}}",
        "on": {"workflow_dispatch": {"inputs": {key: {"description": what, "required": True, "type": "string"} for key, what in INPUTS.items()}}},
        "concurrency": GROUP,
        "jobs": {
            "gate": {"name": "Ask", "if": f"github.actor == '{ENGINE}'", "runs-on": GATE_LABEL, "enable-openid-connect": True, "timeout-minutes": 10,
                     "steps": [{"name": "Register this run with the account broker", "env": FIRST_ENV, "run": FIRST.format(script="gate.py")}]},
            "run": {"name": job, "needs": "gate", "runs-on": runner, "timeout-minutes": minutes,
                    "steps": [{"name": "Claim this run, once", "env": FIRST_ENV, "run": FIRST.format(script="claim.py")},
                              {"name": does, "run": UNPACK + ask},
                              {"name": "Leave the result for the home run", "env": WHICH, "run": leave}]}}}


def script(line: str) -> str:
    return f'python3 "$RUNNER_TEMP/work/control/scripts/{line}\n'


def on_arm64(doc: dict) -> dict:
    """The same workflow for arm64 machines: another label, another name for the run and its job, and the word by which the claim knows its machine."""
    run = doc["jobs"]["run"]
    claim, *rest = run["steps"]
    return {**doc, "name": f"{doc['name']} on {ARM64}", "run-name": f"{ARM64} {doc['run-name']}",
            "jobs": {**doc["jobs"], "run": {**run, "name": f"{run['name']} ({ARM64})", "runs-on": ARM64_LABEL,
                                            "steps": [{**claim, "env": {**claim["env"], "RUN_MACHINE": ARM64}}, *rest]}}}


def files() -> dict:
    """The jobs' names are the broker's (broker/runchain.py CHAINS) and the lab's (`room.workflows`). The model's job ends before the runner does, at 110; the scan's runner, a pool of its own, at 185."""
    made = {
        "work.yml": workflow("Work", "Agent", "agent", 105, script('room_work.py" work'), "Run the writer", session=True),
        # The same, in a pod that may read the lab. Only the broker's word gives a run this step (runchain.py `_lab`), and the file starts nothing without it.
        "work-lab.yml": workflow("Work in the lab", "Agent (lab)", "agent-lab", 105, script('room_work.py" work-lab'), "Run the writer", session=True, runner=LAB_LABEL),
        "tests.yml": workflow("Tests", "Tests", "tests", 90, script('room_work.py" tests'), "Run the repository's tests"),
        "gate.yml": workflow("Gate", "Gate", "gate", 55, script('room_step.py" gate'), "Ask the reviewer"),
        "second-review.yml": workflow("Second review", "Second review", "second-review", 25,
                                      'bash "$RUNNER_TEMP/work/control/scripts/ensure-runner.sh" --bubblewrap\n' + script('room_step.py" second-review'), "Ask the second reviewer"),
        "schedule.yml": workflow("Schedule", "Model", "model", 105, script('room_work.py" schedule'), "Run the scheduled job"),
        "scan.yml": workflow("Scan", "Scan", "scan", 180, script('room_work.py" scan'), "Run the scanners", runner=SCAN_LABEL),
    }
    # A scheduled job and a run that reads the lab have their places on amd64 alone.
    return {**made, **{name.replace(".yml", f"-{ARM64}.yml"): on_arm64(made[name]) for name in ("work.yml", "tests.yml", "gate.yml", "second-review.yml")}}


def text() -> str:
    return json.dumps({"workflows": files()}, indent=1, ensure_ascii=False) + "\n"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--check"]:
        with open(PATH, encoding="utf-8") as handle:
            same = handle.read() == text()
        print("room/room.json is as scripts/room_files.py makes it." if same else "::error::room/room.json is not what scripts/room_files.py makes: run it and commit the file.")
        return 0 if same else 1
    if argv:
        print("usage: room_files.py [--check]")
        return 2
    with open(PATH, "w", encoding="utf-8") as handle:
        handle.write(text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
