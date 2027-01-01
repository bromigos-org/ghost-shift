"""The sandbox caches' store, for the account broker (docs/caches.md; the
lab's docs/sandbox-cache.md).

A business's sandboxes fetch read-only dependency caches (a Go module cache,
a pnpm store) instead of downloading them cold on every run. Each cache is an
immutable archive in the business's own bucket of the lab's object storage:

    <repo>/<ecosystem>/<arch>/<key>/<sha256>.tar.zst   the archive
    <repo>/<ecosystem>/<arch>/<key>/manifest.json      what it is

`key` is the SHA-256 of the lock files and the toolchain that built it
(scripts/agentlib/depcache.py); `sha256` is the archive's own. The broker
alone holds the bucket's writer key. Only the publish step of the control
repository's cache.yml writes, by its identity token, never a job that runs
a model or a repository's code:

    POST /v1/cache/status   {repo, ecosystem, arch, key}
                            -> {"exists": bool}
    POST /v1/cache/upload   {repo, ecosystem, arch, key, sha256, bytes}
                            -> {"url": a PUT of that one object, signed for 15 minutes}
                            -> 409 when the key already has a manifest
    POST /v1/cache/commit   the manifest
                            -> 200 once the object is there at its size and
                               the manifest is written; 409 when one exists

And one route to read, for the trusted jobs that announce an archive to a
sandbox (cache.yml's, and work.yml's in the environment `agents`, which run
no model and nothing of a repository):

    POST /v1/cache/lookup   {repo, ecosystem, entries: [{arch, key}, ...]}
                            -> {"found": [{arch, key, sha256, bytes}, ...]}
                               the entries that have a manifest, from it

That is how a sandbox learns the one hash it may fetch: the trusted job
hands the hash on, and the sandbox checks the archive it fetched against it.
Never a list of the bucket: each entry is a key the asker worked out itself.

An object is never replaced: a key with a manifest is closed, and an upload
URL names the archive by its own hash. The sandboxes read through the
business's front (the lab's helm/sandbox-cache), which serves archives only,
by their full name, and never a manifest.

Standard library only; broker.py signs with its own sigv4_headers.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

# pip: the engine's own pinned wheels (its MCP kit, scripts/mcp-requirements.txt),
# per architecture and Python version, for the sandboxes to install with
# --no-index (docs/caches.md, "The MCP kit").
# sandbox: a company's sandbox snapshot (its control repository's sandbox.yml,
# scripts/agentlib/sandboxsnap.py), per architecture and week.
ECOSYSTEMS = ("go", "pnpm", "gradle", "pub", "cli", "pip", "sandbox")
ARCHES = ("amd64", "arm64")
UPLOAD_SECONDS = 900
MAX_CACHE_BODY = 4096
# A lookup's entries at most (two architectures, a handful of Python
# versions), each a manifest read; and how long one read may take.
MAX_LOOKUP_ENTRIES = 16
MAX_MANIFEST_BYTES = 4096
LOOKUP_TIMEOUT = 5.0
DEFAULT_MAX_BYTES = 3 * 1024 ** 3
KEY_FILES = ("s3_access_key", "s3_secret_key")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_HEX_RE = re.compile(r"[0-9a-f]{64}")
_BUCKET_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
_BUSINESS_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_REGION_RE = re.compile(r"[a-z0-9-]{1,40}")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_TOOLCHAIN_RE = re.compile(r"[A-Za-z0-9@._+-]{1,60}")
UNSIGNED = "UNSIGNED-PAYLOAD"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


class CacheConfigError(ValueError):
    pass


@dataclass(frozen=True)
class CacheBusiness:
    bucket: str
    max_bytes: int


@dataclass(frozen=True)
class CacheConfig:
    endpoint: str
    region: str
    businesses: dict


def parse_cache_config(text: str, known: set) -> CacheConfig:
    """BROKER_CACHE_CONFIG, read strictly: an endpoint inside the lab (plain
    HTTP to the object storage's Service), its region, and per business its
    bucket and the largest archive it takes."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise CacheConfigError(f"cache: not JSON ({error})") from None
    if not isinstance(data, dict) or set(data) != {"endpoint", "region", "businesses"}:
        raise CacheConfigError("cache: an object with endpoint, region and businesses")
    endpoint = data["endpoint"]
    parts = urllib.parse.urlsplit(endpoint) if isinstance(endpoint, str) else None
    if parts is None or parts.scheme != "http" or not parts.hostname or parts.path not in ("", "/") or parts.query or parts.username:
        raise CacheConfigError("cache.endpoint: http://<service>:<port>, the object storage inside the lab")
    if not isinstance(data["region"], str) or not _REGION_RE.fullmatch(data["region"]):
        raise CacheConfigError("cache.region: a region name")
    businesses = {}
    if not isinstance(data["businesses"], dict) or not data["businesses"]:
        raise CacheConfigError("cache.businesses: at least one business")
    for name, entry in data["businesses"].items():
        if not _BUSINESS_RE.fullmatch(str(name)) or name not in known:
            raise CacheConfigError(f"cache.businesses: {str(name)[:40]!r} is not a configured business")
        if not isinstance(entry, dict) or set(entry) - {"bucket", "max_bytes"} or "bucket" not in entry:
            raise CacheConfigError(f"cache.businesses.{name}: bucket and max_bytes")
        bucket = entry["bucket"]
        if not isinstance(bucket, str) or bucket != f"sandbox-cache-{name}" or not _BUCKET_RE.fullmatch(bucket):
            raise CacheConfigError(f"cache.businesses.{name}.bucket: sandbox-cache-{name}, the business's own")
        limit = entry.get("max_bytes", DEFAULT_MAX_BYTES)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 16 * 1024 ** 3:
            raise CacheConfigError(f"cache.businesses.{name}.max_bytes: 1 byte to 16 GiB")
        businesses[name] = CacheBusiness(bucket, limit)
    return CacheConfig(endpoint.rstrip("/"), data["region"], businesses)


def _object_dir(data: dict) -> str | None:
    repo, ecosystem, arch, key = data.get("repo"), data.get("ecosystem"), data.get("arch"), data.get("key")
    if (not isinstance(repo, str) or not _REPO_RE.fullmatch(repo) or repo in (".", "..") or ecosystem not in ECOSYSTEMS
            or arch not in ARCHES or not isinstance(key, str) or not _HEX_RE.fullmatch(key)):
        return None
    return f"{repo}/{ecosystem}/{arch}/{key}"


def read_request(body: bytes, fields: set) -> dict | None:
    """A request body with exactly these fields, or None."""
    if len(body) > MAX_CACHE_BODY:
        return None
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != fields:
        return None
    return data


def read_lookup(body: bytes) -> tuple | None:
    """A lookup's body, read strictly: (repo, ecosystem, [(arch, key), ...]
    without repeats), or None."""
    data = read_request(body, {"repo", "ecosystem", "entries"})
    if data is None or not isinstance(data["entries"], list) or not 1 <= len(data["entries"]) <= MAX_LOOKUP_ENTRIES:
        return None
    entries = []
    for entry in data["entries"]:
        if not isinstance(entry, dict) or set(entry) != {"arch", "key"}:
            return None
        if _object_dir({"repo": data["repo"], "ecosystem": data["ecosystem"], "arch": entry["arch"], "key": entry["key"]}) is None:
            return None
        if (entry["arch"], entry["key"]) not in entries:
            entries.append((entry["arch"], entry["key"]))
    return data["repo"], data["ecosystem"], entries


MANIFEST_FIELDS = {"schema", "repo", "ecosystem", "arch", "key", "sha256", "bytes", "unpacked_bytes", "files", "commit", "toolchain",
                   "cold_seconds", "cold_bytes", "built_at"}


def check_manifest(data: dict, limit: int) -> str | None:
    """Why this manifest is refused, or None."""
    if data.get("schema") != 1:
        return "schema"
    if _object_dir(data) is None:
        return "name"
    if not isinstance(data.get("sha256"), str) or not _HEX_RE.fullmatch(data["sha256"]):
        return "sha256"
    for name, top in (("bytes", limit), ("unpacked_bytes", 64 * 1024 ** 3), ("files", 1_000_000), ("cold_bytes", 64 * 1024 ** 3),
                      ("cold_seconds", 86_400), ("built_at", 2 ** 33)):
        value = data.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= top:
            return name
    if data["bytes"] < 1:
        return "bytes"
    if not isinstance(data.get("commit"), str) or not _COMMIT_RE.fullmatch(data["commit"]):
        return "commit"
    if not isinstance(data.get("toolchain"), str) or not _TOOLCHAIN_RE.fullmatch(data["toolchain"]):
        return "toolchain"
    return None


def presign(method: str, url: str, region: str, access_key: str, secret_key: str, when: float, seconds: int) -> str:
    """A query-string-signed URL (AWS Signature Version 4) for one request
    to one object: path-style, no other parameter, the payload unsigned."""
    parts = urllib.parse.urlsplit(url)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(when))
    day = stamp[:8]
    scope = f"{day}/{region}/s3/aws4_request"
    query = {"X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{access_key}/{scope}", "X-Amz-Date": stamp,
             "X-Amz-Expires": str(seconds), "X-Amz-SignedHeaders": "host"}
    canonical_query = "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}" for k, v in sorted(query.items()))
    path = urllib.parse.quote(parts.path or "/", safe="/-_.~")
    canonical = "\n".join([method, path, canonical_query, f"host:{parts.netloc}\n", "host", UNSIGNED])
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = ("AWS4" + secret_key).encode("utf-8")
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode("utf-8"), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{parts.scheme}://{parts.netloc}{path}?{canonical_query}&X-Amz-Signature={signature}"


