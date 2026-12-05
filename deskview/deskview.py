#!/usr/bin/env python3
"""The live view of VECTOR's desk (docs/desk.md, "The live view").

A small service in the lab, one per business, on the lab's private network
only. A founder opens it in a browser tab (and shares that tab in the call):
VECTOR's desktop live, the call's chat beside it, and, for an owner, the
keyboard and mouse ("Take the wheel", for the one-time sign-in of step 2).

  * Who may look: a member of the business's company in the session store,
    signed in with their own company account, three ways:
    - on this page, with the Bromigos code on the website (the account's
      device sign-in, `/api/signin/code`): nothing to paste; the sign-in is
      kept, and renewed, until the person signs out;
    - from the BRODEC app, by a desk grant the store signed for this viewer
      (`/api/grant`, docs/sessions.md "VECTOR's desk in the app"): 5
      minutes, once, view only (or, for an owner, the wheel, a grant of its
      own); the app's own sign-in never reaches this view;
    - with a token an app hands over itself (`/api/signin`).
    The view asks the store who a token belongs to (`GET /v1/me` on the
    people's port) and keeps it for that browser, sealed on its own volume,
    until the person signs out: the token's own rights are all the view
    ever uses.
  * The screen: the desk's VNC (its view-only port; an owner's "wheel" its
    control port), carried over a WebSocket to noVNC in the browser. Only
    this service's pod may reach the desk (the lab's network policy); the
    desk itself never sees anyone's token.
  * The chat: a person's message to the call's session, with that person's
    own token (`POST /v1/t/{tenant}/sessions/{id}/messages`): the same chat
    every surface uses. VECTOR reads it through its session grant; a note
    from someone on the desk's people list is that person's direction.
    VECTOR's answers come back from the desk's status port.

Standard library, and `cryptography` for a desk grant's signature
(deskview/requirements.txt, pinned by hash); the page carries noVNC,
MPL-2.0, from the image.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import socket
import socketserver
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
COOKIE = "deskview"
SESSION_DAYS = 30
MAX_BODY = 64 * 1024
MAX_PAGE_BODY = 300 * 1024   # a page's declaration is at most 256 KB (docs/pages.md)
MAX_FRAME = 16 * 1024 * 1024
TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{20,4096}")
SID_RE = re.compile(r"[A-Za-z0-9_-]{43}")
GRANT_DOMAIN = b"bromigos-desk-grant.v1\0"   # the store's desk grant context (sessions.py DESK_GRANT_DOMAIN)
GRANT_AUDIENCE = "desk-viewer"
GRANT_MOST_SECONDS = 300
GRANT_SESSION_SECONDS = 3600                   # a grant's sign-in: an hour, renewed by the app
KEYS_SECONDS = 600
GRANT_GETS = ("/api/me", "/api/desk")          # what a desk grant's sign-in may read: who it is, and the desk's state
AUTH_ISSUER = "https://auth.bromigos.org"
AUTH_CLIENT = "bromigos-cli"                   # the account's own public client (bromigOS lib/bromigos_account.py)
AUTH_SCOPES = "openid offline_access lab:read ghosts:send"
CODE_MOST_SECONDS = 900
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".json": "application/json", ".ico": "image/x-icon", ".woff2": "font/woff2", ".webp": "image/webp", ".txt": "text/plain; charset=utf-8"}


def html_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def log(**line) -> None:
    print(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **line}), flush=True)


class Config:
    """DESKVIEW_CONFIG (JSON), checked at start: a mistake stops it."""

    def __init__(self, data: dict):
        def need(key, kind):
            value = data.get(key)
            if not isinstance(value, kind) or (isinstance(value, str) and not value):
                raise SystemExit(f"deskview: config `{key}` is missing or not a {kind.__name__}")
            return value
        self.tenant = need("tenant", str)
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", self.tenant):
            raise SystemExit("deskview: `tenant` is a company's slug")
        self.store = need("store", str).rstrip("/")
        desk = need("desk", dict)
        self.desk_host = str(desk.get("host") or "")
        self.view_port = int(desk.get("view_port", 5900))
        self.status_port = int(desk.get("status_port", 5901))
        self.control_port = int(desk.get("control_port", 5902))
        if not re.fullmatch(r"[a-z0-9.-]{1,253}", self.desk_host):
            raise SystemExit("deskview: `desk.host` is a host name")
        self.origin = need("origin", str).rstrip("/")
        self.state_dir = need("state_dir", str)
        self.static = data.get("static") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
        self.secure = data.get("secure_cookie", True) is True
        # The account's sign-in service for the code on the website (optional; the account's own defaults).
        signin = data.get("signin") if isinstance(data.get("signin"), dict) else {}
        self.auth_issuer = str(signin.get("issuer") or AUTH_ISSUER).rstrip("/")
        self.auth_client = str(signin.get("client_id") or AUTH_CLIENT)
        if not re.fullmatch(r"https://[a-z0-9.-]{1,200}(:[0-9]{1,5})?|http://(127\.0\.0\.1|localhost):[0-9]{1,5}", self.auth_issuer) \
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", self.auth_client):
            raise SystemExit("deskview: `signin` is {issuer: https://…, client_id}")
        # What a call made, opened afterwards (docs/desk.md, "Made in the call"): the agent-media
        # bucket read with the view's own key, which may get this business's files and nothing else.
        media = data.get("media") if isinstance(data.get("media"), dict) else None
        self.media = None
        if media:
            for key in ("endpoint", "bucket", "region", "prefix", "access_key_file", "secret_key_file"):
                if not isinstance(media.get(key), str) or not media[key]:
                    raise SystemExit(f"deskview: config `media.{key}` is missing")
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", media["prefix"]):
                raise SystemExit("deskview: `media.prefix` is a business's short id")
            self.media = media


# ------------------------------------------------------------ sign-ins

class SignIns:
    """Each browser's sign-in: a random id in an HttpOnly cookie, the
    person's token and who they are, kept on the view's own volume (mode
    600) until they sign out or SESSION_DAYS pass. Only the id's hash is a
    key; the file never holds an id."""

    def __init__(self, directory: str):
        self.path = os.path.join(directory, "signins.json")
        self.lock = threading.Lock()
        self.entries: dict = {}
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                self.entries = {k: v for k, v in data.items() if isinstance(v, dict) and v.get("until", 0) > time.time()}
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(self.entries, handle)
        os.replace(tmp, self.path)

    @staticmethod
    def key(sid: str) -> str:
        return hashlib.sha256(sid.encode("ascii")).hexdigest()

    def add(self, token: str | None, sub: str, role: str, kind: str = "token", refresh: str = "", seconds: float = SESSION_DAYS * 86400) -> str:
        """`kind`: `token` (the person's own token, kept), `view` or `wheel`
        (a desk grant's: no token at all, the screen and nothing else)."""
        sid = secrets.token_urlsafe(32)
        with self.lock:
            entry = {"token": token, "sub": sub, "role": role, "kind": kind, "until": time.time() + seconds}
            if refresh:
                entry["refresh"] = refresh
            self.entries[self.key(sid)] = entry
            self._save()
        return sid

    def find(self, sid: str) -> dict | None:
        if not SID_RE.fullmatch(sid or ""):
            return None
        with self.lock:
            entry = self.entries.get(self.key(sid))
            return {**entry, "key": self.key(sid), "kind": entry.get("kind", "token")} if entry and entry.get("until", 0) > time.time() else None

    def renewed(self, key: str, token: str, refresh: str) -> None:
        """A refreshed sign-in's new token (and refresh token, when the
        account rotated it), in place."""
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None:
                entry["token"] = token
                if refresh:
                    entry["refresh"] = refresh
                self._save()

    def drop(self, sid: str) -> None:
        with self.lock:
            if self.entries.pop(self.key(sid or ""), None) is not None:
                self._save()


# ------------------------------------------------------------ calls out

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def call(url: str, token: str = "", body: dict | None = None, method: str | None = None, timeout: float = 15) -> tuple[int, dict]:
    """(status, JSON object) of one request; 0 when there was no answer."""
    headers = {"Accept": "application/json", "User-Agent": "deskview"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method or ("POST" if data is not None else "GET"), headers=headers)
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as error:
        with error:
            status, raw = error.code, error.read(65536)
    except (urllib.error.URLError, OSError, ValueError):
        return 0, {}
    try:
        answer = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        answer = {}
    return status, answer if isinstance(answer, dict) else {}


# ------------------------------------------------------------ made in the call

MADE_KEY = re.compile(r"([a-z0-9][a-z0-9-]{0,40})/([0-9]{1,15}-[0-9]{1,3})/([a-z0-9][a-z0-9_-]{0,63}\.([a-z0-9]{1,5}))")
MADE_TYPES = {"html": "text/html; charset=utf-8", "md": "text/plain; charset=utf-8", "txt": "text/plain; charset=utf-8", "csv": "text/plain; charset=utf-8",
              "json": "application/json", "png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif", "pdf": "application/pdf",
              "mp4": "video/mp4", "webm": "video/webm", "wav": "audio/wav"}
MAX_MADE_BYTES = 48 * 1024 * 1024
# A page VECTOR made runs in a sandbox with no origin of its own: its script
# runs (charts, tabs, a sortable table), but it can read nothing of this view
# (no cookie, no API) and change nothing here.
# A living page and its live data (docs/pages.md).
PAGE_PATH = re.compile(r"/pages/pg_[0-9a-hjkmnp-tv-z]{26}")
PAGE_LIVE = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/live")
PAGE_ONE = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})")
GROUP_PATH = re.compile(r"/groups/pgg_[0-9a-hjkmnp-tv-z]{26}")
GROUP_ONE = re.compile(r"/api/groups/(pgg_[0-9a-hjkmnp-tv-z]{26})")
PAGE_SAVE = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/save")
# A page as it was shown (docs/pages.md, "As shown"): its copies, one drawn, and keeping one now.
SHOWN_PATH = re.compile(r"/pages/pg_[0-9a-hjkmnp-tv-z]{26}/shown/[1-9][0-9]{0,2}")
PAGE_SHOWN = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/shown(?:/([1-9][0-9]{0,2}))?")
PAGE_KEEP = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/keep")
# A page's life (docs/pages.md, "Life of a page"): delete, restore, review; the
# restorable list; a stamped export built from a copy as shown.
PAGE_LIFE = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/(delete|restore|review|rights)")
PAGE_EXPORT = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/export")
# Sharing a page (docs/pages.md, "Sharing"): inside or outside, its links, and the company's switch.
PAGE_SHARE = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/(share|shares)")
SHARE_ACT = re.compile(r"/api/page-shares/(shr_[0-9a-hjkmnp-tv-z]{26})/(invite|keep|revoke)")
SHARE_READS = {"/api/page-shares": "page-shares", "/api/page-shares/policy": "page-shares/policy", "/api/pages/shared-with-me": "pages/shared-with-me"}
# One editor at a time on a note (docs/pages.md): the lease, taken while typing.
# A diagram widget drawn by the store (docs/pages.md, "Diagrams"), in a look and theme.
PAGE_DIAGRAM = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/widgets/([a-z][a-z0-9_-]{0,31})/diagram")
DIAGRAM_LOOKS, DIAGRAM_THEMES, DIAGRAM_DETAILS = ("holo", "plain", "sketch"), ("dark", "light"), ("route", "full")
NOTE_LEASE = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/widgets/([a-z][a-z0-9_-]{0,31})/lease")
# Comments on a page (docs/pages.md, "Comments"): read, write, resolve.
PAGE_COMMENTS = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/comments")
COMMENT_STATE = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/comments/([1-9][0-9]{0,3})/state")
# What a person's edit may send on (docs/pages.md, "Recall and edit"): the
# store checks every widget again; the person's own token decides who may.
PAGE_EDIT_KEYS = {"title", "widgets", "layout", "about", "topics", "why", "base", "pinned", "time_zone"}
MADE_CSP = "sandbox allow-scripts allow-popups allow-forms allow-modals; default-src * data: blob: 'unsafe-inline' 'unsafe-eval'; frame-ancestors 'self'"


