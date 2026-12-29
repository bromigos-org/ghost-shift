"""A repository's dependency caches in a work run (docs/caches.md, "A
repository's caches in a run").

A repository that lists caches in projects.yml (`cache:`, go or pnpm) has
its dependency store built by cache.yml from its lock files and kept by the
account broker (agentlib/depcache.py, broker/cache.py). A work run starts
from that prepared store instead of downloading the same packages cold.
Here, the first part of that: which archives a run may use.

1. The prepare job, which holds the clone, works out the keys of the
   repository's caches at the run's base commit (`ask_from_clone`): the
   lock files read straight from the clone's objects (no checkout, no
   filters), the checks cache.yml makes on them, and the same key
   (`depcache.cache_key`), for each architecture the model's job may run
   on. Its output `repo_cache_ask` is one line of JSON: names and hashes
   only.
2. The `cachelookup` job (environment `agents`, no GitHub token, nothing of
   the repository on its machine) asks the broker which of those keys are
   kept (`POST /v1/cache/lookup`, scripts/repo_cache_lookup.py) and
   announces them, with their archives' SHA-256 and the business's cache
   front, as its output `repo_cache`: what is kept (`found`), and what is
   not (`missing`: a key that was never built, or a lock file that changed
   since the last build).

Neither ever fails the run: anything less is a line in the log, and the run
downloads its dependencies as before.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tarfile

from agentlib import depcache

ASK_OUTPUT = "repo_cache_ask"
OUTPUT = "repo_cache"
# The ecosystems a repository's `cache:` may name (projects.yml), each a
# lookup of its own at the broker.
ECOSYSTEMS = ("go", "pnpm")
# projects.yml allows four caches, on at most two architectures; the
# broker's limit per lookup is 16.
MAX_ENTRIES = 8
MAX_ASK_CHARS = 8192
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_DIR_RE = re.compile(r"\.|[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*")
_HEX_RE = re.compile(r"[0-9a-f]{64}")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_FRONT_RE = re.compile(r"http://[a-z0-9.-]{1,200}:[0-9]{1,5}")


class NotDone(Exception):
    """Why nothing is announced; for the run's log, never a token."""


def arches_for(arch: str) -> tuple:
    """The architectures the model's job may run on: both for a repository
    that is `arch: any`, else its one."""
    if arch == "any":
        return depcache.ARCHES
    return (arch,) if arch in depcache.ARCHES else ()


def _git_env() -> dict:
    return {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "HOME": os.devnull, "LANG": "C.UTF-8"}


def read_blob(clone: str, commit: str, path: str, run=subprocess.run) -> bytes | None:
    """The bytes of `path` at `commit` in the clone, read from its objects
    (`git cat-file blob`: no checkout, no attributes, no filters, so exactly
    the bytes cache.yml reads through the API); None when there is no such
    file. Refused when it is larger than a lock file may be."""
    if not _COMMIT_RE.fullmatch(commit or ""):
        raise depcache.Refused("no base commit")
    spec = f"{commit}:{path}"
    base = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-C", clone]
    size = run(base + ["cat-file", "-s", spec], capture_output=True, env=_git_env())
    if size.returncode != 0:
        return None
    try:
        if int(size.stdout.strip() or b"0") > depcache.MAX_LOCK_BYTES:
            raise depcache.Refused(f"{path} is larger than {depcache.MAX_LOCK_BYTES} bytes")
    except ValueError:
        return None
    blob = run(base + ["cat-file", "blob", spec], capture_output=True, env=_git_env())
    return blob.stdout if blob.returncode == 0 else None


def toolchain(ecosystem: str, files: dict) -> str:
    return depcache.go_toolchain(files["go.mod"]) if ecosystem == "go" else depcache.pnpm_toolchain(files["package.json"])


