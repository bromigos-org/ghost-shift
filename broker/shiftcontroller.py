"""The shift controller's identity and its GitHub read token, for the account
broker (docs/shift-controller.md).

The shift controller is the tick as a long-running service in the lab, one
Deployment per company (architecture P2, control#2828). It holds no GitHub App
key and no Actions identity. It proves what it is with the projected
ServiceAccount token Kubernetes mounts into its pod, made out to this broker's
audience, which the broker checks with the API server's TokenReview (the same
review the desk's pod passes, deskservice.TokenReviewer):

  * the token is authenticated, for this business's audience;
  * its user is exactly `system:serviceaccount:<namespace>:<service_account>`
    of the configured business;
  * it is bound to one pod (pod name and uid in the review's extra).

What the controller may then ask depends on its mode (BROKER_CONTROLLER_CONFIG):

  shadow   it plans and acts on nothing (docs/shift-controller.md, "Rollout"):
           its GitHub read token (POST /v1/controller/token), the ledgers and
           runs the store keeps (POST /v1/sessions/ledger/read and
           /v1/sessions/runs/read, as the tick reads them), and the bell
           (POST /v1/wake on the wake port, its own listener, so a ring it
           takes is never one the heartbeat misses). Nothing else: every
           route that takes, files or writes is the tick's alone.

There is no other mode yet. The takeover (`act`) is its own change, with the
controller's own App and the store's lease the tick yields to.

    POST /v1/controller/token   Authorization: Bearer <the controller's projected token>
    -> 200 {"token", "expires_at", "permissions"}
    -> 403 for any failed check; 404 when the lab configures no controller;
       503 when the API server, GitHub or the events App's files can't be used

The token is the business's events App's (BROKER_EVENTS_APP_DIR, read-only by
construction), for every repository its installation holds, with exactly
READ_PERMISSIONS: what the tick's read-only token has. GitHub's answer must be
exactly those permissions and the configured owner. The installation's own
permissions are read first: one it lacks is refused as
`events_app_lacks_<names>`, with the owner's step (`bromigos connect github
--company <business> --events`) in the log, never sent for GitHub's bare 422.
One token is minted and
handed out again until TOKEN_MARGIN before it expires (at most an hour), so a
controller that asks every pass costs one mint an hour.

The review of a token is remembered for REVIEW_KEEP_SECONDS by its hash, so a
pass's few calls cost one review. Never a token in the log.

Standard library only (plus egress.app_jwt's `cryptography`, as every App
token here).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field

import egress
from deskservice import SA_CA_FILE, SA_TOKEN_FILE, DeskServiceConfig, TokenReviewer

__all__ = ["ControllerConfig", "ControllerConfigError", "ControllerSite", "ControllerDesk", "MODES", "SHADOW_ROUTES", "READ_PERMISSIONS",
           "parse_controller_config", "looks_like_github", "TOKEN_ROUTE"]

TOKEN_ROUTE = "/v1/controller/token"
MODES = ("shadow",)
# What a controller in shadow may ask, and nothing else.
SHADOW_ROUTES = (TOKEN_ROUTE, "/v1/sessions/ledger/read", "/v1/sessions/runs/read", "/v1/wake")
# What the tick's read-only token has (tick.yml, "Mint a read-only token for the organisation").
READ_PERMISSIONS = {"actions": "read", "checks": "read", "contents": "read", "issues": "read", "metadata": "read", "pull_requests": "read",
                    "statuses": "read"}
_LEVELS = {"read": 1, "write": 2, "admin": 3}


def installation_lacks(granted) -> list:
    """The READ_PERMISSIONS the events App's installation does not hold (at
    least at the level asked), sorted; every one of them if GitHub's answer
    carries no permissions. Not metadata: GitHub gives every token that."""
    held = granted if isinstance(granted, dict) else {}
    return sorted(name for name, level in READ_PERMISSIONS.items() if name != "metadata"
                  if _LEVELS.get(held.get(name) if isinstance(held.get(name), str) else "", 0) < _LEVELS[level])


REVIEW_KEEP_SECONDS = 60
TOKEN_MARGIN = 600
GITHUB_ISSUER = "https://token.actions.githubusercontent.com"
_NAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_AUDIENCE_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,120}")
_OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


class ControllerConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ControllerSite:
    """One business's controller."""
    business: str
    namespace: str           # where its Deployment runs
    service_account: str     # its ServiceAccount there
    audience: str            # the projected token's audience: this broker's, never the API server's
    owner: str               # the GitHub organisation its read token is for
    mode: str = "shadow"


