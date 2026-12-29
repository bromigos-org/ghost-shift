"""Where the files go: company object storage, under this run's prefix.

  broker  The way a ghost stores media. Each file is sent to the account
          broker's media port with this run's grant; the broker writes it to
          the lab's object storage (RustFS) at `<business>/<run>-<attempt>/
          <name>` with a key that only it holds, and answers with the key.
          The shell never holds a storage credential and cannot reach the
          storage itself.
  local   A directory (SHELL_MEDIA_STORE_DIR), for tests and for drafts made
          outside a run.

Every file stored is listed in media.json (manifest.py), which the run's
receipt links (docs/media.md).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import urllib.parse

from . import MediaError, http
from .grant import Grant

# The broker's own rule (broker/broker.py _MEDIA_NAME_RE).
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9_-]{1,10}){0,2}")
MAX_OBJECT_BYTES = 48 * 1024 * 1024
TYPES = {
    ".mp4": "video/mp4", ".webm": "video/webm", ".gif": "image/gif", ".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".wav": "audio/wav", ".srt": "application/x-subrip", ".vtt": "text/vtt", ".txt": "text/plain; charset=utf-8",
    ".json": "application/json",
}


def content_type(name: str) -> str:
    kind = TYPES.get(os.path.splitext(name)[1].lower())
    if kind is None:
        raise MediaError(f"{name}: not a kind of file the kit stores ({', '.join(sorted(TYPES))})")
    return kind


def check_name(name: str) -> str:
    if not NAME_RE.fullmatch(name) or "." not in name:
        raise MediaError(f"{name!r}: a stored name is lower-case letters, digits, dash and underscore, then an extension")
    content_type(name)
    return name


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Store:
    name = "store"
    bucket = ""
    prefix = ""

    def put(self, path: str, name: str) -> dict:
        raise NotImplementedError


class BrokerStore(Store):
    name = "broker"

    def __init__(self, grant: Grant, request=http.request):
        self.grant = grant
        self._request = request

    def put(self, path: str, name: str) -> dict:
        check_name(name)
        size = os.path.getsize(path)
        if size > MAX_OBJECT_BYTES:
            raise MediaError(f"{name} is {size // (1024 * 1024)} MiB; one stored file is at most {MAX_OBJECT_BYTES // (1024 * 1024)} MiB "
                             "(shorten the take or the loop)")
        if self.grant.expired:
            raise MediaError("this run's media grant has expired")
        with open(path, "rb") as handle:
            body = handle.read()
        return self.put_bytes(body, name)

    def put_bytes(self, body: bytes, name: str) -> dict:
        """`body` stored as `name`: the exact bytes a caller already read and checked."""
        check_name(name)
        size = len(body)
        if size > MAX_OBJECT_BYTES:
            raise MediaError(f"{name} is {size // (1024 * 1024)} MiB; one stored file is at most {MAX_OBJECT_BYTES // (1024 * 1024)} MiB")
        if self.grant.expired:
            raise MediaError("this run's media grant has expired")
        headers = {"Authorization": f"Bearer {self.grant.value}", "Content-Type": content_type(name), "User-Agent": "shell-media"}
        status, _, raw = self._request(f"{self.grant.url}/v1/media/objects/{urllib.parse.quote(name)}", "PUT", body, headers, 600)
        try:
            answer = json.loads(raw.decode("utf-8"))
        except ValueError:
            answer = {}
        if status != 200 or not isinstance(answer, dict) or not isinstance(answer.get("key"), str):
            raise MediaError(f"company storage did not take {name} ({status} {answer.get('error', '') if isinstance(answer, dict) else ''})".strip())
        if answer.get("sha256") != hashlib.sha256(body).hexdigest():
            raise MediaError(f"company storage stored something else than {name} (checksum)")
        self.bucket = str(answer.get("bucket", ""))
        self.prefix = answer["key"][: -len(name)]
        return {"name": name, "key": answer["key"], "bucket": self.bucket, "bytes": size, "sha256": answer["sha256"], "content_type": content_type(name)}


class LocalStore(Store):
    name = "local"

    def __init__(self, directory: str, prefix: str = "local/"):
        self.directory, self.prefix, self.bucket = directory, prefix, "local"

    def put(self, path: str, name: str) -> dict:
        check_name(name)
        target = os.path.join(self.directory, self.prefix, name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.abspath(path) != os.path.abspath(target):
            shutil.copyfile(path, target)
        return {"name": name, "key": self.prefix + name, "bucket": self.bucket, "bytes": os.path.getsize(path), "sha256": _sha256(path),
                "content_type": content_type(name)}


def from_environment(kind: str = "", grant: Grant | None = None) -> Store | None:
    """The store `kind` names, or SHELL_MEDIA_STORE; the broker when this run
    has a grant; else none (files stay where they were written)."""
    kind = kind or os.environ.get("SHELL_MEDIA_STORE", "")
    if not kind:
        kind = "broker" if grant is not None else "none"
    if kind == "broker":
        if grant is None:
            raise MediaError("no media grant in this shell: company storage is reached only with this run's grant")
        return BrokerStore(grant)
    if kind == "local":
        directory = os.environ.get("SHELL_MEDIA_STORE_DIR", "")
        if not directory:
            raise MediaError("the local store needs SHELL_MEDIA_STORE_DIR")
        return LocalStore(directory)
    if kind == "none":
        return None
    raise MediaError(f"unknown store {kind!r} (broker, local or none)")
