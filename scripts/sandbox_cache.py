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
           package.json's exact pin with scripts off. Packs it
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

from agentlib import brokerclient, depcache, projects  # noqa: E402

GITHUB_API = "https://api.github.com"
GO_RELEASES = "https://go.dev/dl/?mode=json&include=all"
GO_DOWNLOADS = "https://dl.google.com/go/"
CONTROL_FILES = ("scripts/sandbox_cache.py", "scripts/agentlib/__init__.py", "scripts/agentlib/depcache.py")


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


def prepare() -> int:
    """The lane's step: see the module's docstring."""
    token, owner = os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY_OWNER", "")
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
    plan, _files = _unpack_in(area)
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
        else:
            version = plan["toolchain"].split("@", 1)[1]
            env.update(npm_config_registry=depcache.NPM_REGISTRY, npm_config_ignore_scripts="true", npm_config_update_notifier="false",
                       npm_config_cache=os.path.join(home, "npm-cache"))
            subprocess.run(["npm", "exec", "--yes", f"--package=pnpm@{version}", "--", "pnpm", "fetch", "--store-dir", store,
                            f"--registry={depcache.NPM_REGISTRY}", "--config.ignore-scripts=true"], cwd=area, env=env, check=True, timeout=3000)
            root, subtree = store, "."
    except depcache.Refused as refused:
        return fail(f"no cache: {refused}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError) as error:
        return fail(f"the download failed ({type(error).__name__}); nothing is published")
    cold_seconds = int(time.monotonic() - started)
    cold_bytes = _size(store)
    archive = os.path.join(temp, "cache-area", "store.tar.zst")
    pack = subprocess.run(f"tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --format=pax -C {_quote(root)} -cf - {_quote(subtree)}"
                          f" | zstd -q -19 -T0 -o {_quote(archive)}", shell=True, check=False, env={"PATH": env["PATH"]})
    if pack.returncode:
        return fail("packing the store failed")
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


def _quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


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
    plan, _files = _unpack_in(os.path.join(area, "lock"))
    with tarfile.open(os.path.join(temp, "cache-out.tar")) as bundle:
        names = {m.name: m for m in bundle.getmembers()}
        if set(names) != {"store.tar.zst", "stats.json"} or not all(m.isfile() for m in names.values()) or names["stats.json"].size > 4096:
            return fail("the build's hand-over is not what it should be")
        stats = json.loads(bundle.extractfile("stats.json").read(4096))
        archive = os.path.join(area, "store.tar.zst")
        with bundle.extractfile("store.tar.zst") as source, open(archive, "wb") as target:
            shutil.copyfileobj(source, target)
    if os.path.getsize(archive) > depcache.MAX_UNPACKED_BYTES:
        return fail("not published: the archive is too large")
    unzstd = subprocess.Popen(["zstd", "-q", "-dc", archive], stdout=subprocess.PIPE)
    try:
        counts = depcache.scan(unzstd.stdout, plan["ecosystem"], [owner])
    except (depcache.Refused, tarfile.TarError) as refused:
        unzstd.kill()
        return fail(f"not published: {refused}")
    finally:
        unzstd.stdout.close()
        unzstd.wait()
    if unzstd.returncode:
        return fail("not published: the archive does not decompress")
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
        # A fresh identity token for each request: the broker takes each once.
        return brokerclient.post(broker, path, brokerclient.identity_token(broker), body)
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
