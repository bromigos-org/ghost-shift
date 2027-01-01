"""A company's ghost sandbox, described once and reused (ticket 32;
docs/caches.md, "The company's sandbox snapshot").

The control repository's `sandbox.yml` describes what every ghost sandbox of
the company starts with: the sites it reaches, plain settings for the
writer's tools, the names of the secrets it may be granted (never a value),
pinned tool downloads (one URL and SHA-256 per architecture), and setup
steps. Its canonical form, with the architecture and the week, hashes to a
key (`key`). cache.yml (ecosystem `sandbox`) turns it into one immutable
archive in the company's sandbox cache: the tools unpacked, the setup run,
and `sandbox.json` (`build`). A work run starts from it: the ledgers job
asks the broker which keys are kept (scripts/sandbox_lookup.py), and the
model's job fetches the archive for its machine from the cache front, uses
it only if its SHA-256 is the announced one, and gives the writer's tools
its PATH and settings (`start_from`). A changed description is a new key,
and so is a new week: the lookup then names it `missing`, the run starts
from last week's snapshot if it is kept, and the finish job starts cache.yml
for the new key once (scripts/sandbox_lookup.py rebuild).

What it reuses: the sandbox caches' pipeline (cache.yml's prepare, build,
scan and publish jobs, agentlib/depcache.py's stored packing and scan, the
broker's /v1/cache/lookup, upload and commit, the lab's cache front), as
the MCP kit and the repositories' dependency caches do.

Standard library only at import (the build and scan jobs carry this file and
depcache.py alone); the YAML reader is imported where the description is read.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from datetime import datetime, timezone

from agentlib import depcache

FILE = "sandbox.yml"
ECOSYSTEM = "sandbox"
SCHEMA = 1
# The archive's top folder, and the file in it that says what it is.
TOP = "sandbox"
MANIFEST = "sandbox.json"
ENV = "AGENT_SANDBOX_SNAPSHOT"
OUTPUT = "sandbox_snapshot"
UNPACKS = ("file", "tar.gz")
MAX_TOOLS = 24
MAX_TOOL_BYTES = 512 * 1024 * 1024
MAX_SETUP = 16
SETUP_SECONDS = 1200
FETCH_SECONDS = 600
# Settings the description may not set: the run's own plumbing.
RESERVED = re.compile(r"(PATH|HOME|USER|SHELL|LANG|TERM|CI|TMPDIR|PWD|HTTPS?_PROXY|NO_PROXY|https?_proxy|no_proxy|SSL_CERT_FILE|"
                      r"REQUESTS_CA_BUNDLE|NODE_EXTRA_CA_CERTS|LD_PRELOAD|LD_LIBRARY_PATH|PYTHONPATH|GIT_.*|GH_.*|GITHUB_.*|AGENT_.*|"
                      r"CLAUDE_.*|ANTHROPIC_.*|OPENAI_.*|RUNNER_.*|ACTIONS_.*)")
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_ENV_VALUE = re.compile(r"[^\x00-\x1f\x7f]{0,512}")
_HOST = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
_SECRET = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_TOOL = re.compile(r"[a-z0-9][a-z0-9._-]{0,40}")
_BIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]{0,200}")
_URL = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._~%/+=-]{1,800}")
_HEX = re.compile(r"[0-9a-f]{64}")
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
_FRONT = re.compile(r"http://[a-z0-9.-]{1,200}:[0-9]{1,5}")
_WEEK = re.compile(r"[0-9]{4}-W[0-9]{2}")
MACHINES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


class Refused(ValueError):
    """The description, or what was built from it, may not be used."""


# ----------------------------------------------------------- the description

def parse(text: str) -> dict:
    """sandbox.yml read strictly into its canonical form:
    {hosts, env, secrets, tools: {name: {unpack, bin, amd64, arm64}}, setup}.
    Anything outside it is refused with why."""
    from agentlib import miniyaml

    try:
        data = miniyaml.loads(text)
    except miniyaml.YamlError as error:
        raise Refused(f"{FILE}: {error}") from None
    return check(data if data is not None else {})


def check(data) -> dict:
    """The canonical description from a parsed mapping (see `parse`)."""
    if not isinstance(data, dict) or set(data) - {"hosts", "env", "secrets", "tools", "setup"}:
        raise Refused(f"{FILE}: only hosts, env, secrets, tools and setup")
    hosts = data.get("hosts") or []
    if not isinstance(hosts, list) or not all(isinstance(h, str) and _HOST.fullmatch(h) for h in hosts) or len(hosts) > 64:
        raise Refused(f"{FILE}: hosts are site names (registry.npmjs.org), at most 64")
    env = data.get("env") or {}
    if not isinstance(env, dict) or len(env) > 32:
        raise Refused(f"{FILE}: env is a mapping of at most 32 settings")
    for name, value in env.items():
        if not _ENV_NAME.fullmatch(str(name)) or RESERVED.fullmatch(str(name)):
            raise Refused(f"{FILE}: env {str(name)[:40]!r} is not a setting the description may set")
        if not isinstance(value, (str, int, bool)) or not _ENV_VALUE.fullmatch(str(value)):
            raise Refused(f"{FILE}: env {name} is a plain value on one line")
    secrets = data.get("secrets") or []
    if not isinstance(secrets, list) or not all(isinstance(s, str) and _SECRET.fullmatch(s) for s in secrets) or len(secrets) > 32:
        raise Refused(f"{FILE}: secrets are names only (NPM_TOKEN), never a value")
    tools = data.get("tools") or {}
    if not isinstance(tools, dict) or len(tools) > MAX_TOOLS:
        raise Refused(f"{FILE}: tools is a mapping of at most {MAX_TOOLS}, by name")
    canonical_tools = {}
    for name, tool in tools.items():
        if not _TOOL.fullmatch(str(name)) or not isinstance(tool, dict) or set(tool) - {"unpack", "bin", "amd64", "arm64"}:
            raise Refused(f"{FILE}: tool {str(name)[:40]!r}: unpack, bin, amd64, arm64")
        unpack = tool.get("unpack", "file")
        if unpack not in UNPACKS:
            raise Refused(f"{FILE}: tool {name}: unpack is file or tar.gz")
        bins = tool.get("bin") or ([] if unpack == "tar.gz" else [str(name)])
        bins = [bins] if isinstance(bins, str) else bins
        if not isinstance(bins, list) or not bins or not all(isinstance(b, str) and _BIN.fullmatch(b) and ".." not in b.split("/") for b in bins):
            raise Refused(f"{FILE}: tool {name}: bin names the folders or files inside it to put on PATH")
        entry = {"unpack": unpack, "bin": bins}
        for arch in depcache.ARCHES:
            pin = tool.get(arch)
            if pin is None:
                continue
            if not isinstance(pin, dict) or set(pin) != {"url", "sha256"} or not _URL.fullmatch(str(pin["url"])) or not _HEX.fullmatch(str(pin["sha256"])):
                raise Refused(f"{FILE}: tool {name}: {arch} is a url (https) and its sha256")
            entry[arch] = {"url": pin["url"], "sha256": pin["sha256"]}
        if not any(arch in entry for arch in depcache.ARCHES):
            raise Refused(f"{FILE}: tool {name}: a download for amd64 or arm64")
        canonical_tools[str(name)] = entry
    setup = data.get("setup") or []
    if not isinstance(setup, list) or len(setup) > MAX_SETUP or not all(isinstance(s, str) and 0 < len(s) <= 1000 and "\n" not in s for s in setup):
        raise Refused(f"{FILE}: setup is at most {MAX_SETUP} one-line commands")
    return {"hosts": sorted(set(hosts)), "env": {str(k): str(v).lower() if isinstance(v, bool) else str(v) for k, v in sorted(env.items())},
            "secrets": sorted(set(secrets)), "tools": dict(sorted(canonical_tools.items())), "setup": list(setup)}


def for_arch(description: dict, arch: str) -> dict:
    """What one architecture's snapshot is built from: the tools that have a
    download for it, with only that download."""
    tools = {name: {"unpack": t["unpack"], "bin": t["bin"], **t[arch]} for name, t in description["tools"].items() if arch in t}
    return {**{k: description[k] for k in ("hosts", "env", "secrets", "setup")}, "tools": tools}


def week(now: datetime | None = None) -> str:
    """The ISO week, part of every key: a snapshot is rebuilt about weekly."""
    year, number, _day = (now or datetime.now(timezone.utc)).isocalendar()
    return f"{year}-W{number:02d}"


def key(description: dict, arch: str, when: str) -> str:
    """The snapshot's key: the description for this architecture, the week,
    the packing layout and this module's schema. Any change is another key."""
    if arch not in depcache.ARCHES or not _WEEK.fullmatch(when):
        raise Refused("an architecture and a week")
    material = {"schema": SCHEMA, "layout": depcache.LAYOUT, "arch": arch, "week": when, "description": for_arch(description, arch)}
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def toolchain(when: str) -> str:
    """The manifest's `toolchain` (the broker's pattern: letters, digits, @._+-)."""
    return f"sandbox@{when}"


