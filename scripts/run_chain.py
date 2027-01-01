#!/usr/bin/env python3
"""What a run of a chain on the lab's own forge says to the account broker
(docs/security.md, "A run as a chain of runs").

    run_chain.py open [HOLD.json]          the job `Open`: names the job `Work` and leaves it the passes of HOLD.json ({name: pass})
    run_chain.py ask STEP PURPOSE [--account N] [--words FILE] [--file NAME=PATH]... [--from NAME=STEP/NAME]...
                                           `Work`: asks for the next room step and sends its files
    run_chain.py end stop|over [--why TEXT] [--words FILE] [--next FILE] [--keep]
    run_chain.py wait SECONDS [--for OWNER/REPO@COMMIT]
    run_chain.py get STEP/NAME PATH        one file of the chain, whole and with its hash
    run_chain.py put STEP/NAME PATH        one file of this run's own result: `session` first, `out` last (with it the step is done)
    run_chain.py earlier START|RUN FILE    an ended chain's results: FILE then stands for RUN_CHAIN_FILE in `get`

`Work` takes its chain (`/v1/chain/take`) in the workflow file itself, before a
checkout; a room run claims (`/v1/redeem`). Either leaves the broker's answer in
RUN_CHAIN_FILE ($RUNNER_TEMP/chain/take.json), which this reads the grant from.
The grant is in no argument, no output and no line of the log.

Which run this is: RUN_START, RUN_STEP and RUN_TRY, the run's inputs. Every call
may be made again, and is, while the broker restarts or has no place free. What
the broker refuses ends the step, with its reason. Exit 3 from `wait`: waited
long enough, decide without. Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import os
import re
import stat
import sys
import tempfile
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agentlib import brokerclient  # noqa: E402

GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
WHERE_RE = re.compile(r"[a-z][a-z-]{0,30}/[a-z][a-z0-9-]{0,30}")
_WORD_RE = re.compile(r"[a-z_]{1,40}")
CHUNK = 256 * 1024
IDLE_SECONDS = 60
WAITED_LONG = 3
NOT_LAB = 4


class Refused(Exception):
    """The broker said no, for the job's log. `word`: its reason."""

    def __init__(self, what: str, status: int, answer: dict):
        found = answer.get("error")
        self.word = found if isinstance(found, str) and _WORD_RE.fullmatch(found) else ""
        size = f": {answer['bytes']} bytes, and at most {answer['limit']} are taken" if self.word == "too_big" and type(answer.get("bytes")) is int and type(answer.get("limit")) is int else ""
        super().__init__(f"the account broker refused {what} ({status}{', ' + self.word if self.word else ''}{size}).")


def broker_url(env) -> str:
    broker = env.get("AGENT_BROKER_URL", "").strip().rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise brokerclient.NoToken("AGENT_BROKER_URL is not an address.")
    return broker


def taken(env) -> dict:
    """What this job took: {"grant", "files_url"}; the answer of `take`, or the `chain` of a claim's."""
    try:
        with open(_take_file(env), encoding="utf-8") as handle:
            found = json.load(handle)
        found = found.get("chain", found)
        if not GRANT_RE.fullmatch(found["grant"]) or not re.fullmatch(r"http://[a-z0-9.-]{1,253}(:[0-9]{2,5})?/v1/run/files", found["files_url"]):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise brokerclient.NoToken("RUN_CHAIN_FILE has no grant: the first step of this job takes the chain (`/v1/chain/take`).") from None
    brokerclient.mask(found["grant"])
    return found


def call(env, what: str, body: dict, bearer, **more) -> dict:
    """One call that may be made again: `bearer` is asked for each time. A 200 that can't be read is no answer."""
    for turn in range(3):
        if turn:
            time.sleep(2)       # two identity tokens of one second are the same token, and one counts once
        status, answer = brokerclient.post(broker_url(env), f"/v1/chain/{what}", bearer, {"schema": 1, **body}, wait_for=brokerclient.patience(env), **more)
        if status != 200:
            raise Refused(f"`{what}`", status, answer)
        if answer.get("schema") == 1:
            return answer
    raise brokerclient.NoToken(f"`{what}`: the account broker's answer can't be read.")


