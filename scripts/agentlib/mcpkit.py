"""The interpreter our stdio MCP servers run under (scripts/ghosts_mcp.py,
desk/desk_mcp.py): one with the official MCP SDK (scripts/mcp-requirements.txt).

The engine itself is standard-library Python; the servers are not, since they
serve MCP through the SDK (both the `initialize` handshake and the stateless
2026-07-28 form). This interpreter when it already has the SDK (CI's test
venv, a workstation); else the kit an image baked in (BAKED, or the prefix
AGENT_MCP_KIT names: the lab's runner image, lab-infra images/actions-runner,
installs the same pins there), so a run installs nothing; else a venv of
the SDK's own, made once under `prefix` by scripts/ensure-mcp.sh: exact
versions, every file checked against its hash. ensure-mcp.sh takes the kit
from the business's sandbox cache first, when a trusted job of this run
announced it (`from_cache`, run as `python3 -m agentlib.mcpkit from-cache`;
docs/caches.md, "The MCP kit in a run"): no apt and no PyPI. Without one it
installs from PyPI.

Also CI's test venv where python3 has no ensurepip (`pip_venv`, run as
`python3 -m agentlib.mcpkit venv <dir>`): made the kit's way (`without_pip`),
with pip's own wheel at mcp-pip.txt's pin from PyPI.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from agentlib import depcache

# The oldest SDK whose servers speak 2026-07-28 and the older handshake from one process.
MIN_VERSION = (2, 3)
# Where an image bakes the kit in: <prefix>/venv/bin/python with the SDK.
BAKED = "/opt/agent-mcp"
_CHECK = ("import importlib.metadata as m, sys; v = tuple(int(''.join(c for c in p if c.isdigit()) or 0) for p in m.version('mcp').split('.')[:2]); "
          "import mcp.server.lowlevel; sys.exit(0 if v >= %r else 1)" % (MIN_VERSION,))


def baked(run=subprocess.run) -> str:
    """The baked kit's interpreter when it is there and has the SDK at
    MIN_VERSION or later, else ''."""
    python = os.path.join(os.environ.get("AGENT_MCP_KIT") or BAKED, "venv", "bin", "python")
    if not os.path.isfile(python):
        return ""
    try:
        done = run([python, "-c", _CHECK], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return python if done.returncode == 0 else ""


# The announcement of the kit's archives (work.yml: the ledgers job looked
# them up at the broker, scripts/kit_lookup.py; the prepare job hands it on).
KIT_ENV = "AGENT_MCP_CACHE"
MAX_KIT_BYTES = 256 * 1024 * 1024
FETCH_SECONDS = 60
_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_HEX_RE = re.compile(r"[0-9a-f]{64}")
_FRONT_RE = re.compile(r"http://[a-z0-9.-]{1,200}:[0-9]{1,5}")
MACHINES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
NOT_BUILT = "this engine builds no MCP kit yet (cache.yml's `pip` ecosystem)"
FRONT_DID_NOT_SERVE = "the cache front did not serve it"
NOT_THE_ONE = "the archive is not the one announced"

# Why a ghost's run fell back to PyPI after its trusted jobs announced the
# kit and named an archive for its machine, as a code: the
# cache front answered with an error (`refused`: it answers 404 to whatever
# it will not serve, and says why only in its own log: no-key, missing,
# s3-error), did not answer (`unreachable`), served another archive
# (`hash`), or one that does not unpack or holds no pip (`unpack`).
# `interpreter` reads it from ensure-mcp.sh's `mcp:` line into CACHE_MISS;
# work.py's report carries it, the finish job writes an `agent-mcp-cache`
# line on the Runs ledger, and the shift doctor's `mcp_cache` check reads
# those. A miss of the run's own making (no announcement, no archive kept
# yet, a failed install) is not one.
CACHE_MISS_CODES = ("refused", "unreachable", "hash", "unpack")
CACHE_MISS = ""
_PYPI_LINE = re.compile(r"mcp: not from the sandbox cache \((.*)\); installing it from PyPI")


def cache_miss(line: str) -> str:
    """The CACHE_MISS_CODES code for one of ensure-mcp.sh's `mcp:` lines,
    or '' (the kit came from the cache, or the miss is not the cache's)."""
    found = _PYPI_LINE.fullmatch(line.strip())
    if not found:
        return ""
    why = found.group(1)
    if why.startswith(FRONT_DID_NOT_SERVE):
        return "refused" if why == f"{FRONT_DID_NOT_SERVE} (HTTPError)" else "unreachable"
    if why == NOT_THE_ONE:
        return "hash"
    return "unpack" if why.startswith("the archive does not unpack") or why == "the archive holds no pip" else ""


def kit_built() -> bool:
    """Whether this engine's agentlib/depcache.py knows the MCP kit: its
    `pip` ecosystem, the kit's key per architecture and Python, and the
    stored-zstd reader its archives are packed for (control#1857). Before
    that, nothing is looked up or fetched, and the SDK comes from PyPI."""
    return "pip" in getattr(depcache, "LOCK_FILES", {}) and all(
        hasattr(depcache, name) for name in ("pip_key", "PIP_PYTHONS", "zstd_stored_reader"))


def announced(text: str, arch: str, python: str, files: dict) -> tuple:
    """(the archive's URL, its SHA-256) for this machine, from the
    announcement, or ("", why). The key is worked out here, from this run's
    own kit files: an announcement can only name the archive, never what it
    is for."""
    try:
        data = json.loads(text)
    except ValueError:
        return "", "the announcement is not JSON"
    if not isinstance(data, dict) or set(data) != {"repo", "front", "found"} or not isinstance(data["found"], list):
        return "", "the announcement is not one"
    repo, front = data["repo"], data["front"]
    if not isinstance(repo, str) or not _NAME_RE.fullmatch(repo) or repo in (".", "..") or not isinstance(front, str) or not _FRONT_RE.fullmatch(front):
        return "", "the announcement is not one"
    try:
        key = depcache.pip_key(files, python, arch)
    except depcache.Refused as refused:
        return "", str(refused)
    for entry in data["found"]:
        if isinstance(entry, dict) and entry.get("arch") == arch and entry.get("key") == key and isinstance(entry.get("sha256"), str) \
                and _HEX_RE.fullmatch(entry["sha256"]):
            return f"{front}/{repo}/pip/{arch}/{key}/{entry['sha256']}.tar.zst", entry["sha256"]
    return "", f"no archive for {arch} and Python {python} is kept yet"


def _fetch(url: str, path: str, timeout: float = FETCH_SECONDS) -> str:
    """The archive at `url` (the cache front, inside the lab: no proxy) into
    `path`; its SHA-256."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    digest, size = hashlib.sha256(), 0
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "agent-mcp-kit"}), timeout=timeout) as response, open(path, "wb") as handle:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            size += len(chunk)
            if size > MAX_KIT_BYTES:
                raise OSError("the archive is larger than the kit can be")
            digest.update(chunk)
            handle.write(chunk)
    return digest.hexdigest()


def without_pip(venv: str, pip_wheel: str, find_links: str, requirements: str) -> list:
    """The commands that make a venv with no ensurepip (a Debian or Ubuntu
    python3 without python3-venv: GitHub's runner image, the stock
    actions-runner image): `-m venv --without-pip`, then pip, run from its
    own wheel, installs `requirements` into it from `find_links` alone, each
    file by its hash, wheels only. The kit from the sandbox cache
    (`from_cache`) and CI's test venv (`pip_venv`) are both made this way."""
    return [[sys.executable or "python3", "-m", "venv", "--without-pip", "--clear", venv],
            [os.path.join(venv, "bin", "python"), os.path.join(pip_wheel, "pip"), "install", "--quiet", "--no-index", "--find-links", find_links,
             "--require-hashes", "--only-binary=:all:", "--disable-pip-version-check", "--no-input", "-r", requirements]]


def _run_steps(steps: list, run) -> str:
    """Each command in turn, with no pip configuration or user site of the
    machine's: '' or why the first that failed did."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
    env.update(PIP_CONFIG_FILE=os.devnull, PYTHONNOUSERSITE="1")
    for step in steps:
        try:
            done = run(step, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300, check=False, env=env)
        except (OSError, subprocess.TimeoutExpired) as error:
            return type(error).__name__
        if done.returncode != 0:
            return " ".join((done.stderr or b"").decode("utf-8", "replace").split())[-200:] or f"exit {done.returncode}"
    return ""


def _pypi(url: str, limit: int) -> bytes:
    """`url` from PyPI (through the machine's proxy, if it has one): at most
    `limit` bytes."""
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "agent-mcp-kit"}), timeout=300) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise depcache.Refused(f"{url} is larger than expected")
    return data


def pip_venv(venv: str, scripts: str, run=subprocess.run, get=_pypi) -> str:
    """A venv at `venv` with pip in it, made where this Python has no
    ensurepip: '' or why not. pip's own wheel at mcp-pip.txt's pin, from
    PyPI and checked against its hash (as cache.yml takes it for the kit),
    then `without_pip` installs that same pin into the venv. CI's test venv
    (.github/workflows/ci.yml) on a private copy's own runner, whose system
    python3 may have no ensurepip; with one, CI keeps `python3 -m venv`."""
    try:
        with open(os.path.join(scripts, "mcp-pip.txt"), "rb") as handle:
            pin = handle.read(depcache.MAX_LOCK_BYTES + 1)
    except OSError:
        return "no mcp-pip.txt"
    area = tempfile.mkdtemp(prefix="pip-venv-")
    try:
        try:
            wheel = depcache.pip_wheel(pin, area, get)
        except (OSError, ValueError) as error:
            # depcache.Refused is a ValueError; a fetch that failed, an OSError.
            return f"no pip wheel: {error}"
        why = _run_steps(without_pip(venv, wheel, area, os.path.join(scripts, "mcp-pip.txt"))
                         + [[os.path.join(venv, "bin", "python"), "-m", "pip", "--version"]], run)
    finally:
        shutil.rmtree(area, ignore_errors=True)
    if why:
        shutil.rmtree(venv, ignore_errors=True)
    return why


def _unpacked(prefix: str, scripts: str, fetch=_fetch, environ=None) -> tuple[str, str]:
    """The announced archive for this machine and this interpreter's Python,
    from the cache front, checked against its announced SHA-256 and unpacked
    into <prefix>/kit: (its wheels folder, with exactly one pip wheel in it,
    '') or ('', why not, and nothing left in <prefix>/kit)."""
    text = (environ if environ is not None else os.environ).get(KIT_ENV, "")
    if not text:
        return "", "no kit was announced"
    if not kit_built():
        return "", NOT_BUILT
    arch = MACHINES.get(platform.machine().lower(), "")
    python = f"{sys.version_info[0]}.{sys.version_info[1]}"
    files = {}
    for name in depcache.LOCK_FILES["pip"]:
        try:
            with open(os.path.join(scripts, name), "rb") as handle:
                files[name] = handle.read(depcache.MAX_LOCK_BYTES + 1)
        except OSError:
            return "", f"no {name}"
    if not arch:
        return "", f"no kit for {platform.machine()}"
    url, sha = announced(text, arch, python, files)
    if not url:
        return "", sha
    kit = os.path.join(prefix, "kit")
    shutil.rmtree(kit, ignore_errors=True)
    os.makedirs(kit)
    archive = os.path.join(prefix, "kit.tar.zst")
    why = ""
    try:
        try:
            got = fetch(url, archive)
        except OSError as error:
            got, why = "", f"{FRONT_DID_NOT_SERVE} ({type(error).__name__})"
        if not why and got != sha:
            why = NOT_THE_ONE
        if not why:
            try:
                with open(archive, "rb") as raw, tarfile.open(fileobj=depcache.zstd_stored_reader(raw), mode="r|") as members:
                    members.extractall(kit, filter="data")
            except (depcache.Refused, tarfile.TarError, OSError) as error:
                why = f"the archive does not unpack ({type(error).__name__})"
    finally:
        try:
            os.remove(archive)
        except OSError:
            pass
    if why:
        shutil.rmtree(kit, ignore_errors=True)
        return "", why
    wheels = os.path.join(kit, "wheels")
    pips = sorted(n for n in os.listdir(wheels) if re.fullmatch(r"pip-[0-9A-Za-z.+!]+-py3-none-any\.whl", n)) if os.path.isdir(wheels) else []
    if len(pips) != 1:
        shutil.rmtree(kit, ignore_errors=True)
        return "", "the archive holds no pip"
    return wheels, ""


def from_cache(prefix: str, scripts: str, run=subprocess.run, fetch=_fetch, environ=None) -> tuple[str, str]:
    """The SDK from the business's sandbox cache: (the interpreter, '') or
    ('', why not). The archive is the one the announcement names for this
    machine's architecture and this interpreter's Python; it is used only if
    its SHA-256 is the announced one. Then a venv without pip, pip run from
    its own wheel in the archive, and `pip install --no-index
    --require-hashes` of mcp-requirements.txt from the archive's wheels: no
    apt, no PyPI."""
    wheels, why = _unpacked(prefix, scripts, fetch, environ)
    if not wheels:
        return "", why
    kit = os.path.dirname(wheels)
    pip = next(n for n in sorted(os.listdir(wheels)) if re.fullmatch(r"pip-[0-9A-Za-z.+!]+-py3-none-any\.whl", n))
    venv, python_path = os.path.join(prefix, "venv"), os.path.join(prefix, "venv", "bin", "python")
    steps = without_pip(venv, os.path.join(wheels, pip), wheels, os.path.join(scripts, "mcp-requirements.txt")) + [[python_path, "-c", _CHECK]]
    why = _run_steps(steps, run)
    shutil.rmtree(kit, ignore_errors=True)
    if why:
        # Half a venv is not left for ensure-mcp.sh's PyPI path to build on.
        shutil.rmtree(venv, ignore_errors=True)
        return "", why
    return python_path, ""


def media_wheels(prefix: str, scripts: str, fetch=None, environ=None) -> tuple[str, str]:
    """The media kit's wheels (media-requirements.txt: Playwright, greenlet)
    from the same archive: (the unpacked wheels folder under
    <prefix>/kit, '') or ('', why not). shell/ensure-media.sh installs them
    with `pip install --no-index --find-links <folder> --require-hashes`,
    each file by its hash as before, and removes the folder after. Every
    wheel the archive holds is one the scan let in by its hash, and pip
    takes only those the media kit's own requirements pin."""
    return _unpacked(prefix, scripts, fetch or _fetch, environ)


def has_sdk() -> bool:
    """Whether this interpreter has the MCP SDK, at MIN_VERSION or later."""
    try:
        version = importlib.metadata.version("mcp")
    except importlib.metadata.PackageNotFoundError:
        return False
    parts = []
    for part in version.split(".")[:2]:
        digits = "".join(c for c in part if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) >= MIN_VERSION


# Why a run has no interpreter for the servers, as a code (work.py's report;
# the Runs ledger's `agent-mcp` line; the shift doctor's `ghosts_tool` check).
WHY_CODES = ("no_script", "timeout", "install")


def why_code(why: str) -> str:
    """The code for interpreter()'s `why`."""
    if why.startswith("no scripts/"):
        return "no_script"
    return "timeout" if why == "TimeoutExpired" else "install"


def interpreter(prefix: str, scripts: str, run=subprocess.run) -> tuple[str, str]:
    """(the interpreter for the servers, '') or ('', why not). `scripts` is the
    directory holding ensure-mcp.sh and mcp-requirements.txt. CACHE_MISS
    says whether the sandbox cache let this run down."""
    global CACHE_MISS
    CACHE_MISS = ""
    if has_sdk():
        return sys.executable or "python3", ""
    found = baked(run)
    if found:
        return found, ""
    script = os.path.join(scripts, "ensure-mcp.sh")
    if not os.path.isfile(script):
        return "", "no scripts/ensure-mcp.sh"
    try:
        # It takes the kit from the sandbox cache first when this run's
        # trusted jobs announced it (KIT_ENV, which it inherits), else PyPI.
        done = run(["bash", script, prefix], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return "", type(error).__name__
    # Its `mcp:` lines (where the SDK came from) go to the run's log.
    for line in (done.stdout or b"").decode("utf-8", "replace").splitlines()[:20]:
        if line.startswith("mcp: "):
            print(line[:300])
            CACHE_MISS = cache_miss(line) or CACHE_MISS
    python = os.path.join(prefix, "venv", "bin", "python")
    if done.returncode != 0 or not os.path.isfile(python):
        return "", " ".join((done.stderr or b"").decode("utf-8", "replace").split())[-200:] or f"exit {done.returncode}"
    return python, ""


def main(argv: list) -> int:
    """`python3 -m agentlib.mcpkit from-cache <prefix>`, from scripts/ (as
    scripts/ensure-mcp.sh runs it): the SDK from the sandbox cache into
    <prefix>/venv, exit 0; or one line why not and exit 1, and ensure-mcp.sh
    installs it from PyPI.

    `python3 -m agentlib.mcpkit venv <dir>` (CI's test venv where python3
    has no ensurepip): `pip_venv`, exit 0; or one line why not and exit 1.

    `python3 -m agentlib.mcpkit media-wheels <prefix>` (shell/ensure-media.sh):
    the media kit's wheels from the same archive into <prefix>/kit, their
    folder on stdout and exit 0; or exit 1, and Playwright comes from PyPI."""
    if len(argv) != 2 or argv[0] not in ("from-cache", "venv", "media-wheels") or not argv[1]:
        print("usage: python3 -m agentlib.mcpkit from-cache <prefix> | venv <dir> | media-wheels <prefix>", file=sys.stderr)
        return 2
    scripts = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if argv[0] == "media-wheels":
        # shell/ensure-media.sh: the folder on stdout, its `media:` line on stderr.
        wheels, why = media_wheels(os.path.abspath(argv[1]), scripts)
        if wheels:
            print(wheels)
            print("media: Playwright's wheels came from the sandbox cache (no PyPI)", file=sys.stderr)
            return 0
        print(f"media: Playwright's wheels not from the sandbox cache ({why}); installing them from PyPI", file=sys.stderr)
        return 1
    if argv[0] == "venv":
        why = pip_venv(os.path.abspath(argv[1]), scripts)
        if why:
            print(f"venv: not made ({why})", file=sys.stderr)
            return 1
        print("venv: made without ensurepip, with pip from its own wheel at mcp-pip.txt's pin")
        return 0
    python, why = from_cache(os.path.abspath(argv[1]), scripts)
    if python:
        print("mcp: the SDK came from the sandbox cache (no apt, no PyPI)")
        return 0
    print(f"mcp: not from the sandbox cache ({why}); installing it from PyPI")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