def wanted(caches, arches, read, orgs) -> tuple[list, list]:
    """([{ecosystem, dir, arch, key}], [{ecosystem, dir, why}]): the keys of
    the repository's caches as cache.yml works them out (its `prepare`
    step), from the lock files `read(path)` gives; and the caches whose lock
    files are missing or refused by the same checks, with why."""
    entries, refused = [], []
    for ecosystem, folder in caches:
        if ecosystem not in ECOSYSTEMS:
            continue
        try:
            files = {}
            for name in depcache.LOCK_FILES[ecosystem]:
                where = name if folder == "." else f"{folder}/{name}"
                data = read(where)
                if data is None:
                    raise depcache.Refused(f"there is no {where}")
                files[name] = data
            depcache.check_lock(ecosystem, files, orgs)
            chain = toolchain(ecosystem, files)
            for arch in arches:
                entries.append({"ecosystem": ecosystem, "dir": folder, "arch": arch, "key": depcache.cache_key(ecosystem, folder, files, chain, arch)})
        except depcache.Refused as why:
            refused.append({"ecosystem": ecosystem, "dir": folder, "why": str(why)[:200]})
    return entries[:MAX_ENTRIES], refused


def ask_from_clone(repo: str, caches, arch: str, clone: str, commit: str, orgs, run=subprocess.run) -> str:
    """The prepare job's output `repo_cache_ask`: one line of JSON, or ""
    when the repository lists no cache (nothing to ask)."""
    caches = tuple(c for c in caches if c[0] in ECOSYSTEMS)
    if not caches or not arches_for(arch):
        return ""
    entries, refused = wanted(caches, arches_for(arch), lambda path: read_blob(clone, commit, path, run=run), orgs)
    return json.dumps({"repo": repo, "commit": commit, "entries": entries, "refused": refused}, separators=(",", ":"), sort_keys=True)


def checked_ask(text: str) -> dict:
    """The ask as the lookup job takes it from the prepare job's output:
    read strictly, names and hashes only. Raises NotDone."""
    if not text:
        raise NotDone("the repository lists no cache in projects.yml")
    if len(text) > MAX_ASK_CHARS:
        raise NotDone("the ask is larger than one can be")
    try:
        data = json.loads(text)
    except ValueError:
        raise NotDone("the ask is not JSON") from None
    if not isinstance(data, dict) or set(data) != {"repo", "commit", "entries", "refused"}:
        raise NotDone("the ask is not one")
    repo, commit, entries, refused = data["repo"], data["commit"], data["entries"], data["refused"]
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo) or repo in (".", "..") or not isinstance(commit, str) \
            or not _COMMIT_RE.fullmatch(commit) or not isinstance(entries, list) or not isinstance(refused, list) or len(entries) > MAX_ENTRIES:
        raise NotDone("the ask is not one")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"ecosystem", "dir", "arch", "key"} or entry["ecosystem"] not in ECOSYSTEMS \
                or not isinstance(entry["dir"], str) or not _DIR_RE.fullmatch(entry["dir"]) or ".." in entry["dir"].split("/") \
                or entry["arch"] not in depcache.ARCHES or not isinstance(entry["key"], str) or not _HEX_RE.fullmatch(entry["key"]):
            raise NotDone("the ask names an entry that is not one")
        seen.add((entry["ecosystem"], entry["dir"], entry["arch"]))
    if len(seen) != len(entries):
        raise NotDone("the ask names an entry twice")
    clean_refused = []
    for entry in refused[:MAX_ENTRIES]:
        if isinstance(entry, dict) and entry.get("ecosystem") in ECOSYSTEMS and isinstance(entry.get("dir"), str) and _DIR_RE.fullmatch(entry["dir"]):
            clean_refused.append({"ecosystem": entry["ecosystem"], "dir": entry["dir"], "why": str(entry.get("why", ""))[:200]})
    return {"repo": repo, "commit": commit, "entries": entries, "refused": clean_refused}


