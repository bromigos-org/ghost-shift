#!/usr/bin/env python3
"""The sandbox caches' steps, one per job of cache.yml (docs/caches.md).

  prepare  (the lane; a read-only App token for the one target repository,
           no identity token) Reads the repository's `cache:` entry in
           projects.yml, fetches its lock files at the default branch's head,
           refuses one that names the business's own organisation or
           anything but the public registries, works out the key, and packs
           the lock files, the plan and the control scripts (cache-in.tar).
  build    (the shell; no credential at all, through the egress proxy)
           Downloads exactly what the lock files name, from the public
           registries, into an empty store: Go with its pinned toolchain
           from go.dev (checked against Go's own SHA-256), pnpm at
           package.json's exact pin with scripts off, the engine's MCP kit
           (`pip`) as the wheels its hashes pin, from PyPI. Packs it
           (cache-out.tar). Nothing of the repository runs: only its lock
           files are here.
  scan     (the lane; no credential) Reads the build's hand-over as hostile
           data: its shape, the archive's hash, every entry
           (agentlib/depcache.scan: paths, links, sizes, the business's own
           modules, credential shapes), and writes the manifest (cache-ok.tar).
  publish  (the lane; this job's identity token) Takes the checked archive
           as opaque bytes, asks the broker for a signed upload of that one
           object, uploads it, and commits its manifest. A key already kept
           is refused at the upload (409): building it again costs only the build.

Every value comes from the environment, never from the command line.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Only depcache travels to the build and scan jobs (CONTROL_FILES); the
# lane's steps import the rest where they use it.
from agentlib import depcache, sandboxsnap  # noqa: E402

GITHUB_API = "https://api.github.com"
GO_RELEASES = "https://go.dev/dl/?mode=json&include=all"
GO_DOWNLOADS = "https://dl.google.com/go/"
CONTROL_FILES = ("scripts/sandbox_cache.py", "scripts/agentlib/depcache.py", "scripts/agentlib/sandboxsnap.py")
PIP_TIMEOUT = 1200


def fail(message: str) -> int:
    print(f"::error::{message}", flush=True)
    return 1


def output(**values) -> None:
    path = os.environ.get("GITHUB_OUTPUT", "")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            for key, value in values.items():
                handle.write(f"{key}={value}\n")
    for key, value in values.items():
        print(f"{key}: {value}")


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def github(path: str, token: str, raw: bool = False, limit: int = depcache.MAX_LOCK_BYTES) -> bytes:
    request = urllib.request.Request(f"{GITHUB_API}{path}", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agents-cache"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise depcache.Refused(f"{path.rsplit('/', 1)[-1].split('?')[0]} is larger than {limit} bytes")
    return data


def _plan_from_environment() -> tuple:
    from agentlib import projects

    repo, ecosystem, folder, arch = (os.environ.get(k, "") for k in ("TARGET_REPO", "ECOSYSTEM", "LOCK_DIR", "CACHE_ARCH"))
    folder = folder or "."
    with open("projects.yml", encoding="utf-8") as handle:
        registry = projects.parse(handle.read())
    project = registry.get(repo) if hasattr(registry, "get") else None
    if project is None:
        raise depcache.Refused(f"{repo!r} is not in projects.yml")
    if (ecosystem, folder) not in project.cache:
        raise depcache.Refused(f"projects.yml gives {project.name} no {ecosystem} cache in {folder} (a person adds it under `cache:`)")
    if arch not in depcache.ARCHES:
        raise depcache.Refused(f"arch {arch!r}")
    return project.name, ecosystem, folder, arch


def _prepare_pip(owner: str) -> tuple:
    """The engine's own MCP kit: its files from this checkout (never a
    target repository's), for one architecture and Python version. The
    repository is this one; the commit is the one this run checked out."""
    repo, folder, arch, python = (os.environ.get(k, "") for k in ("TARGET_REPO", "LOCK_DIR", "CACHE_ARCH", "CACHE_PYTHON"))
    own = os.environ.get("GITHUB_REPOSITORY", "").rsplit("/", 1)[-1]
    commit = os.environ.get("GITHUB_SHA", "")
    if not own or repo != own:
        raise depcache.Refused(f"the MCP kit is this repository's own: repo {own!r}")
    if (folder or depcache.PIP_DIR) not in (depcache.PIP_DIR, f"{depcache.PIP_DIR}/"):
        raise depcache.Refused(f"the MCP kit's files are in {depcache.PIP_DIR}/")
    if arch not in depcache.ARCHES:
        raise depcache.Refused(f"arch {arch!r}")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise depcache.Refused("no commit")
    files = {}
    for name in depcache.LOCK_FILES["pip"]:
        with open(os.path.join(depcache.PIP_DIR, name), "rb") as handle:
            files[name] = handle.read(depcache.MAX_LOCK_BYTES + 1)
    depcache.check_lock("pip", files, [owner])
    plan = {"repo": repo, "ecosystem": "pip", "dir": depcache.PIP_DIR, "arch": arch, "commit": commit, "toolchain": depcache.pip_toolchain(python),
            "python": python, "key": depcache.pip_key(files, python, arch)}
    return plan, files


def _prepare_sandbox() -> tuple:
    """The company's sandbox snapshot (agentlib/sandboxsnap.py):
    this checkout's sandbox.yml (the control repository's own, never a
    target repository's), for one architecture and this week."""
    repo, arch = os.environ.get("TARGET_REPO", ""), os.environ.get("CACHE_ARCH", "")
    own = os.environ.get("GITHUB_REPOSITORY", "").rsplit("/", 1)[-1]
    commit = os.environ.get("GITHUB_SHA", "")
    if not own or repo != own:
        raise depcache.Refused(f"the sandbox snapshot is this repository's own: repo {own!r}")
    if arch not in depcache.ARCHES:
        raise depcache.Refused(f"arch {arch!r}")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise depcache.Refused("no commit")
    with open(sandboxsnap.FILE, "rb") as handle:
        data = handle.read(depcache.MAX_LOCK_BYTES + 1)
    try:
        description = sandboxsnap.parse(data.decode("utf-8"))
    except (sandboxsnap.Refused, UnicodeDecodeError) as refused:
        raise depcache.Refused(str(refused)) from None
    if not sandboxsnap.for_arch(description, arch)["tools"] and not description["setup"] and not description["env"]:
        raise depcache.Refused(f"{sandboxsnap.FILE} describes nothing to build for {arch}")
    when = sandboxsnap.week()
    plan = {"repo": repo, "ecosystem": sandboxsnap.ECOSYSTEM, "dir": ".", "arch": arch, "commit": commit, "toolchain": sandboxsnap.toolchain(when),
            "week": when, "description": description, "key": sandboxsnap.key(description, arch, when)}
    return plan, {sandboxsnap.FILE: data}


