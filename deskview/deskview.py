#!/usr/bin/env python3
"""The live view of VECTOR's desk (docs/desk.md, "The live view").

A small service in the lab, one per business, on the lab's private network
only. A founder opens it in a browser tab (and shares that tab in the call):
VECTOR's desktop live, the call's chat beside it, and, for an owner, the
keyboard and mouse ("Take the wheel", for the one-time sign-in of step 2).

  * Who may look: a member of the business's company in the session store,
    signed in with their own company account, three ways:
    - on this page, with their Bromigos account in one click: the account's
      standard sign-in redirect (OpenID Connect's authorization code with
      PKCE, `/signin/start` and `/signin/callback`, the view's own
      first-party client), so a browser already signed in to Bromigos goes
      straight through; or, on a TV or a phone, with the code on the website
      (the account's device sign-in, `/api/signin/code`), whose page opens
      by itself with the code filled in. Nothing to paste; the sign-in is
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
    control port), carried over a WebSocket to noVNC in the browser; on a
    KasmVNC desk, its `viewer` or `pilot` to Kasm's own client, which the
    view carries from the desk under /kasm/. Only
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
import binascii
import concurrent.futures
import hashlib
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import signal
import socket
import socketserver
import struct
import sys
import threading
import time
import typing
import urllib.error
import urllib.parse
import urllib.request

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
COOKIE = "deskview"
SESSION_DAYS = 30
MAX_BODY = 64 * 1024
MAX_PAGE_BODY = 300 * 1024   # a page's declaration is at most 256 KB (docs/pages.md)
MAX_FRAME = 16 * 1024 * 1024
# Take over and hand back (docs/desk.md): a wheel taken here whose last control screen closed this long ago
# (a tab closed, a laptop shut) is handed back to VECTOR by itself, as "left".
WHEEL_LEFT_SECONDS = 20
DESKS_SECONDS = 5             # with two desks: how often they are asked which one is in use
DESK_MISSES = 3               # and how many answers the shown one may miss before the view leaves it
DESK_EVENTS_SECONDS = 35      # the desk sends a keep-alive every 15 s; silence this long is a failed stream
TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{20,4096}")
SID_RE = re.compile(r"[A-Za-z0-9_-]{43}")
GRANT_DOMAIN = b"bromigos-desk-grant.v1\0"   # the store's desk grant context (sessions.py DESK_GRANT_DOMAIN)
GRANT_AUDIENCE = "desk-viewer"
GRANT_MOST_SECONDS = 300                       # a wheel link: once, within five minutes
VIEW_GRANT_MOST_SECONDS = 24 * 3600            # a view link: long-lived, opened again until it expires
GRANT_SESSION_SECONDS = 3600                   # a wheel grant's sign-in: an hour, renewed by the app
# Separate links for watching and control (docs/desk.md, "Links to watch and to control"): a wheel grant's sign-in
# may open the wheel for this long, then it watches only; each control screen needs a ticket of its own, once,
# within a minute, for the sign-in that asked for it.
WHEEL_RIGHT_SECONDS = 900
WHEEL_TICKET_SECONDS = 60
KEYS_SECONDS = 600
GRANT_GETS = ("/api/me", "/api/desk", "/api/desk/events", "/api/doctor")
CHECK_SUB_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
CHECK_KEY_RE = re.compile(r"[0-9a-f]{32}")
CHECK_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
CHECK_REPORT_CHARS = 1500
AUTH_ISSUER = "https://auth.bromigos.org"
AUTH_CLIENT = "bromigos-cli"                   # the account's own public client (bromigOS lib/bromigos_account.py)
# `profile email`: the ID token's callsign or address, for the page's "Signed in as ..." alone.
AUTH_SCOPES = "openid offline_access profile email lab:read ghosts:send"
CODE_MOST_SECONDS = 900
FLOW_COOKIE = "deskview_signin"                # binds a redirect sign-in to the browser that started it
FLOW_SECONDS = 600
FLOWS_AT_MOST = 500
NEXT_RE = re.compile(r"/(?!/)[A-Za-z0-9._~/%-]{0,500}")
AUTH_CODE_RE = re.compile(r"[A-Za-z0-9._~+/=-]{8,2048}")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".json": "application/json", ".ico": "image/x-icon", ".woff2": "font/woff2", ".webp": "image/webp", ".txt": "text/plain; charset=utf-8"}


def html_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def log(**line) -> None:
    print(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **line}), flush=True)


class Desk(typing.NamedTuple):
    host: str
    screen: str


class Desks:
    """The desk the view shows, when a company has two: the one in a call or a
    sign-in, else the one that is up. It stays with a desk in use, and over a
    few answers it misses. **It never changes while a person acts on it**: from
    the first byte of a control screen to its last, while the wheel is held
    (`held`), and through each request that does something there (`pin`). So
    what somebody types goes to the desk they see. `moved`: the pages' screens
    are let go, and open again on the other desk. Asked at most every
    DESKS_SECONDS, by one request at a time, and no other waits for it."""

    def __init__(self, desks: list, status_port: int, ask=None, clock=time.monotonic, moved=lambda: None, held=lambda: False):
        self.desks, self.clock, self.moved, self.held = desks, clock, moved, held
        self.ask = ask or (lambda desk: call(f"http://{desk.host}:{status_port}/status", timeout=2))
        self.lock = threading.Lock()
        self.shown, self.missed, self.read = desks[0], DESK_MISSES, float("-inf")
        self.pins, self.reading = 0, False

    def now(self) -> Desk:
        if len(self.desks) == 1:
            return self.shown
        with self.lock:
            if self.reading or self.pins or self.held() or self.clock() - self.read < DESKS_SECONDS:
                return self.shown
            self.reading = True
        said, went = {}, False
        try:
            with concurrent.futures.ThreadPoolExecutor(len(self.desks)) as pool:
                said = dict(zip(self.desks, pool.map(self.ask, self.desks)))
        finally:
            with self.lock:
                self.reading, self.read = False, self.clock()
                if said and not self.pins and not self.held():
                    went = self._choose(said)
        if went:
            log(event="desk", shown=self.shown.host)
            self.moved()
        return self.shown

    def _choose(self, said: dict) -> bool:
        up = [desk for desk in self.desks if said[desk][0] == 200]
        # The workflow's desk is up only for a call or a sign-in; the always-on one says whether it has one.
        used = [desk for desk in up if not said[desk][1].get("service") or said[desk][1].get("in_call") or (said[desk][1].get("wheel") or {}).get("held")]
        self.missed = 0 if self.shown in up else self.missed + 1
        if self.shown in used or 0 < self.missed < DESK_MISSES or (self.shown in up and not used):
            return False
        other = (used or up or self.desks)[0]
        went, self.shown = other != self.shown, other
        self.missed = 0 if other in up else DESK_MISSES
        return went

    def pin(self) -> "Pin":
        return Pin(self)


class Pin:
    """The desk shown now, and no other until `release` (once, however often it is called)."""

    def __init__(self, desks: Desks):
        desks.now()
        self.desks, self.lock, self.on = desks, threading.Lock(), True
        with desks.lock:
            desks.pins += 1
            self.desk = desks.shown

    def release(self) -> None:
        with self.lock:
            on, self.on = self.on, False
        if on:
            with self.desks.lock:
                self.desks.pins -= 1

    def __enter__(self) -> Desk:
        return self.desk

    def __exit__(self, *_error) -> None:
        self.release()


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
        # The desk's screen server (docs/desk-always-on.md, "The screen"): `x11vnc`, raw RFB on
        # view_port and control_port (the workflow's desk), or `kasm`, KasmVNC's one WebSocket on
        # kasm_port, as its `viewer` (watching) or its `pilot` (the wheel), whose passwords are the
        # files `viewer` and `pilot` in kasm_dir. A browser never sees them.
        self.screen = str(desk.get("screen") or "x11vnc")
        if self.screen not in ("x11vnc", "kasm"):
            raise SystemExit("deskview: `desk.screen` is x11vnc or kasm")
        self.kasm_port = int(desk.get("kasm_port", 8444))
        self.kasm_dir = str(desk.get("kasm_dir") or "/kasm")
        self.desks = [Desk(self.desk_host, self.screen)]
        # While a company has both desks (docs/desk-always-on.md, "Tried out on named calls"): the
        # always-on one beside `host`, the workflow's. The view shows the one in use (`Desks`).
        both = desk.get("always_on")
        if both is not None:
            if (not isinstance(both, dict) or set(both) - {"host", "screen"} or not isinstance(both.get("host"), str)
                    or not re.fullmatch(r"[a-z0-9.-]{1,253}", both["host"]) or both["host"] == self.desk_host
                    or both.get("screen", "kasm") not in ("x11vnc", "kasm")):
                raise SystemExit("deskview: `desk.always_on` is {host, screen: x11vnc or kasm}, another desk than `desk.host`")
            self.desks.append(Desk(both["host"], both.get("screen", "kasm")))
        # VECTOR's Workspace seat (lab-infra agent-broker `desk.seat`), for the guided
        # sign-in: Google's sign-in on the desk with this address filled in. Optional.
        self.seat = str(desk.get("seat") or "")
        if self.seat and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}@[a-z0-9.-]{1,200}\.[a-z]{2,63}", self.seat):
            raise SystemExit("deskview: `desk.seat` is one lower-case address")
        self.origin = need("origin", str).rstrip("/")
        self.state_dir = need("state_dir", str)
        self.static = data.get("static") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
        self.secure = data.get("secure_cookie", True) is True
        # The account's sign-in service for the code on the website (optional; the account's own defaults).
        signin = data.get("signin") if isinstance(data.get("signin"), dict) else {}
        self.auth_issuer = str(signin.get("issuer") or AUTH_ISSUER).rstrip("/")
        self.auth_client = str(signin.get("client_id") or AUTH_CLIENT)
        # The view's own first-party client for the redirect sign-in (platform identity
        # hydra/clients/bromigos-deskview.json): its redirect is this view's
        # `<origin>/signin/callback`. Absent: the code on the website alone.
        self.web_client = str(signin.get("web_client_id") or "")
        if not re.fullmatch(r"https://[a-z0-9.-]{1,200}(:[0-9]{1,5})?|http://(127\.0\.0\.1|localhost):[0-9]{1,5}", self.auth_issuer) \
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", self.auth_client) \
                or (self.web_client and not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", self.web_client)):
            raise SystemExit("deskview: `signin` is {issuer: https://…, client_id, web_client_id}")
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
        # The end-to-end check (docs/desk-always-on.md, "The check before every call"): its
        # identities (a member's account each, never an owner's), which may take the wheel
        # inside a check window alone; and the in-cluster origin its headless browser uses,
        # on which only those identities may sign in.
        check = data.get("check") if isinstance(data.get("check"), dict) else {}
        subs = check.get("subs") or []
        if not isinstance(subs, list) or not all(isinstance(x, str) and CHECK_SUB_RE.fullmatch(x) for x in subs):
            raise SystemExit("deskview: `check.subs` is a list of account ids")
        self.check_subs = frozenset(subs)
        self.check_origin = str(check.get("origin") or "").rstrip("/")
        if self.check_origin and not re.fullmatch(r"http://[a-z0-9.-]{1,200}(:[0-9]{1,5})?", self.check_origin):
            raise SystemExit("deskview: `check.origin` is the view's in-cluster http address")
        self.check_channel = check.get("channel") or {"kind": "company"}
        if self.check_channel != {"kind": "company"} and not (isinstance(self.check_channel, dict) and set(self.check_channel) == {"kind", "line"}
                                                              and self.check_channel.get("kind") == "line" and isinstance(self.check_channel.get("line"), str)):
            raise SystemExit("deskview: `check.channel` is {kind: company} or {kind: line, line: <key>}")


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

    def add(self, token: str | None, sub: str, role: str, kind: str = "token", refresh: str = "", seconds: float = SESSION_DAYS * 86400,
            name: str = "", client: str = "", wheel_seconds: float = 0) -> str:
        """`kind`: `token` (the person's own token, kept), `view` or `wheel`
        (a desk grant's: no token at all, the screen and nothing else).
        `name`: who signed in, in words, for the page alone (`token_name`);
        `client`: the account's client its refresh token belongs to, when it
        is not the code's (the redirect sign-in's own)."""
        sid = secrets.token_urlsafe(32)
        with self.lock:
            entry = {"token": token, "sub": sub, "role": role, "kind": kind, "until": time.time() + seconds}
            if kind == "wheel":
                # The wheel for minutes; the sign-in watches on after that.
                entry["wheel_until"] = time.time() + (wheel_seconds or WHEEL_RIGHT_SECONDS)
            if refresh:
                entry["refresh"] = refresh
            if name:
                entry["name"] = name
            if client:
                entry["client"] = client
            self.entries[self.key(sid)] = entry
            self._save()
        return sid

    def find(self, sid: str) -> dict | None:
        if not SID_RE.fullmatch(sid or ""):
            return None
        with self.lock:
            entry = self.entries.get(self.key(sid))
            if not entry or entry.get("until", 0) <= time.time():
                return None
            kind = entry.get("kind", "token")
            if kind == "wheel" and entry.get("wheel_until", 0) <= time.time():
                kind = "view"
            return {**entry, "key": self.key(sid), "kind": kind}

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


# ------------------------------------------------------------ the account's sign-in

def pkce() -> tuple[str, str]:
    """RFC 7636's verifier and its S256 challenge, made as the store makes
    Google's (sessions/connect.py `pkce`): the standard library's random
    bytes and SHA-256, nothing of our own."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def token_name(answer: dict) -> str:
    """Who signed in, in words, for the page's "Signed in as ...": the ID
    token's callsign, name or address. The view had the ID token straight
    from the account's token endpoint over TLS (OpenID Connect Core 3.1.3.7,
    6), and only shows it: what a person may do is the store's answer to
    their access token, never this."""
    id_token = answer.get("id_token") if isinstance(answer, dict) else None
    if not isinstance(id_token, str) or id_token.count(".") != 2 or len(id_token) > 16384:
        return ""
    part = id_token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return ""
    for key in ("preferred_username", "name", "email"):
        value = claims.get(key) if isinstance(claims, dict) else None
        if isinstance(value, str) and 0 < len(value.strip()) <= 120:
            return value.strip()
    return ""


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
PAGE_MEETINGS = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/meetings")
# A meeting's graph ref, as the store writes it (sessions/links.py:76): its start is group 1.
MEETING_REF = re.compile(r"calendar/[A-Za-z0-9_]{5,90}@(20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z)")
PAGE_PICTURE = re.compile(r"/api/pages/(pg_[0-9a-hjkmnp-tv-z]{26})/pictures/(art_[0-9a-hjkmnp-tv-z]{26})")
MAX_PAGE_PICTURE = 8 * 1024 * 1024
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


# The screens open now, each as (browser's socket, desk's socket): closed all at once when the
# view is told to stop (close_screens), so the desk's x11vnc sees each one end.
SCREENS: set = set()
SCREENS_LOCK = threading.Lock()


def close_screens() -> int:
    """End every open screen: the desk's side first, so x11vnc reads its
    end (FIN) while this pod's network is still there, then the browser's.
    Returns how many."""
    with SCREENS_LOCK:
        open_now = list(SCREENS)
    for pair in open_now:
        for sock in reversed(pair):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    return len(open_now)


def stop_on_term(server) -> None:
    """On SIGTERM (the pod replaced or stopped): close every screen to the
    desk, then stop serving, so main() returns and the process exits well
    inside the pod's grace. Without this, Python as the container's first
    process ignores SIGTERM and is killed at the end of the grace, with the
    desk's sockets left to whatever the pod's teardown does to them."""
    def on_term(_signum, _frame):
        log(event="stop", screens=close_screens())
        threading.Thread(target=server.shutdown, name="stop", daemon=True).start()
    signal.signal(signal.SIGTERM, on_term)


def _shut(sock) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


KASM_PATH = "/websockify"
KASM_USERS = {"view": "viewer", "control": "pilot"}
# Kasm's web client, carried from the desk (Handler.kasm_file): its files by name, no folder that is
# KasmVNC's API or a download, at most this large each, and the page that embeds it is the only one
# that may frame it. Its own page has one inline script and its decoders a WebAssembly module.
KASM_FILE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){0,6}")
KASM_NOT_FILES = {"api", "websockify", "Downloads"}
KASM_FILE_MOST = 32 * 1024 * 1024
KASM_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
              ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
              ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".wasm": "application/wasm",
              ".mp3": "audio/mpeg", ".oga": "audio/ogg", ".txt": "text/plain; charset=utf-8"}
