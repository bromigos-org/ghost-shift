"""The package manager a Node project pins, for the tests job.

The tests job runs a repository's test command and its acceptance
contract's `check:` lines in a fresh `bash -c`, with only PATH, HOME and the
lane's proxy settings (work.py `tests`). On 2026-12-04 a company's checks
(`pnpm install --frozen-lockfile && pnpm exec vitest ...`) exited 127
there, `pnpm: command not found`, and the ticket was held as infrastructure
for days. pnpm came only from an action step, at a version the engine
hard-coded, on a PATH the step's own environment carried; nothing checked
that the shell work.py starts could find it.

Now the engine provides it itself, before any check runs:

* `pin`: which manager and version, from the checkout's package.json
  `packageManager` (`pnpm@11.5.3`, optionally `+sha512.<hex>`, corepack's
  form), else `devEngines.packageManager` with an exact version; a
  `pnpm-lock.yaml` with neither gets DEFAULT_PNPM, the version the tests job
  installed before. pnpm, yarn (1 and 2+) and npm; anything else is left to
  the runner.
* `provide`: fetches that exact package from the npm registry with the
  runner's own npm (`npm pack`, which checks the registry's integrity; then
  the pin's own hash when it has one), unpacks it (no install scripts: the
  three are self-contained) and writes a shim per command it declares into
  one folder, which work.py puts first on the PATH of every command.
* `check`: `<manager> --version` from that PATH must print the pinned
  version, or nothing runs.
* `install_command`: the manager's frozen install (`pnpm install
  --frozen-lockfile`, `yarn install --immutable`/`--frozen-lockfile`, `npm
  ci`) for its lock file, run once before the test command and the checks,
  while the job still has the lane's network.

Standard library only. package.json is the writer's file: read as data,
held to a closed shape; nothing of it reaches a command line but a name from
the list and a version of digits.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
from dataclasses import dataclass

__all__ = ["Pin", "Unavailable", "pin", "needed", "provide", "check", "install_command", "DEFAULT_PNPM", "LOCKS", "REGISTRY"]

# The pnpm the tests job installed for a pnpm-lock.yaml before this module
# (work.yml, #1562), for a project that pins none.
DEFAULT_PNPM = "11.5.3"
REGISTRY = "https://registry.npmjs.org/"
LOCKS = {"pnpm": "pnpm-lock.yaml", "yarn": "yarn.lock", "npm": "package-lock.json"}
MAX_PACKAGE_JSON = 1024 * 1024
MAX_TARBALL = 64 * 1024 * 1024
_PIN = re.compile(r"(pnpm|yarn|npm)@([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6})(?:\+(sha1|sha224|sha256|sha384|sha512)\.([0-9a-f]{40,128}))?")
_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6}")
_BIN_NAME = re.compile(r"[a-z][a-z0-9-]{0,20}")
# A command that runs the project's JavaScript tooling. Only then does the
# tests job fetch a package manager and install: a repository whose tests are
# Python next to a package.json is left as it was.
_NODE_WORDS = re.compile(r"(?<![\w.-])(?:pnpm|pnpx|yarn|yarnpkg|npm|npx|node|node_modules|corepack)(?![\w.-])")


class Unavailable(RuntimeError):
    """The pinned package manager could not be provided (no value of what
    the registry or the file said beyond fixed words)."""


@dataclass(frozen=True)
class Pin:
    name: str          # pnpm | yarn | npm
    version: str       # x.y.z
    algorithm: str     # the pin's own hash: "" or sha1..sha512
    digest: str        # hex, with `algorithm`
    source: str        # packageManager | devEngines | default

    @property
    def package(self) -> str:
        """The npm package that carries this manager at this version."""
        if self.name == "yarn" and int(self.version.split(".")[0]) >= 2:
            return "@yarnpkg/cli-dist"
        return self.name

    @property
    def spec(self) -> str:
        return f"{self.package}@{self.version}"

    def words(self) -> str:
        return f"{self.name}@{self.version}"


def _read_package_json(checkout: str) -> dict | None:
    path = os.path.join(checkout, "package.json")
    if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > MAX_PACKAGE_JSON:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def pin(checkout: str) -> Pin | None:
    """The package manager the checkout pins, or None (not a Node project,
    or one that pins nothing this module provides)."""
    data = _read_package_json(checkout)
    if data is not None:
        found = _PIN.fullmatch(data.get("packageManager") or "") if isinstance(data.get("packageManager"), str) else None
        if found:
            return Pin(found.group(1), found.group(2), found.group(3) or "", found.group(4) or "", "packageManager")
        engines = data.get("devEngines") if isinstance(data.get("devEngines"), dict) else {}
        wanted = engines.get("packageManager") if isinstance(engines.get("packageManager"), dict) else {}
        if wanted.get("name") in LOCKS and isinstance(wanted.get("version"), str) and _VERSION.fullmatch(wanted["version"]):
            return Pin(wanted["name"], wanted["version"], "", "", "devEngines")
    if os.path.isfile(os.path.join(checkout, LOCKS["pnpm"])) and not os.path.islink(os.path.join(checkout, LOCKS["pnpm"])):
        return Pin("pnpm", DEFAULT_PNPM, "", "", "default")
    return None


def needed(commands) -> bool:
    """Whether any of the commands runs the project's JavaScript tooling."""
    return any(isinstance(c, str) and _NODE_WORDS.search(c) for c in commands)


