"""Go, Node.js and Flutter for a repository's tests in the room on the lab's
forge. On GitHub these are steps of work.yml's tests job (actions/setup-go,
actions/setup-node and a script); here nothing is fetched but the makers' own
releases, each held to the hash its maker publishes. The versions are chosen
as there: Go's by go.mod (`toolchain`, else `go`; `1.24` is its newest patch),
Node one fixed release, Flutter's by the repository's pin, else the newest
stable. Rust, Python and Postgres are the tests command's own
(agentlib/testtools.py).

One that can't be had is said and left out: the tests then fail with the
tool's name, which counts as the lab's fault and not the change's
(agentlib/failcause.py). Standard library only."""

from __future__ import annotations

import http.client
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import urllib.request

from . import testtools

NODE_VERSION = "24.22.1"            # as .github/workflows/work.yml's tests job
GO_LIST = "https://go.dev/dl/?mode=json&include=all"
GO_FILES = "https://dl.google.com/go/"
NODE_FILES = "https://nodejs.org/dist/"
FLUTTER = "/flutter_infra_release/releases"
FLUTTER_HOST = "https://storage.googleapis.com"
_RELEASE = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
MACHINES = {"x86_64": ("amd64", "x64"), "aarch64": ("arm64", "arm64"), "arm64": ("arm64", "arm64")}


class Unavailable(Exception):
    """Why a toolchain can't be had, for the log."""


def read_json(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "agent-room"}), timeout=60) as answer:
        return json.loads(answer.read(64 * 1024 * 1024))


def read_text(url: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "agent-room"}), timeout=60) as answer:
        return answer.read(4 * 1024 * 1024).decode("utf-8", "replace")


def fetch(url: str, path: str) -> None:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "agent-room"}), timeout=120) as answer, open(path, "wb") as handle:
        shutil.copyfileobj(answer, handle, 1024 * 1024)


def _file(path: str) -> str:
    try:
        if os.path.islink(path) or os.path.getsize(path) > 256 * 1024:
            return ""
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def go_wanted(checkout: str) -> str:
    """"" without a go.mod; else `1.24.3`, `1.24`, or a pre-release as go.mod writes it."""
    text = _file(os.path.join(checkout, "go.mod"))
    found = re.search(r"(?m)^toolchain\s+go([0-9][0-9A-Za-z.]{0,20})", text) or re.search(r"(?m)^go\s+([0-9][0-9A-Za-z.]{0,20})", text)
    return found.group(1) if found else ""


def go_release(wanted: str, listed, arch: str) -> tuple:
    """(file name, sha256) of the release `wanted` names, from go.dev's own list, newest first."""
    for release in listed if isinstance(listed, list) else []:
        version = str(release.get("version", ""))[2:]
        if version != wanted and not (release.get("stable") is True and re.fullmatch(re.escape(wanted) + r"\.[0-9]+", version) and wanted.count(".") == 1):
            continue
        for item in release.get("files") or []:
            if (item.get("os"), item.get("arch"), item.get("kind")) == ("linux", arch, "archive") and _SHA256.fullmatch(str(item.get("sha256"))) \
                    and re.fullmatch(r"go[0-9A-Za-z.]{1,24}\.linux-[a-z0-9]{1,8}\.tar\.gz", str(item.get("filename"))):
                return item["filename"], item["sha256"]
    raise Unavailable(f"go.dev lists no Go {wanted} for Linux on {arch}")


def node_wanted(checkout: str) -> bool:
    return any(os.path.isfile(os.path.join(checkout, name)) for name in ("package.json", "pnpm-lock.yaml"))


