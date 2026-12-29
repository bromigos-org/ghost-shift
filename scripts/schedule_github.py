"""The scheduled jobs' own GitHub allowance (docs/schedules.md, "The scheduled
jobs' own budget"): their tokens from the company's scheduled jobs' App,
which the account broker holds, instead of the fleet's App, whose one hourly
allowance the tick and every work run spend too.

Two commands, in two kinds of job of schedule.yml:

  ticket   the `ledgers` job (it may ask GitHub for an identity token; it
           holds no GitHub token and nothing of a target repository): asks
           the broker for this run's ticket (POST /v1/schedule/ticket) and
           seals it for the run's later jobs (agentlib/sealed.py). No App
           (404 `no_app`), no broker, or any failure: nothing is sealed and
           the run mints from the fleet's App, as before. Never fails the job.
           With a ticket, the step output `own_app=1`: the company has the
           App, so a later job without its token is on the fleet's App by
           accident (schedule.py `fleet_room`).

  token    the `prepare` and `file` jobs, right before each step that mints
           from the fleet's App: exchanges the sealed ticket for a token of
           the scheduled jobs' App (POST /v1/schedule/token) with the
           permissions (`--scopes`) and repositories that step would ask for, masks it,
           and writes it to the step output `token`. No ticket, or any
           failure: no output, and the fleet's App's step runs instead. Never
           fails the job and never waits long: one try.

    python3 scripts/schedule_github.py ticket
    python3 scripts/schedule_github.py token --scopes issues=write,metadata=read [--repositories "a,b"]

Never a ticket or a token in the log or a step's env. Standard library only:
the ledgers job installs nothing.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, sealed  # noqa: E402
from agentlib import github as github_mod  # noqa: E402

SEALED_NAME = "github_ticket"
PRODUCER = "ledgers"
# What a step may ask for: the scheduled jobs' App's permissions (broker/schedtoken.py).
PERMISSIONS = {"actions": "write", "checks": "read", "contents": "read", "issues": "write", "metadata": "read",
               "pull_requests": "write", "statuses": "read"}
_LEVELS = {"read": 1, "write": 2}
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{20,4096}")


def _output(text: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT", "")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(text)


def _broker() -> str:
    broker = os.environ.get("AGENT_BROKER_URL", "").strip().rstrip("/")
    return broker if brokerclient.BROKER_URL_RE.fullmatch(broker) else ""


def ticket() -> int:
    broker = _broker()
    if not broker:
        print("No account broker (AGENT_BROKER_URL): this run's jobs mint from the fleet's App.")
        return 0
    try:
        status, answer = brokerclient.post(broker, "/v1/schedule/ticket", lambda: brokerclient.identity_token(broker), None, wait_for=60)
    except brokerclient.NoToken as error:
        print(f"::notice::No ticket for the scheduled jobs' own App ({error}): this run's jobs mint from the fleet's App.")
        return 0
    if status == 404 and answer.get("error") == "no_app":
        print("This company has no scheduled jobs' App yet (docs/schedules.md, \"The scheduled jobs' own budget\"): this run's jobs "
              "mint from the fleet's App.")
        return 0
    value = answer.get("ticket") if status == 200 else None
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        print(f"::notice::The account broker answered {status} without a ticket for the scheduled jobs' own App: this run's jobs mint "
              "from the fleet's App.")
        return 0
    brokerclient.mask(value)
    try:
        sealed.put(SEALED_NAME, value)
    except (sealed.SealError, OSError) as error:
        print(f"::notice::The ticket could not be sealed ({error}): this run's jobs mint from the fleet's App.")
        return 0
    sealed.announce()
    # The company has the scheduled jobs' App: a later job that gets no token of it (a ticket the broker lost, a refusal) is on
    # the fleet's App by accident, not by design, and takes a snapshot there only while half its hour is left (schedule.py `fleet_room`).
    _output("own_app=1\n")
    print(f"The account broker made this run's ticket for the scheduled jobs' own App: good for {answer.get('uses', 'a few')} tokens. "
          "The prepare and file jobs mint from it, on that App's own GitHub allowance.")
    return 0


def parse_permissions(text: str) -> dict:
    out = {}
    for part in (p.strip() for p in text.split(",")):
        if not part:
            continue
        name, _, level = part.partition("=")
        name = name.strip().replace("-", "_")
        if name not in PERMISSIONS or level not in _LEVELS or _LEVELS[level] > _LEVELS[PERMISSIONS[name]]:
            raise ValueError(f"not a permission the scheduled jobs' App gives: {part}")
        out[name] = level
    if not out:
        raise ValueError("no permission named")
    return out


def parse_repositories(text: str) -> list:
    """create-github-app-token's `repositories`: names, by commas or new lines."""
    names = [n.strip() for n in re.split(r"[,\n]", text or "") if n.strip()]
    for name in names:
        if not _REPO_RE.fullmatch(name):
            raise ValueError(f"not a repository's name: {name!r}")
    return sorted(set(names))


# The broker's word for a GitHub that doesn't answer (broker/egress.py `_away`). Not among them: a rate limit, which passes, and
# anything GitHub or the App's own files said no to.
_AWAY_RE = re.compile(r"github_(?:slow|unreachable|error|busy|5[0-9]{2})")


def token(permissions: dict, repositories: list) -> int:
    broker = _broker()
    if not broker:
        return 0
    try:
        held = sealed.read(PRODUCER).get(SEALED_NAME, "")
    except (sealed.SealError, OSError) as error:
        print(f"::notice::This run's ticket for the scheduled jobs' own App can't be read ({error}): minting from the fleet's App.")
        return 0
    if not held:
        return 0
    body = {"permissions": permissions}
    if repositories:
        body["repositories"] = repositories
    try:
        status, answer = brokerclient.post(broker, "/v1/schedule/token", held, body, wait_for=0)
    except brokerclient.NoToken as error:
        print(f"::notice::The scheduled jobs' own App gave no token ({error}): minting from the fleet's App.")
        if _AWAY_RE.fullmatch(error.reason):
            _output("github=away\n")
        return 0
    value = answer.get("token") if status == 200 else None
    if not isinstance(value, str) or not TOKEN_RE.fullmatch(value):
        why = answer.get("reason") or answer.get("error") or status
        why = why if isinstance(why, int) or re.fullmatch(r"[a-z0-9_]{1,60}", str(why)) else status
        print(f"::notice::The scheduled jobs' own App gave no token (the account broker answered {status}: {why}): minting from the "
              "fleet's App.")
        return 0
    brokerclient.mask(value)
    # Its calls are counted against this App's allowance, apart from the fleet's (agentlib/ghspend.py).
    github_mod.tag_budget(value, "schedule")
    _output(f"token={value}\n")
    print("Minted from the scheduled jobs' own App: this step's GitHub calls spend that App's allowance, not the fleet's.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ticket")
    mint = sub.add_parser("token")
    mint.add_argument("--scopes", required=True)
    mint.add_argument("--repositories", default="")
    args = parser.parse_args(argv)
    if args.command == "ticket":
        return ticket()
    try:
        permissions, repositories = parse_permissions(args.scopes), parse_repositories(args.repositories)
    except ValueError as error:
        print(f"::notice::{error}: minting from the fleet's App.")
        return 0
    return token(permissions, repositories)


if __name__ == "__main__":
    sys.exit(main())