KASM_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; "
            "frame-ancestors 'self'; base-uri 'self'; form-action 'none'")


class KasmScreen:
    """KasmVNC's WebSocket, as `bridge` uses a desk's raw RFB socket:
    `sendall` sends the browser's bytes as one masked binary frame, `recv`
    returns the next frame's bytes (answering pings; a close is the end),
    `shutdown` ends the connection. Opened as the screen's `viewer` or its
    `pilot` with HTTP Basic, which KasmVNC checks on the upgrade, and with an
    Origin, without which KasmVNC refuses the upgrade."""

    def __init__(self, sock):
        self.sock = sock
        self.send_lock = threading.Lock()
        self.pending = b""

    @classmethod
    def open(cls, host: str, port: int, user: str, password: str, timeout: float = 5.0) -> "KasmScreen":
        sock = socket.create_connection((host, port), timeout=timeout)
        try:
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            basic = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
            where = f"{host}:{port}"
            sock.sendall((f"GET {KASM_PATH} HTTP/1.1\r\nHost: {where}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: binary\r\n"
                          f"Origin: http://{where}\r\nAuthorization: Basic {basic}\r\n\r\n").encode("ascii"))
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("KasmVNC closed the upgrade")
                head += chunk
                if len(head) > 16384:
                    raise ConnectionError("KasmVNC's answer is too long")
            head, rest = head.split(b"\r\n\r\n", 1)
            lines = head.decode("latin-1").split("\r\n")
            status = lines[0].split(" ")
            if len(status) < 2 or status[1] != "101":
                raise PermissionError(f"KasmVNC answered {' '.join(status[1:3])}")
            accept = next((l.split(":", 1)[1].strip() for l in lines[1:] if l.lower().startswith("sec-websocket-accept:")), "")
            if accept != accept_key(key):
                raise ConnectionError("KasmVNC's upgrade is not for this key")
        except Exception:
            sock.close()
            raise
        sock.settimeout(None)
        screen = cls(sock)
        screen.pending = rest
        return screen

    def _read(self, size: int) -> bytes:
        data = b""
        if self.pending:
            data, self.pending = self.pending[:size], self.pending[size:]
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                raise ConnectionError("closed")
            data += chunk
        return data

    def _frame(self, payload: bytes, opcode: int) -> bytes:
        mask = os.urandom(4)
        size = len(payload)
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 1 << 16:
            head += bytes([0x80 | 126]) + struct.pack("!H", size)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", size)
        return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

    def sendall(self, payload: bytes) -> None:
        with self.send_lock:
            self.sock.sendall(self._frame(payload, 0x2))

    def recv(self, _size: int = 65536) -> bytes:
        """The next data frame's bytes; b"" when KasmVNC closes."""
        message = b""
        try:
            while True:
                first, second = self._read(2)
                opcode, size = first & 0x0F, second & 0x7F
                if second & 0x80:
                    raise ConnectionError("a masked frame from the server")
                if size == 126:
                    size = struct.unpack("!H", self._read(2))[0]
                elif size == 127:
                    size = struct.unpack("!Q", self._read(8))[0]
                if size > MAX_FRAME:
                    raise ConnectionError("a frame larger than allowed")
                payload = self._read(size) if size else b""
                if opcode == 0x8:
                    return b""
                if opcode == 0x9:
                    with self.send_lock:
                        self.sock.sendall(self._frame(payload, 0xA))
                    continue
                if opcode == 0xA:
                    continue
                message += payload
                if first & 0x80:
                    if message:
                        return message
                    continue
        except (ConnectionError, OSError):
            return b""

    def shutdown(self, how=socket.SHUT_RDWR) -> None:
        self.sock.shutdown(how)

    def close(self) -> None:
        self.sock.close()

    def settimeout(self, value) -> None:
        self.sock.settimeout(value)