def _read_key(path: str) -> str:
    with open(path, encoding="ascii") as handle:
        return handle.read(1024).strip()


def sigv4_get(url: str, region: str, access_key: str, secret_key: str, when: time.struct_time) -> dict:
    """The headers of an S3 GET signed with AWS Signature Version 4 (path-style
    URL, no query string, an empty body)."""
    parts = urllib.parse.urlsplit(url)
    amz_date = time.strftime("%Y%m%dT%H%M%SZ", when)
    day = amz_date[:8]
    empty = hashlib.sha256(b"").hexdigest()
    headers = {"host": parts.netloc, "x-amz-content-sha256": empty, "x-amz-date": amz_date}
    names = sorted(headers)
    canonical = "\n".join(["GET", parts.path or "/", "", "".join(f"{n}:{headers[n]}\n" for n in names), ";".join(names), empty])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = ("AWS4" + secret_key).encode("utf-8")
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode("utf-8"), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={';'.join(names)}, Signature={signature}"
    headers.pop("host")
    return headers


def fetch_made(media: dict, key: str) -> tuple[int, bytes]:
    url = f"{media['endpoint'].rstrip('/')}/{media['bucket']}/{urllib.parse.quote(key, safe='/-_.~')}"
    try:
        access, secret = _read_key(media["access_key_file"]), _read_key(media["secret_key_file"])
    except OSError:
        return 503, b""
    request = urllib.request.Request(url, headers=sigv4_get(url, media["region"], access, secret, time.gmtime()))
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as response:
            raw = response.read(MAX_MADE_BYTES + 1)
            return (200, raw) if len(raw) <= MAX_MADE_BYTES else (413, b"")
    except urllib.error.HTTPError as error:
        with error:
            return error.code, b""
    except (urllib.error.URLError, OSError, ValueError):
        return 502, b""