@dataclass(frozen=True)
class ControllerConfig:
    sites: dict
    api_server: str = "https://kubernetes.default.svc"
    token_file: str = SA_TOKEN_FILE
    ca_file: str = SA_CA_FILE


def parse_controller_config(text: str, businesses) -> ControllerConfig:
    """`{"businesses": {"<name>": {"namespace", "service_account"?, "audience"?,
    "owner", "mode"?}}, "api_server"?}`; a mistake stops the broker."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ControllerConfigError(f"not JSON: {error}") from None
    if not isinstance(data, dict) or set(data) - {"businesses", "api_server"} or not isinstance(data.get("businesses"), dict):
        raise ControllerConfigError('{"businesses": {...}, "api_server"?: "https://..."}')
    api = data.get("api_server", "https://kubernetes.default.svc")
    if not isinstance(api, str) or not re.fullmatch(r"https://[a-z0-9.-]{1,253}(:[0-9]{2,5})?", api):
        raise ControllerConfigError("api_server: the API server's https address")
    sites, audiences = {}, set()
    for name, entry in data["businesses"].items():
        if name not in businesses:
            raise ControllerConfigError(f"businesses.{name}: not a business of this broker")
        if not isinstance(entry, dict) or set(entry) - {"namespace", "service_account", "audience", "owner", "mode"}:
            raise ControllerConfigError(f"businesses.{name}: {{namespace, service_account?, audience?, owner, mode?}}")
        namespace = entry.get("namespace")
        service_account = entry.get("service_account", "shift-controller")
        audience = entry.get("audience", f"agent-broker-{name}-controller")
        owner, mode = entry.get("owner"), entry.get("mode", "shadow")
        if not isinstance(namespace, str) or not _NAME_RE.fullmatch(namespace):
            raise ControllerConfigError(f"businesses.{name}.namespace: a namespace")
        if not isinstance(service_account, str) or not _NAME_RE.fullmatch(service_account):
            raise ControllerConfigError(f"businesses.{name}.service_account: a ServiceAccount's name")
        if not isinstance(audience, str) or not _AUDIENCE_RE.fullmatch(audience) or audience in ("https://kubernetes.default.svc", "kubernetes"):
            raise ControllerConfigError(f"businesses.{name}.audience: the broker's own audience, never the API server's")
        if audience in audiences:
            raise ControllerConfigError(f"businesses.{name}.audience: each business's controller has its own audience")
        if not isinstance(owner, str) or not _OWNER_RE.fullmatch(owner):
            raise ControllerConfigError(f"businesses.{name}.owner: the GitHub organisation")
        if mode not in MODES:
            raise ControllerConfigError(f"businesses.{name}.mode: one of {', '.join(MODES)}")
        audiences.add(audience)
        sites[name] = ControllerSite(name, namespace, service_account, audience, owner, mode)
    return ControllerConfig(sites, api)


def looks_like_github(token: str) -> bool:
    """Whether a bearer names GitHub Actions as its issuer. Read without any
    check, only to pick which check applies: a GitHub token goes to
    broker.verify_token, anything else to the TokenReview; neither believes
    this."""
    try:
        body = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError, TypeError):
        return True
    return not isinstance(claims, dict) or claims.get("iss") == GITHUB_ISSUER


def allows(site: ControllerSite, route: str) -> bool:
    return site.mode == "shadow" and route in SHADOW_ROUTES


@dataclass
class ControllerDesk:
    """The configuration, the reviewer and the read token. No configuration: no controller."""
    config: ControllerConfig | None = None
    events_app_dir: str = ""
    send: object = egress._github_send
    jwt: object = None                 # egress.app_jwt; tests give a stand-in
    review_send: object = None         # TokenReviewer's send; tests give a stand-in
    clock: object = time.time
    _reviewer: object = None
    _reviewed: dict = field(default_factory=dict)      # sha256(token) -> (site, pod, until)
    _installation: dict = field(default_factory=dict)  # owner -> the events App's installation id
    _tokens: dict = field(default_factory=dict)        # business -> (token, expires_at)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def reviewer(self) -> TokenReviewer:
        if self._reviewer is None:
            cfg = self.config
            self._reviewer = TokenReviewer(DeskServiceConfig({}, cfg.api_server, cfg.token_file, cfg.ca_file), send=self.review_send)
        return self._reviewer

    def who(self, token: str) -> tuple:
        """(site, pod name, None) for a projected token TokenReview takes for
        one configured controller; (None, None, why) otherwise. `unavailable`:
        the API server could not be asked."""
        if self.config is None:
            return None, None, "no_controller_config"
        now = self.clock()
        key = hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
        with self._lock:
            for old in [k for k, v in self._reviewed.items() if v[2] <= now]:
                del self._reviewed[old]
            kept = self._reviewed.get(key)
        if kept is not None:
            return kept[0], kept[1], None
        why = "not_a_controller"
        for site in self.config.sites.values():
            pod, refused = self.reviewer().review(token, site)
            if pod is not None:
                with self._lock:
                    if len(self._reviewed) < 256:
                        self._reviewed[key] = (site, pod["pod_name"], now + REVIEW_KEEP_SECONDS)
                return site, pod["pod_name"], None
            if refused == "unavailable":
                return None, None, "unavailable"
            if refused not in ("not_authenticated", "wrong_audience"):
                why = refused
        return None, None, why

    def _headers(self, jwt: str) -> dict:
        return {"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json", "User-Agent": "agent-broker"}

    def token(self, site: ControllerSite, detail: dict | None = None) -> tuple:
        """({"token", "expires_at", "permissions"}, "minted"|"kept") or (None, why)."""
        now = self.clock()
        with self._lock:
            held = self._tokens.get(site.business)
        if held is not None and held[1] - now > TOKEN_MARGIN:
            return {"token": held[0], "expires_at": held[1], "permissions": dict(READ_PERMISSIONS)}, "kept"
        app_id = _read(self.events_app_dir, site.business, "github_app_id", 32)
        key = _read(self.events_app_dir, site.business, "github_app_private_key")
        if app_id is None or key is None:
            return None, "events_app_no_app"
        if not re.fullmatch(rb"[0-9]{1,12}", app_id):
            return None, "events_app_app_files"
        try:
            jwt = (self.jwt or egress.app_jwt)(app_id.decode(), key, now)
        except egress.MintError as error:
            return None, f"events_app_{error.reason}"
        except (ValueError, TypeError):
            return None, "events_app_app_key"
        try:
            number = self._installation.get(site.owner)
            if number is None:
                status, raw = self.send("GET", f"{egress.GITHUB_API}/orgs/{site.owner}/installation", self._headers(jwt), None, egress.MINT_SECONDS)
                if status != 200:
                    raise egress.MintError(f"installation_github_{status}")
                installation = json.loads(raw)
                found = installation.get("id")
                if isinstance(found, bool) or not isinstance(found, int) or not 0 < found < 10 ** 15:
                    raise egress.MintError("github_answer", "github_answer_installation_id")
                # What the installation holds, before asking for it: GitHub answers a
                # permission it does not hold with a bare 422 (2026-12-14: Bromigos's
                # events App, made before control#2849, lacked Commit statuses). The
                # owner's step is named instead, and the id is kept only once it holds them.
                lacks = installation_lacks(installation.get("permissions"))
                if lacks:
                    raise egress.MintError("events_app_lacks_" + "_".join(lacks), "installation_permissions", lacks=lacks,
                                           step=f"bromigos connect github --company {site.business} --events")
                number = self._installation[site.owner] = found
            body = json.dumps({"permissions": READ_PERMISSIONS}, separators=(",", ":")).encode()
            status, raw = self.send("POST", f"{egress.GITHUB_API}/app/installations/{number}/access_tokens", self._headers(jwt), body,
                                    egress.MINT_SECONDS)
            if status != 201:
                if 400 <= status < 500:
                    self._installation.pop(site.owner, None)
                raise egress.MintError(f"github_{status}")
            answer, value, until = egress.read_token_answer(raw)
            account = (answer.get("account") or {}).get("login", "")
            granted = dict(answer.get("permissions") or {})
            if not isinstance(account, str):
                raise egress.MintError("github_answer", "github_answer_fields")
        except egress.MintError as error:
            if detail is not None:
                detail.update(error.detail())
            return None, error.reason
        except (ValueError, TypeError, AttributeError):
            return None, "github_answer"
        if account and account.lower() != site.owner.lower():
            return None, "other_account"
        # GitHub adds metadata: read to every token; nothing may differ from what was asked.
        if {k: v for k, v in granted.items() if k != "metadata"} != {k: v for k, v in READ_PERMISSIONS.items() if k != "metadata"}:
            return None, "other_permissions"
        with self._lock:
            self._tokens[site.business] = (value, until)
        return {"token": value, "expires_at": until, "permissions": dict(READ_PERMISSIONS)}, "minted"


def _read(base: str, business: str, name: str, limit: int = 8192) -> bytes | None:
    if not base or not _NAME_RE.fullmatch(business):
        return None
    try:
        with open(f"{base}/{business}/{name}", "rb") as handle:
            raw = handle.read(limit + 1)
    except OSError:
        return None
    return raw.strip() if 0 < len(raw) <= limit else None