def kasm_password(directory: str, user: str) -> str:
    with open(os.path.join(directory, user), encoding="utf-8") as handle:
        return handle.read().strip()


def bridge(client, upstream, lock: threading.Lock, open_now=lambda: None) -> None:
    """Carry RFB bytes both ways until either side closes: the browser's
    frames' payloads to the desk, the desk's bytes to the browser as binary
    frames. Pings are answered; a close frame ends it. `open_now`: told once
    it is among the screens `close_screens` ends."""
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
    pair = (client, upstream)
    with SCREENS_LOCK:
        SCREENS.add(pair)
    open_now()
    try:
        for thread in threads:
            thread.start()
        stop.wait()
    finally:
        with SCREENS_LOCK:
            SCREENS.discard(pair)
        for sock in (upstream, client):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    for thread in threads:
        thread.join(2)


# ------------------------------------------------------------ the desk doctor

RFB_BANNER = re.compile(rb"RFB [0-9]{3}\.[0-9]{3}\n")
DOCTOR_RESTART = "Stop and start the desk (BRODEC's Desk tab, or the Desk workflow): it starts every part again."


def vnc_handshake(host: str, port: int, seconds: float = 2) -> bool:
    """The desk's screen server answers as one: its 12-byte RFB banner within
    `seconds`, not just an open port (a hung x11vnc takes the connection and
    says nothing)."""
    try:
        with socket.create_connection((host, port), timeout=seconds) as sock:
            sock.settimeout(seconds)
            banner = b""
            deadline = time.monotonic() + seconds
            while len(banner) < 12 and time.monotonic() < deadline:
                chunk = sock.recv(12 - len(banner))
                if not chunk:
                    break
                banner += chunk
    except OSError:
        return False
    return bool(RFB_BANNER.fullmatch(banner))


def doctor_screens(host: str, view_port: int, control_port: int, check=vnc_handshake) -> list:
    """The two screens as this view reaches them (docs/desk.md, "The desk doctor")."""
    lines = []
    for key, port, what in (("view", view_port, "The watching screen"), ("wheel", control_port, "The wheel's screen")):
        if check(host, port):
            lines.append({"id": key, "ok": True, "line": f"{what} answers (VNC handshake on {port})."})
        else:
            lines.append({"id": key, "ok": False, "line": f"{what} does not answer a VNC handshake on {port}.",
                          "fix": "A screen server that hangs is restarted with the desk: " + DOCTOR_RESTART})
    return lines


def doctor_kasm(host: str, config: Config, opens=None) -> list:
    """The same two lines for a desk whose screen is KasmVNC: its one port, as the watcher and as the wheel."""
    opens = opens or (lambda user: KasmScreen.open(host, config.kasm_port, user, kasm_password(config.kasm_dir, user), timeout=2).close())
    lines = []
    for key, mode, what in (("view", "view", "The watching screen"), ("wheel", "control", "The wheel's screen")):
        try:
            opens(KASM_USERS[mode])
            lines.append({"id": key, "ok": True, "line": f"{what} answers (KasmVNC on {config.kasm_port})."})
        except (OSError, ValueError):
            lines.append({"id": key, "ok": False, "line": f"{what} does not answer (KasmVNC on {config.kasm_port}).",
                          "fix": "The always-on desk starts a part that stops again by itself: look again in a minute. The shift doctor files it when it stays down."})
    return lines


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
            or not isinstance(body.get("exp"), int) or not isinstance(body.get("iat"), int) or not isinstance(body.get("nonce"), str)):
        return None
    # A view link may live long; a wheel link expires in minutes.
    most = VIEW_GRANT_MOST_SECONDS if body["kind"] == "view" else GRANT_MOST_SECONDS
    if not now < body["exp"] <= now + most + 60 or body["exp"] - body["iat"] > most:
        return None
    return body


# ------------------------------------------------------------ the app

AudioSource = typing.Callable[[], typing.ContextManager[typing.Iterator[bytes]]]