# ------------------------------------------------------------ the WebSocket

def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")


def encode_frame(payload: bytes, opcode: int = 0x2) -> bytes:
    """One unmasked frame from the server (RFC 6455, section 5.2)."""
    head = bytes([0x80 | opcode])
    size = len(payload)
    if size < 126:
        head += bytes([size])
    elif size < 1 << 16:
        head += bytes([126]) + struct.pack("!H", size)
    else:
        head += bytes([127]) + struct.pack("!Q", size)
    return head + payload


def read_exact(sock, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


def read_frame(sock) -> tuple[int, bytes]:
    """(opcode, payload) of one frame from a client. A client's frames are
    masked (RFC 6455, 5.1); one that is not ends the connection."""
    first, second = read_exact(sock, 2)
    opcode, masked, size = first & 0x0F, second & 0x80, second & 0x7F
    if not masked:
        raise ConnectionError("an unmasked frame from a client")
    if size == 126:
        size = struct.unpack("!H", read_exact(sock, 2))[0]
    elif size == 127:
        size = struct.unpack("!Q", read_exact(sock, 8))[0]
    if size > MAX_FRAME:
        raise ConnectionError("a frame larger than allowed")
    mask = read_exact(sock, 4)
    data = bytearray(read_exact(sock, size))
    for i in range(size):
        data[i] ^= mask[i % 4]
    return opcode, bytes(data)


def bridge(client, upstream, lock: threading.Lock) -> None:
    """Carry RFB bytes both ways until either side closes: the browser's
    frames' payloads to the desk, the desk's bytes to the browser as binary
    frames. Pings are answered; a close frame ends it."""
    stop = threading.Event()

    def to_desk():
        try:
            while not stop.is_set():
                opcode, payload = read_frame(client)
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    with lock:
                        client.sendall(encode_frame(payload, 0xA))
                    continue
                if opcode in (0x0, 0x1, 0x2) and payload:
                    upstream.sendall(payload)
        except (ConnectionError, OSError):
            pass
        stop.set()

    def to_browser():
        try:
            while not stop.is_set():
                chunk = upstream.recv(65536)
                if not chunk:
                    break
                with lock:
                    client.sendall(encode_frame(chunk))
        except (ConnectionError, OSError):
            pass
        stop.set()

    threads = [threading.Thread(target=to_desk, daemon=True), threading.Thread(target=to_browser, daemon=True)]
    for thread in threads:
        thread.start()
    stop.wait()
    for sock in (upstream, client):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    for thread in threads:
        thread.join(2)


# ------------------------------------------------------------ the desk grant

def ed25519_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    """`cryptography`'s Ed25519 check (deskview/requirements.txt, pinned by
    hash): the view checks the store's signature on a desk grant and holds no
    key. Anything malformed is simply not a signature."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def check_grant(grant: str, sig: str, public_keys: list, tenant: str, now: float) -> dict | None:
    """The grant's body when it is the store's, for this viewer and this
    company, not expired and not too long: its signature over GRANT_DOMAIN
    and its exact bytes, under a key /v1/keys lists. None otherwise."""
    if not isinstance(grant, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,2000}", grant) or not isinstance(sig, str) or not sig.startswith("ed25519:"):
        return None
    try:
        raw = base64.urlsafe_b64decode(grant + "=" * (-len(grant) % 4))
        signature = base64.b64decode(sig[8:], validate=True)
    except ValueError:
        return None
    keys = []
    for entry in public_keys:
        try:
            keys.append(base64.b64decode(str(entry)[8:], validate=True))
        except ValueError:
            continue
    if not any(ed25519_verify(key, GRANT_DOMAIN + raw, signature) for key in keys if str(key) and len(key) == 32):
        return None
    try:
        body = json.loads(raw.decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        return None
    if (not isinstance(body, dict) or body.get("v") != 1 or body.get("aud") != GRANT_AUDIENCE or body.get("tenant") != tenant
            or body.get("kind") not in ("view", "wheel") or body.get("role") not in ("owner", "member") or not isinstance(body.get("sub"), str)
            or (body["kind"] == "wheel" and body["role"] != "owner")
            or not isinstance(body.get("exp"), int) or not isinstance(body.get("iat"), int) or not isinstance(body.get("nonce"), str)
            or not now < body["exp"] <= now + GRANT_MOST_SECONDS + 60 or body["exp"] - body["iat"] > GRANT_MOST_SECONDS):
        return None
    return body


# ------------------------------------------------------------ the app

class View:
    def __init__(self, config: Config, signins: SignIns):
        self.config = config
        self.signins = signins
        self.session_lock = threading.Lock()
        self.session_for: dict = {}   # (repo, issue) -> session id
        self.keys_lock = threading.Lock()
        self.keys_cache: tuple = (0.0, [])
        self.used_nonces: dict = {}   # a desk grant's nonce -> its expiry: each grant once
        self.codes: dict = {}         # a code sign-in's id -> {device_code, until, interval}

    def store_keys(self) -> list:
        """The store's public keys (GET /v1/keys, no token), kept a while."""
        with self.keys_lock:
            at, keys = self.keys_cache
            if keys and time.time() - at < KEYS_SECONDS:
                return keys
        status, answer = call(f"{self.config.store}/v1/keys")
        keys = [k for k in answer.get("resolution") or [] if isinstance(k, str)] if status == 200 else []
        if keys:
            with self.keys_lock:
                self.keys_cache = (time.time(), keys)
        return keys

    def take_nonce(self, nonce: str, until: int) -> bool:
        with self.keys_lock:
            now = time.time()
            self.used_nonces = {k: v for k, v in self.used_nonces.items() if v > now}
            if nonce in self.used_nonces:
                return False
            self.used_nonces[nonce] = until
            return True

    def call_as(self, who: dict, url: str, body: dict | None = None, method: str | None = None, timeout: float = 15) -> tuple[int, dict]:
        """A call with the person's own token; a sign-in from the code on the
        website is renewed once, by its refresh token, when the store says
        the token has expired, so it lasts until they sign out."""
        status, answer = call(url, who.get("token") or "", body, method, timeout)
        if status == 401 and who.get("refresh"):
            fresh = self.refresh(who)
            if fresh:
                status, answer = call(url, fresh, body, method, timeout)
        return status, answer

    def auth(self, path: str, form: dict) -> tuple[int, dict]:
        """One form post to the account's sign-in service."""
        data = urllib.parse.urlencode(form).encode("ascii")
        request = urllib.request.Request(f"{self.config.auth_issuer}{path}", data=data, method="POST",
                                         headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json", "User-Agent": "deskview"})
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=15) as response:
                status, raw = response.status, response.read(65536)
        except urllib.error.HTTPError as error:
            with error:
                status, raw = error.code, error.read(65536)
        except (urllib.error.URLError, OSError, ValueError):
            return 0, {}
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            answer = {}
        return status, answer if isinstance(answer, dict) else {}

    def refresh(self, who: dict) -> str:
        status, answer = self.auth("/oauth2/token", {"grant_type": "refresh_token", "refresh_token": who["refresh"], "client_id": self.config.auth_client})
        token = answer.get("access_token") if status == 200 and isinstance(answer.get("access_token"), str) else ""
        if token and TOKEN_RE.fullmatch(token):
            self.signins.renewed(who["key"], token, answer.get("refresh_token") if isinstance(answer.get("refresh_token"), str) else "")
            who["token"] = token  # renewed
            log(event="signin", decision="renewed")
            return token
        log(event="signin", decision="renew_failed", status=status)
        return ""

    def desk(self, path: str) -> tuple[int, dict]:
        return call(f"http://{self.config.desk_host}:{self.config.status_port}{path}", timeout=5)

    def call_session(self, who: dict) -> tuple[str | None, dict]:
        """The call's session in the store, resolved with the person's own
        token from the desk's call page (`org/repo#n`)."""
        status, desk = self.desk("/status")
        if status != 200 or not isinstance(desk.get("issue"), int) or not isinstance(desk.get("repo"), str):
            return None, {"state": "away", "say": "VECTOR's desk is not running. Start it from the Desk workflow."}
        key = (desk["repo"], desk["issue"])
        with self.session_lock:
            known = self.session_for.get(key)
        if known:
            return known, desk
        ref = urllib.parse.quote(f"{desk['repo']}#{desk['issue']}", safe="")
        status, found = self.call_as(who, f"{self.config.store}/v1/t/{self.config.tenant}/resolve?ref={ref}")
        session = found.get("session_id") if status == 200 and isinstance(found.get("session_id"), str) else None
        if session:
            with self.session_lock:
                self.session_for[key] = session
        return session, desk


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "deskview"
    sys_version = ""
    view: View = None  # set by serve()

    def log_message(self, *_args):
        pass

    # -- helpers
    def _who(self) -> tuple[str, dict | None]:
        cookies = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            cookies[name] = value
        sid = cookies.get(COOKIE, "")
        return sid, self.view.signins.find(sid)

    def _send(self, status: int, body, kind: str = "application/json", extra: dict | None = None) -> None:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                                                    "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _same_origin(self) -> bool:
        """A state-changing request or the WebSocket comes from the view's
        own page: its Origin is the view's (no other site can drive a
        signed-in browser here)."""
        return (self.headers.get("Origin") or "").rstrip("/") == self.view.config.origin

    def _body(self, limit: int = MAX_BODY) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= limit:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    # -- routes
    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/healthz":
            return self._send(200, {"status": "ok"})
        if path == "/ws":
            return self.websocket(urllib.parse.parse_qs(query).get("mode", ["view"])[0])
        if path.startswith("/api/"):
            _sid, who = self._who()
            if who is None:
                return self._send(401, {"error": "sign in"})
            if who["kind"] != "token" and path not in GRANT_GETS:
                return self._send(403, {"error": "the app's view shows the desk only: sign in on this page for the rest"})
            return self.api_get(path, urllib.parse.parse_qs(query), who)
        if path.startswith("/made/"):
            return self.made(urllib.parse.unquote(path[len("/made/"):]))
        if PAGE_PATH.fullmatch(path) or SHOWN_PATH.fullmatch(path) or GROUP_PATH.fullmatch(path) or path == "/pages":
            # A living page (docs/pages.md): the renderer's shell, for a
            # signed-in member; its data comes from /api/pages/<id>/live.
            _sid, who = self._who()
            if who is None or who["kind"] != "token":
                return self._send(303, b"", "text/plain", {"Location": "/?next=" + urllib.parse.quote(path, safe="")})
            return self.static("/pages.html")
        return self.static(path)

    def made(self, key: str):
        """A thing a call made, by its storage key (the call's page links here):
        for a signed-in member only, this business's files only."""
        _sid, who = self._who()
        if who is None or who["kind"] != "token":
            return self._send(303, b"", "text/plain", {"Location": "/?next=" + urllib.parse.quote("/made/" + key, safe="")})
        media = self.view.config.media
        match = MADE_KEY.fullmatch(key)
        if media is None:
            return self._send(503, {"error": "this view opens no stored files (no media configuration)"})
        if not match or match.group(1) != media["prefix"] or match.group(4) not in MADE_TYPES:
            return self._send(404, {"error": "not found"})
        status, raw = fetch_made(media, key)
        log(event="made", decision="served" if status == 200 else "refused", status=status, key=key)
        if status != 200:
            return self._send(404 if status in (403, 404) else 502, {"error": "not in company storage" if status in (403, 404) else "company storage did not answer"})
        kind = MADE_TYPES[match.group(4)]
        extra = {"Content-Disposition": f'inline; filename="{match.group(3)}"'}
        if kind.startswith("text/html"):
            extra["Content-Security-Policy"] = MADE_CSP
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "private, max-age=300")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in extra.items():
            self.send_header(name, value)
        if "Content-Security-Policy" not in extra:
            self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox")
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        if not self._same_origin():
            return self._send(403, {"error": "from the view's own page only"})
        path = self.path.partition("?")[0]
        if path == "/api/signin":
            return self.signin(self._body())
        if path == "/api/grant":
            return self.grant(self._body())
        if path == "/api/signin/code":
            return self.code_start()
        if path == "/api/signin/code/poll":
            return self.code_poll(self._body())
        sid, who = self._who()
        if path == "/api/signout":
            self.view.signins.drop(sid)
            return self._send(200, {"ok": True}, extra={"Set-Cookie": f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"
                                                       + ("; Secure" if self.view.config.secure else "")})
        if who is None:
            return self._send(401, {"error": "sign in"})
        if who["kind"] != "token":
            return self._send(403, {"error": "the app's view shows the desk only: sign in on this page for the rest"})
        if path == "/api/chat":
            return self.chat(self._body(), who)
        if path == "/api/pages/names":
            return self.allow_name(self._body(), who)
        sharing, acting = PAGE_SHARE.fullmatch(path), SHARE_ACT.fullmatch(path)
        if (sharing and sharing.group(2) == "share") or acting or path == "/api/page-shares/policy":
            data = self._body()
            allowed = ({"with", "line", "people"} if sharing else {"sha256", "invitees"} if acting and acting.group(2) == "invite"
                       else {"enabled", "lapse_days"} if path == "/api/page-shares/policy" else set())
            if not isinstance(data, dict) or set(data) - allowed:
                return self._send(400, {"error": "not a share's fields"})
            target = (f"pages/{sharing.group(1)}/share" if sharing else f"page-shares/{acting.group(1)}/{acting.group(2)}" if acting else "page-shares/policy")
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/{target}", {"schema": 1, **data})
            log(event="share", decision=(acting.group(2) if acting else "share") if status == 200 else "refused", status=status)
            if status == 200:
                return self._send(200, answer)
            reason = answer.get("error")
            return self._send(status if status in (400, 403, 404, 409) else 502,
                              {"error": reason.get("message") if isinstance(reason, dict) else "not shared", "code": reason.get("code") if isinstance(reason, dict) else None})
        leasing = NOTE_LEASE.fullmatch(path)
        if leasing:
            data = self._body()
            if not isinstance(data, dict) or set(data) - {"release"} or not isinstance(data.get("release", False), bool):
                return self._send(400, {"error": "take the note, or release it"})
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{leasing.group(1)}/widgets/{leasing.group(2)}/lease",
                                  {"schema": 1, **data})
            if status in (200, 409):
                return self._send(status, {k: answer.get(k) for k in ("status", "until", "seconds", "holder") if answer.get(k) is not None})
            reason = answer.get("error")
            return self._send(status if status in (400, 403, 404) else 502, {"error": reason.get("message") if isinstance(reason, dict) else "not taken"})
        living = PAGE_LIFE.fullmatch(path)
        if living:
            # Delete (a tombstone), restore, or set a review: under the person's own account.
            data = self._body()
            allowed = {"review": {"by", "owner"}, "rights": {"edit", "delete", "audience", "ghosts"}}.get(living.group(2), set())
            if not isinstance(data, dict) or set(data) - allowed:
                return self._send(400, {"error": "a review's date and reviewer, who may do what, or nothing"})
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{living.group(1)}/{living.group(2)}",
                                  {"schema": 1, **data})
            log(event="page", decision=living.group(2) if status == 200 else "refused", status=status)
            if status != 200:
                reason = answer.get("error")
                return self._send(status if status in (400, 403, 404, 409, 410) else 502,
                                  {"error": reason.get("message") if isinstance(reason, dict) else "not changed"})
            return self._send(200, answer)
        commenting = PAGE_COMMENTS.fullmatch(path)
        if commenting:
            return self.comment(commenting.group(1), self._body(), who)
        resolving = COMMENT_STATE.fullmatch(path)
        if resolving:
            data = self._body()
            if not isinstance(data, dict) or set(data) != {"state"} or data["state"] not in ("open", "resolved"):
                return self._send(400, {"error": "open or resolved"})
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{resolving.group(1)}/comments/{resolving.group(2)}/state",
                                  {"schema": 1, "state": data["state"]})
            return self._send(status if status in (200, 400, 403, 404) else 502, answer if status == 200 else {"error": "not changed"})
        keeping = PAGE_KEEP.fullmatch(path)
        if keeping:
            # Keep the page as shown now, under the person's own account.
            data = self._body()
            label = data.get("label") if isinstance(data, dict) else None
            if label is not None and not (isinstance(label, str) and len(label) <= 120):
                return self._send(400, {"error": "a short label, or none"})
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{keeping.group(1)}/shown",
                                  {"schema": 1, "key": secrets.token_hex(16), **({"label": label} if label else {})})
            log(event="page", decision="kept" if status == 200 else "refused", status=status)
            if status != 200:
                reason = answer.get("error")
                return self._send(status if status in (400, 403, 404, 409) else 502, {"error": reason.get("message") if isinstance(reason, dict) else "not kept"})
            return self._send(200, {"number": answer.get("number"), "capped": answer.get("capped") or []})
        saving = PAGE_SAVE.fullmatch(path)
        if saving:
            return self.page_save(saving.group(1), self._body(MAX_PAGE_BODY), who)
        return self._send(404, {"error": "not found"})

    def page_save(self, page_id: str, data: dict, who: dict):
        """A person's edit of a page, as its next version under their own
        account (the store's `POST /v1/t/{tenant}/pages`, ghosts:send)."""
        if not isinstance(data, dict) or not data or set(data) - PAGE_EDIT_KEYS or not isinstance(data.get("widgets"), list):
            return self._send(400, {"error": "a page's title, widgets and the version it was opened at"})
        body = {"schema": 1, "key": secrets.token_hex(16), "page": page_id, **data}
        status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages", body)
        log(event="page", decision="saved" if status == 200 else "refused", status=status)
        if status == 409 and (answer.get("error") or {}).get("code") == "held":
            return self._send(409, {"error": answer["error"].get("message"), "held": {"widget": answer.get("widget"), "holder": answer.get("holder"),
                                                                                   "until": answer.get("until")}})
        if status == 409:
            return self._send(409, {"error": "changed since you opened it", "current_version": answer.get("current_version"), "widgets": answer.get("widgets")})
        if status in (400, 403, 404):
            reason = answer.get("error")
            return self._send(status, {"error": reason.get("message") if isinstance(reason, dict) else "not saved"})
        if status != 200:
            return self._send(502, {"error": "the session store did not answer"})
        # What the store's name screen took out is said to the person who typed
        # it, once, never kept (docs/pages.md, "Names are not kept").
        screened = answer.get("screened") if isinstance(answer.get("screened"), dict) else None
        return self._send(200, {"page_id": answer.get("page_id"), "version": answer.get("version"), **({"screened": screened} if screened else {})})

    def export(self, page_id: str, who: dict):
        """A page as one file that reads nothing (docs/pages.md, "Life of a
        page"): a copy as shown kept now (labelled "Exported"), drawn by the
        same renderer from inside the file, stamped with when, which version,
        and when each number was read. ECharts goes inside with its licence."""
        store = f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{page_id}"
        status, kept = self.view.call_as(who, f"{store}/shown", {"schema": 1, "key": secrets.token_hex(16), "label": "Exported"})
        if status != 200 or not isinstance(kept.get("number"), int):
            return self._send(404 if status in (403, 404, 410) else 502, {"error": "this page cannot be exported now"})
        status, copy = self.view.call_as(who, f"{store}/shown/{kept['number']}")
        if status != 200:
            return self._send(502, {"error": "the session store did not answer"})
        root = os.path.realpath(self.view.config.static)

        def read(name: str) -> str:
            try:
                with open(os.path.join(root, name), encoding="utf-8") as handle:
                    return handle.read()
            except OSError:
                return ""

        def inline_script(text: str) -> str:
            return text.replace("</script", "<\\/script")

        stamp = (f"Exported {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} from Bromigos Pages · version {copy['shown']['version']} · "
                 "the numbers as read then (each widget says when) · this file reads nothing")
        data = base64.b64encode(json.dumps(copy).encode("utf-8")).decode("ascii")
        title = html_escape(str(copy["page"].get("title") or "Page"))
        notice = read("ECHARTS-NOTICE.txt").strip()
        try:
            with open(os.path.join(root, "vector.svg"), "rb") as handle:
                vector = "data:image/svg+xml;base64," + base64.b64encode(handle.read()).decode("ascii")
        except OSError:
            vector = ""
        page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                f"<title>{title}</title><meta name=\"page-live\" content=\"data:application/json;base64,{data}\"><meta name=\"page-export\" content=\"1\">"
                f"<meta name=\"page-vector\" content=\"{vector}\">"
                f"<style>{read('ghost.css')}\n{read('pages.css')}\nfooter.stamp{{margin:24px 16px;color:var(--ink3);font-size:12px}}</style></head>"
                "<body><main class=\"page\" id=\"page\"></main>"
                f"<footer class=\"stamp\">{html_escape(stamp)}</footer>"
                f"<!-- Charts: Apache ECharts 5.6.0, Apache License 2.0. {html_escape(notice)} -->"
                f"<script>{inline_script(read('echarts.min.js'))}</script><script>{inline_script(read('pages.js'))}</script></body></html>")
        name = re.sub(r"[^a-z0-9-]+", "-", str(copy["page"].get("title") or "page").lower()).strip("-")[:60] or "page"
        log(event="page", decision="exported", status=200)
        self.send_response(200)
        raw = page.encode("utf-8")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Disposition", f'attachment; filename="{name}-v{copy["shown"]["version"]}.html"')
        self.end_headers()
        self.wfile.write(raw)

    def comment(self, page_id: str, data: dict, who: dict):
        """A person's comment on a page, under their own account (the store's
        `POST /v1/t/{tenant}/pages/{id}/comments`). One to VECTOR while its desk
        is in the call also tells it there, without the words: VECTOR reads
        the comment, screened, from the page."""
        if not isinstance(data, dict) or set(data) - {"body", "widget", "parent", "to_vector"} or not isinstance(data.get("body"), str):
            return self._send(400, {"error": "a comment's words, and the widget or thread it is on"})
        body = {"schema": 1, "key": secrets.token_hex(16), **data}
        status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{page_id}/comments", body)
        log(event="comment", decision="made" if status == 200 else "refused", status=status)
        if status != 200:
            reason = answer.get("error")
            return self._send(status if status in (400, 403, 404, 409) else 502, {"error": reason.get("message") if isinstance(reason, dict) else "not written"})
        told = False
        if data.get("to_vector") is True:
            session, desk = self.view.call_session(who)
            if session and desk.get("state") not in (None, "away"):
                note = {"schema": 1, "key": secrets.token_hex(16), "kind": "note", "reply_to": None, "refs": [], "from_session": None, "expires_in": 3600,
                        "text": f"I asked you something on a page (comment {answer.get('number')}): open_page {page_id} and see `asked`."}
                told = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/sessions/{session}/messages", note)[0] == 200
        screened = answer.get("screened") if isinstance(answer.get("screened"), dict) else None
        return self._send(200, {"number": answer.get("number"), "told_vector": told, **({"direction_id": answer["direction_id"]} if answer.get("direction_id") else {}),
                                **({"screened": screened} if screened else {})})

    def allow_name(self, data: dict, who: dict):
        """An owner marks a name the screen took out as one of the company's own
        (the store's `POST /v1/t/{tenant}/pages/names`, owners, ghosts:answer)."""
        if who["role"] != "owner":
            return self._send(403, {"error": "an owner says which names are the company's own"})
        if not isinstance(data, dict) or set(data) - {"name", "allow"} or not isinstance(data.get("name"), str) or not isinstance(data.get("allow"), bool):
            return self._send(400, {"error": "a name, and whether it is allowed"})
        status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/names",
                              {"schema": 1, "name": data["name"], "allow": data["allow"]})
        log(event="names", decision="changed" if status == 200 else "refused", status=status)
        if status == 200:
            return self._send(200, {"names": answer.get("names") or []})
        reason = answer.get("error")
        return self._send(status if status in (400, 403, 409) else 502,
                          {"error": reason.get("message") if isinstance(reason, dict) else "an owner's sign-in in this browser can do this from settings"})

    def static(self, path: str):
        if path in ("", "/"):
            path = "/index.html"
        root = os.path.realpath(self.view.config.static)
        full = os.path.realpath(os.path.join(root, path.lstrip("/")))
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            return self._send(404, {"error": "not found"})
        kind = TYPES.get(os.path.splitext(full)[1])
        if kind is None:
            return self._send(404, {"error": "not found"})
        with open(full, "rb") as handle:
            return self._send(200, handle.read(), kind)

    def signin(self, data: dict):
        token = data.get("token") if isinstance(data.get("token"), str) else ""
        token = token.strip()
        if not TOKEN_RE.fullmatch(token):
            return self._send(400, {"error": "an access token or personal access token of your account"})
        return self._signed_in(token)

    def grant(self, data: dict):
        """A desk grant from the app (docs/sessions.md, "VECTOR's desk in the
        app"): the store's signature under its desk grant context, for this
        viewer and company, five minutes at most, each grant once. A view-only
        sign-in (or an owner's wheel) for an hour, with no token behind it."""
        data = data if isinstance(data, dict) else {}
        body = check_grant(data.get("grant"), data.get("sig"), self.view.store_keys(), self.view.config.tenant, time.time())
        if body is None:
            log(event="grant", decision="refused", reason="not_a_grant")
            return self._send(403, {"error": "not a desk grant for this view, or it has expired"})
        if not self.view.take_nonce(body["nonce"], body["exp"]):
            log(event="grant", decision="refused", reason="used")
            return self._send(403, {"error": "that grant was used already"})
        sid = self.view.signins.add(None, body["sub"], body["role"], kind=body["kind"], seconds=GRANT_SESSION_SECONDS)
        log(event="grant", decision="signed_in", kind=body["kind"], role=body["role"])
        cookie = f"{COOKIE}={sid}; Max-Age={GRANT_SESSION_SECONDS}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self.view.config.secure else "")
        return self._send(200, {"ok": True, "role": body["role"], "kind": body["kind"]}, extra={"Set-Cookie": cookie})

    def code_start(self):
        """The Bromigos code on the website: the account's device sign-in. The
        page shows the code and the address; nothing is pasted here."""
        status, answer = self.view.auth("/oauth2/device/auth", {"client_id": self.view.config.auth_client, "scope": AUTH_SCOPES})
        needed = ("device_code", "user_code", "verification_uri")
        if status != 200 or not all(isinstance(answer.get(k), str) for k in needed):
            log(event="signin", decision="code_unavailable", status=status)
            return self._send(502, {"error": "the account's sign-in did not answer: try again"})
        flow = secrets.token_urlsafe(24)
        seconds = min(int(answer.get("expires_in") or 600), CODE_MOST_SECONDS)
        with self.view.keys_lock:
            now = time.time()
            self.view.codes = {k: v for k, v in self.view.codes.items() if v["until"] > now}
            self.view.codes[flow] = {"device_code": answer["device_code"], "until": now + seconds}
        return self._send(200, {"flow": flow, "user_code": answer["user_code"], "verification_uri": answer["verification_uri"],
                                "verification_uri_complete": answer.get("verification_uri_complete") or "", "expires_in": seconds,
                                "interval": max(2, int(answer.get("interval") or 5))})

    def code_poll(self, data: dict):
        flow = data.get("flow") if isinstance(data, dict) and isinstance(data.get("flow"), str) else ""
        with self.view.keys_lock:
            pending = self.view.codes.get(flow)
        if pending is None or pending["until"] < time.time():
            return self._send(410, {"state": "expired", "error": "that code has expired: start again"})
        status, answer = self.view.auth("/oauth2/token", {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                                          "device_code": pending["device_code"], "client_id": self.view.config.auth_client})
        if status == 200 and isinstance(answer.get("access_token"), str) and TOKEN_RE.fullmatch(answer["access_token"]):
            with self.view.keys_lock:
                self.view.codes.pop(flow, None)
            refresh = answer.get("refresh_token") if isinstance(answer.get("refresh_token"), str) else ""
            return self._signed_in(answer["access_token"], refresh)
        reason = answer.get("error")
        if reason in ("authorization_pending", "slow_down"):
            return self._send(202, {"state": "pending", "slow": reason == "slow_down"})
        with self.view.keys_lock:
            self.view.codes.pop(flow, None)
        log(event="signin", decision="code_refused", reason=str(reason)[:40])
        return self._send(403, {"state": "refused", "error": "the sign-in was not approved: start again"})

    def _signed_in(self, token: str, refresh: str = ""):
        status, me = call(f"{self.view.config.store}/v1/me", token)
        if status != 200:
            log(event="signin", decision="refused", reason=f"store_{status}")
            return self._send(403, {"error": "the session store did not take that token"})
        role = next((t.get("role") for t in me.get("tenants") or [] if isinstance(t, dict) and t.get("slug") == self.view.config.tenant), None)
        if role not in ("owner", "member") or not isinstance(me.get("sub"), str):
            log(event="signin", decision="refused", reason="not_a_member")
            return self._send(403, {"error": "that account is not an owner or member of this company"})
        sid = self.view.signins.add(token, me["sub"], role, refresh=refresh)
        log(event="signin", decision="signed_in", role=role, kept="renewed" if refresh else "token")
        cookie = f"{COOKIE}={sid}; Max-Age={SESSION_DAYS * 86400}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self.view.config.secure else "")
        return self._send(200, {"ok": True, "role": role}, extra={"Set-Cookie": cookie})

    def api_get(self, path: str, query: dict, who: dict):
        listed = {"/api/pages": "pages", "/api/groups": "page-groups"}.get(path)
        grouped = GROUP_ONE.fullmatch(path)
        if listed or grouped:
            # The company's shelf (pages and groups) and one group with its pages, as the store lets this person see them.
            target = f"page-groups/{grouped.group(1)}" if grouped else listed
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/{target}")
            return self._send(status if status in (200, 404) else 502, answer if status == 200 else {"error": "not here, or not on this lab yet"})
        sharing = PAGE_SHARE.fullmatch(path)
        if path in SHARE_READS or (sharing and sharing.group(2) == "shares"):
            # Shares, under the person's own account: an owner sees every one, a member their own.
            target = SHARE_READS.get(path) or f"pages/{sharing.group(1)}/shares"
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/{target}")
            return self._send(status if status in (200, 404) else 502, answer if status == 200 else {"error": "not here, or not on this lab yet"})
        if path == "/api/pages/deleted":
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/deleted")
            return self._send(status if status in (200, 404) else 502, answer if status == 200 else {"error": "not on this lab yet"})
        exporting = PAGE_EXPORT.fullmatch(path)
        if exporting:
            return self.export(exporting.group(1), who)
        commented = PAGE_COMMENTS.fullmatch(path)
        if commented:
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{commented.group(1)}/comments")
            return self._send(status if status in (200, 404) else 502, answer if status == 200 else {"error": "not here, or not on this lab yet"})
        shown = PAGE_SHOWN.fullmatch(path)
        if shown:
            # A page's copies as shown, or one of them, as the store lets this person see them.
            target = f"pages/{shown.group(1)}/shown" + (f"/{shown.group(2)}" if shown.group(2) else "")
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/{target}")
            return self._send(status if status in (200, 404) else 502, answer if status == 200 else {"error": "not here, or not on this lab yet"})
        one = PAGE_ONE.fullmatch(path)
        if one:
            # The page's declaration and versions, for the editor.
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{one.group(1)}")
            return self._send(status if status in (200, 404) else 502, answer if status == 200 else {"error": "no such page here"})
        drawing = PAGE_DIAGRAM.fullmatch(path)
        if drawing:
            # A diagram as the store drew it, with the person's own token (the store decides who may open the page).
            look, theme, detail = query.get("look", ["holo"])[0], query.get("theme", ["dark"])[0], query.get("detail", ["route"])[0]
            if look not in DIAGRAM_LOOKS or theme not in DIAGRAM_THEMES or detail not in DIAGRAM_DETAILS:
                return self._send(400, {"error": "a look (holo, plain), a theme (dark, light) and a detail (route, full)"})
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{drawing.group(1)}/widgets/{drawing.group(2)}/diagram"
                                  f"?look={look}&theme={theme}&detail={detail}")
            return self._send(status if status in (200, 400, 404) else 502, answer if status == 200 else {"error": "no such diagram here"})
        live = PAGE_LIVE.fullmatch(path)
        if live:
            # The page's latest version with each widget's reading, read from
            # the store with the person's own token: the store decides what
            # this person may open (another company's or an owners' page: 404).
            status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/pages/{live.group(1)}/live")
            log(event="page", decision="served" if status == 200 else "refused", status=status)
            if status == 404 and not answer.get("page"):
                return self._send(404, {"error": "no such page here, or not on this lab yet"})
            return self._send(status if status in (200, 400, 401, 403, 404) else 502, answer if status == 200 else {"error": "the session store did not answer"})
        if path == "/api/me":
            return self._send(200, {"sub": who["sub"], "role": who["role"], "tenant": self.view.config.tenant, "kind": who["kind"]})
        if path == "/api/desk":
            session, desk = self.view.call_session(who)
            return self._send(200, {"desk": desk, "session": session})
        if path == "/api/chat":
            session, desk = self.view.call_session(who)
            after_reply = query.get("reply", ["0"])[0]
            replies = []
            if desk.get("state") != "away":
                status, answer = self.view.desk(f"/replies?after={int(after_reply) if after_reply.isdigit() else 0}")
                replies = answer.get("replies") if status == 200 and isinstance(answer.get("replies"), list) else []
            messages = []
            if session:
                after = query.get("message", ["0"])[0]
                status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/sessions/{session}/messages"
                                      f"?after={int(after) if after.isdigit() else 0}")
                if status == 401:
                    return self._send(401, {"error": "your sign-in has expired: sign in again"})
                for m in answer.get("messages") or [] if status == 200 else []:
                    if isinstance(m, dict) and m.get("to_session") == session and (m.get("from") or {}).get("kind") == "person":
                        messages.append({"number": m.get("number"), "text": m.get("text"), "state": m.get("state"), "at": m.get("created_at"),
                                         "mine": (m.get("from") or {}).get("sub") == who["sub"]})
            return self._send(200, {"replies": replies, "messages": messages, "session": session})
        return self._send(404, {"error": "not found"})

    def chat(self, data: dict, who: dict):
        text = data.get("text") if isinstance(data.get("text"), str) else ""
        text = text.strip()
        if not 1 <= len(text) <= 2000:
            return self._send(400, {"error": "1 to 2000 characters"})
        session, _desk = self.view.call_session(who)
        if not session:
            return self._send(409, {"error": "VECTOR's desk is not running, or its session is not in the store yet"})
        body = {"schema": 1, "key": secrets.token_hex(16), "kind": "note", "text": text, "reply_to": None, "refs": [], "from_session": None,
                "expires_in": 3600}
        status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/sessions/{session}/messages", body)
        log(event="chat", decision="sent" if status == 200 else "refused", status=status)
        if status == 401:
            return self._send(401, {"error": "your sign-in has expired: sign in again"})
        if status != 200:
            return self._send(502, {"error": "the session store did not take the message", "status": status})
        return self._send(200, {"ok": True, "state": answer.get("state"), "number": answer.get("number")})

    def websocket(self, mode: str):
        _sid, who = self._who()
        if who is None:
            return self._send(401, {"error": "sign in"})
        if not self._same_origin():
            return self._send(403, {"error": "from the view's own page only"})
        if mode not in ("view", "control") or (mode == "control" and (who["role"] != "owner" or who["kind"] == "view")):
            # The wheel: an owner signed in here, or an owner's wheel grant (asked for on its own, each time).
            return self._send(403, {"error": "the keyboard and mouse are an owner's"})
        key = self.headers.get("Sec-WebSocket-Key") or ""
        if (self.headers.get("Upgrade") or "").lower() != "websocket" or not re.fullmatch(r"[A-Za-z0-9+/]{22}==", key):
            return self._send(400, {"error": "a WebSocket"})
        port = self.view.config.control_port if mode == "control" else self.view.config.view_port
        try:
            upstream = socket.create_connection((self.view.config.desk_host, port), timeout=5)
            upstream.settimeout(None)
        except OSError:
            return self._send(503, {"error": "VECTOR's desk is not running"})
        offered = [p.strip() for p in (self.headers.get("Sec-WebSocket-Protocol") or "").split(",") if p.strip()]
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept_key(key))
        if "binary" in offered:
            self.send_header("Sec-WebSocket-Protocol", "binary")
        self.end_headers()
        self.wfile.flush()
        log(event="screen", decision="opened", mode=mode, role=who["role"])
        self.close_connection = True
        bridge(self.connection, upstream, threading.Lock())
        log(event="screen", decision="closed", mode=mode)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(config: Config, host: str = "0.0.0.0", port: int = 8095) -> Server:
    os.makedirs(config.state_dir, exist_ok=True)
    Handler.view = View(config, SignIns(config.state_dir))
    server = Server((host, port), Handler)
    return server


def main() -> int:
    with open(os.environ.get("DESKVIEW_CONFIG", "/config/config.json"), encoding="utf-8") as handle:
        config = Config(json.load(handle))
    server = serve(config, port=int(os.environ.get("DESKVIEW_PORT", "8095")))
    log(event="start", tenant=config.tenant, desk=config.desk_host)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