def found_in(answer: dict, asked: list) -> list:
    """The asked entries the broker's answer says are kept, each with its
    archive's SHA-256 and size; anything it names that was not asked is
    left out."""
    if not isinstance(answer, dict) or not isinstance(answer.get("found"), list):
        return []
    kept = {}
    for entry in answer["found"]:
        if not isinstance(entry, dict):
            continue
        sha, size = entry.get("sha256"), entry.get("bytes")
        if isinstance(sha, str) and _HEX_RE.fullmatch(sha) and isinstance(size, int) and not isinstance(size, bool) and 0 < size <= depcache.MAX_ARCHIVE_BYTES:
            kept[(entry.get("arch"), entry.get("key"))] = (sha, size)
    found = []
    for entry in asked:
        hit = kept.get((entry["arch"], entry["key"]))
        if hit:
            found.append({**entry, "sha256": hit[0], "bytes": hit[1]})
    return found


def announcement(repo: str, front: str, commit: str, found: list, missing: list, refused: list) -> str:
    """The lookup job's output `repo_cache`: one line of JSON."""
    return json.dumps({"repo": repo, "front": front, "commit": commit, "found": found, "missing": missing, "refused": refused},
                      separators=(",", ":"), sort_keys=True)


def read_announcement(text: str) -> dict | None:
    """The `repo_cache` output read strictly, or None when it is not one."""
    try:
        data = json.loads(text or "")
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"repo", "front", "commit", "found", "missing", "refused"}:
        return None
    repo, front, commit = data["repo"], data["front"], data["commit"]
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo) or repo in (".", "..") or not isinstance(front, str) or not _FRONT_RE.fullmatch(front) \
            or not isinstance(commit, str) or not _COMMIT_RE.fullmatch(commit):
        return None
    for name in ("found", "missing", "refused"):
        if not isinstance(data[name], list) or len(data[name]) > MAX_ENTRIES:
            return None
    for entry in data["found"] + data["missing"]:
        if not isinstance(entry, dict) or entry.get("ecosystem") not in ECOSYSTEMS or entry.get("arch") not in depcache.ARCHES \
                or not isinstance(entry.get("dir"), str) or not _DIR_RE.fullmatch(entry["dir"]) or ".." in entry["dir"].split("/") \
                or not isinstance(entry.get("key"), str) or not _HEX_RE.fullmatch(entry["key"]):
            return None
    for entry in data["found"]:
        if not isinstance(entry.get("sha256"), str) or not _HEX_RE.fullmatch(entry["sha256"]) or not isinstance(entry.get("bytes"), int):
            return None
    return data


# --------------------------------------------------- part 2: start from it

# The model's job reads the lookup job's announcement from this variable
# (work.yml's run step) and starts from the archives it names for its own
# machine (`start_from`).
ENV = "AGENT_REPO_CACHE"
# How the cache let a run down when it named an archive for the run's
# machine: for the Runs ledger's `agent-repo-cache` line and the shift
# doctor's `repo_cache` check, as mcpkit's CACHE_MISS_CODES for the MCP kit.
MISS_CODES = ("refused", "unreachable", "hash", "unpack")
MACHINES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
FETCH_SECONDS = 600


def archives_for(data: dict, arch: str) -> list:
    """[(entry, url)]: the announced archives for this machine's architecture,
    at the path the lab's front serves
    (`<front>/<repo>/<ecosystem>/<arch>/<key>/<sha256>.tar.zst`)."""
    return [(entry, f"{data['front']}/{data['repo']}/{entry['ecosystem']}/{arch}/{entry['key']}/{entry['sha256']}.tar.zst")
            for entry in data["found"] if entry["arch"] == arch]


def _fetch(url: str, path: str, timeout: float = FETCH_SECONDS) -> str:
    """The archive at `url` (the cache front, inside the lab: no proxy) into
    `path`; its SHA-256. An HTTP error is `refused`, no answer `unreachable`."""
    import hashlib
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    digest, size = hashlib.sha256(), 0
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "agent-repo-cache"}), timeout=timeout) as response, open(path, "wb") as handle:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            size += len(chunk)
            if size > depcache.MAX_ARCHIVE_BYTES:
                raise OSError("the archive is larger than a cache can be")
            digest.update(chunk)
            handle.write(chunk)
    return digest.hexdigest()