def _environment(env: dict, home: str) -> dict:
    out = dict(env)
    out.update(npm_config_registry=REGISTRY, npm_config_ignore_scripts="true", npm_config_update_notifier="false",
               npm_config_fund="false", npm_config_audit="false", npm_config_cache=os.path.join(home, "npm-cache"),
               npm_config_userconfig=os.path.join(home, "npmrc"), npm_config_loglevel="error")
    return out


def _bins(package_json: dict, name: str) -> dict:
    """{command: relative script} from the package's own `bin`, held to
    plain names and paths inside the package."""
    found = package_json.get("bin")
    if isinstance(found, str):
        found = {name: found}
    out = {}
    for command, target in (found or {}).items() if isinstance(found, dict) else ():
        if not (isinstance(command, str) and _BIN_NAME.fullmatch(command) and isinstance(target, str)):
            continue
        norm = os.path.normpath(target)
        if norm.startswith("..") or os.path.isabs(norm):
            continue
        out[command] = norm
    return out


def provide(wanted: Pin, tools: str, env: dict, timeout: int = 600) -> str:
    """Fetch, check and unpack the pinned manager under `tools`; the folder
    of its command shims. Raises Unavailable."""
    if not shutil.which("npm", path=env.get("PATH", "")) or not shutil.which("node", path=env.get("PATH", "")):
        raise Unavailable("the runner has no node and npm to fetch it with")
    downloads = os.path.join(tools, "downloads")
    os.makedirs(downloads, exist_ok=True)
    try:
        packed = subprocess.run(["npm", "pack", wanted.spec, "--json", "--pack-destination", downloads], cwd=downloads,
                                env=_environment(env, tools), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unavailable(f"npm pack {wanted.spec} did not finish ({type(error).__name__})") from None
    if packed.returncode != 0:
        tail = packed.stdout.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise Unavailable(f"npm pack {wanted.spec} exited {packed.returncode}: " + " / ".join(line[:200] for line in tail))
    tarballs = [os.path.join(downloads, f) for f in os.listdir(downloads) if f.endswith(".tgz")]
    if len(tarballs) != 1 or os.path.getsize(tarballs[0]) > MAX_TARBALL:
        raise Unavailable(f"npm pack {wanted.spec} did not leave exactly one tarball")
    with open(tarballs[0], "rb") as handle:
        data = handle.read()
    if wanted.algorithm and hashlib.new(wanted.algorithm, data).hexdigest() != wanted.digest:
        raise Unavailable(f"{wanted.spec} does not match the {wanted.algorithm} in package.json's packageManager")
    root = os.path.join(tools, f"{wanted.name}-{wanted.version}")
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    try:
        with tarfile.open(tarballs[0]) as archive:
            archive.extractall(root, filter="data")
    except (tarfile.TarError, OSError) as error:
        raise Unavailable(f"{wanted.spec}'s tarball does not unpack ({type(error).__name__})") from None
    package = os.path.join(root, "package")
    try:
        with open(os.path.join(package, "package.json"), encoding="utf-8") as handle:
            meta = json.load(handle)
    except (OSError, ValueError):
        raise Unavailable(f"{wanted.spec}'s tarball has no package.json") from None
    if not isinstance(meta, dict) or meta.get("version") != wanted.version:
        raise Unavailable(f"{wanted.spec}'s tarball is another version")
    bins = _bins(meta, wanted.name)
    if wanted.name not in bins:
        raise Unavailable(f"{wanted.spec} declares no `{wanted.name}` command")
    folder = os.path.join(tools, "bin")
    os.makedirs(folder, exist_ok=True)
    for command, target in bins.items():
        script = os.path.join(package, target)
        if not os.path.isfile(script):
            continue
        shim = os.path.join(folder, command)
        with open(shim, "w", encoding="utf-8") as handle:
            # node from the same PATH: the job's own Node, never one the checkout brings.
            handle.write(f"#!/bin/sh\nexec node {shlex.quote(script)} \"$@\"\n")
        os.chmod(shim, 0o755)
    return folder


def check(wanted: Pin, env: dict, cwd: str, timeout: int = 120) -> str:
    """'' when `<manager> --version`, run as the checks will run it, prints
    the pinned version; else what it did instead."""
    try:
        ran = subprocess.run(["bash", "-c", f"{wanted.name} --version"], cwd=cwd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"{wanted.name} --version did not finish ({type(error).__name__})"
    said = ran.stdout.decode("utf-8", "replace").strip()
    last = said.splitlines()[-1].strip() if said else ""
    if ran.returncode != 0 or last != wanted.version:
        return f"{wanted.name} --version exited {ran.returncode} and printed {last[:80]!r}, not {wanted.version}"
    return ""


def install_command(wanted: Pin, checkout: str) -> str:
    """The manager's frozen install for its lock file, or "" without one."""
    lock = os.path.join(checkout, LOCKS[wanted.name])
    if os.path.islink(lock) or not os.path.isfile(lock):
        return ""
    if wanted.name == "pnpm":
        return "pnpm install --frozen-lockfile"
    if wanted.name == "yarn":
        return "yarn install --immutable" if int(wanted.version.split(".")[0]) >= 2 else "yarn install --frozen-lockfile"
    return "npm ci"