def read(path: str) -> dict | None:
    """The control repository's description, or None when it has none."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read(depcache.MAX_LOCK_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(text) > depcache.MAX_LOCK_BYTES:
        raise Refused(f"{FILE} is too large")
    return parse(text)


# ------------------------------------------------------------- the build

def _get(url: str, limit: int = MAX_TOOL_BYTES) -> bytes:
    import urllib.request

    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "agents-sandbox"}), timeout=300) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise Refused(f"{url} is larger than a tool may be")
    return data


def flatten_links(root: str) -> None:
    """A link inside the snapshot becomes a copy of the file it names, when
    that file is inside the snapshot; any other link is refused (the scan and
    the packing take no link)."""
    real_root = os.path.realpath(root)
    for folder, dirs, names in os.walk(root):
        for name in list(dirs) + names:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                continue
            target = os.path.realpath(path)
            if not target.startswith(real_root + os.sep) or not os.path.isfile(target):
                raise Refused(f"a link out of the snapshot, or to a folder: {os.path.relpath(path, root)}")
            os.remove(path)
            shutil.copy2(target, path)


def build(description: dict, arch: str, when: str, into: str, get=None, run=None, env: dict | None = None) -> str:
    """The snapshot for `arch`, built in `into/sandbox`: each tool downloaded
    and used only if its SHA-256 is the pinned one, unpacked into
    tools/<name>; the setup steps run there with no credential; then
    sandbox.json. Returns the folder's path."""
    get, run = get or _get, run or subprocess.run
    top = os.path.join(into, TOP)
    os.makedirs(os.path.join(top, "tools"), exist_ok=False)
    wanted = for_arch(description, arch)
    path = []
    for name, tool in wanted["tools"].items():
        data = get(tool["url"])
        if hashlib.sha256(data).hexdigest() != tool["sha256"]:
            raise Refused(f"tool {name}: the download does not match its pinned SHA-256")
        place = os.path.join(top, "tools", name)
        os.makedirs(place)
        if tool["unpack"] == "file":
            target = os.path.join(place, tool["bin"][0].rsplit("/", 1)[-1])
            with open(target, "wb") as handle:
                handle.write(data)
            os.chmod(target, 0o755)
            path.append(f"tools/{name}")
        else:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                archive.extractall(place, filter="data")
            for entry in tool["bin"]:
                where = os.path.join(place, entry)
                if not os.path.exists(where):
                    raise Refused(f"tool {name}: it holds no {entry}")
                # A folder goes on PATH as it is; a file, by the folder it is in.
                folder = entry if os.path.isdir(where) else os.path.dirname(entry)
                path.append(f"tools/{name}/{folder}".rstrip("/"))
    steps_env = {k: v for k, v in (env or {}).items()}
    steps_env.update(wanted["env"])
    steps_env.update(SANDBOX=top, PATH=":".join([os.path.join(top, p) for p in dict.fromkeys(path)] + [steps_env.get("PATH", "/usr/bin:/bin")]))
    for step in wanted["setup"]:
        run(["bash", "-euo", "pipefail", "-c", step], cwd=top, env=steps_env, check=True, timeout=SETUP_SECONDS)
    flatten_links(top)
    with open(os.path.join(top, MANIFEST), "w", encoding="utf-8") as handle:
        json.dump({"schema": SCHEMA, "arch": arch, "week": when, "key": key(description, arch, when), "path": list(dict.fromkeys(path)),
                   "env": wanted["env"], "hosts": wanted["hosts"], "secrets": wanted["secrets"]}, handle, sort_keys=True)
    return top


