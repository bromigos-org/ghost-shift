"""Sensitive values one job hands to a later job of the same run: through a
file, never through a step's `env:`.

GitHub prints every step's `env:` in the run's log, value by value, before
the step starts; a value is hidden there only when it is a secret of the
workflow (`${{ secrets.X }}`) or was masked earlier in the same job. A job's
output can be neither: the runner refuses to hand on an output that holds a
masked value, and the job that takes it can only put it in a step's `env:`
(or in the step's script, which is printed too). So a call's record, a
tracker snapshot, the business's numbers, an owners-only digest or a broker
ticket handed on as a job output is in the log of the job that takes it, for
anyone who can read the repository's runs (a tenant's run on
engine 8a78a120: a call's record and a ticket, 2026-12-09).

The rule (docs/security.md, "Nothing sensitive in a step's env"): such a
value goes in one file, `$RUNNER_TEMP/sealed-out/sealed.json` (mode 600, in
a folder of mode 700), written by the step that produced it. The producing
job uploads that file as an artifact of this run (kept a day) and announces
its id and SHA-256 as outputs; the job that needs it fetches it by id into
`$RUNNER_TEMP/sealed-<producer>/`, checks the hash, and its script reads it
here. Only names, ids and hashes ever cross in a step's `env:`.

Standard library only: the jobs that may ask for an identity token use this
too, and nothing is installed on their machines.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets

__all__ = ["OUT", "FILE", "SealError", "out_path", "path_of", "put", "sha256", "announce", "read", "take", "into_environ"]

OUT = "sealed-out"
FILE = "sealed.json"
# The names a value is kept under: the environment variable its reader
# knows it by (MEETING_RECORD), or a ticket's slot (ticket, ticket_local).
NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
# A producer's job name, as in `$RUNNER_TEMP/sealed-<producer>`.
PRODUCER_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")


class SealError(ValueError):
    """A sealed file that is not what its producer announced."""


def _temp() -> str:
    temp = os.environ.get("RUNNER_TEMP", "")
    if not temp:
        raise SealError("RUNNER_TEMP is not set: a sealed value is handed on only inside a workflow job")
    return temp


def out_path() -> str:
    """This job's own sealed file, which its upload step hands on."""
    return os.path.join(_temp(), OUT, FILE)


def path_of(producer: str) -> str:
    """Where a job's fetch step put the sealed file of job `producer`."""
    if not PRODUCER_RE.fullmatch(producer):
        raise SealError(f"not a job's name: {producer!r}")
    return os.path.join(_temp(), f"sealed-{producer}", FILE)


def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise SealError(f"the sealed file is not readable: {error}") from None
    if not isinstance(data, dict) or not all(isinstance(k, str) and NAME_RE.fullmatch(k) and isinstance(v, str) for k, v in data.items()):
        raise SealError("the sealed file is not a map of names to text")
    return data


def put(name: str, value: str) -> str:
    """Keep `value` under `name` in this job's sealed file (created with mode
    600 in a folder of mode 700; written whole each time, never appended).
    Returns the file's path. Nothing of the value is printed."""
    if not NAME_RE.fullmatch(name):
        raise SealError(f"not a name a value is kept under: {name!r}")
    path = out_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    os.chmod(os.path.dirname(path), 0o700)
    data = _load(path)
    data[name] = "" if value is None else str(value)
    partial = path + ".partial"
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(data, handle, separators=(",", ":"), sort_keys=True)
    os.chmod(partial, 0o600)
    os.replace(partial, path)
    return path


def sha256(path: str) -> str:
    """The file's SHA-256 in hex, or "" when there is no file."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    except FileNotFoundError:
        return ""
    return digest.hexdigest()


def announce(output: str = "sealed_sha256", suffix: bool = True) -> str:
    """Write this job's sealed file's hash to the step output `output`, for
    the job output the taker checks it against, and (with `suffix`) the step
    output `suffix`, a random name part for its artifact made for this run.
    A hash, never a value: it is safe in any log. Returns it ("" with no
    file, and then nothing is written)."""
    if not os.environ.get("RUNNER_TEMP", ""):
        return ""
    digest = sha256(out_path())
    target = os.environ.get("GITHUB_OUTPUT", "")
    if digest and target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(f"{output}={digest}\n" + (f"suffix={secrets.token_hex(8)}\n" if suffix else ""))
    return digest


def read(producer: str, expected_sha256: str = "") -> dict:
    """The values job `producer` sealed for this one, as fetched into
    `$RUNNER_TEMP/sealed-<producer>/`. With `expected_sha256`, the file must
    have that hash (a mismatch raises SealError, and nothing of it is read).
    No file gives an empty map: that job had nothing to hand on."""
    path = path_of(producer)
    if expected_sha256:
        found = sha256(path)
        if found != expected_sha256.strip().lower():
            raise SealError(f"the file job `{producer}` sealed does not have the hash it announced" if found
                            else f"job `{producer}` announced a sealed file, and it did not reach this job")
    return _load(path)


def take(producer: str, expected_sha256: str = "") -> dict:
    """`read`, then remove the file: what a step took is not left on the
    machine for a later step (a model's) to find."""
    data = read(producer, expected_sha256)
    try:
        os.remove(path_of(producer))
    except FileNotFoundError:
        pass
    return data


def into_environ(producer: str, names, expected_sha256: str = "") -> list:
    """`take` the values job `producer` sealed and set those of `names` in
    this process's own environment, where the script's readers have always
    found them (os.environ is never printed; a step's `env:` is). Returns the
    names set. A value already in the environment is replaced. Outside a
    workflow job (no RUNNER_TEMP) there is nothing to take."""
    if not os.environ.get("RUNNER_TEMP", "") and not expected_sha256:
        return []
    data = take(producer, expected_sha256)
    found = []
    for name in names:
        if name in data:
            os.environ[name] = data[name]
            found.append(name)
    return found
