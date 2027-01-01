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
  proxy.golang.org, npm packages from registry.npmjs.org, and the engine's
  own pinned wheels (its MCP kit, `pip`) from PyPI. Never a module or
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
import os
import re
import tarfile
import urllib.parse

LAYOUT = 2                       # how a store is packed (2: a tar in stored zstd frames); part of every key
MAX_UNPACKED_BYTES = 3 * 1024 ** 3
MAX_FILES = 400_000
# A stored archive: the files, and at most a header and its padding each.
MAX_ARCHIVE_BYTES = MAX_UNPACKED_BYTES + MAX_FILES * 1536
MAX_LOCK_BYTES = 8 * 1024 * 1024
MAX_SCANNED_BYTES = 1024 * 1024  # metadata files read whole for the checks
ARCHES = ("amd64", "arm64")
LOCK_FILES = {"go": ("go.mod", "go.sum"), "pnpm": ("pnpm-lock.yaml", "package.json"),
              # The engine's own MCP kit (docs/caches.md, "The MCP kit"): the SDK's
              # pinned wheels and the pip that installs them, from the control
              # repository's own scripts/, never a target repository's. With
              # them the media kit's Playwright and greenlet
              # (media-requirements.txt, a copy of shell/requirements.txt: the
              # tests hold the two equal), which shell/ensure-media.sh installs
              # from the same archive.
              "pip": ("mcp-requirements.txt", "mcp-pip.txt", "media-requirements.txt")}
NPM_REGISTRY = "https://registry.npmjs.org/"
PIP_DIR = "scripts"
PYPI = "https://pypi.org/"
PYPI_FILES = "https://files.pythonhosted.org/"
# The Python versions a lookup asks for (the kit's wheels differ by version;
# a sandbox installs the one for its own python3). mcp-requirements.txt is
# for 3.10 and up.
PIP_PYTHONS = ("3.10", "3.11", "3.12", "3.13", "3.14")
PIP_MACHINES = {"amd64": "x86_64", "arm64": "aarch64"}
# The newest glibc a wheel may need: Ubuntu 22.04's. GitHub's runner image
# (the lanes' and the shells') is that or newer.
PIP_GLIBC = (2, 35)
_PYTHON_RE = re.compile(r"3\.(?:1[0-9]|[2-9][0-9])")
_PIP_SPEC_RE = re.compile(r"([A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?)==([0-9][A-Za-z0-9.+!]{0,40})(?:\s*;\s*([A-Za-z0-9_.'\" <>=!~()]{1,400}))?")
_PIP_HASH_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_WHEEL_RE = re.compile(r"wheels/([A-Za-z0-9_.+!-]{1,200}\.whl)")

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


def pip_requirements(data: bytes) -> list:
    """A hash-pinned requirements file (pip install --require-hashes), read
    strictly: [{name, version, marker, hashes}]. Only `name==version`, an
    optional environment marker and its `--hash=sha256:` lines: no option,
    no URL, no path, no other index. Anything else is refused."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("a requirements file that is not UTF-8") from None
    logical, current = [], ""
    for line in text.splitlines():
        stripped = line.strip()
        if not current and (not stripped or stripped.startswith("#")):
            continue
        if stripped.endswith("\\"):
            current += stripped[:-1] + " "
            continue
        logical.append(current + stripped)
        current = ""
    if current.strip():
        logical.append(current)
    found = []
    for line in logical:
        hashes = _PIP_HASH_RE.findall(line)
        spec = _PIP_HASH_RE.sub(" ", line).strip()
        match = _PIP_SPEC_RE.fullmatch(spec)
        if match is None or not hashes:
            raise Refused("a requirements line that is not `name==version [; marker]` with its --hash lines")
        found.append({"name": match.group(1).lower().replace("_", "-"), "version": match.group(2), "marker": (match.group(3) or "").strip(),
                      "hashes": tuple(hashes)})
    if not found:
        raise Refused("a requirements file with no requirement")
    return found


def pip_hashes(files: dict) -> set:
    """Every SHA-256 the kit's files pin: the only wheels it may hold."""
    return {h for name in LOCK_FILES["pip"] for entry in pip_requirements(files[name]) for h in entry["hashes"]}


def pip_toolchain(python: str) -> str:
    """The Python the kit's wheels are for, as `python3.N`."""
    if not isinstance(python, str) or not _PYTHON_RE.fullmatch(python):
        raise Refused(f"python {str(python)[:10]!r} (3.N)")
    return f"python{python}"


def pip_key(files: dict, python: str, arch: str) -> str:
    """The kit's key: its files, the Python version, the architecture."""
    return cache_key("pip", PIP_DIR, files, pip_toolchain(python), arch)