def _send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    """(status, headers) of one request to the object storage; nothing of its
    answer's body is kept."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        response.read(65536)
        head = {k.lower(): v for k, v in (response.headers or {}).items()}
        return (response.status if hasattr(response, "status") else response.code), head


def _fetch(url: str, headers: dict, limit: int, timeout: float) -> tuple:
    """(status, body) of one GET to the object storage: at most `limit`
    bytes of the body, and b"" for anything but 200."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, method="GET", headers=headers)
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, b""
    with response:
        return response.status, response.read(limit + 1)


@dataclass
class CacheDesk:
    """The broker's cache side: its configuration, the writer keys' folder,
    and the calls to the object storage (send(method, url, headers, body,
    timeout) -> (status, headers); fetch(url, headers, limit, timeout) ->
    (status, body); sign: broker.sigv4_headers)."""
    config: CacheConfig | None = None
    keys_dir: str = ""
    send: object = _send
    fetch: object = _fetch
    sign: object = None
    clock: object = time.time
    timeout: float = 20.0

    def _keys(self, business: str) -> tuple | None:
        found = []
        for name in KEY_FILES:
            try:
                with open(os.path.join(self.keys_dir, business, name), "rb") as handle:
                    raw = handle.read(257).strip()
            except OSError:
                return None
            if not raw or len(raw) > 256 or not re.fullmatch(rb"[A-Za-z0-9+/=_.-]+", raw):
                return None
            found.append(raw.decode("ascii"))
        return tuple(found)

    def _url(self, business: str, name: str) -> str:
        bucket = self.config.businesses[business].bucket
        return f"{self.config.endpoint}/{bucket}/{urllib.parse.quote(name, safe='/-_.~')}"

    def _signed(self, method: str, url: str, keys: tuple, payload_sha256: str, extra: dict | None = None) -> dict:
        from datetime import datetime, timezone

        return self.sign(method, url, self.config.region, keys[0], keys[1], payload_sha256, datetime.fromtimestamp(self.clock(), tz=timezone.utc), extra)

    def configured(self, business: str) -> bool:
        return self.config is not None and business in self.config.businesses

    def exists(self, business: str, directory: str) -> tuple:
        """(True or False, "") whether this key has a manifest; (None, why)
        when the store could not say."""
        keys = self._keys(business)
        if keys is None:
            return None, "no_keys"
        url = self._url(business, f"{directory}/manifest.json")
        try:
            status, _head = self.send("HEAD", url, self._signed("HEAD", url, keys, EMPTY_SHA256), None, self.timeout)
        except OSError:
            return None, "store_unreachable"
        if status == 200:
            return True, ""
        if status == 404:
            return False, ""
        return None, f"store_{status}"

    def upload_url(self, business: str, directory: str, sha256: str) -> tuple:
        """(a presigned PUT of the archive, "") or ("", why)."""
        keys = self._keys(business)
        if keys is None:
            return "", "no_keys"
        return presign("PUT", self._url(business, f"{directory}/{sha256}.tar.zst"), self.config.region, keys[0], keys[1],
                       self.clock(), UPLOAD_SECONDS), ""

    def commit(self, business: str, manifest: dict) -> tuple:
        """(200 or 409, "") once the archive is there at its size and the
        manifest is written; (status, why) otherwise."""
        keys = self._keys(business)
        if keys is None:
            return 503, "no_keys"
        directory = _object_dir(manifest)
        archive = self._url(business, f"{directory}/{manifest['sha256']}.tar.zst")
        try:
            status, head = self.send("HEAD", archive, self._signed("HEAD", archive, keys, EMPTY_SHA256), None, self.timeout)
        except OSError:
            return 503, "store_unreachable"
        if status != 200:
            return 409, "no_archive"
        if str(head.get("content-length", "")) != str(manifest["bytes"]):
            return 409, "wrong_size"
        found, why = self.exists(business, directory)
        if found is None:
            return 503, why
        if found:
            return 409, "exists"
        body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        url = self._url(business, f"{directory}/manifest.json")
        digest = hashlib.sha256(body).hexdigest()
        try:
            status, _head = self.send("PUT", url, self._signed("PUT", url, keys, digest, {"content-type": "application/json"}), body, self.timeout)
        except OSError:
            return 503, "store_unreachable"
        if status not in (200, 201):
            return 503, f"store_{status}"
        return 200, ""

    def lookup(self, business: str, repo: str, ecosystem: str, entries: list) -> tuple:
        """([{arch, key, sha256, bytes}, ...], "") for the entries whose key
        has a manifest, read from it; ([], why) when the store could not say.
        A manifest that is not one this broker would have written, or that
        names another object, is left out as if it were not there."""
        keys = self._keys(business)
        if keys is None:
            return [], "no_keys"
        limit = self.config.businesses[business].max_bytes
        found = []
        for arch, key in entries:
            directory = f"{repo}/{ecosystem}/{arch}/{key}"
            url = self._url(business, f"{directory}/manifest.json")
            try:
                status, body = self.fetch(url, self._signed("GET", url, keys, EMPTY_SHA256), MAX_MANIFEST_BYTES, LOOKUP_TIMEOUT)
            except OSError:
                return [], "store_unreachable"
            if status == 404:
                continue
            if status != 200:
                return [], f"store_{status}"
            if len(body) > MAX_MANIFEST_BYTES:
                continue
            try:
                manifest = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(manifest, dict) or set(manifest) != MANIFEST_FIELDS or check_manifest(manifest, limit) is not None:
                continue
            if _object_dir(manifest) != directory:
                continue
            found.append({"arch": arch, "key": key, "sha256": manifest["sha256"], "bytes": manifest["bytes"]})
        return found, ""
