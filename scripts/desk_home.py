#!/usr/bin/env python3
"""The always-on desk's two runs on the lab's forge (docs/desk-always-on.md,
"On the lab's forge"): one job each, where GitHub has two and an artifact
between them.

  prepare  .forgejo/workflows/desk-prepare.yml: asks the account broker what the
           offer DESK_OFFER is (the date, and the owner's signed start or the
           calendar's join: every job of the repository can read a run's inputs,
           so the run is told the offer's id alone), makes or finds the call's
           page (desk_prepare.py) and hands it over with the call's records
           (desk_service.py prepared).
  finish   .forgejo/workflows/desk-finish.yml: fetches what the desk handed back
           under DESK_FINISHED, and does what desk-finish.yml does with it
           on GitHub: where the seat stands (desk_seat.py), then the page, the
           items and the tickets (desk_finish.py). Then it tells the broker,
           which lets go of it; a run that failed is started again. The next
           tick starts the wrap-up; a run here may start none.

The scripts are GitHub's own. What this adds is what a job there gets from its
workflow file: the run's passes, and the names the scripts read. No model runs
in either. What the desk handed on is hostile data all the same, so the scripts
that read it get no way to an identity token: this process asks for everything
first, and hands none of the job's own credentials on.

Reads: AGENTS_ENABLED, AGENT_BROKER_URL, RUNNER_TEMP, DESK_VIEW_URL, DESK_OFFER
or DESK_FINISHED. Standard library only.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

from agentlib import brokerclient, config, deskplace, runtime  # noqa: E402
import desk_service  # noqa: E402 - beside this file

PASS_ROUTE = "/v1/sessions/ledger/pass"
OFFERED_ROUTE = "/v1/desk/offered"
# What an offer's run is told, and the names desk_prepare.py reads them by (.github/workflows/desk-prepare.yml).
TOLD = {"date": "CALL_DATE", "request": "DESK_REQUEST", "request_sig": "DESK_REQUEST_SIG", "join": "DESK_JOIN", "meet": "DESK_MEET_URL"}
# Never handed to a command: the way to an identity token, and the job's own token of the forge.
CREDENTIALS = re.compile(r"ACTIONS_.*|FORGEJO_TOKEN|GITEA_TOKEN|GITHUB_TOKEN|GH_TOKEN")
PATIENCE_SECONDS = 120


def tell(broker: str, route: str, body: dict, post=None) -> tuple:
    return (post or brokerclient.post)(broker, route, lambda: brokerclient.identity_token(broker), body, wait_for=PATIENCE_SECONDS)


def ask(broker: str, route: str, body: dict, post=None) -> dict:
    """The broker's answer to this job's own identity; the job fails without one."""
    try:
        status, answer = tell(broker, route, body, post)
    except brokerclient.NoToken as error:
        runtime.fail(f"the account broker did not answer: {error}")
    if status != 200:
        runtime.fail(f"the account broker refused {route} ({status}: {str(answer.get('reason') or answer.get('error') or '')[:160]}).")
    return answer


def run_pass(broker: str, name: str, kinds: list, scope: dict | None, post=None) -> str:
    """The file with this run's pass of these kinds, which its commands write with."""
    value = ask(broker, PASS_ROUTE, {"schema": 1, "kinds": kinds, "scope": scope}, post).get("pass")
    if not isinstance(value, str) or not brokerclient.PASS_RE.fullmatch(value):
        runtime.fail(f"the account broker gave this run no pass ({', '.join(kinds)}).")
    brokerclient.mask(value)
    path = os.path.join(os.environ["RUNNER_TEMP"], f"desk-pass-{name}")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="ascii") as handle:
        handle.write(value)
    return path


def tickets_pass(cfg, broker: str, post=None) -> str:
    return run_pass(broker, "tickets", ["forge_tickets", "forge_issue"], {"repos": [cfg.control_repo], "issue": None, "pull": None, "subject": None}, post)