def pip_wheel(pin: bytes, into: str, get) -> str:
    """pip's own wheel at `pin`'s version (mcp-pip.txt), from PyPI, checked
    against the pin's hash; its path in `into`. `get(url, limit)` fetches
    (at most `limit` bytes, else Refused): this module itself does no
    network. cache.yml keeps the wheel in the MCP kit; CI's test venv runs
    it where python3 has no ensurepip (agentlib/mcpkit.py `pip_venv`)."""
    entry = pip_requirements(pin)[0]
    about = json.loads(get(f"{PYPI}pypi/pip/{urllib.parse.quote(entry['version'])}/json", 8 * 1024 * 1024))
    wanted = next((u for u in about.get("urls", []) if isinstance(u, dict) and str(u.get("filename", "")).endswith(".whl")
                   and (u.get("digests") or {}).get("sha256") in entry["hashes"]), None)
    if wanted is None or not str(wanted.get("url", "")).startswith(PYPI_FILES) \
            or not re.fullmatch(r"pip-[0-9A-Za-z.+!]+-py3-none-any\.whl", str(wanted.get("filename", ""))):
        raise Refused("PyPI has no pip wheel at mcp-pip.txt's pin and hash")
    data = get(wanted["url"], 64 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() not in entry["hashes"]:
        raise Refused("pip's wheel does not match mcp-pip.txt's hash")
    path = os.path.join(into, wanted["filename"])
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def pip_platforms(arch: str) -> list:
    """The platform tags the kit's wheels may have, newest glibc first."""
    machine = PIP_MACHINES[arch]
    newest, oldest = PIP_GLIBC[1], 17
    return [f"manylinux_2_{minor}_{machine}" for minor in range(newest, oldest - 1, -1)] + [f"manylinux2014_{machine}"]


def _version(text: str) -> tuple:
    if not re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}", text):
        raise Refused(f"a marker compares a version that is not N.N ({text[:20]!r})")
    parts = [int(p) for p in text.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


_MARKER_TOKEN = re.compile(r"\s*(?:(and|or|not in|in)\b|(==|!=|<=|>=|<|>)|(\(|\))|'([^']*)'|\"([^\"]*)\"|([a-z_]+))")
_VERSION_VARS = ("python_version", "python_full_version", "implementation_version")


def pip_marker(marker: str, environment: dict) -> bool:
    """An environment marker, evaluated for a target that is not this
    interpreter (pip download evaluates them for the running one): the
    comparisons of PEP 508 that the kit uses, joined by `and`, `or` and
    parentheses. Versions compare as numbers; the rest as == and !=.
    Anything else is refused, never guessed."""
    if not marker:
        return True
    tokens, at = [], 0
    while at < len(marker):
        match = _MARKER_TOKEN.match(marker, at)
        if match is None or match.end() == at:
            if marker[at:].strip() == "":
                break
            raise Refused("a marker this kit cannot read")
        word, op, paren, single, double, name = match.groups()
        if word:
            tokens.append(("word", word))
        elif op:
            tokens.append(("op", op))
        elif paren:
            tokens.append(("paren", paren))
        elif single is not None or double is not None:
            tokens.append(("str", single if single is not None else double))
        else:
            if name not in environment:
                raise Refused(f"a marker names {name[:30]!r}")
            tokens.append(("var", name))
        at = match.end()
    position = [0]

    def peek():
        return tokens[position[0]] if position[0] < len(tokens) else (None, None)

    def take():
        token = peek()
        position[0] += 1
        return token

    def value():
        kind, text = take()
        if kind == "var":
            return text, environment[text]
        if kind == "str":
            return None, text
        raise Refused("a marker this kit cannot read")

    def comparison():
        if peek() == ("paren", "("):
            take()
            result = either()
            if take() != ("paren", ")"):
                raise Refused("a marker this kit cannot read")
            return result
        left_name, left = value()
        kind, op = take()
        if kind != "op":
            raise Refused("a marker this kit cannot read")
        right_name, right = value()
        if (left_name is None) == (right_name is None):
            raise Refused("a marker this kit cannot read")
        if (left_name or right_name) in _VERSION_VARS:
            left, right = _version(left), _version(right)
        elif op not in ("==", "!="):
            raise Refused("a marker orders something that is not a version")
        return {"==": left == right, "!=": left != right, "<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]

    def both():
        result = comparison()
        while peek() == ("word", "and"):
            take()
            result = comparison() and result
        return result

    def either():
        result = both()
        while peek() == ("word", "or"):
            take()
            result = both() or result
        return result

    result = either()
    if position[0] != len(tokens):
        raise Refused("a marker this kit cannot read")
    return result


def pip_environment(python: str, arch: str) -> dict:
    """The markers' values for CPython `python` on Linux `arch`."""
    pip_toolchain(python)
    full = f"{python}.0"
    return {"python_version": python, "python_full_version": full, "implementation_version": full, "implementation_name": "cpython",
            "platform_python_implementation": "CPython", "sys_platform": "linux", "platform_system": "Linux", "os_name": "posix",
            "platform_machine": PIP_MACHINES[arch]}


def pip_selected(data: bytes, python: str, arch: str) -> list:
    """The requirements that apply to CPython `python` on Linux `arch`."""
    environment = pip_environment(python, arch)
    return [entry for entry in pip_requirements(data) if pip_marker(entry["marker"], environment)]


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
    if ecosystem == "pip":
        # Hash-pinned `name==version` lines alone: no index, URL or path can
        # be named, so pip fetches from PyPI only, and only these files.
        kit = pip_requirements(files["mcp-requirements.txt"])
        pip = pip_requirements(files["mcp-pip.txt"])
        if len(pip) != 1 or pip[0]["name"] != "pip" or pip[0]["marker"]:
            raise Refused("mcp-pip.txt pins pip alone, with its hashes")
        if any(entry["name"] == "pip" for entry in kit):
            raise Refused("mcp-requirements.txt names pip (mcp-pip.txt pins it)")
        media = pip_requirements(files["media-requirements.txt"])
        if any(entry["name"] == "pip" for entry in media):
            raise Refused("media-requirements.txt names pip (mcp-pip.txt pins it)")
        if {entry["name"] for entry in kit} & {entry["name"] for entry in media}:
            raise Refused("media-requirements.txt pins a package mcp-requirements.txt pins too (one wheel each)")


def _unescape_go(path: str) -> str:
    """A module cache path back to the module path (`!a` is `A`)."""
    return re.sub(r"!([a-z])", lambda m: m.group(1).upper(), path)


# zstd frames of raw (stored) blocks (RFC 8878): how every cache is packed.
# The machines that pack and unpack one have no zstd binary (GitHub's runner
# image, the lanes' and the shells') and no zstd module (Python before
# 3.14), so a cache is a real zstd stream that the standard library alone
# writes and reads, and any zstd tool reads too. Not compressed: Go's module
# zips and the wheels are compressed already, and an archive travels only
# inside the lab.
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
ZSTD_BLOCK = 128 * 1024
_ZSTD_WINDOW_128K = 7 << 3          # Window_Descriptor: 2**(10 + 7) bytes


def _read_full(source, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = source.read(size - len(data))
        if not chunk:
            break
        data += chunk
    return data


class ZstdStoreWriter(io.RawIOBase):
    """A writable stream that `target` receives as one zstd frame of raw
    blocks (no compression, no checksum: the archive's SHA-256 is checked
    whole). close() ends the frame; `written` is its size so far."""

    def __init__(self, target):
        self.target = target
        self.pending = b""
        self.written = 0
        self._emit(ZSTD_MAGIC + bytes([0x00, _ZSTD_WINDOW_128K]))

    def _emit(self, data: bytes) -> None:
        self.target.write(data)
        self.written += len(data)

    def _block(self, data: bytes, last: bool) -> None:
        self._emit(((len(data) << 3) | int(last)).to_bytes(3, "little") + data)

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        self.pending += bytes(data)
        # Keep at least one byte back: the last block is marked when the frame ends.
        while len(self.pending) > ZSTD_BLOCK:
            self._block(self.pending[:ZSTD_BLOCK], False)
            self.pending = self.pending[ZSTD_BLOCK:]
        return len(data)

    def close(self) -> None:
        if not self.closed:
            self._block(self.pending, True)
            self.pending = b""
        super().close()


def zstd_store(source, target) -> int:
    """`source` into `target` as one zstd frame of raw blocks. Returns the
    bytes written."""
    writer = ZstdStoreWriter(target)
    for chunk in iter(lambda: source.read(ZSTD_BLOCK), b""):
        writer.write(chunk)
    writer.close()
    return writer.written


class _StoredZstd(io.RawIOBase):
    """The reading side of zstd_store: raw and RLE blocks only. A frame
    with compressed blocks, a dictionary or more than one frame is refused,
    never guessed at."""

    def __init__(self, raw):
        self.raw = raw
        if _read_full(raw, 4) != ZSTD_MAGIC:
            raise Refused("not a zstd frame")
        head = _read_full(raw, 1)
        if len(head) != 1:
            raise Refused("a truncated zstd frame")
        descriptor = head[0]
        single, self.checksum = (descriptor >> 5) & 1, (descriptor >> 2) & 1
        if descriptor & 0b1011:            # a dictionary, or the reserved bit
            raise Refused("a zstd frame with a dictionary")
        if not single and len(_read_full(raw, 1)) != 1:
            raise Refused("a truncated zstd frame")
        size_bytes = (1 if single else 0, 2, 4, 8)[descriptor >> 6]
        if len(_read_full(raw, size_bytes)) != size_bytes:
            raise Refused("a truncated zstd frame")
        self.remaining, self.rle, self.last, self.ended = 0, None, False, False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        while self.remaining == 0:
            if self.last:
                if not self.ended:
                    if self.checksum and len(_read_full(self.raw, 4)) != 4:
                        raise Refused("a truncated zstd frame")
                    if self.raw.read(1):
                        raise Refused("more than one zstd frame")
                    self.ended = True
                return 0
            header = _read_full(self.raw, 3)
            if len(header) != 3:
                raise Refused("a truncated zstd frame")
            value = int.from_bytes(header, "little")
            self.last, kind, size = bool(value & 1), (value >> 1) & 3, value >> 3
            if kind not in (0, 1) or size > ZSTD_BLOCK:
                raise Refused("a compressed zstd block: not a stored archive")
            self.rle = _read_full(self.raw, 1) if kind == 1 else None
            if kind == 1 and len(self.rle) != 1:
                raise Refused("a truncated zstd frame")
            self.remaining = size
        count = min(len(buffer), self.remaining)
        data = self.rle * count if self.rle is not None else _read_full(self.raw, count)
        if len(data) != count:
            raise Refused("a truncated zstd frame")
        buffer[:count] = data
        self.remaining -= count
        return count


def zstd_stored_reader(raw):
    """A buffered reader of the bytes in a zstd_store frame."""
    return io.BufferedReader(_StoredZstd(raw), buffer_size=ZSTD_BLOCK)


def pack_stored(root: str, subtree: str, target) -> int:
    """`root/subtree` as a tar (sorted, owner 0, time 0, folders 0755, files
    0644 or 0755 as their owner's execute bit: the same bytes for the same
    files) streamed into a zstd frame of raw blocks, never whole in memory.
    A link or a special file is refused. Returns the archive's size."""
    import os

    writer = ZstdStoreWriter(target)
    with tarfile.open(fileobj=writer, mode="w|", format=tarfile.PAX_FORMAT) as archive:
        top = os.path.join(root, subtree)
        for folder, dirs, names in os.walk(top):
            dirs.sort()
            for name in dirs:
                if os.path.islink(os.path.join(folder, name)):
                    raise Refused("a link in the store")
            relative = os.path.normpath(os.path.relpath(folder, root))
            info = tarfile.TarInfo(relative)
            info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, 0
            archive.addfile(info)
            for name in sorted(names):
                path = os.path.join(folder, name)
                if os.path.islink(path) or not os.path.isfile(path):
                    raise Refused("a link or a special file in the store")
                info = tarfile.TarInfo(f"{relative}/{name}")
                info.size, info.mtime = os.path.getsize(path), 0
                info.mode = 0o755 if os.stat(path).st_mode & 0o100 else 0o644
                with open(path, "rb") as handle:
                    archive.addfile(info, handle)
    writer.close()
    return writer.written


def scan(stream, ecosystem: str, orgs, max_bytes: int = MAX_UNPACKED_BYTES, max_files: int = MAX_FILES, allowed=None) -> dict:
    """Read a store's tar stream (already decompressed) to its end and refuse
    it on the first thing that may not be published. Returns
    {files, unpacked_bytes}. For `pip`, `allowed` is the set of SHA-256s the
    kit's files pin (pip_hashes): the archive holds `wheels/` and wheels
    whose hash is one of them, and nothing else."""
    patterns = _org_patterns(orgs)
    if ecosystem == "pip" and not allowed:
        raise Refused("a pip kit is checked against its pinned hashes")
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
            if ecosystem == "pip":
                if member.isdir():
                    if plain.rstrip("/") != "wheels":
                        raise Refused("a folder other than wheels/")
                    continue
                if not _WHEEL_RE.fullmatch(plain):
                    raise Refused("a file that is not a wheel in wheels/")
                digest = hashlib.sha256()
                source = archive.extractfile(member)
                for chunk in iter(lambda: source.read(1 << 20), b""):
                    digest.update(chunk)
                if digest.hexdigest() not in allowed:
                    raise Refused("a wheel that matches no pinned hash")
                continue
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