def prepare() -> int:
    """The lane's step: see the module's docstring."""
    token, owner = os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    if os.environ.get("ECOSYSTEM") == sandboxsnap.ECOSYSTEM:
        try:
            plan, files = _prepare_sandbox()
        except depcache.Refused as refused:
            return fail(f"no snapshot: {refused}")
        except OSError as error:
            return fail(f"could not read {sandboxsnap.FILE} ({type(error).__name__})")
        return _hand_over(plan, files)
    if os.environ.get("ECOSYSTEM") == "pip":
        if not owner:
            return fail("prepare needs GITHUB_REPOSITORY_OWNER")
        try:
            plan, files = _prepare_pip(owner)
        except depcache.Refused as refused:
            return fail(f"no cache: {refused}")
        except OSError as error:
            return fail(f"could not read the kit's files ({type(error).__name__})")
        return _hand_over(plan, files)
    if not token or not owner:
        return fail("prepare needs GH_TOKEN and GITHUB_REPOSITORY_OWNER")
    try:
        repo, ecosystem, folder, arch = _plan_from_environment()
        about = json.loads(github(f"/repos/{owner}/{repo}", token))
        branch = about["default_branch"]
        commit = json.loads(github(f"/repos/{owner}/{repo}/commits/{urllib.parse.quote(branch, safe='')}", token))["sha"]
        files = {}
        for name in depcache.LOCK_FILES[ecosystem]:
            where = name if folder == "." else f"{folder}/{name}"
            files[name] = github(f"/repos/{owner}/{repo}/contents/{urllib.parse.quote(where)}?ref={commit}", token, raw=True)
        depcache.check_lock(ecosystem, files, [owner])
        toolchain = depcache.go_toolchain(files["go.mod"]) if ecosystem == "go" else depcache.pnpm_toolchain(files["package.json"])
        key = depcache.cache_key(ecosystem, folder, files, toolchain, arch)
    except depcache.Refused as refused:
        return fail(f"no cache: {refused}")
    except (OSError, ValueError, KeyError) as error:
        return fail(f"could not read the repository's lock files ({type(error).__name__})")
    plan = {"repo": repo, "ecosystem": ecosystem, "dir": folder, "arch": arch, "commit": commit, "toolchain": toolchain, "key": key}
    return _hand_over(plan, files)