def flutter_pubspec(checkout: str) -> str:
    """The first pubspec.yaml of a Flutter package, at the root or one folder down."""
    try:
        folders = [checkout, *(entry.path for entry in sorted(os.scandir(checkout), key=lambda e: e.name) if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."))]
    except OSError:
        return ""
    for folder in folders:
        path = os.path.join(folder, "pubspec.yaml")
        if re.search(r"(?m)^\s+sdk:\s*.?flutter.?\s*(#.*)?$", _file(path)):
            return path
    return ""


def flutter_pin(checkout: str, pubspec: str) -> str:
    """The release the repository pins, in the order the GitHub job looks; "" for none."""
    workflows = []
    for here, _folders, files in os.walk(os.path.join(checkout, ".github")):
        for name in files:
            workflows += re.findall(r"flutter-version:\s*.?([0-9]+\.[0-9]+\.[0-9]+)", _file(os.path.join(here, name)))
    workflows.sort(key=lambda v: [int(part) for part in v.split(".")])
    environment = re.search(r"(?ms)^environment\s*:.*?(?=^[^\s#]|\Z)", _file(pubspec))
    found = [re.search(r'"flutter"\s*:\s*"([^"]*)"', _file(os.path.join(checkout, ".fvmrc"))),
             re.search(r'"flutterSdkVersion"\s*:\s*"([^"]*)"', _file(os.path.join(checkout, ".fvm", "fvm_config.json"))),
             re.match(r"(.*)", re.sub(r"[^\S\n]", "", _file(os.path.join(checkout, ".flutter-version")))),       # its first line
             re.search(r"(?m)^\s+flutter:\s*.?([0-9][0-9.]*).?\s*$", environment.group(0)) if environment else None]
    for version in [match.group(1) for match in found if match] + workflows[-1:]:
        if _RELEASE.fullmatch(version):
            return version
    return ""


def flutter_release(wanted: str, manifest) -> tuple:
    """(version, archive, sha256), from Flutter's own release list."""
    newest = (manifest.get("current_release") or {}).get("stable")
    for release in manifest.get("releases") or []:
        if release.get("channel") != "stable" or release.get("dart_sdk_arch", "x64") != "x64" or (release.get("version") != wanted if wanted else release.get("hash") != newest):
            continue
        version, archive, sha = str(release.get("version")), str(release.get("archive")), str(release.get("sha256"))
        if _RELEASE.fullmatch(version) and re.fullmatch(r"stable/linux/flutter_linux_[0-9.]+-stable\.tar\.xz", archive) and _SHA256.fullmatch(sha):
            return version, archive, sha
    raise Unavailable(f"Flutter {wanted or 'stable'} is not in Flutter's release list for Linux x64")


def _install(url: str, sha: str, folder: str, env: dict) -> None:
    os.makedirs(folder)
    packed = folder + ".download"
    fetch(url, packed)
    if testtools._sha256(packed) != sha:
        raise Unavailable(f"{url} is not what its maker's list says")
    if url.endswith(".xz") and not shutil.which("xz", path=env.get("PATH", "")):
        with tarfile.open(packed) as archive:           # slower, and Python has its own xz
            archive.extractall(folder, filter="tar")
    else:
        done = subprocess.run(["tar", "--no-same-owner", "-xf", packed, "-C", folder], env=env, capture_output=True, text=True, timeout=900)
        if done.returncode:
            raise Unavailable(f"{url} could not be unpacked: {done.stderr.strip()[-200:]}")
    os.remove(packed)


def go(checkout: str, folder: str, env: dict, arch: tuple) -> str:
    wanted = go_wanted(checkout)
    if not wanted:
        raise Unavailable("go.mod names no version")
    name, sha = go_release(wanted, read_json(GO_LIST), arch[0])
    _install(GO_FILES + name, sha, os.path.join(folder, "go"), env)
    if not shutil.which("cc", path=env.get("PATH", "")):        # for cgo and the race detector
        for argv in (["sudo", "apt-get", "update", "-qq"], ["sudo", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "-qq", "build-essential"]):
            subprocess.run(argv, env=env, stdout=subprocess.DEVNULL, timeout=600, check=False)
    return os.path.join(folder, "go", "go", "bin")


def node(_checkout: str, folder: str, env: dict, arch: tuple) -> str:
    name = f"node-v{NODE_VERSION}-linux-{arch[1]}"
    sums = dict(reversed(line.split(None, 1)) for line in read_text(f"{NODE_FILES}v{NODE_VERSION}/SHASUMS256.txt").splitlines() if len(line.split()) == 2)
    sha = sums.get(name + ".tar.gz", "")
    if not _SHA256.fullmatch(sha):
        raise Unavailable(f"nodejs.org lists no {name}")
    _install(f"{NODE_FILES}v{NODE_VERSION}/{name}.tar.gz", sha, os.path.join(folder, "node"), env)
    return os.path.join(folder, "node", name, "bin")


def flutter(checkout: str, folder: str, env: dict, arch: tuple) -> str:
    if arch[1] != "x64":
        raise Unavailable("Flutter has no Linux SDK for this machine")
    base = (env.get("FLUTTER_STORAGE_BASE_URL") or FLUTTER_HOST) + FLUTTER
    version, archive, sha = flutter_release(flutter_pin(checkout, flutter_pubspec(checkout)), read_json(base + "/releases_linux.json"))
    _install(f"{base}/{archive}", sha, os.path.join(folder, "flutter"), env)
    path = os.path.join(folder, "flutter", "flutter", "bin")
    done = subprocess.run([os.path.join(path, "flutter"), "--version"], env={**env, "CI": "true"}, stdout=subprocess.DEVNULL, timeout=900, check=False)
    if done.returncode:
        raise Unavailable(f"Flutter {version} does not start here")
    return path


def provide(checkout: str, folder: str, env: dict) -> dict:
    """What the checkout's files ask for, under `folder`: {"PATH": ...} with them first, or {}."""
    arch = MACHINES.get(platform.machine())
    wanted = [(name, make) for name, make, asked in (("Go", go, os.path.isfile(os.path.join(checkout, "go.mod"))), ("Node.js", node, node_wanted(checkout)),
                                                    ("Flutter", flutter, bool(flutter_pubspec(checkout)))) if asked]
    paths = []
    for name, make in wanted:
        try:
            if arch is None:
                raise Unavailable(f"no release for {platform.machine()}")
            paths.append(make(checkout, folder, env, arch))
        except (Unavailable, OSError, http.client.HTTPException, ValueError, AttributeError, TypeError, tarfile.TarError, subprocess.SubprocessError) as error:
            print(f"::warning::{name} could not be set up for the tests ({type(error).__name__}: {str(error)[:200]}).", flush=True)
        else:
            print(f"Tests: {name} is on PATH, from {paths[-1]}.", flush=True)
    return {"PATH": os.pathsep.join([*paths, env.get("PATH", "")])} if paths else {}
