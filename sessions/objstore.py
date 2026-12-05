"""Object storage for the session store and its edition publisher: the few
S3 calls they make, signed with AWS Signature Version 4 (path-style URLs),
standard library only.

    get     the store streams an edition's item to a person in its audience
            (the lab's RustFS, the read-only `session-store-media-ro` user)
    put     the publisher copies a sealed edition off the lab (Cloudflare R2)
    delete, list
            the publisher removes a copy at its expiry or on revoke

Keys are read from mounted files when a call is made, so a rotated key
counts at once. No proxy, no redirects.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone

UNSIGNED = "UNSIGNED-PAYLOAD"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_KEY_FILE_RE = re.compile(r"[!-~]{3,256}")
# A temporary credential's session token (Cloudflare R2's temporary access
# credentials; sent as X-Amz-Security-Token) is longer than a key.
_TOKEN_FILE_RE = re.compile(r"[!-~]{16,8192}")
_ENDPOINT_RE = re.compile(r"(https?)://([A-Za-z0-9.-]{1,200})(?::([0-9]{1,5}))?")


class StorageError(Exception):
    """The storage did not answer, or not as expected (never a key in it)."""


def read_key(path: str) -> str | None:
    try:
        with open(path, encoding="ascii") as handle:
            value = handle.read(1024).strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value if _KEY_FILE_RE.fullmatch(value) else None


def read_session_token(path: str) -> str | None:
    try:
        with open(path, encoding="ascii") as handle:
            value = handle.read(8193).strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value if _TOKEN_FILE_RE.fullmatch(value) else None


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="-_.~")


def sign(method: str, host: str, path: str, query: dict, region: str, access_key: str, secret_key: str, payload_sha256: str, when: datetime,
         extra: dict | None = None) -> dict:
    """The headers of one SigV4-signed S3 request. `path` is already
    URI-encoded (each segment); `query` is {name: value}, encoded here."""
    amz_date = when.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    headers = {"host": host, "x-amz-content-sha256": payload_sha256, "x-amz-date": amz_date}
    headers.update({k.lower(): str(v) for k, v in (extra or {}).items()})
    names = sorted(headers)
    canonical_query = "&".join(f"{_quote(k)}={_quote(str(v))}" for k, v in sorted(query.items()))
    canonical = "\n".join([method, path or "/", canonical_query, "".join(f"{n}:{' '.join(headers[n].split())}\n" for n in names), ";".join(names),
                           payload_sha256])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = ("AWS4" + secret_key).encode("utf-8")
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode("utf-8"), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={';'.join(names)}, Signature={signature}"
    return headers


@dataclass(frozen=True)
class Bucket:
    """One bucket on one S3 endpoint, with its keys in files. With
    `session_token_file`, the keys are a temporary credential and every
    request carries (and signs) its session token."""
    endpoint: str
    bucket: str
    region: str
    access_key_file: str
    secret_key_file: str
    timeout: float = 30.0
    session_token_file: str | None = None

    def _connection(self):
        match = _ENDPOINT_RE.fullmatch(self.endpoint)
        if match is None:
            raise StorageError("endpoint")
        scheme, host, port = match.group(1), match.group(2), match.group(3)
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return cls(host, int(port) if port else None, timeout=self.timeout), host + (f":{port}" if port else "")

    def _keys(self) -> tuple:
        access, secret = read_key(self.access_key_file), read_key(self.secret_key_file)
        # No token file (or an empty one): the keys are a plain pair. A
        # temporary credential without its token is refused by the storage.
        token = read_session_token(self.session_token_file) if self.session_token_file else None
        if access is None or secret is None:
            raise StorageError("no_key")
        return access, secret, token

    def request(self, method: str, key: str = "", query: dict | None = None, body=None, payload_sha256: str = EMPTY_SHA256,
                extra: dict | None = None):
        """(connection, response): the caller reads the response and closes
        the connection. `body` is bytes or a file object (sent as is)."""
        access, secret, token = self._keys()
        connection, host = self._connection()
        path = "/" + _quote(self.bucket) + ("/" + "/".join(_quote(part) for part in key.split("/")) if key else "")
        query = query or {}
        if token:
            extra = {**(extra or {}), "x-amz-security-token": token}
        headers = sign(method, host, path, query, self.region, access, secret, payload_sha256, datetime.now(timezone.utc), extra)
        target = path + ("?" + "&".join(f"{_quote(k)}={_quote(str(v))}" for k, v in sorted(query.items())) if query else "")
        try:
            connection.request(method, target, body=body, headers={k: v for k, v in headers.items() if k != "host"})
            return connection, connection.getresponse()
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            raise StorageError(type(error).__name__) from None

    def get(self, key: str, byte_range: str | None = None):
        """(connection, response) of a GET; `byte_range` is a Range header's
        value, passed on."""
        return self.request("GET", key, extra={"range": byte_range} if byte_range else None)

    def put(self, key: str, data: bytes, content_type: str, extra: dict | None = None) -> None:
        digest = hashlib.sha256(data).hexdigest()
        connection, response = self.request("PUT", key, body=data, payload_sha256=digest,
                                            extra={"content-type": content_type, "content-length": str(len(data)), **(extra or {})})
        try:
            response.read(65536)
            if response.status != 200:
                raise StorageError(f"put_{response.status}")
        finally:
            connection.close()

    def delete(self, key: str) -> None:
        connection, response = self.request("DELETE", key)
        try:
            response.read(65536)
            if response.status not in (200, 204, 404):
                raise StorageError(f"delete_{response.status}")
        finally:
            connection.close()

    def list(self, prefix: str, limit: int = 1000) -> list:
        """The keys under a prefix (one page of at most `limit`)."""
        connection, response = self.request("GET", "", query={"list-type": "2", "prefix": prefix, "max-keys": str(limit)})
        try:
            raw = response.read(4 * 1024 * 1024)
            if response.status != 200:
                raise StorageError(f"list_{response.status}")
        finally:
            connection.close()
        # Our keys are hex paths and plain file names: anything with markup
        # in it is not one of ours and is left alone.
        return [k.decode("ascii") for k in re.findall(rb"<Key>([A-Za-z0-9._/-]{1,1024})</Key>", raw)]