def _hand_over(plan: dict, files: dict) -> int:
    """cache-in.tar: the plan, the lock files and the control scripts."""
    key = plan["key"]
    path = os.path.join(os.environ.get("RUNNER_TEMP", "."), "cache-in.tar")
    with tarfile.open(path, "w") as archive:
        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            archive.addfile(info, io.BytesIO(data))
        add("plan.json", json.dumps(plan, sort_keys=True).encode())
        for name, data in sorted(files.items()):
            add(f"lock/{name}", data)
        for name in CONTROL_FILES:
            with open(name, "rb") as handle:
                add(f"control/{name}", handle.read())
    output(key=key, in_sha256=file_sha256(path), suffix=secrets.token_hex(8))
    return 0


def _unpack_in(area: str) -> tuple:
    """cache-in.tar (checked against prepare's hash by the workflow) into
    `area`: (plan, {name: bytes})."""
    with tarfile.open(os.path.join(os.environ["RUNNER_TEMP"], "cache-in.tar")) as archive:
        plan = json.loads(archive.extractfile("plan.json").read())
        files = {m.name[len("lock/"):]: archive.extractfile(m).read() for m in archive.getmembers() if m.isfile() and m.name.startswith("lock/")}
    os.makedirs(area, exist_ok=True)
    for name, data in files.items():
        with open(os.path.join(area, name), "wb") as handle:
            handle.write(data)
    return plan, files


def _get(url: str, limit: int) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "agents-cache"}), timeout=300) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise depcache.Refused(f"{url} is larger than expected")
    return data