def check_built(manifest: dict, plan_key: str) -> None:
    """The scan's check of sandbox.json, read from the archive: it names the
    plan's key, and its PATH entries stay inside the snapshot."""
    if not isinstance(manifest, dict) or manifest.get("key") != plan_key or manifest.get("schema") != SCHEMA:
        raise Refused(f"{MANIFEST} is not this snapshot's")
    paths = manifest.get("path")
    if not isinstance(paths, list) or not all(isinstance(p, str) and _BIN.fullmatch(p) and ".." not in p.split("/") for p in paths):
        raise Refused(f"{MANIFEST}: its PATH leaves the snapshot")
    try:
        check({"env": manifest.get("env") or {}, "hosts": manifest.get("hosts") or [], "secrets": manifest.get("secrets") or []})
    except Refused as refused:
        raise Refused(f"{MANIFEST}: {refused}") from None


# ------------------------------------------------- the lookup and the run

def entries(description: dict, now: datetime | None = None) -> list:
    """(arch, week, key) for each architecture, this week's and last week's:
    a run starts from last week's while this week's is built."""
    from datetime import timedelta

    now = now or datetime.now(timezone.utc)
    weeks = [week(now), week(now - timedelta(days=7))]
    return [(arch, when, key(description, arch, when)) for arch in depcache.ARCHES for when in weeks]