class View:
    def __init__(self, config: Config, signins: SignIns, *, audio_source: AudioSource | None = None):
        self.config = config
        self.audio_source = audio_source
        self.desks = Desks(config.desks, config.status_port, moved=close_screens, held=lambda: self.wheel_held)
        self.signins = signins
        self.session_lock = threading.Lock()
        self.session_for: dict = {}   # (repo, issue) -> session id
        self.always_on = len(config.desks) > 1   # a desk nobody starts: configured beside the workflow's, or it said so (`service`)
        self.keys_lock = threading.Lock()
        self.keys_cache: tuple = (0.0, [])
        self.used_nonces: dict = {}   # a desk grant's nonce -> its expiry: each grant once
        self.codes: dict = {}         # a code sign-in's id -> {device_code, until, interval}
        self.flows: dict = {}         # a redirect sign-in's state -> {verifier, until, next}
        self.wheel_lock = threading.Lock()
        self.wheel_held = False       # a person took the wheel through this view and has not handed it back
        self.control_open = 0         # control screens open now
        self.controls: dict = {}      # and how many of them are each sign-in's
        self.wheel_takes = 0          # so a take's own timer never ends a later one
        self.tickets: dict = {}       # a control screen's ticket's hash -> (the sign-in's key, until): each once
        self.check_lock = threading.Lock()
        self.check_until: dict = {}   # a check identity's sign-in key -> (when its check window ends, the desk that opened it)

    def wheel_ticket(self, key: str) -> str:
        ticket = secrets.token_urlsafe(24)
        with self.keys_lock:
            now = time.time()
            self.tickets = {k: v for k, v in self.tickets.items() if v[1] > now}
            if len(self.tickets) > 500:
                self.tickets.pop(next(iter(self.tickets)))
            self.tickets[hashlib.sha256(ticket.encode("ascii")).hexdigest()] = (key, now + WHEEL_TICKET_SECONDS)
        return ticket

    def take_ticket(self, ticket: str, key: str) -> bool:
        """A control screen's ticket: this sign-in's, within its minute, once."""
        if not isinstance(ticket, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}", ticket):
            return False
        with self.keys_lock:
            found = self.tickets.pop(hashlib.sha256(ticket.encode("ascii")).hexdigest(), None)
        return found is not None and found[0] == key and found[1] > time.time()

    def hand_back_if_left(self) -> None:
        """No control screen open for WHEEL_LEFT_SECONDS with the wheel held: hand it back as "left"."""
        with self.desks.pin():
            with self.wheel_lock:
                if not self.wheel_held or self.control_open:
                    return
                self.wheel_held = False
            status, _answer = self.desk_post("/wheel/done", {"outcome": "left"})
        log(event="wheel", decision="left", status=status)

    def hand_back_unless_seen(self) -> None:
        """A wheel taken whose control screen never opened: handed back as one that was left. Only with two desks, where a held wheel
        also keeps the view from going to the other."""
        with self.wheel_lock:
            self.wheel_takes += 1
            take = self.wheel_takes
        if len(self.desks.desks) > 1:
            timer = threading.Timer(WHEEL_LEFT_SECONDS, lambda: take == self.wheel_takes and self.hand_back_if_left())
            timer.daemon = True
            timer.start()

    def desk_post(self, path: str, body: dict) -> tuple[int, dict]:
        with self.desks.pin() as desk:
            return call(f"http://{desk.host}:{self.config.status_port}{path}", "", body, timeout=15)

    def is_check(self, who: dict | None) -> bool:
        """The end-to-end check's own identity, signed in on this page."""
        return bool(who) and who.get("kind") == "token" and who.get("sub") in self.config.check_subs

    def check_window(self, who: dict) -> float:
        """Seconds left in this check identity's window, 0 when none."""
        with self.check_lock:
            until, desk = self.check_until.get(who["key"], (0, None))
            left = until - time.time() if desk == self.desks.shown else 0       # the desk that opened it, never the other's call
            if left <= 0:
                self.check_until.pop(who["key"], None)
            return max(0.0, left)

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
        status, answer = self.auth("/oauth2/token", {"grant_type": "refresh_token", "refresh_token": who["refresh"],
                                                     "client_id": who.get("client") or self.config.auth_client})
        token = answer.get("access_token") if status == 200 and isinstance(answer.get("access_token"), str) else ""
        if token and TOKEN_RE.fullmatch(token):
            self.signins.renewed(who["key"], token, answer.get("refresh_token") if isinstance(answer.get("refresh_token"), str) else "")
            who["token"] = token  # renewed
            log(event="signin", decision="renewed")
            return token
        log(event="signin", decision="renew_failed", status=status)
        return ""

    def desk(self, path: str) -> tuple[int, dict]:
        return call(f"http://{self.desks.now().host}:{self.config.status_port}{path}", timeout=5)

    def call_session(self, who: dict) -> tuple[str | None, dict]:
        """The call's session in the store, resolved with the person's own
        token from the desk's call page (`org/repo#n`)."""
        status, desk = self.desk("/status")
        if status != 200 or not isinstance(desk.get("issue"), int) or not isinstance(desk.get("repo"), str):
            if self.always_on:
                return None, {"state": "away", "always_on": True, "say": "VECTOR's desk does not answer"}
            return None, {"state": "away", "say": "VECTOR's desk is not running. Start it from the Desk workflow."}
        self.always_on = self.always_on or desk.get("service") is True
        if desk.get("mode") == "sign_in":
            # A desk with no call, for the seat's sign-in (`bromigos desk sign-in`): no session to resolve.
            return None, desk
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
    def _cookies(self) -> dict:
        cookies = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            cookies[name] = value
        return cookies

    def _who(self) -> tuple[str, dict | None]:
        sid = self._cookies().get(COOKIE, "")
        return sid, self.view.signins.find(sid)

    def _send(self, status: int, body, kind: str = "application/json", extra: dict | None = None,
              *, page_shell: bool = False, csp: str = "") -> None:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        base = "'self'" if page_shell else "'none'"
        self.send_header("Content-Security-Policy", csp or ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                                                           f"font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri {base}; form-action 'none'"))
        for name, value in (extra or {}).items():
            for one in (value if isinstance(value, list) else [value]):
                self.send_header(name, one)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _same_origin(self) -> bool:
        """A state-changing request or the WebSocket comes from the view's
        own page: its Origin is the view's (no other site can drive a
        signed-in browser here)."""
        return (self.headers.get("Origin") or "").rstrip("/") == self.view.config.origin

    def _check_origin(self) -> bool:
        """The page as the end-to-end check opens it, on the view's in-cluster
        address (docs/desk-always-on.md): only the check's identities sign in
        there, and only the check's routes answer."""
        origin = self.view.config.check_origin
        return bool(origin) and (self.headers.get("Origin") or "").rstrip("/") == origin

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
        if path == "/api/signin/ways":
            # Before anyone is signed in: which sign-ins this view offers.
            return self._send(200, {"web": bool(self.view.config.web_client), "code": True})
        if path == "/signin/start":
            return self.web_start(urllib.parse.parse_qs(query))
        if path == "/signin/callback":
            return self.web_callback(urllib.parse.parse_qs(query))
        if path.startswith("/api/"):
            sid, who = self._who()
            if who is None:
                return self._send(401, {"error": "sign in"})
            if path.startswith("/api/check/"):
                return self.check_get(path, urllib.parse.parse_qs(query), who)
            if who["kind"] != "token" and path not in GRANT_GETS:
                return self._send(403, {"error": "the app's view shows the desk only: sign in on this page for the rest"})
            if path == "/api/desk/audio":
                return self.desk_audio(sid)
            return self.api_get(path, urllib.parse.parse_qs(query), who)
        if path.startswith("/made/"):
            return self.made(urllib.parse.unquote(path[len("/made/"):]))
        if path == "/kasm" or path.startswith("/kasm/"):
            return self.kasm_file(path[len("/kasm/"):])
        if PAGE_PATH.fullmatch(path) or SHOWN_PATH.fullmatch(path) or GROUP_PATH.fullmatch(path) or path == "/pages":
            # A living page (docs/pages.md): the renderer's shell, for a
            # signed-in member; its data comes from /api/pages/<id>/live.
            _sid, who = self._who()
            if who is None or who["kind"] != "token":
                return self._send(303, b"", "text/plain", {"Location": "/?next=" + urllib.parse.quote(path, safe="")})
            return self.static("/pages.html")
        return self.static(path)

    def kasm_file(self, rest: str):
        """Kasm's own web client, the one KasmVNC serves from the desk (its
        `-httpd` folder), for the page's screen on a KasmVNC desk (docs/desk.md,
        "The screen on a KasmVNC desk"). Carried from the desk same-origin, so
        its WebSocket comes back to `/ws` and its clipboard works in Chrome.
        For a signed-in person (any sign-in: it is the screen), static files
        only: never KasmVNC's API. The view adds the `viewer`'s credentials
        itself; the browser never sees them."""
        _sid, who = self._who()
        if who is None:
            return self._send(401, {"error": "sign in"})
        rest = rest or "vnc.html"
        if not KASM_FILE.fullmatch(rest) or ".." in rest.split("/") or rest.split("/", 1)[0] in KASM_NOT_FILES:
            return self._send(404, {"error": "not found"})
        kind = KASM_TYPES.get(os.path.splitext(rest)[1].lower())
        if kind is None:
            return self._send(404, {"error": "not found"})
        desk = self.view.desks.now()
        if desk.screen != "kasm":
            return self._send(404, {"error": "this desk's screen is not KasmVNC"})
        config = self.view.config
        try:
            password = kasm_password(config.kasm_dir, KASM_USERS["view"])
        except OSError:
            log(event="kasm_file", decision="no_password")
            return self._send(503, {"error": "the view has no sign-in for the desk's screen"})
        basic = base64.b64encode(f"{KASM_USERS['view']}:{password}".encode("utf-8")).decode("ascii")
        connection = http.client.HTTPConnection(desk.host, config.kasm_port, timeout=10)
        try:
            connection.request("GET", "/" + rest, headers={"Authorization": "Basic " + basic})
            answer = connection.getresponse()
            body = answer.read(KASM_FILE_MOST + 1)
            status = answer.status
        except (OSError, http.client.HTTPException) as error:
            log(event="kasm_file", decision="desk_unreachable", error=type(error).__name__)
            return self._send(503, {"error": "VECTOR's desk is not running"})
        finally:
            connection.close()
        if status in (401, 403):
            log(event="kasm_file", decision="refused_by_desk", status=status)
            return self._send(502, {"error": "VECTOR's desk refused the view's sign-in"})
        if status == 404:
            return self._send(404, {"error": "not found"})
        if status != 200 or len(body) > KASM_FILE_MOST:
            log(event="kasm_file", decision="bad_answer", status=status, bytes=len(body))
            return self._send(502, {"error": "the desk's screen did not give that file"})
        return self._send(200, body, kind, csp=KASM_CSP)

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
        path = self.path.partition("?")[0]
        if self._check_origin():
            return self.check_post(path)
        if not self._same_origin():
            return self._send(403, {"error": "from the view's own page only"})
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
        if path == "/api/seat/open":
            return self.seat_open(who)
        if path in ("/api/wheel/take", "/api/wheel/done"):
            return self.wheel_hold(path == "/api/wheel/take", self._body(), who)
        if path == "/api/type":
            return self.type_in(who)
        if path == "/api/wheel/ticket":
            return self.ticket(who)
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
        return self._send(200, {"page_id": answer.get("page_id"), "version": answer.get("version"), **({"screened": screened} if screened else {}),
                                **({"warnings": answer["warnings"]} if answer.get("warnings") else {})})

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
            with open(os.path.join(root, "vector.webp"), "rb") as handle:
                vector = "data:image/webp;base64," + base64.b64encode(handle.read()).decode("ascii")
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
            return self._send(200, handle.read(), kind, page_shell=path == "/pages.html")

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
        # A wheel link is used once; a view link is a link to watch, opened again until it expires.
        if body["kind"] == "wheel" and not self.view.take_nonce(body["nonce"], body["exp"]):
            log(event="grant", decision="refused", reason="used")
            return self._send(403, {"error": "that grant was used already"})
        seconds = GRANT_SESSION_SECONDS if body["kind"] == "wheel" else max(60, int(body["exp"] - time.time()))
        sid = self.view.signins.add(None, body["sub"], body["role"], kind=body["kind"], seconds=seconds)
        log(event="grant", decision="signed_in", kind=body["kind"], role=body["role"])
        cookie = f"{COOKIE}={sid}; Max-Age={seconds}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self.view.config.secure else "")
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
            return self._signed_in(answer["access_token"], refresh, token_name(answer))
        reason = answer.get("error")
        if reason in ("authorization_pending", "slow_down"):
            return self._send(202, {"state": "pending", "slow": reason == "slow_down"})
        with self.view.keys_lock:
            self.view.codes.pop(flow, None)
        log(event="signin", decision="code_refused", reason=str(reason)[:40])
        return self._send(403, {"state": "refused", "error": "the sign-in was not approved: start again"})

    def _admit(self, token: str, refresh: str = "", name: str = "", client: str = "", only_subs: frozenset | None = None) -> tuple[str | None, str, str]:
        """A token checked with the store (`GET /v1/me`): an owner or member
        of this company is kept, and gets (the browser's id, their role, '');
        anyone else (None, '', why)."""
        status, me = call(f"{self.view.config.store}/v1/me", token)
        if status != 200:
            log(event="signin", decision="refused", reason=f"store_{status}")
            return None, "", "store"
        role = next((t.get("role") for t in me.get("tenants") or [] if isinstance(t, dict) and t.get("slug") == self.view.config.tenant), None)
        if role not in ("owner", "member") or not isinstance(me.get("sub"), str):
            log(event="signin", decision="refused", reason="not_a_member")
            return None, "", "not_a_member"
        if only_subs is not None and me["sub"] not in only_subs:
            log(event="signin", decision="refused", reason="not_the_check")
            return None, "", "not_the_check"
        sid = self.view.signins.add(token, me["sub"], role, refresh=refresh, name=name, client=client)
        log(event="signin", decision="signed_in", role=role, kept="renewed" if refresh else "token")
        return sid, role, ""

    def _session_cookie(self, sid: str) -> str:
        return f"{COOKIE}={sid}; Max-Age={SESSION_DAYS * 86400}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self.view.config.secure else "")

    def _signed_in(self, token: str, refresh: str = "", name: str = ""):
        sid, role, why = self._admit(token, refresh, name)
        if sid is None:
            return self._send(403, {"error": "the session store did not take that token" if why == "store"
                                    else "that account is not an owner or member of this company"})
        return self._send(200, {"ok": True, "role": role, "name": name}, extra={"Set-Cookie": self._session_cookie(sid)})

    def _flow_cookie(self, state: str, seconds: int) -> str:
        # Lax, and for the callback alone: the account's redirect back here is a
        # top-level GET from its own site, which a Strict cookie would not ride.
        return (f"{FLOW_COOKIE}={state}; Max-Age={seconds}; Path=/signin/callback; HttpOnly; SameSite=Lax"
                + ("; Secure" if self.view.config.secure else ""))

    def web_start(self, query: dict):
        """The one-click sign-in: the account's standard sign-in redirect
        (OpenID Connect, authorization code with PKCE S256, RFC 7636), with
        the view's own first-party client. A browser already signed in to
        Bromigos comes straight back signed in; otherwise the person signs in
        on the account's site and comes back. The state is bound to this
        browser by a cookie of its own."""
        config = self.view.config
        if not config.web_client:
            return self._send(303, b"", "text/plain", {"Location": "/?signin=code"})
        wanted = (query.get("next") or ["/"])[0]
        wanted = wanted if NEXT_RE.fullmatch(wanted) else "/"
        verifier, challenge = pkce()
        state = secrets.token_urlsafe(32)
        with self.view.keys_lock:
            now = time.time()
            self.view.flows = {k: v for k, v in self.view.flows.items() if v["until"] > now}
            if len(self.view.flows) >= FLOWS_AT_MOST:
                return self._send(429, {"error": "too many sign-ins at once: try again in a few minutes"})
            self.view.flows[state] = {"verifier": verifier, "until": now + FLOW_SECONDS, "next": wanted}
        asked = urllib.parse.urlencode({"response_type": "code", "client_id": config.web_client, "redirect_uri": config.origin + "/signin/callback",
                                        "scope": AUTH_SCOPES, "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        log(event="signin", decision="redirected")
        return self._send(303, b"", "text/plain", {"Location": f"{config.auth_issuer}/oauth2/auth?{asked}",
                                                   "Set-Cookie": self._flow_cookie(state, FLOW_SECONDS)})

    def web_callback(self, query: dict):
        """The account's redirect back: the state this browser started, its
        code traded once with the PKCE verifier for the person's tokens,
        checked with the store like every sign-in. Then the page, signed in."""
        config = self.view.config
        state = (query.get("state") or [""])[0]
        code = (query.get("code") or [""])[0]
        error = (query.get("error") or [""])[0]
        bound = self._cookies().get(FLOW_COOKIE, "")
        pending = None
        if state and bound and hmac.compare_digest(state.encode(), bound.encode()):
            # Only the browser that started it ends it: a stranger's request never spends it.
            with self.view.keys_lock:
                pending = self.view.flows.pop(state, None)
        clear = self._flow_cookie("", 0)

        def back(why: str):
            log(event="signin", decision="refused", reason=why)
            return self._send(303, b"", "text/plain", {"Location": "/?signin_error=" + why, "Set-Cookie": clear})

        if pending is None or pending["until"] < time.time():
            return back("expired")
        if error:
            return back("declined" if error in ("access_denied", "consent_required", "login_required", "interaction_required") else "refused")
        if not config.web_client or not AUTH_CODE_RE.fullmatch(code):
            return back("refused")
        status, answer = self.view.auth("/oauth2/token", {"grant_type": "authorization_code", "code": code, "client_id": config.web_client,
                                                          "redirect_uri": config.origin + "/signin/callback", "code_verifier": pending["verifier"]})
        token = answer.get("access_token") if status == 200 else None
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            log(event="signin", decision="code_refused", status=status, reason=str(answer.get("error"))[:40])
            return back("refused")
        refresh = answer.get("refresh_token") if isinstance(answer.get("refresh_token"), str) else ""
        sid, _role, why = self._admit(token, refresh, token_name(answer), config.web_client)
        if sid is None:
            return back(why)
        target = "/?signed_in=1" + ("" if pending["next"] == "/" else "&next=" + urllib.parse.quote(pending["next"], safe=""))
        return self._send(303, b"", "text/plain", {"Location": target, "Set-Cookie": [clear, self._session_cookie(sid)]})

    def page_picture(self, who: dict, path: str, version: str):
        config = self.view.config
        url = f"{config.store}/v1/t/{config.tenant}{path.removeprefix('/api')}"
        if version:
            url += "?" + urllib.parse.urlencode({"version": version})
        opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))

        def get(bearer):
            request = urllib.request.Request(url, headers={"Authorization": f"Bearer {bearer}"})
            try:
                with opener.open(request, timeout=15) as response:
                    kind = response.headers.get("Content-Type")
                    raw = response.read(MAX_PAGE_PICTURE + 1)
                    if response.status == 200 and kind in ("image/png", "image/jpeg", "image/webp") and 0 < len(raw) <= MAX_PAGE_PICTURE:
                        return 200, kind, raw
            except urllib.error.HTTPError as failure:
                with failure:
                    return failure.code, None, b""
            except (OSError, ValueError, http.client.HTTPException):
                return 502, None, b""
            return 502, None, b""

        status, kind, raw = get(who.get("token") or "")
        if status == 401 and who.get("refresh"):
            fresh = self.view.refresh(who)
            if fresh:
                status, kind, raw = get(fresh)
        if status == 200:
            return self._send(200, raw, kind)
        return self._send(status if status in (400, 401, 403, 404) else 502, {"error": "picture unavailable"})

    def page_meetings(self, who: dict, page_id: str):
        store = f"{self.view.config.store}/v1/t/{self.view.config.tenant}"
        # The graph is tenant-scoped. Check access to the page itself first.
        status, _ = self.view.call_as(who, f"{store}/pages/{page_id}/card")
        if status != 200:
            return self._send(status if status in (401, 403, 404, 410) else 502, {"error": "page unavailable"})
        query = urllib.parse.urlencode({"node": f"page:{page_id}"})
        status, graph = self.view.call_as(who, f"{store}/graph?{query}")
        if status != 200 or not isinstance(graph.get("in"), list):
            return self._send(status if status in (401, 403) else 502, {"error": "meeting links unavailable"})
        meetings = []
        for edge in graph["in"]:
            source = edge.get("from") if isinstance(edge, dict) else None
            if not isinstance(source, dict) or edge.get("kind") not in ("agenda", "outcome") or source.get("kind") != "meeting":
                continue
            # A meeting is keyed `calendar/<event>@<start>` (sessions/links.py:76); the
            # graph returns stored refs unchecked, so one that is not skips only itself.
            ref = source.get("ref")
            start = MEETING_REF.fullmatch(ref) if isinstance(ref, str) else None
            if start is None:
                log(event="page_meetings", decision="malformed_meeting_ref")
                continue
            meetings.append({"role": edge["kind"], "start": start.group(1)})
        return self._send(200, {"meetings": meetings})

    def desk_audio(self, sid: str):
        """Stream a supplied source's 16 kHz mono, big-endian signed PCM."""
        source = self.view.audio_source
        if source is None:
            return self._send(503, {"error": "desk audio unavailable"})
        if self.headers.get("Origin") is not None and not self._same_origin():
            return self._send(403, {"error": "wrong origin"})

        started = False
        try:
            with source() as chunks:
                self.close_connection = True
                self.connection.settimeout(5)
                self.send_response(200)
                self.send_header("Content-Type", "audio/L16;rate=16000;channels=1")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                started = True
                try:
                    self.end_headers()
                except OSError:
                    log(event="desk_audio", decision="subscriber_closed")
                    return
                for chunk in chunks:
                    if self.view.signins.find(sid) is None:
                        return
                    try:
                        self.wfile.write(chunk)
                    except OSError:
                        log(event="desk_audio", decision="subscriber_closed")
                        return
        except OSError as error:
            log(event="desk_audio", decision="source_failed", error=type(error).__name__)
            if not started:
                return self._send(503, {"error": "desk audio unavailable"})

    def desk_events(self):
        """Forward only change signals, never a desk payload or a person's credentials."""
        config = self.view.config
        desk = self.view.desks.now()
        connection = http.client.HTTPConnection(desk.host, config.status_port, timeout=DESK_EVENTS_SECONDS)
        started = False
        try:
            connection.request("GET", "/events", headers={"Accept": "text/event-stream"})
            with connection.getresponse() as response:
                if response.status != 200 or response.getheader("Content-Type") != "text/event-stream":
                    log(event="desk_events", decision="desk_refused", status=response.status)
                    return self._send(502, {"error": "desk events unavailable"})
                if not self._to_browser(self._start_events):
                    return
                started = True
                while line := response.readline(64):
                    if self.view.desks.now() != desk:
                        return          # the page asks again, and hears the desk in use
                    if line == b": keep-alive\n":
                        frame = line
                    elif re.fullmatch(rb"id: [0-9]+\n", line) and response.readline(64) == b"data: changed\n":
                        frame = line + b"data: changed\n"
                    else:
                        log(event="desk_events", decision="invalid_frame")
                        return
                    if response.readline(64) != b"\n":
                        log(event="desk_events", decision="invalid_frame")
                        return
                    if not self._who()[1]:
                        return
                    if not self._to_browser(lambda: self.wfile.write(frame + b"\n")):
                        return
                # The desk never ends its stream by itself (desk/deskd.py Board.stream).
                log(event="desk_events", decision="desk_closed")
        except (OSError, http.client.HTTPException) as error:
            # Only the desk's side reaches here: a browser that left is _to_browser's.
            log(event="desk_events", decision="desk_failed" if started else "desk_unreachable", error=type(error).__name__)
            if not started:
                return self._send(502, {"error": "desk events unavailable"})
        finally:
            connection.close()

    def _start_events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _to_browser(self, write) -> bool:
        """Write to the browser; False, logged as the ordinary end, when it has left."""
        try:
            write()
            return True
        except OSError:
            self.close_connection = True
            log(event="desk_events", decision="browser_closed")
            return False

    def api_get(self, path: str, query: dict, who: dict):
        if path == "/api/desk/events":
            return self.desk_events()
        if meeting_page := PAGE_MEETINGS.fullmatch(path):
            return self.page_meetings(who, meeting_page.group(1))
        if PAGE_PICTURE.fullmatch(path):
            if set(query) - {"version"} or len(query.get("version", [])) > 1:
                return self._send(400, {"error": "invalid picture version"})
            return self.page_picture(who, path, query.get("version", [""])[0])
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
            return self._send(200, {"sub": who["sub"], "role": who["role"], "tenant": self.view.config.tenant, "kind": who["kind"],
                                    "name": who.get("name") or "", **({"check": True} if self.view.is_check(who) else {})})
        if path == "/api/doctor":
            return self.doctor(query, who)
        if path == "/api/desk":
            session, desk = self.view.call_session(who)
            # `seat`: the Workspace seat's address, for the guided sign-in's words ("Sign in ghost@...").
            # `screen`: which client the page loads for the desk shown now (x11vnc: noVNC; kasm: Kasm's own, from /kasm/).
            return self._send(200, {"desk": desk, "session": session, "seat": self.view.config.seat, "screen": self.view.desks.now().screen})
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

    def doctor(self, query: dict, who: dict):
        """The desk doctor (docs/desk.md, "The desk doctor"): the desk's own
        lines (its status port's `/doctor`) and the two screens' handshakes as
        this view makes them, one green or red list. The listen-only test
        join of Meet (`meet=test`) is an owner's ask."""
        config = self.view.config
        meet_test = query.get("meet", [""])[0] == "test"
        if meet_test and who["role"] != "owner":
            return self._send(403, {"error": "an owner asks for the test join"})
        ask = "/doctor?" + urllib.parse.urlencode({"seat": config.seat, **({"meet": "test"} if meet_test else {})})
        desk = self.view.desks.now()
        status, answer = call(f"http://{desk.host}:{config.status_port}{ask}", timeout=120 if meet_test else 30)
        if status == 0:
            checks = [{"id": "desk", "ok": False, "line": "VECTOR's desk is not running.",
                       "fix": "Start it: BRODEC's Desk tab (Start), or `bromigos desk sign-in --company <name>` for a desk with no call."}]
        elif status == 404:
            checks = [{"id": "desk", "ok": True, "line": "VECTOR's desk is running (a desk from before the doctor: its own lines come with its next update)."}]
            checks += doctor_screens(desk.host, config.view_port, config.control_port) if desk.screen == "x11vnc" else doctor_kasm(desk.host, config)
        else:
            checks = [{"id": "desk", "ok": True, "line": "VECTOR's desk is running."}]
            checks += doctor_screens(desk.host, config.view_port, config.control_port) if desk.screen == "x11vnc" else doctor_kasm(desk.host, config)
            checks += [c for c in answer.get("checks") or [] if isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("line"), str)]
        clean = [{k: (str(c[k])[:400].replace("<name>", config.tenant) if k in ("id", "line", "fix") else c[k]) for k in ("id", "ok", "line", "fix") if k in c and (k != "ok" or c[k] in (True, False, None))}
                 for c in checks]
        log(event="doctor", decision="served", red=[c["id"] for c in clean if c.get("ok") is False])
        return self._send(200, {"schema": 1, "ok": all(c.get("ok") is not False for c in clean), "checks": clean,
                                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "seat": config.seat})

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

    # -- the end-to-end check (docs/desk-always-on.md, "The check before every call")

    def check_post(self, path: str):
        """The check's routes on the in-cluster origin: its sign-in (its
        identities only, a cookie without `Secure`: the address is http
        inside the lab), its window on the desk, the seat probe and its
        report. Nothing else answers there."""
        if path == "/api/signin":
            data = self._body()
            token = data.get("token").strip() if isinstance(data.get("token"), str) else ""
            if not TOKEN_RE.fullmatch(token):
                return self._send(400, {"error": "an access token of the check's account"})
            sid, role, why = self._admit(token, only_subs=self.view.config.check_subs)
            if sid is None:
                return self._send(403, {"error": "only the desk's check signs in here" if why == "not_the_check" else "not signed in"})
            return self._send(200, {"ok": True, "role": role}, extra={
                "Set-Cookie": f"{COOKIE}={sid}; Max-Age=3600; Path=/; HttpOnly; SameSite=Strict"})
        sid, who = self._who()
        if path == "/api/signout":
            self.view.signins.drop(sid)
            return self._send(200, {"ok": True}, extra={"Set-Cookie": f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"})
        if who is None:
            return self._send(401, {"error": "sign in"})
        if not self.view.is_check(who):
            return self._send(403, {"error": "the desk's check alone"})
        if path in ("/api/check/open", "/api/check/close", "/api/check/seat"):
            act = path.rsplit("/", 1)[1]
            with self.view.desks.pin() as desk:
                status, answer = call(f"http://{desk.host}:{self.view.config.status_port}/check/{act}", "", {}, timeout=40 if act == "seat" else 15)
            if act == "open" and status == 200:
                seconds = answer.get("window_s") if isinstance(answer.get("window_s"), int) and 0 < answer["window_s"] <= 120 else 90
                with self.view.check_lock:
                    self.view.check_until[who["key"]] = (time.time() + seconds, desk)
            if act == "close":
                with self.view.check_lock:
                    self.view.check_until.pop(who["key"], None)
            log(event="check", act=act, status=status, **({"seat": answer.get("seat")} if act == "seat" and status == 200 else {}))
            if status == 0:
                return self._send(503, {"error": "VECTOR's desk is not running"})
            if status == 404:
                return self._send(501, {"error": "this desk has no check window yet"})
            return self._send(status if status in (200, 409, 410, 502) else 502, answer)
        if path == "/api/check/report":
            return self.check_report(self._body(), who)
        if path == "/api/wheel/ticket":
            # The page asks for a control screen's ticket (docs/desk.md, "Links to watch and to control"):
            # the check has one inside the window the desk opened, never outside it.
            if not self.view.check_window(who):
                return self._send(403, {"error": "no check window is open"})
            log(event="wheel", decision="ticket", kind="check")
            return self._send(200, {"ticket": self.view.wheel_ticket(who["key"]), "expires_in": WHEEL_TICKET_SECONDS})
        return self._send(404, {"error": "not here"})

    def check_get(self, path: str, query: dict, who: dict):
        """The check's reads: what arrived on the desk's check page, and the
        company's calendar (for when its next call is)."""
        if not self.view.is_check(who):
            return self._send(403, {"error": "the desk's check alone"})
        if path == "/api/check/read":
            with self.view.desks.pin():
                if not self.view.check_window(who):
                    return self._send(409, {"error": "no check window is open"})
                status, answer = self.view.desk("/check/read")
            return self._send(status if status in (200, 409, 410, 502) else 502 if status else 503, answer if status else {"error": "VECTOR's desk is not running"})
        if path == "/api/check/calendar":
            start, end = (query.get("from") or [""])[0], (query.get("to") or [""])[0]
            if not (CHECK_DATE_RE.fullmatch(start) and CHECK_DATE_RE.fullmatch(end)):
                return self._send(400, {"error": "from and to, UTC times"})
            tenant = self.view.config.tenant
            url = f"{self.view.config.store}/v1/calendar?" + urllib.parse.urlencode({"from": start, "to": end, "companies": tenant})
            status, answer = self.view.call_as(who, url)
            items = [i for i in answer.get("items") or [] if isinstance(i, dict) and i.get("kind") in ("call", "meeting") and i.get("company") in (tenant, None)]
            return self._send(200 if status == 200 else 502, {"items": [{"kind": i.get("kind"), "at": i.get("at"), "title": i.get("title")} for i in items]}
                              if status == 200 else {"error": "the session store did not answer", "status": status})
        return self._send(404, {"error": "not here"})

    def check_report(self, data: dict, who: dict):
        """A failed check, to the company's lead: a message in the company's
        channel from the check's own account (its words, `to` nobody, so it
        is for the lead), which the lead reads as a member's message."""
        text, key = data.get("text"), data.get("key")
        if not (isinstance(text, str) and 1 <= len(text.strip()) <= CHECK_REPORT_CHARS and isinstance(key, str) and CHECK_KEY_RE.fullmatch(key)):
            return self._send(400, {"error": f"text (1 to {CHECK_REPORT_CHARS}) and a key (32 hex)"})
        body = {"schema": 1, "key": key, "text": text.strip(), "target": self.view.config.check_channel,
                "device": {"id": "desk-check", "surface": "board"}}
        status, answer = self.view.call_as(who, f"{self.view.config.store}/v1/t/{self.view.config.tenant}/direction", body)
        log(event="check", act="report", status=status)
        return self._send(202 if status == 202 else 502, answer if status == 202 else {"error": "the session store did not take the report", "status": status})

    def seat_open(self, who: dict):
        """The guided sign-in of VECTOR's seat (docs/desk.md, "Signing the
        seat in"): for whoever may hold the wheel (an owner signed in here, or
        an owner's wheel grant), the desk opens Google's own sign-in in its
        Chrome with the seat's address filled in. The password and the 2-step
        code are typed over the wheel into Google's page; none of it passes
        through this view."""
        if who["role"] != "owner" or who["kind"] == "view":
            return self._send(403, {"error": "an owner signs VECTOR's seat in, at the wheel"})
        status, answer = self.view.desk_post("/seat/open", {"email": self.view.config.seat})
        log(event="seat", decision="opened" if status == 200 else "refused", status=status)
        if status == 0:
            return self._send(503, {"error": "VECTOR's desk is not running"})
        if status == 404:
            return self._send(501, {"error": "this desk cannot open the seat's sign-in yet: take the wheel and sign it in by hand"})
        return self._send(status if status in (200, 400, 429) else 502,
                          {"ok": status == 200, **({"error": str(answer.get("error") or "not opened")[:200]} if status != 200 else {})})

    def wheel_hold(self, take: bool, data: dict, who: dict):
        """Take over and hand back (docs/desk.md): whoever may hold the wheel
        tells the desk they have it (VECTOR pauses: no screenshot, no tool,
        no new turn, and it stops presenting in Meet), then hands it back,
        done or not ("Done", "Couldn't do it"); the desk re-reads the seat.
        Handing back also from an owner's wheel grant whose wheel has expired
        (it reads as view now): it only lets VECTOR carry on."""
        if who["role"] != "owner" or (take and who["kind"] == "view"):
            return self._send(403, {"error": "the keyboard and mouse are an owner's"})
        outcome = data.get("outcome") if isinstance(data, dict) else None
        if not take and outcome not in ("done", "failed"):
            return self._send(400, {"error": "done, or failed"})
        body = {"by": (who.get("name") or "An owner")[:80]} if take else {"outcome": outcome}
        with self.view.desks.pin():
            status, answer = self.view.desk_post("/wheel/take" if take else "/wheel/done", body)
            if status == 200:
                with self.view.wheel_lock:
                    self.view.wheel_held = take
                if take:
                    self.view.hand_back_unless_seen()
        log(event="wheel", decision=("taken" if take else outcome) if status == 200 else "refused", status=status)
        if status == 0:
            return self._send(503, {"error": "VECTOR's desk is not running"})
        if status == 404:
            return self._send(501, {"error": "this desk cannot pause VECTOR yet: the wheel works, but VECTOR is not paused"})
        return self._send(status if status in (200, 400) else 502,
                          {"ok": status == 200, **({"seat": answer.get("seat")} if isinstance(answer.get("seat"), str) else {}),
                           **({"error": str(answer.get("error") or "not changed")[:200]} if status != 200 else {})})

    def type_in(self, who: dict):
        """Type into the desk (docs/desk.md, "Type into the desk"): text from
        the page's password box, for whoever may hold the wheel, sent to the
        desk's status port, which types it into the focused field of its
        Chrome. Over this signed-in, same-origin channel only. Never logged
        (not even its length), never kept, never echoed in an answer."""
        if who["role"] != "owner" or who["kind"] == "view":
            return self._send(403, {"error": "the keyboard and mouse are an owner's"})
        data = self._body(8 * 1024)
        text, enter = data.get("text"), data.get("enter", False)
        data = None
        if not isinstance(text, str) or not 1 <= len(text) <= 512 or not isinstance(enter, bool):
            return self._send(400, {"error": "1 to 512 characters"})
        with self.view.desks.pin() as desk:
            if len(self.view.desks.desks) > 1 and not self.view.controls.get(who["key"]):
                # Two desks: only into the one whose control screen this very sign-in has open, which nothing changes meanwhile.
                return self._send(409, {"error": "take the wheel first: nothing was typed"})
            status, answer = call(f"http://{desk.host}:{self.view.config.status_port}/type", "", {"text": text, "enter": enter}, timeout=60)
        text = None
        log(event="type", decision="typed" if status == 200 else "refused", status=status, via=str(answer.get("via") or "")[:10])
        if status == 0:
            return self._send(503, {"error": "VECTOR's desk is not running"})
        if status == 404:
            return self._send(501, {"error": "this desk cannot type for you yet: click into the field on the desk's screen and type there"})
        if status != 200:
            return self._send(status if status in (400, 502) else 502, {"error": str(answer.get("error") or "not typed")[:200]})
        return self._send(200, {"ok": True, "via": answer.get("via"), **({"enter": answer["enter"]} if isinstance(answer.get("enter"), bool) else {})})

    def ticket(self, who: dict):
        """One control screen's ticket (docs/desk.md, "Links to watch and to
        control"): for this sign-in alone, once, within a minute. An owner
        signed in here is asked of the store again first (`GET /v1/me`), so
        the wheel follows their sign-in as it is now; a wheel grant's sign-in
        has it for minutes after the grant."""
        if who["role"] != "owner" or who["kind"] == "view":
            return self._send(403, {"error": "the keyboard and mouse are an owner's" if who["kind"] != "view" or who["role"] != "owner"
                                    else "your wheel has expired: ask for it again"})
        if who["kind"] == "token":
            status, me = self.view.call_as(who, f"{self.view.config.store}/v1/me")
            role = next((t.get("role") for t in me.get("tenants") or [] if isinstance(t, dict) and t.get("slug") == self.view.config.tenant), None)
            if status == 401:
                return self._send(401, {"error": "your sign-in has expired: sign in again"})
            if status != 200 or role != "owner" or me.get("sub") != who["sub"]:
                log(event="wheel", decision="refused", reason="not_an_owner_now" if status == 200 else f"store_{status}")
                return self._send(403 if status == 200 else 502, {"error": "the keyboard and mouse are an owner's" if status == 200
                                                                  else "the session store did not answer"})
        log(event="wheel", decision="ticket", kind=who["kind"])
        return self._send(200, {"ticket": self.view.wheel_ticket(who["key"]), "expires_in": WHEEL_TICKET_SECONDS})

    def websocket(self, mode: str):
        _sid, who = self._who()
        if who is None:
            return self._send(401, {"error": "sign in"})
        pin = self.view.desks.pin()
        try:
            return self._screen(mode, who, pin)
        finally:
            pin.release()

    def _screen(self, mode: str, who: dict, pin: Pin):
        checking = self.view.is_check(who)
        if not (self._same_origin() or (checking and self._check_origin())):
            return self._send(403, {"error": "from the view's own page only"})
        window = self.view.check_window(who) if checking and mode == "control" else 0.0
        if mode not in ("view", "control") or (mode == "control" and not window and (who["role"] != "owner" or who["kind"] == "view")):
            # The wheel: an owner signed in here, or an owner's wheel grant (asked for on its own, each time);
            # or the end-to-end check's identity, inside a check window the desk opened (docs/desk-always-on.md).
            return self._send(403, {"error": "the keyboard and mouse are an owner's"})
        if mode == "control" and not self.view.take_ticket(urllib.parse.parse_qs(self.path.partition("?")[2]).get("ticket", [""])[0], who["key"]):
            # Each control screen: a ticket of this sign-in's own, once, within a minute (POST /api/wheel/ticket).
            return self._send(403, {"error": "the wheel needs a fresh ticket from this page"})
        key = self.headers.get("Sec-WebSocket-Key") or ""
        if (self.headers.get("Upgrade") or "").lower() != "websocket" or not re.fullmatch(r"[A-Za-z0-9+/]{22}==", key):
            return self._send(400, {"error": "a WebSocket"})
        config, desk = self.view.config, pin.desk
        try:
            if desk.screen == "kasm":
                # KasmVNC: its viewer to watch, its pilot for the wheel (the right was checked above).
                user = KASM_USERS[mode]
                upstream = KasmScreen.open(desk.host, config.kasm_port, user, kasm_password(config.kasm_dir, user))
            else:
                port = config.control_port if mode == "control" else config.view_port
                upstream = socket.create_connection((desk.host, port), timeout=5)
                upstream.settimeout(None)
        except PermissionError:
            log(event="screen", decision="refused_by_desk", mode=mode)
            return self._send(502, {"error": "VECTOR's desk refused the view's sign-in"})
        except (OSError, ConnectionError, ValueError):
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
        log(event="screen", decision="opened", mode=mode, role=who["role"], **({"check": True} if checking else {}))
        self.close_connection = True
        if mode == "control":
            with self.view.wheel_lock:
                self.view.control_open += 1
                self.view.controls[who["key"]] = self.view.controls.get(who["key"], 0) + 1
        if window:
            # The check's wheel ends with its window, whatever the browser does.
            ender = threading.Timer(window, lambda: _shut(upstream))
            ender.daemon = True
            ender.start()
        try:
            # A control screen keeps the view on its desk to its end; one to watch only until it can be ended (`close_screens`).
            bridge(self.connection, upstream, threading.Lock(), pin.release if mode == "view" else lambda: None)
        finally:
            if mode == "control":
                with self.view.wheel_lock:
                    self.view.control_open -= 1
                    self.view.controls[who["key"]] -= 1
                    if not self.view.controls[who["key"]]:
                        del self.view.controls[who["key"]]
                    last = self.view.control_open == 0 and self.view.wheel_held
                if last:
                    timer = threading.Timer(WHEEL_LEFT_SECONDS, self.view.hand_back_if_left)
                    timer.daemon = True
                    timer.start()
        log(event="screen", decision="closed", mode=mode)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(config: Config, host: str = "0.0.0.0", port: int = 8095, *, audio_source: AudioSource | None = None) -> Server:
    os.makedirs(config.state_dir, exist_ok=True)
    Handler.view = View(config, SignIns(config.state_dir), audio_source=audio_source)
    server = Server((host, port), Handler)
    return server


def main() -> int:
    with open(os.environ.get("DESKVIEW_CONFIG", "/config/config.json"), encoding="utf-8") as handle:
        config = Config(json.load(handle))
    server = serve(config, port=int(os.environ.get("DESKVIEW_PORT", "8095")))
    log(event="start", tenant=config.tenant, desk=config.desk_host, **({"always_on": config.desks[1].host} if len(config.desks) > 1 else {}))
    stop_on_term(server)
    server.serve_forever()
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