def _unpack(archive: str, into: str) -> None:
    with open(archive, "rb") as raw, tarfile.open(fileobj=depcache.zstd_stored_reader(raw), mode="r|") as members:
        # `data`: no absolute or `..` path, no link out of the tree, no device,
        # no setuid bit (the scan refused those before the broker kept it).
        members.extractall(into, filter="data")


def env_for(ecosystem: str, store: str) -> dict:
    """What the writer's tools read the store from: Go's module cache
    (its `cache/download`, which go reads before any proxy), pnpm's store."""
    if ecosystem == "go":
        return {"GOMODCACHE": store}
    return {"npm_config_store_dir": store, "pnpm_config_store_dir": store}


def start_from(text: str, root: str, machine: str = "", fetch=None) -> tuple[dict, list, str]:
    """(the environment the writer's tools get, lines for the run's log, the
    miss code or ""). Each archive the announcement names for this machine
    is fetched from the front and used only if its SHA-256 is the announced
    one; then unpacked into `root/<ecosystem>`. Anything less is a line and
    the run downloads that ecosystem as before. The miss code says how the
    cache let the run down when it named an archive for this machine:
    `refused` (the front answered with an error), `unreachable`, `hash`,
    `unpack`; a run with nothing announced for it is not one."""
    import platform
    import shutil
    import urllib.error

    fetch = fetch or _fetch
    if not text:
        return {}, ["repo-cache: none announced (no cache listed, or no broker); dependencies download as before"], ""
    data = read_announcement(text)
    if data is None:
        return {}, ["repo-cache: the announcement is not one; dependencies download as before"], ""
    arch = MACHINES.get((machine or platform.machine()).lower(), "")
    wanted = archives_for(data, arch) if arch else []
    lines = [f"repo-cache: {e['ecosystem']} in {e['dir']} is not kept for {e['arch']} yet; it downloads as before"
             for e in data["missing"] if e["arch"] == arch]
    if not wanted:
        return {}, lines or [f"repo-cache: nothing kept for {arch or machine or 'this machine'}; dependencies download as before"], ""
    env, miss, used = {}, "", []
    os.makedirs(root, exist_ok=True)
    for entry, url in wanted:
        store = os.path.join(root, entry["ecosystem"])
        archive = os.path.join(root, f"{entry['ecosystem']}-{entry['key'][:16]}.tar.zst")
        why = code = ""
        try:
            try:
                got = fetch(url, archive)
            except urllib.error.HTTPError as error:
                got, why, code = "", f"the cache front refused it ({error.code})", "refused"
            except OSError as error:
                got, why, code = "", f"the cache front did not answer ({type(error).__name__})", "unreachable"
            if not why and got != entry["sha256"]:
                why, code = "the archive is not the one announced", "hash"
            if not why:
                try:
                    os.makedirs(store, exist_ok=True)
                    _unpack(archive, store)
                except (depcache.Refused, tarfile.TarError, OSError, ValueError, EOFError) as error:
                    why, code = f"the archive does not unpack ({type(error).__name__})", "unpack"
        finally:
            try:
                os.remove(archive)
            except OSError:
                pass
        if why:
            if not any(e["ecosystem"] == entry["ecosystem"] for e in used):
                # Half a store is not left for the tools to read.
                shutil.rmtree(store, ignore_errors=True)
            miss = miss or code
            lines.append(f"repo-cache: {entry['ecosystem']} in {entry['dir']} not from the sandbox cache ({why}); it downloads as before")
            continue
        env.update(env_for(entry["ecosystem"], store))
        used.append(entry)
        lines.append(f"repo-cache: {entry['ecosystem']} in {entry['dir']} came from the sandbox cache ({entry['bytes']} bytes, {arch})")
    return env, lines, miss