def announcement(repo: str, front: str, found: list, missing: list) -> str:
    """The ledgers job's output `sandbox_snapshot`: one line of JSON."""
    return json.dumps({"repo": repo, "front": front, "found": found, "missing": missing}, separators=(",", ":"), sort_keys=True)


def plan(found: list, wanted: list) -> tuple[list, list]:
    """From the broker's kept keys: (found, missing). Found: per
    architecture, this week's snapshot if kept, else last week's. Missing:
    this week's key wherever it is not kept, for the finish job to build."""
    kept = {(f["arch"], f["key"]): f for f in found}
    out, missing = [], []
    for arch in depcache.ARCHES:
        mine = [(when, k) for a, when, k in wanted if a == arch]
        if not mine:
            continue
        current = mine[0]
        if (arch, current[1]) not in kept:
            missing.append({"arch": arch, "key": current[1]})
        for when, k in mine:
            if (arch, k) in kept:
                out.append({"arch": arch, "week": when, "key": k, "sha256": kept[(arch, k)]["sha256"]})
                break
    return out, missing


def read_announcement(text: str) -> dict | None:
    """The `sandbox_snapshot` output read strictly, or None."""
    try:
        data = json.loads(text or "")
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"repo", "front", "found", "missing"}:
        return None
    if not isinstance(data["repo"], str) or not _REPO.fullmatch(data["repo"]) or data["repo"] in (".", "..") \
            or not isinstance(data["front"], str) or not _FRONT.fullmatch(data["front"]):
        return None
    if not isinstance(data["found"], list) or not isinstance(data["missing"], list) or len(data["found"]) > 4 or len(data["missing"]) > 4:
        return None
    for entry in data["found"] + data["missing"]:
        if not isinstance(entry, dict) or entry.get("arch") not in depcache.ARCHES or not isinstance(entry.get("key"), str) or not _HEX.fullmatch(entry["key"]):
            return None
    for entry in data["found"]:
        if not isinstance(entry.get("sha256"), str) or not _HEX.fullmatch(entry["sha256"]):
            return None
    return data


