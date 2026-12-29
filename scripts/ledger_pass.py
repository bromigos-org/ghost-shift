"""A run's pass for its writer job (docs/security.md, "A run's pass").

The job that writes a run's records handles what a model wrote, so it holds
no right to an identity token. An earlier job of the same run that may hold
one, and has nothing of a model's or of a target repository's on its machine,
asks the account broker for the run's pass and hands it on. With it the writer
job keeps its ledger lines in the session store (agentlib/ledgerwrite.py).

    python3 scripts/ledger_pass.py ask     # work.yml's ledgers_publish, review.yml's and schedule.yml's ledgers job
    python3 scripts/ledger_pass.py take    # finish, report, file

A second pass of a run, for what its jobs read or write on the lab's forge, has
a name of its own, its kinds and what the run is about (broker/runpass.py):

    python3 scripts/ledger_pass.py ask --name reads --kinds forge_read --repos "$REPO" [--issue 7] [--pull 12] [--subject plane:APP-7]
    python3 scripts/ledger_pass.py take --name reads

`--repos` takes names with spaces or commas between; `--moved`, instead of it,
is every one that moved. Only a repository projects.yml says lives on the forge goes in, and
with none left nobody is asked: while nothing has moved there is no such pass.
An empty --issue, --pull or --subject is one nobody knows yet.

  ask    writes the pass to one file of this run, mixed with random bytes of
         the same length (a one-time pad). The pad and the file's SHA-256 are
         step outputs. The file alone says nothing, and neither does the pad:
         both go to the writer job, one as an artifact, one as a job output.
         Without a name, asked for only when the configuration names a ledger
         in `ledger_sources`.
  take   checks the file, puts the two together, masks the pass in the log
         and leaves it in $RUNNER_TEMP/ledger-pass/pass (mode 600), where the
         later steps' LEDGER_PASS_FILE points; one with a name, in
         $RUNNER_TEMP/ledger-pass-<name>/pass.

Neither ever fails its job: without a pass, a line is written as the library
says for a job that cannot prove what it is.

Standard library only, besides the configuration's reader.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, projects  # noqa: E402

ROUTE = "/v1/sessions/ledger/pass"
FOLDER, SEALED, PASS = "ledger-pass", "pass.sealed", "pass"
PATIENCE_SECONDS = 40
_HEX = re.compile(r"[0-9a-f]+")
_NAME = re.compile(r"[a-z]{1,20}")


def _path(name: str, which: str = "") -> str:
    return os.path.join(os.environ["RUNNER_TEMP"], FOLDER + (f"-{which}" if which else ""), name)


def _write(name: str, data: bytes, which: str = "") -> None:
    folder = os.path.dirname(_path(name, which))
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    with os.fdopen(os.open(_path(name, which), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as handle:
        handle.write(data)


def _mixed(data: bytes, pad: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, pad, strict=True))


def moved(names: str | None) -> list:
    """Of these repositories (None: of all it lists), the ones projects.yml says live on the forge."""
    registry = projects.load_homes()
    if registry is None:
        raise projects.ProjectsError("projects.yml cannot be read")
    wanted = [p.name for p in registry.projects] if names is None else re.split(r"[\s,]+", names.strip())
    once = {name.lower(): name for name in reversed(wanted)}        # a name is one repository's however it is written
    return [name for name in wanted if name and once.pop(name.lower(), None) and projects.home(registry, name) == "forge"]


def _number(text: str | None) -> int | None:
    return int(text) if text else None


def ask(which: str = "", kinds: str = "", repos: str | None = "", issue: str | None = None, pull: str | None = None, subject: str | None = None) -> str:
    """What happened, in words."""
    body = None
    if which:
        names = moved(repos)
        if not names:
            return "Nothing this run is about lives on the forge: no pass is needed."
        body = {"schema": 1, "kinds": kinds.split(","), "scope": {"repos": names, "issue": _number(issue), "pull": _number(pull), "subject": subject or None}}
    elif not config.load().ledger_sources:
        return "No ledger is written to the session store yet: no pass is needed."
    broker = os.environ.get("AGENT_BROKER_URL", "").strip().rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        return "::warning::no pass for this run: AGENT_BROKER_URL is not the broker's address"
    try:
        status, answer = brokerclient.post(broker, ROUTE, lambda: brokerclient.identity_token(broker), body, wait_for=PATIENCE_SECONDS)
    except brokerclient.NoToken as error:
        return f"::warning::no pass for this run: {error}"
    value = answer.get("pass")
    if status != 200 or not isinstance(value, str) or not brokerclient.PASS_RE.fullmatch(value):
        return f"::warning::no pass for this run: the account broker answered {status}"
    brokerclient.mask(value)
    pad = secrets.token_bytes(len(value))
    data = _mixed(value.encode("ascii"), pad)
    _write(SEALED, data, which)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.write(f"sha256={hashlib.sha256(data).hexdigest()}\npad={pad.hex()}\nsuffix={secrets.token_hex(8)}\n")
    return "This run's pass is sealed for its writer job." if not which else f"This run's pass `{which}` ({kinds}) is sealed for the jobs that use it: {', '.join(body['scope']['repos'])}."


def take(which: str = "") -> str:
    pad, expected = os.environ.get("PASS_PAD", ""), os.environ.get("PASS_SHA256", "")
    try:
        with open(_path(SEALED, which), "rb") as handle:
            data = handle.read(4096)
        os.remove(_path(SEALED, which))
    except OSError as error:
        return f"::warning::this run's pass did not reach this job ({type(error).__name__})"
    if hashlib.sha256(data).hexdigest() != expected or not _HEX.fullmatch(pad) or len(pad) != 2 * len(data):
        return "::warning::this run's pass is not the one that was announced: not used"
    value = _mixed(data, bytes.fromhex(pad)).decode("latin-1")
    if not brokerclient.PASS_RE.fullmatch(value):
        return "::warning::this run's pass is not one: not used"
    brokerclient.mask(value)
    _write(PASS, value.encode("ascii"), which)
    return "This run's pass is here: its ledger lines can go to the session store." if not which else f"This run's pass `{which}` is here."


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ledger_pass.py", description="A run's pass for a job that has no identity token.")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("ask", "take"):
        one = commands.add_parser(command)
        one.add_argument("--name", default="")
        if command == "ask":
            for option in ("kinds", "repos", "issue", "pull", "subject"):
                one.add_argument(f"--{option}", default="")
            one.add_argument("--moved", action="store_true")
    return parser


def main(argv: list[str]) -> int:
    given = _parser().parse_args(argv)
    asks = {name: getattr(given, name) for name in ("kinds", "repos", "issue", "pull", "subject")} if given.command == "ask" else {}
    if given.command == "ask" and given.moved:
        if asks["repos"]:
            print("ledger_pass.py: --repos or --moved, not both")
            return 2
        asks["repos"] = None
    if (given.name and (not _NAME.fullmatch(given.name) or (asks and not asks["kinds"]))) or (not given.name and any(value != "" for value in asks.values())):
        print("ledger_pass.py: a pass of other kinds has a name of small letters and its --kinds; one without a name takes nothing else")
        return 2
    try:
        print(ask(given.name, **asks) if asks else take(given.name))
    except Exception as error:  # noqa: BLE001 - a run goes on without a pass
        print(f"::warning::no pass for this run: {type(error).__name__}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
