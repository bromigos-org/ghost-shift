"""Read-only dependency caches for the sandboxes (docs/caches.md).

What a cache is: the dependency store a repository's lock file names, built
from that lock file alone on the default branch by cache.yml, packed into one
immutable archive and kept by the account broker in the business's own bucket
of the lab's object storage. A sandbox fetches the archive whose key matches
its own lock file (slice 2) instead of downloading the same packages cold.

Here: the cache's key, the checks on a lock file before anything is fetched,
how a store is packed, and the scan the publish step runs over an archive
before the broker is asked to keep it. Two rules above all:

* a cache holds only what the public registries serve: Go modules through
  proxy.golang.org, npm packages from registry.npmjs.org. Never a module or
  package of the business's own GitHub organisation, public or private: a
  cache must not become a way to read another repository of the company;
* nothing in an archive escapes its tree: no absolute or `..` path, no link,
  no device, no setuid file, bounded in size and file count.

Standard library only.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile

LAYOUT = 1                       # how a store is packed; part of every key
MAX_UNPACKED_BYTES = 3 * 1024 ** 3
MAX_FILES = 400_000
MAX_LOCK_BYTES = 8 * 1024 * 1024
MAX_SCANNED_BYTES = 1024 * 1024  # metadata files read whole for the checks
ARCHES = ("amd64", "arm64")
LOCK_FILES = {"go": ("go.mod", "go.sum"), "pnpm": ("pnpm-lock.yaml", "package.json")}
NPM_REGISTRY = "https://registry.npmjs.org/"

# High-precision credential shapes (agentlib/scrub.py's, the ones that do not
# match ordinary words): a match in a cache's metadata refuses it.
_CREDENTIALS = (
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(rb"github_pat_[A-Za-z0-9_]{30,}"),
    re.compile(rb"sk-ant-[A-Za-z0-9_-]{16,}"),
    re.compile(rb"\b(?:sk|rk)_live_[A-Za-z0-9]{16,}"),
    re.compile(rb"\bnpm_[A-Za-z0-9]{36}\b"),
    re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(rb"xox[abpsr]-[A-Za-z0-9-]{10,}"),
)


class Refused(ValueError):
    """A lock file or an archive that is not published, and why (no value
    of what matched)."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def cache_key(ecosystem: str, folder: str, files: dict, toolchain: str, arch: str) -> str:
    """The key: the SHA-256 of the lock files' contents, the toolchain that
    builds the store, the architecture and the packing layout. Any change to
    any of them is another cache; a cache is never changed."""
    if arch not in ARCHES:
        raise Refused(f"arch {arch!r}")
    body = {"layout": LAYOUT, "ecosystem": ecosystem, "dir": folder, "arch": arch, "toolchain": toolchain,
            "files": {name: sha256(files[name]) for name in sorted(files)}}
    return sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _org_patterns(orgs) -> list:
    """What names one of the business's own organisations: a module path
    (github.com/<org>/...), a codeload or git URL, an npm scope of the same
    name. Compared without case."""
    found = []
    for org in orgs:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", org or ""):
            raise Refused("an organisation name that is no name")
        o = re.escape(org.lower())
        found.append(re.compile(rf"(?i)(?:github\.com|codeload\.github\.com|githubusercontent\.com)[/:]{o}(?:/|\b)".encode()))
        found.append(re.compile(rf"(?i)\bgithub:{o}/".encode()))
    return found


def go_toolchain(gomod: bytes) -> str:
    """The Go that downloads the modules: go.mod's `toolchain`, else its
    `go` line, as `go<version>`. A go.mod with neither is refused."""
    text = gomod.decode("utf-8", "replace")
    found = re.search(r"(?m)^toolchain\s+(go[0-9]+\.[0-9]+(?:\.[0-9]+)?)\s*$", text)
    if found:
        return found.group(1)
    found = re.search(r"(?m)^go\s+([0-9]+\.[0-9]+(?:\.[0-9]+)?)\s*$", text)
    if not found:
        raise Refused("go.mod names no Go version")
    version = found.group(1)
    return f"go{version}" if version.count(".") == 2 else f"go{version}.0"