def _fetch(url: str, path: str, timeout: float = FETCH_SECONDS) -> str:
    """The archive at `url` (the cache front, inside the lab: no proxy) into `path`; its SHA-256."""
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    digest, size = hashlib.sha256(), 0
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "agent-sandbox"}), timeout=timeout) as response, open(path, "wb") as handle:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            size += len(chunk)
            if size > depcache.MAX_ARCHIVE_BYTES:
                raise OSError("the archive is larger than a cache can be")
            digest.update(chunk)
            handle.write(chunk)
    return digest.hexdigest()


def start_from(text: str, root: str, machine: str = "", base_path: str = "", fetch=None) -> tuple[dict, list]:
    """(the environment the writer's tools get, lines for the run's log).
    The snapshot the announcement names for this machine is fetched from the
    front, used only if its SHA-256 is the announced one, unpacked into
    `root`, and its sandbox.json read: its tools' folders go first on PATH,
    and its settings are added. Anything less is a line, and the run starts
    as before."""
    import platform
    import urllib.error

    fetch = fetch or _fetch
    if not text:
        return {}, ["sandbox: no snapshot announced (no sandbox.yml, or no broker); the sandbox starts as before"]
    data = read_announcement(text)
    if data is None:
        return {}, ["sandbox: the announcement is not one; the sandbox starts as before"]
    arch = MACHINES.get((machine or platform.machine()).lower(), "")
    lines = [f"sandbox: this week's snapshot for {e['arch']} is not built yet; the finish job starts its build"
             for e in data["missing"] if e["arch"] == arch]
    entry = next((e for e in data["found"] if e["arch"] == arch), None)
    if entry is None:
        return {}, lines + [f"sandbox: no snapshot kept for {arch or machine or 'this machine'}; the sandbox starts as before"]
    url = f"{data['front']}/{data['repo']}/{ECOSYSTEM}/{arch}/{entry['key']}/{entry['sha256']}.tar.zst"
    os.makedirs(root, exist_ok=True)
    archive = os.path.join(root, f"snapshot-{entry['key'][:16]}.tar.zst")
    why = ""
    try:
        try:
            got = fetch(url, archive)
        except urllib.error.HTTPError as error:
            got, why = "", f"the cache front refused it ({error.code})"
        except OSError as error:
            got, why = "", f"the cache front did not answer ({type(error).__name__})"
        if not why and got != entry["sha256"]:
            why = "the archive is not the one announced"
        if not why:
            try:
                with open(archive, "rb") as raw, tarfile.open(fileobj=depcache.zstd_stored_reader(raw), mode="r|") as members:
                    members.extractall(root, filter="data")
                with open(os.path.join(root, TOP, MANIFEST), encoding="utf-8") as handle:
                    manifest = json.load(handle)
                check_built(manifest, entry["key"])
            except (Refused, depcache.Refused, tarfile.TarError, OSError, ValueError, EOFError) as error:
                why = f"the snapshot does not unpack ({type(error).__name__})"
    finally:
        try:
            os.remove(archive)
        except OSError:
            pass
    if why:
        shutil.rmtree(os.path.join(root, TOP), ignore_errors=True)
        return {}, lines + [f"sandbox: not from the snapshot ({why}); the sandbox starts as before"]
    top = os.path.join(root, TOP)
    env = dict(manifest["env"])
    env["PATH"] = ":".join([os.path.join(top, p) for p in manifest["path"]] + [base_path or os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")])
    env["AGENT_SANDBOX"] = top
    return env, lines + [f"sandbox: started from the company's snapshot ({entry['week']}, {arch}, key {entry['key'][:12]}): "
                         f"{len(manifest['path'])} tool folder(s) on PATH, {len(manifest['env'])} setting(s)"]