def command(script: str, *argv: str, call=subprocess.run, **more) -> tuple:
    """(its exit code, its outputs) of one of the engine's scripts, with none of this job's credentials."""
    said = os.path.join(os.environ["RUNNER_TEMP"], f"said-{script}-{'-'.join(argv)}")
    env = {name: value for name, value in os.environ.items() if not CREDENTIALS.fullmatch(name)}
    env.update(more, AGENT_RUN_PLACE="forge", GITHUB_OUTPUT=said)
    open(said, "w", encoding="utf-8").close()
    code = call([sys.executable, os.path.join(SCRIPTS, script), *argv], env=env, stdin=subprocess.DEVNULL).returncode
    with open(said, encoding="utf-8") as handle:
        rows = handle.read().split("\n")
    return code, dict(row.split("=", 1) for row in rows if "=" in row)


def start() -> tuple:
    """(the configuration, the broker's address) of a run that may go on."""
    os.environ["AGENT_RUN_PLACE"] = "forge"
    cfg = config.load()
    runtime.require_enabled()
    runtime.require_control_repo(cfg)
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        runtime.fail("no account broker (AGENT_BROKER_URL)")
    return cfg, broker


def prepare(post=None, call=subprocess.run, hand=desk_service.prepared) -> int:
    cfg, broker = start()
    offer = runtime.env("DESK_OFFER")
    if not desk_service.OFFER_RE.fullmatch(offer):
        runtime.fail("DESK_OFFER is not the broker's offer: this runs only when the lab starts it.")
    told = ask(broker, OFFERED_ROUTE, {"schema": 1, "offer": offer}, post).get("inputs")
    if not isinstance(told, dict) or not set(told) <= set(TOLD) or not all(isinstance(value, str) for value in told.values()):
        runtime.fail("the account broker's answer is not an offer of the desk's")
    os.environ["DESK_IN"] = os.path.join(os.environ["RUNNER_TEMP"], "desk-in")
    # Who started this run is the workflow file's to check, and it was the broker's own account; what it carries of the
    # owner's or the calendar's is checked by desk_prepare.py exactly as in a run the broker's App started on GitHub.
    code, said = command("desk_prepare.py", call=call, DESK_MODE="call", GITHUB_ACTOR=cfg.events_app, GITHUB_TRIGGERING_ACTOR=cfg.events_app,
                         **{deskplace.PASS_FILE: tickets_pass(cfg, broker, post)}, **{name: told.get(key, "") for key, name in TOLD.items()})
    if code:
        return code
    if said.get("request_id") != offer:
        runtime.fail("the call that was prepared is not the one this run was started for")
    return hand()


def finish(post=None, call=subprocess.run) -> int:
    cfg, broker = start()
    # The passes first: a run that can't write down what the desk left has no use for it.
    passes = {deskplace.PASS_FILE: tickets_pass(cfg, broker, post)}
    if cfg.ledger_sources:
        passes["LEDGER_PASS_FILE"] = run_pass(broker, "ledger", ["ledger"], None, post)
    found = desk_service.fetch(broker, post)
    result = os.path.join(os.environ["RUNNER_TEMP"], "desk-out.tar")
    with os.fdopen(os.open(result, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as handle:
        handle.write(desk_service.pack(found["files"]))
    passes["DESK_RESULT_TAR"] = result
    # Decides nothing: a line written nowhere fails the run at its end.
    command("desk_seat.py", call=call, AGENT_LEDGER_PATIENCE="40", **passes)
    code, _said = command("desk_finish.py", call=call, CALL_ISSUE=str(found["issue"]), CALL_DATE=found["date"], DESK_STORED=found["stored"], **passes)
    _code, said = command("ledger_lost.py", "out", call=call)
    if said.get("lost"):
        command("ledger_lost.py", "fail", call=call, LOST=said["lost"])
    if not code:
        done(broker, post)
    return code or (1 if said.get("lost") else 0)


def done(broker: str, post=None) -> None:
    """The call is written down: the broker lets go of what the desk left. Not heard, it asks the forge how this run ended."""
    try:
        status, _answer = tell(broker, desk_service.FINISHED_ROUTE, {"schema": 1, "id": runtime.env("DESK_FINISHED"), "done": True}, post)
    except brokerclient.NoToken as error:
        status = str(error)
    if status != 200:
        print(f"::warning::the account broker did not hear that this call is written down ({status})")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv in (["prepare"], ["finish"]):
        return {"prepare": prepare, "finish": finish}[argv[0]]()
    print("usage: desk_home.py prepare|finish", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