def _take_file(env) -> str:
    return env.get("RUN_CHAIN_FILE") or os.path.join(env.get("RUNNER_TEMP", ""), "chain", "take.json")


def _is_at(descriptor: int, path: str, env) -> bool:
    """Whether what is open is the very thing at this path, with no link on the way below the job's own folders."""
    place = os.path.abspath(path)
    base = next((b for b in (env.get("RUNNER_TEMP", "").rstrip("/"), os.getcwd()) if b and (place + "/").startswith(b + "/")), "")
    return os.readlink(f"/proc/self/fd/{descriptor}") == (os.path.realpath(base) + place[len(base):] if base else place)


@contextlib.contextmanager
def folder(path: str, env):
    """The folder a file is to be written in, held open, as a path that leads there whatever becomes of its name: a model may
    have made it, or put a link to a grant's folder in its place."""
    where = os.path.dirname(os.path.abspath(path))
    descriptor = os.open(where, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not _is_at(descriptor, where, env):
            raise ValueError(f"{where}: a link is on the way there")
        yield f"/proc/self/fd/{descriptor}"
    finally:
        os.close(descriptor)


def opened(path: str, env):
    """A file to send, open: the very file at this path, with no link anywhere on the way below the job's own folders, and no
    second name. A model may have made the file or its folder, and a link there could lead to a grant this job holds."""
    handle = open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    found = os.fstat(handle.fileno())
    if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1 or not _is_at(handle.fileno(), path, env):
        handle.close()
        raise ValueError(f"{path}: no file to send (a link, or no plain file)")
    return handle


def digest(handle) -> tuple:
    seen, size = hashlib.sha256(), 0
    handle.seek(0)
    while chunk := handle.read(CHUNK):
        seen.update(chunk)
        size += len(chunk)
    return seen.hexdigest(), size


# ------------------------------------------------------------------ the files

def _again(what: str, once, env, sleep) -> object:
    """`once()` until it gives something else than None, within the job's patience: no answer, or no place free."""
    left = brokerclient.waits(brokerclient.patience(env))
    while True:
        found = once()
        if found is not None:
            return found
        if not left:
            raise brokerclient.NoToken(f"{what} did not go through: the account broker's port for files had no place, or did not answer.")
        wait = left.pop(0)
        print(f"{what}: not yet. Trying again in {int(wait)} s.", flush=True)
        sleep(wait)


def _connect(url: str) -> tuple:
    parts = urllib.parse.urlsplit(url)
    return http.client.HTTPConnection(parts.hostname, parts.port, timeout=IDLE_SECONDS), parts.path      # no proxy: a grant goes where it was meant to


def _said(answer) -> dict:
    try:
        found = json.loads(answer.read(4096))
    except (ValueError, OSError, http.client.HTTPException):
        return {}
    return found if isinstance(found, dict) else {}


def put(chain: dict, grant: str, where: str, handle, env, sleep=time.sleep) -> None:
    sha, size = digest(handle)
    if not size:
        raise brokerclient.NoToken(f"{where}: an empty file is no file of a chain.")
    most = (chain.get("out") or {}).get(where.partition("/")[2])        # of a claim's answer: said here, before a byte is sent
    if type(most) is int and size > most:
        raise Refused(where, 413, {"error": "too_big", "bytes": size, "limit": most})

    def once():
        connection, base = _connect(chain["files_url"])
        try:
            connection.putrequest("PUT", f"{base}/{where}")
            for name, value in (("Authorization", f"Bearer {grant}"), ("Content-Length", str(size)), ("X-Sha256", sha), ("Content-Type", "application/octet-stream")):
                connection.putheader(name, value)
            connection.endheaders()
            try:
                handle.seek(0)
                while chunk := handle.read(CHUNK):
                    connection.send(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass                                    # refused before the last byte: its answer says why
            answer = connection.getresponse()
            if answer.status == 200:
                return True
            if answer.status in brokerclient.PASSING_STATUSES:
                return None
            raise Refused(where, answer.status, _said(answer))
        except (OSError, http.client.HTTPException):
            return None
        finally:
            connection.close()
    _again(where, once, env, sleep)
    print(f"Left {where}: {size} bytes.", flush=True)


def get(chain: dict, where: str, path: str, env, sleep=time.sleep) -> None:
    """The file at `path`, only once it is whole."""
    with folder(path, env) as there:
        size = _get(chain, where, there, os.path.basename(path), env, sleep)
    print(f"Fetched {where}: {size} bytes, whole.", flush=True)


def _get(chain: dict, where: str, there: str, name: str, env, sleep) -> int:
    # A name of its own in the same folder, never one that is there: what a model left there may be a link to elsewhere.
    descriptor, part = tempfile.mkstemp(prefix=".chain-", dir=there)
    os.close(descriptor)

    def once():
        connection, base = _connect(chain["files_url"])
        try:
            connection.request("GET", f"{base}/{where}", headers={"Authorization": f"Bearer {chain['grant']}"})
            answer = connection.getresponse()
            if answer.status in brokerclient.PASSING_STATUSES:
                return None
            if answer.status != 200:
                raise Refused(where, answer.status, _said(answer))
            size, seen, got = answer.length, hashlib.sha256(), 0
            with open(os.open(part, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW), "wb") as handle:
                while chunk := answer.read(CHUNK):
                    seen.update(chunk)
                    got += len(chunk)
                    handle.write(chunk)
            return True if got == size and seen.hexdigest() == answer.headers.get("X-Sha256") else None
        except (OSError, http.client.HTTPException):
            return None
        finally:
            connection.close()
    try:
        _again(where, once, env, sleep)
        size = os.stat(part).st_size
        os.replace(part, os.path.join(there, name))
    except BaseException:
        os.unlink(part)
        raise
    return size


# ---------------------------------------------------------------- the commands

def at(env) -> dict:
    return {key: env.get(f"RUN_{key.upper()}", "") for key in ("start", "step", "try")}


def _json_file(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        found = json.load(handle)
    if not isinstance(found, dict):
        raise ValueError(f"{path}: not an object")
    return found


def do_open(args, env, sleep) -> int:
    broker, hold = broker_url(env), _json_file(args.hold) if args.hold else {}
    call(env, "open", {**at(env), "job": "Work", "hold": hold}, lambda: brokerclient.identity_token(broker), sleep=sleep)
    print("The job `Work` may take this run's chain, once, within 15 minutes.", flush=True)
    return 0


def do_ask(args, env, sleep) -> int:
    chain, files, handles = taken(env), {}, {}
    for given in args.file:
        name, _, path = given.partition("=")
        handles[name] = opened(path, env)
        sha, size = digest(handles[name])
        files[name] = {"sha256": sha, "bytes": size}
    for given in args.from_:
        name, _, where = given.partition("=")
        files[name] = {"from": where}
    body = {**(_json_file(args.words) if args.words else {}), "step": args.step, "purpose": args.purpose, "files": files, **({"account": args.account} if args.account else {})}
    try:
        answer = call(env, "ask", body, lambda: chain["grant"], sleep=sleep)
    except Refused as refused:
        if refused.word != "not_lab":
            raise
        print(f"The step `{args.step}` is for a ticket with the label for the lab, and this one has it no longer.", flush=True)
        return NOT_LAB
    if answer.get("send"):
        brokerclient.mask(answer["grant"])
        for name in answer["send"]:
            put(answer, answer["grant"], f"{args.step}/{name}", handles[name], env, sleep)
    print(f"Asked for the step `{args.step}`: the broker starts it.", flush=True)
    return 0


def do_end(args, env, sleep) -> int:
    chain = taken(env)
    body = {"to": args.to, **({"why": args.why} if args.why else {}), **({"words": _json_file(args.words)} if args.words else {}), **({"next": _json_file(args.next)} if args.next else {}),
            **({"keep": True} if args.keep else {})}
    answer = call(env, "end", body, lambda: chain["grant"], sleep=sleep)
    if args.keep and isinstance(kept := answer.get("keep"), dict):
        print(f"The model's result is kept for this ticket's next round until {kept['until']}." if kept.get("kept") else
              f"The model's result is not kept past a day: {kept.get('why')} ({kept.get('bytes')} bytes).", flush=True)
    print("This chain is over." if args.to == "over" else "On to the chain's last step.", flush=True)
    return 0


def do_wait(args, env, sleep) -> int:
    chain = taken(env)
    try:
        call(env, "end", {"to": "wait", "for": args.for_ or None, "seconds": args.seconds}, lambda: chain["grant"], sleep=sleep)
    except Refused as refused:
        if refused.word != "waited_long":
            raise
        print("Waited long enough: this step decides without.", flush=True)
        return WAITED_LONG
    print("This step waits without a runner; the broker starts it again.", flush=True)
    return 0


def do_get(args, env, sleep) -> int:
    get(taken(env), args.where, args.path, env, sleep)
    return 0


def do_put(args, env, sleep) -> int:
    chain = taken(env)
    with opened(args.path, env) as handle:
        put(chain, chain["grant"], args.where, handle, env, sleep)
    return 0


def do_earlier(args, env, sleep) -> int:
    chain = taken(env)
    answer = call(env, "earlier", {"earlier": {"run": args.start} if args.start.isdigit() else args.start}, lambda: chain["grant"], sleep=sleep, max_bytes=256 * 1024)
    brokerclient.mask(answer["grant"])
    with folder(args.path, env) as there, open(os.open(os.path.join(there, os.path.basename(args.path)), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        json.dump(answer, handle)
    return 0


def _where(value: str) -> str:
    if not WHERE_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("STEP/NAME")
    return value


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="run_chain.py", description="A chain's run and the account broker.")
    commands = top.add_subparsers(dest="command", required=True)
    one = commands.add_parser("open")
    one.add_argument("hold", nargs="?")
    one.set_defaults(do=do_open)
    one = commands.add_parser("ask")
    one.add_argument("step")
    one.add_argument("purpose")
    one.add_argument("--account", type=int)
    one.add_argument("--words")
    one.add_argument("--file", action="append", default=[])
    one.add_argument("--from", dest="from_", action="append", default=[])
    one.set_defaults(do=do_ask)
    one = commands.add_parser("end")
    one.add_argument("to", choices=("stop", "over"))
    one.add_argument("--why")
    one.add_argument("--words")
    one.add_argument("--next")
    one.add_argument("--keep", action="store_true")
    one.set_defaults(do=do_end)
    one = commands.add_parser("wait")
    one.add_argument("seconds", type=int)
    one.add_argument("--for", dest="for_")
    one.set_defaults(do=do_wait)
    for name, do in (("get", do_get), ("put", do_put)):
        one = commands.add_parser(name)
        one.add_argument("where", type=_where)
        one.add_argument("path")
        one.set_defaults(do=do)
    one = commands.add_parser("earlier")
    one.add_argument("start")
    one.add_argument("path")
    one.set_defaults(do=do_earlier)
    return top


def main(argv=None, env=None, sleep=time.sleep) -> int:
    args, env = parser().parse_args(argv), os.environ if env is None else env
    try:
        return args.do(args, env, sleep)
    except (Refused, brokerclient.NoToken) as error:
        print(f"::error::{error}", flush=True)
    except (OSError, ValueError) as error:
        print(f"::error::{type(error).__name__}: {str(error)[:200]}", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