def pnpm_toolchain(package_json: bytes) -> str:
    """The pnpm that fetches the store: package.json's exact `packageManager`
    pin (pnpm@<x.y.z>). Without one the store's layout is unknown: refused."""
    try:
        data = json.loads(package_json.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refused("package.json is not JSON") from None
    pin = data.get("packageManager") if isinstance(data, dict) else None
    found = re.fullmatch(r"pnpm@([0-9]+\.[0-9]+\.[0-9]+)(?:\+sha(?:256|512)\.[0-9a-f]+)?", pin or "")
    if not found:
        raise Refused("package.json has no exact `packageManager: pnpm@x.y.z`")
    return f"pnpm@{found.group(1)}"


def check_lock(ecosystem: str, files: dict, orgs) -> None:
    """Refuse a lock file that could bring in anything but the public
    registries' packages: one that names the business's own organisation,
    and for pnpm, any package not resolved from registry.npmjs.org (a git
    dependency, a tarball URL, another registry)."""
    names = LOCK_FILES.get(ecosystem)
    if names is None:
        raise Refused(f"ecosystem {ecosystem!r}")
    if set(files) != set(names):
        raise Refused(f"{ecosystem} needs exactly {', '.join(names)}")
    for name, data in files.items():
        if len(data) > MAX_LOCK_BYTES:
            raise Refused(f"{name} is larger than {MAX_LOCK_BYTES} bytes")
        for pattern in _org_patterns(orgs):
            if pattern.search(data):
                raise Refused(f"{name} names a module or package of the business's own organisation")
    if ecosystem == "pnpm":
        text = files["pnpm-lock.yaml"].decode("utf-8", "replace")
        for line in text.splitlines():
            stripped = line.strip()
            # A registry package is resolved by its integrity alone; a tarball
            # URL, a git repository or another registry is something else.
            # A workspace's own folders (link:, file:) are not fetched at all.
            for marker in ("tarball:", "repo:", "type: git"):
                if marker in stripped and NPM_REGISTRY not in stripped:
                    raise Refused("pnpm-lock.yaml resolves a package from somewhere other than registry.npmjs.org")
            if re.search(r"(?:git\+|git://|github:|gitlab:|bitbucket:|ssh://)", stripped):
                raise Refused("pnpm-lock.yaml names a git dependency")


def _unescape_go(path: str) -> str:
    """A module cache path back to the module path (`!a` is `A`)."""
    return re.sub(r"!([a-z])", lambda m: m.group(1).upper(), path)


def scan(stream, ecosystem: str, orgs, max_bytes: int = MAX_UNPACKED_BYTES, max_files: int = MAX_FILES) -> dict:
    """Read a store's tar stream (already decompressed) to its end and refuse
    it on the first thing that may not be published. Returns
    {files, unpacked_bytes}."""
    patterns = _org_patterns(orgs)
    files = total = 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            name = member.name
            if name.startswith("/") or name.startswith("\\") or ".." in name.replace("\\", "/").split("/") or "\x00" in name:
                raise Refused("a path outside the archive's tree")
            if member.issym() or member.islnk():
                raise Refused("a link")
            if not (member.isfile() or member.isdir()):
                raise Refused("a device, a pipe or another special file")
            if member.mode & 0o6000:
                raise Refused("a setuid or setgid file")
            files += 1
            total += member.size if member.isfile() else 0
            if files > max_files:
                raise Refused(f"more than {max_files} files")
            if total > max_bytes:
                raise Refused(f"more than {max_bytes} bytes unpacked")
            plain = name[2:] if name.startswith("./") else name
            if ecosystem == "go" and plain.startswith("cache/download/"):
                module = _unescape_go(plain[len("cache/download/"):]).lower()
                if any(module.startswith(f"github.com/{org.lower()}/") for org in orgs):
                    raise Refused("a Go module of the business's own organisation")
            if not member.isfile():
                continue
            metadata = (ecosystem == "go" and plain.endswith((".mod", ".info"))) or (ecosystem == "pnpm" and "/index/" in f"/{plain}" and plain.endswith(".json"))
            if metadata and member.size <= MAX_SCANNED_BYTES:
                data = archive.extractfile(member).read()
                if any(p.search(data) for p in patterns):
                    raise Refused("metadata naming the business's own organisation")
                if any(p.search(data) for p in _CREDENTIALS):
                    raise Refused("metadata holding something shaped like a credential")
    return {"files": files, "unpacked_bytes": total}


def scan_bytes(data: bytes, ecosystem: str, orgs, **limits) -> dict:
    """scan() over an archive already in memory (the tests)."""
    return scan(io.BytesIO(data), ecosystem, orgs, **limits)