def _go(toolchain: str, arch: str, into: str) -> str:
    """Go's own release for this toolchain, checked against the SHA-256 Go
    publishes for it; the folder of its `go` binary."""
    releases = json.loads(_get(GO_RELEASES, 16 * 1024 * 1024))
    wanted = f"{toolchain}.linux-{arch}.tar.gz"
    entry = next((f for r in releases for f in r.get("files", []) if f.get("filename") == wanted), None)
    if entry is None or not isinstance(entry.get("sha256"), str):
        raise depcache.Refused(f"Go publishes no {wanted}")
    data = _get(GO_DOWNLOADS + wanted, 512 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise depcache.Refused(f"{wanted} does not match Go's published SHA-256")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(into, filter="data")
    return os.path.join(into, "go", "bin")


def pip_download_command(pip_wheel: str, python: str, arch: str, requirements: str, into: str) -> list:
    """pip, run from its own wheel by this machine's python3, downloading the
    wheels `requirements` pins for CPython `python` on Linux `arch`: from
    PyPI alone, binaries alone, each checked against its hash, nothing of
    them run, no dependency resolved beyond the file."""
    command = ["python3", f"{pip_wheel}/pip", "download", "--no-deps", "--only-binary=:all:", "--require-hashes", "--no-cache-dir",
               "--disable-pip-version-check", "--no-input", "--index-url", f"{depcache.PYPI}simple/", "--python-version", python,
               "--implementation", "cp", "--abi", f"cp{python.replace('.', '')}"]
    for platform in depcache.pip_platforms(arch):
        command += ["--platform", platform]
    return command + ["-r", requirements, "-d", into]


def _pip_wheel(pin: bytes, into: str) -> str:
    """pip's own wheel at mcp-pip.txt's pin, from PyPI, checked against its
    hash; its path (agentlib/depcache.py `pip_wheel`, which CI's test venv
    takes too where python3 has no ensurepip)."""
    return depcache.pip_wheel(pin, into, _get)


def _pip_kit(plan: dict, files: dict, area: str, wheels: str, env: dict) -> None:
    """The MCP kit: pip's wheel and the wheels mcp-requirements.txt and
    media-requirements.txt pin for the plan's Python and architecture, into
    `wheels`."""
    pip_wheel = _pip_wheel(files["mcp-pip.txt"], wheels)
    selected = [entry for name in ("mcp-requirements.txt", "media-requirements.txt")
                for entry in depcache.pip_selected(files[name], plan["python"], plan["arch"])]
    requirements = os.path.join(area, "selected.txt")
    with open(requirements, "w", encoding="utf-8") as handle:
        for entry in selected:
            handle.write(f"{entry['name']}=={entry['version']} " + " ".join(f"--hash=sha256:{h}" for h in entry["hashes"]) + "\n")
    env = dict(env, PIP_CONFIG_FILE=os.devnull, PYTHONNOUSERSITE="1")
    subprocess.run(pip_download_command(pip_wheel, plan["python"], plan["arch"], requirements, wheels), cwd=area, env=env, check=True,
                   timeout=PIP_TIMEOUT)
    got = [name for name in os.listdir(wheels) if name.endswith(".whl")]
    if len(got) != len(selected) + 1:
        raise depcache.Refused(f"{len(got) - 1} wheels for {len(selected)} pinned requirements")


def _size(root: str) -> int:
    return sum(os.path.getsize(os.path.join(d, f)) for d, _s, names in os.walk(root) for f in names if not os.path.islink(os.path.join(d, f)))


def build() -> int:
    """The shell's step: see the module's docstring. No credential exists here."""
    temp = os.environ["RUNNER_TEMP"]
    area = os.path.join(temp, "cache-area", "lock")
    store = os.path.join(temp, "cache-area", "store")
    home = os.path.join(temp, "cache-area", "home")
    os.makedirs(store)
    os.makedirs(home)
    plan, files = _unpack_in(area)
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy",
                                                       "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "NODE_USE_ENV_PROXY", "LANG")}
    env["HOME"] = home
    started = time.monotonic()
    try:
        if plan["ecosystem"] == "go":
            gobin = _go(plan["toolchain"], plan["arch"], os.path.join(temp, "cache-area", "toolchain"))
            env.update(PATH=f"{gobin}:{env.get('PATH', '')}", GOMODCACHE=store, GOPATH=os.path.join(home, "go"), GOFLAGS="-mod=mod",
                       GOPROXY="https://proxy.golang.org", GOSUMDB="sum.golang.org", GONOSUMDB="", GONOSUMCHECK="", GOPRIVATE="",
                       GONOPROXY="", GOTOOLCHAIN="local", GOENV="off", CGO_ENABLED="0")
            subprocess.run(["go", "mod", "download"], cwd=area, env=env, check=True, timeout=3000)
            root, subtree = store, "cache/download"
        elif plan["ecosystem"] == sandboxsnap.ECOSYSTEM:
            # The description as the prepare job read it, checked again here.
            description = sandboxsnap.check(plan["description"])
            if sandboxsnap.key(description, plan["arch"], plan["week"]) != plan["key"]:
                raise depcache.Refused("the plan's key is not its description's")
            sandboxsnap.build(description, plan["arch"], plan["week"], store, env=env)
            root, subtree = store, sandboxsnap.TOP
        elif plan["ecosystem"] == "pip":
            wheels = os.path.join(store, "wheels")
            os.makedirs(wheels)
            _pip_kit(plan, files, area, wheels, env)
            root, subtree = store, "wheels"
        else:
            version = plan["toolchain"].split("@", 1)[1]
            env.update(npm_config_registry=depcache.NPM_REGISTRY, npm_config_ignore_scripts="true", npm_config_update_notifier="false",
                       npm_config_cache=os.path.join(home, "npm-cache"))
            subprocess.run(["npm", "exec", "--yes", f"--package=pnpm@{version}", "--", "pnpm", "fetch", "--store-dir", store,
                            f"--registry={depcache.NPM_REGISTRY}", "--config.ignore-scripts=true"], cwd=area, env=env, check=True, timeout=3000)
            root, subtree = store, "."
    except (depcache.Refused, sandboxsnap.Refused) as refused:
        return fail(f"no cache: {refused}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError) as error:
        return fail(f"the download failed ({type(error).__name__}); nothing is published")
    cold_seconds = int(time.monotonic() - started)
    cold_bytes = _size(store)
    archive = os.path.join(temp, "cache-area", "store.tar.zst")
    # Stored, not compressed (depcache.pack_stored): the runner image has no
    # zstd, and a sandbox unpacks it with the standard library alone.
    try:
        with open(archive, "wb") as target:
            depcache.pack_stored(root, subtree, target)
    except (depcache.Refused, OSError) as error:
        return fail(f"packing the store failed ({error})")
    out = os.path.join(temp, "cache-out.tar")
    with tarfile.open(out, "w") as bundle:
        bundle.add(archive, "store.tar.zst")
        data = json.dumps({"cold_seconds": cold_seconds, "cold_bytes": cold_bytes}).encode()
        info = tarfile.TarInfo("stats.json")
        info.size = len(data)
        bundle.addfile(info, io.BytesIO(data))
    output(out_sha256=file_sha256(out))
    print(f"{plan['repo']} {plan['ecosystem']}: {cold_bytes // 1_000_000} MB in {cold_seconds} s, packed to {os.path.getsize(archive) // 1_000_000} MB")
    return 0


def _upload(url: str, path: str, size: int) -> int:
    """One PUT of the archive to the URL the broker signed, straight to the
    lab's object storage (no proxy)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with open(path, "rb") as handle:
        request = urllib.request.Request(url, data=handle, method="PUT", headers={"Content-Length": str(size), "Content-Type": "application/zstd"})
        try:
            with opener.open(request, timeout=1800) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code


def scan() -> int:
    """The lane's check of the build's hand-over, as hostile data: its shape,
    the archive's hash, then every entry (agentlib/depcache.scan). Hands the
    publish job the archive and the manifest it may publish (cache-ok.tar)."""
    temp, owner = os.environ["RUNNER_TEMP"], os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    area = tempfile.mkdtemp(prefix="cache-scan-", dir=temp)
    plan, files = _unpack_in(os.path.join(area, "lock"))
    try:
        allowed = depcache.pip_hashes(files) if plan["ecosystem"] == "pip" else None
    except depcache.Refused as refused:
        return fail(f"not published: {refused}")
    with tarfile.open(os.path.join(temp, "cache-out.tar")) as bundle:
        names = {m.name: m for m in bundle.getmembers()}
        if set(names) != {"store.tar.zst", "stats.json"} or not all(m.isfile() for m in names.values()) or names["stats.json"].size > 4096:
            return fail("the build's hand-over is not what it should be")
        stats = json.loads(bundle.extractfile("stats.json").read(4096))
        archive = os.path.join(area, "store.tar.zst")
        with bundle.extractfile("store.tar.zst") as source, open(archive, "wb") as target:
            shutil.copyfileobj(source, target)
    if os.path.getsize(archive) > depcache.MAX_ARCHIVE_BYTES:
        return fail("not published: the archive is too large")
    # Every cache is stored (depcache.pack_stored): read with the standard
    # library, and refused if it is anything else.
    try:
        with open(archive, "rb") as raw:
            counts = depcache.scan(depcache.zstd_stored_reader(raw), plan["ecosystem"], [owner], allowed=allowed)
        if plan["ecosystem"] == sandboxsnap.ECOSYSTEM:
            # The snapshot says what it is: its key, PATH inside it, settings the description may set.
            with open(archive, "rb") as raw, tarfile.open(fileobj=depcache.zstd_stored_reader(raw), mode="r|") as members:
                said = next((json.loads(members.extractfile(m).read(depcache.MAX_SCANNED_BYTES)) for m in members
                             if m.isfile() and m.name == f"{sandboxsnap.TOP}/{sandboxsnap.MANIFEST}"), None)
            sandboxsnap.check_built(said, plan["key"])
    except (depcache.Refused, sandboxsnap.Refused, tarfile.TarError, ValueError) as refused:
        return fail(f"not published: {refused}")
    def whole(name):
        value = stats.get(name, 0) if isinstance(stats, dict) else 0
        return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 64 * 1024 ** 3 else 0
    manifest = {"schema": 1, **{k: plan[k] for k in ("repo", "ecosystem", "arch", "key")}, "sha256": file_sha256(archive),
                "bytes": os.path.getsize(archive), "unpacked_bytes": counts["unpacked_bytes"], "files": counts["files"], "commit": plan["commit"],
                "toolchain": plan["toolchain"], "cold_seconds": min(whole("cold_seconds"), 86_400), "cold_bytes": whole("cold_bytes"),
                "built_at": int(time.time())}
    out = os.path.join(temp, "cache-ok.tar")
    with tarfile.open(out, "w") as bundle:
        bundle.add(archive, "store.tar.zst")
        data = json.dumps(manifest, sort_keys=True).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        bundle.addfile(info, io.BytesIO(data))
    output(ok_sha256=file_sha256(out))
    print(f"Checked {plan['repo']} {plan['ecosystem']}: {manifest['bytes'] // 1_000_000} MB, {counts['files']} files; nothing refused.")
    return 0


def publish() -> int:
    """The lane's last step, with this job's identity token: the archive and
    manifest the scan job handed on (its hash checked by the workflow), as
    opaque bytes; a signed upload of that one object, then its manifest."""
    from agentlib import brokerclient

    temp = os.environ["RUNNER_TEMP"]
    broker = os.environ.get("AGENT_BROKER_URL", "").rstrip("/")
    area = tempfile.mkdtemp(prefix="cache-publish-", dir=temp)
    with tarfile.open(os.path.join(temp, "cache-ok.tar")) as bundle:
        manifest = json.loads(bundle.extractfile("manifest.json").read(8192))
        archive = os.path.join(area, "store.tar.zst")
        with bundle.extractfile("store.tar.zst") as source, open(archive, "wb") as target:
            shutil.copyfileobj(source, target)
    size = os.path.getsize(archive)
    if size != manifest.get("bytes") or file_sha256(archive) != manifest.get("sha256"):
        return fail("the checked archive is not the one its manifest names")
    where = {k: manifest[k] for k in ("repo", "ecosystem", "arch", "key")}

    def ask(path: str, body: dict) -> tuple:
        # A fresh identity token for each request, and for each try of one:
        # the broker takes each once.
        return brokerclient.post(broker, path, lambda: brokerclient.identity_token(broker), body)
    try:
        status, answer = ask("/v1/cache/upload", {**where, "sha256": manifest["sha256"], "bytes": size})
        if status == 409:
            print("This cache was kept meanwhile; nothing to publish.")
            return 0
        if status != 200 or not isinstance(answer.get("url"), str):
            return fail(f"the broker gave no upload ({status})")
        brokerclient.mask(answer["url"])
        put = _upload(answer["url"], archive, size)
        if put not in (200, 201):
            return fail(f"the upload was refused ({put})")
        status, answer = ask("/v1/cache/commit", manifest)
    except (brokerclient.NoToken, OSError, ValueError, TypeError, KeyError) as error:
        return fail(f"not published ({type(error).__name__})")
    if status != 200:
        return fail(f"the broker did not commit the manifest ({status} {str(answer.get('error', ''))[:40]})")
    print(f"Published {where['repo']} {where['ecosystem']} ({where['arch']}) {where['key'][:12]}: {size // 1_000_000} MB.")
    return 0


def main(argv: list) -> int:
    steps = {"prepare": prepare, "build": build, "scan": scan, "publish": publish}
    if len(argv) != 2 or argv[1] not in steps:
        print("usage: cache.py prepare|build|scan|publish", file=sys.stderr)
        return 2
    return steps[argv[1]]()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
