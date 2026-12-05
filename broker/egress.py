"""The egress grant, for the account broker (docs/security.md, "The egress
grant"; the lab's docs/egress-proxy.md).

A business lane's model jobs run on its shell pool, whose only way out is
the lane's egress proxy. The proxy needs to know which run a connection
belongs to, so that it can hold the run's GitHub reads to the repository the
run works on and add the run's own GitHub token on the way out; the token
must never be in the model's machine. So:

  * when a model's job redeems its ticket, and the ticket's purpose is one
    the egress configuration (BROKER_EGRESS_CONFIG) lists for the business,
    the answer carries an **egress grant** beside the token: 256 random bits,
    kept as a hash, bound to the run attempt, the purpose and the repository
    and issue the trusted ticket job named. The job puts it in its proxy URL
    (http://ghost:<grant>@egress-proxy:3129); it is worth nothing outside
    the lane's shells, which are the only pods that reach the proxy;
  * the proxy asks this listener (BROKER_EGRESS_PORT, its own port, which
    only the egress proxies reach) what a grant is:

        POST /v1/egress/resolve   Authorization: Bearer <the business's proxy token>
                                  {"grant": "<grant>"}
        -> 200 {"business", "run", "attempt", "purpose", "repository",
                "push": false, "branches": [...], "github_token"?,
                "token_expires_at"?, "expires_at"}
        -> 403 for a token or grant that is not right, one fixed body

    The proxy token (`<egress dir>/<business>/proxy_token`, read on every
    request) names the business; a grant of another business is refused.
    `github_token` is an installation token of the business's egress App
    (`<egress app dir>/<business>/github_app_id`, `github_app_installation_id`,
    `github_app_private_key`), minted for the grant's one repository and
    the configured permissions (reads today), kept for its hour and minted
    again near its end. Without the App the answer has no token, and the
    proxy adds none.

A grant never allows a push: an agent's commits are pushed by the
workflow's trusted job after review, never from the model's machine.
`push` is in the answer so that the proxy's contract does not change when a
later kind of run is given one.

broker.py imports it. Its one dependency is the broker's own (cryptography,
for the App's RS256 signature).
"""

from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

EGRESS_LIMITS = {"request_seconds": 10.0, "idle_seconds": 3.0, "max_connections": 32, "max_per_source": 8}
MAX_EGRESS_BODY = 512
MAX_EGRESS_GRANTS = 4096
GITHUB_API = "https://api.github.com"
MINT_SECONDS = 10.0
TOKEN_MARGIN = 600                 # mint again when a token has less than this left
PROXY_TOKEN_FILE = "proxy_token"
APP_FILES = ("github_app_id", "github_app_installation_id", "github_app_private_key")
APP_READS_PAGES = 10               # at most 1000 repositories in one listing
_GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_BEARER_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]{32,128})")
_PROXY_URL_RE = re.compile(r"http://[a-z0-9.-]{1,200}:[0-9]{1,5}")
_BUSINESS_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_PURPOSE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{20,255}")
_PERMISSION_LEVELS = {"read", "write"}
_PERMISSIONS = {"contents", "metadata", "issues", "pull_requests"}
FORBIDDEN = (403, {"error": "forbidden"})
NOT_ALLOWED = (405, {"error": "method not allowed"})
NOT_FOUND = (404, {"error": "not found"})


class EgressConfigError(ValueError):
    pass


@dataclass(frozen=True)
class EgressConfig:
    proxy_url: str
    grant_seconds: int
    permissions: dict
    businesses: dict              # name -> tuple of purposes


def parse_egress_config(text: str, businesses) -> EgressConfig:
    """The egress configuration (BROKER_EGRESS_CONFIG). Strict: unknown keys,
    a business the broker does not serve, a purpose that is not a purpose,
    a permission that is not one of the few a run may hold, all refuse."""
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) - {"proxy_url", "grant_seconds", "github_permissions", "businesses"}:
        raise EgressConfigError("egress: an object with proxy_url, grant_seconds, github_permissions, businesses")
    url = data.get("proxy_url")
    if not isinstance(url, str) or not _PROXY_URL_RE.fullmatch(url):
        raise EgressConfigError("egress.proxy_url: http://<host>:<port>, the proxy's run port as a shell names it")
    seconds = data.get("grant_seconds", 21600)
    if not isinstance(seconds, int) or isinstance(seconds, bool) or not 60 <= seconds <= 86400:
        raise EgressConfigError("egress.grant_seconds: a whole number from 60 to 86400")
    permissions = data.get("github_permissions", {"contents": "read", "metadata": "read"})
    if (not isinstance(permissions, dict) or not permissions or set(permissions) - _PERMISSIONS
            or any(v not in _PERMISSION_LEVELS for v in permissions.values())):
        raise EgressConfigError(f"egress.github_permissions: some of {sorted(_PERMISSIONS)}, each read or write")
    if any(v == "write" for v in permissions.values()):
        # Not yet: nothing pushes or writes from a model's machine.
        raise EgressConfigError("egress.github_permissions: reads only (an agent's commits are pushed by the trusted job)")
    raw = data.get("businesses", {})
    if not isinstance(raw, dict):
        raise EgressConfigError("egress.businesses: an object")
    out = {}
    for name, entry in raw.items():
        if name not in businesses:
            raise EgressConfigError(f"egress.businesses: {name!r} is not a business the broker serves")
        if not isinstance(entry, dict) or set(entry) != {"purposes"}:
            raise EgressConfigError(f"egress.businesses.{name}: an object with purposes")
        purposes = entry["purposes"]
        if not isinstance(purposes, list) or not purposes or not all(isinstance(p, str) and _PURPOSE_RE.fullmatch(p) for p in purposes):
            raise EgressConfigError(f"egress.businesses.{name}.purposes: a list of purposes")
        out[name] = tuple(purposes)
    return EgressConfig(url, seconds, dict(permissions), out)


@dataclass
class EgressGrant:
    """What one grant is for. Kept under the grant's hash; the grant itself
    is not kept. The minted token is kept with it, for its lifetime."""
    business: str
    run_id: str
    run_attempt: str
    purpose: str
    repository: str
    issue: int
    expires_at: float
    token: str = field(default="", repr=False)
    token_expires_at: float = 0.0


class EgressGrants:
    """The live grants, in memory and, with the state file (state.py), across
    a restart (never their minted tokens). A grant the broker does not know
    resolves to nothing, and the proxy treats the connection as anonymous
    (the lane's host list, nothing of the run)."""

    def __init__(self, max_entries: int = MAX_EGRESS_GRANTS):
        self._lock = threading.Lock()
        self._grants: dict = {}
        self._max = max_entries

    def issue(self, grant: EgressGrant, now: float) -> str | None:
        with self._lock:
            self._grants = {k: g for k, g in self._grants.items() if g.expires_at > now}
            if len(self._grants) >= self._max:
                return None
            value = secrets.token_urlsafe(32)
            self._grants[_hash(value)] = grant
            return value

    def find(self, value: str, now: float) -> EgressGrant | None:
        with self._lock:
            grant = self._grants.get(_hash(value))
            if grant is None or grant.expires_at <= now:
                return None
            return grant


    def snapshot(self, now: float) -> dict:
        """Each live grant's hash, what it is bound to and its expiry; never a
        grant, and never the repository token minted for it (state.py: it
        is minted again after a restart)."""
        with self._lock:
            return {key: {"business": g.business, "run_id": g.run_id, "run_attempt": g.run_attempt, "purpose": g.purpose, "repository": g.repository,
                          "issue": g.issue, "expires_at": g.expires_at}
                    for key, g in self._grants.items() if g.expires_at > now}

    def restore(self, data: dict, now: float) -> int:
        grants = {}
        for key, g in data.items():
            if isinstance(g["expires_at"], bool) or not isinstance(g["expires_at"], (int, float)) or g["expires_at"] <= now:
                continue
            if not (isinstance(key, str) and len(key) == 64 and all(c in "0123456789abcdef" for c in key)):
                raise ValueError("not a hash")
            if isinstance(g["issue"], bool) or not isinstance(g["issue"], int) or not all(isinstance(g[k], str) and len(g[k]) <= 200
                                                                                         for k in ("business", "run_id", "run_attempt", "purpose", "repository")):
                raise ValueError("not a grant")
            grants[key] = EgressGrant(g["business"], g["run_id"], g["run_attempt"], g["purpose"], g["repository"], g["issue"], float(g["expires_at"]))
        with self._lock:
            self._grants.update(grants)
        return len(grants)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class MintError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _github_send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(65536)
    except urllib.error.HTTPError as error:
        return error.code, error.read(65536)
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise MintError("github_unreachable") from error


def app_jwt(app_id: str, private_key_pem: bytes, now: float) -> str:
    """The App's own JSON Web Token (RS256), good for nine minutes, issued a
    minute in the past for clock drift (GitHub's own advice)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise MintError("app_key_not_rsa")
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"iat": int(now) - 60, "exp": int(now) + 540, "iss": app_id}, separators=(",", ":")).encode())
    signature = key.sign(f"{header}.{claims}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{claims}.{_b64(signature)}"


@dataclass
class EgressDesk:
    """The broker's egress side: the configuration, the live grants, and how
    a run's GitHub token is minted. No configuration: no grant, and the
    egress port refuses everything."""
    config: EgressConfig | None = None
    token_dir: str = ""
    app_dir: str = ""
    grants: EgressGrants = field(default_factory=EgressGrants)
    send: object = _github_send
    clock: object = time.time
    # (business, "org/name") -> True for a repository no shell's token may
    # name: the company's control repository when its project list doesn't
    # include it as a work repository (the broker sets it from the status
    # feed). None: nothing is held back.
    held_back: object = None

    def purposes(self, business: str) -> tuple:
        if self.config is None:
            return ()
        return self.config.businesses.get(business, ())

    def grant_for(self, ticket, now: float) -> dict | None:
        """A grant for this ticket's run, when its purpose has one."""
        if ticket.purpose not in self.purposes(ticket.business):
            return None
        expires_at = now + self.config.grant_seconds
        value = self.grants.issue(EgressGrant(ticket.business, ticket.run_id, ticket.run_attempt, ticket.purpose,
                                              getattr(ticket, "repository", ""), getattr(ticket, "issue", 0), expires_at), now)
        if value is None:
            return None
        return {"grant": value, "proxy": self.config.proxy_url, "expires_at": int(expires_at)}

    def _read(self, base: str, business: str, name: str, limit: int = 8192) -> bytes | None:
        if not base or not _BUSINESS_RE.fullmatch(business):
            return None
        try:
            with open(os.path.join(base, business, name), "rb") as handle:
                raw = handle.read(limit + 1)
        except OSError:
            return None
        return raw.strip() if 0 < len(raw) <= limit else None

    def proxy_business(self, token: str) -> str | None:
        """The business whose proxy token this is, compared in constant time
        with every configured business's; None for any other."""
        found = None
        for business in sorted(self.purposes_by_business()):
            stored = self._read(self.token_dir, business, PROXY_TOKEN_FILE, 256)
            if stored and hmac.compare_digest(stored, token.encode("ascii")):
                found = business
        return found

    def purposes_by_business(self) -> dict:
        return dict(self.config.businesses) if self.config else {}

    def token_for(self, grant: EgressGrant, now: float) -> tuple:
        """(the grant's GitHub token or "", why there is none). Minted for
        the grant's one repository; kept with the grant until near its end."""
        if not grant.repository:
            return "", "no_repository"
        if self.held_back is not None and self.held_back(grant.business, grant.repository):
            return "", "control_repository"
        if grant.token and grant.token_expires_at - now > TOKEN_MARGIN:
            return grant.token, "cached"
        files = [self._read(self.app_dir, grant.business, name) for name in APP_FILES]
        if None in files:
            return "", "no_app"
        app_id, installation, key = files
        if not re.fullmatch(rb"[0-9]{1,12}", app_id) or not re.fullmatch(rb"[0-9]{1,15}", installation):
            return "", "app_files"
        try:
            jwt = app_jwt(app_id.decode(), key, now)
        except MintError as error:
            return "", error.reason
        except (ValueError, TypeError):
            return "", "app_key"
        owner, name = grant.repository.split("/", 1)
        body = json.dumps({"repositories": [name], "permissions": self.config.permissions}, separators=(",", ":")).encode()
        headers = {"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "Content-Type": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.send("POST", f"{GITHUB_API}/app/installations/{installation.decode()}/access_tokens", headers, body, MINT_SECONDS)
        except MintError as error:
            return "", error.reason
        if status != 201:
            return "", f"github_{status}"
        try:
            answer = json.loads(raw)
            token, expires = answer["token"], answer["expires_at"]
            account = (answer.get("account") or {}).get("login", "")
        except (ValueError, KeyError, TypeError, AttributeError):
            return "", "github_answer"
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token) or not isinstance(expires, str):
            return "", "github_answer"
        # The installation must be the repository's owner: a token for a
        # repository of another account is never asked for, but a misfiled
        # App would be caught here too.
        if account and account.lower() != owner.lower():
            return "", "other_account"
        try:
            until = calendar.timegm(time.strptime(expires, "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError:
            return "", "github_answer"
        grant.token, grant.token_expires_at = token, until
        return token, "minted"

    def app_reads(self, business: str, now: float) -> tuple:
        """What the business's egress App can read, from GitHub's own
        answers: ({"repositories": [names], "permissions": {name: level}},
        why, GitHub calls made), or (None, why, calls) without an answer.

        Three kinds of call, with the App's own key: the installation
        (`GET /app/installations/{id}`, its permissions and its account),
        a token minted for this listing alone with `metadata: read` and
        nothing more, and its repositories (`GET /installation/repositories`,
        a page of 100 at a time, at most APP_READS_PAGES pages). The token is
        used for those pages and dropped: it is never kept, answered or
        logged. Repository names only, never another field of them. For the
        owners' `bromigos connect github` and, later, the shift doctor's
        "this company's App cannot read repository X" (docs/security.md,
        "What the egress App can read")."""
        calls = 0
        files = [self._read(self.app_dir, business, name) for name in APP_FILES]
        if None in files:
            return None, "no_app", calls
        app_id, installation, key = files
        if not re.fullmatch(rb"[0-9]{1,12}", app_id) or not re.fullmatch(rb"[0-9]{1,15}", installation):
            return None, "app_files", calls
        try:
            jwt = app_jwt(app_id.decode(), key, now)
        except MintError as error:
            return None, error.reason, calls
        except (ValueError, TypeError):
            return None, "app_key", calls
        key = None
        base = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agent-broker"}
        number = installation.decode()
        try:
            calls += 1
            status, raw = self.send("GET", f"{GITHUB_API}/app/installations/{number}", dict(base, Authorization=f"Bearer {jwt}"), None, MINT_SECONDS)
            if status != 200:
                return None, f"github_{status}", calls
            found = json.loads(raw)
            permissions = found.get("permissions") if isinstance(found, dict) else None
            account = ((found.get("account") or {}).get("login") or "") if isinstance(found, dict) else ""
            selection = found.get("repository_selection") if isinstance(found, dict) and found.get("repository_selection") in ("all", "selected") else ""
            if (not isinstance(permissions, dict) or not all(isinstance(k, str) and re.fullmatch(r"[a-z_]{1,60}", k) and v in ("read", "write", "admin")
                                                             for k, v in permissions.items())):
                return None, "github_answer", calls
            calls += 1
            status, raw = self.send("POST", f"{GITHUB_API}/app/installations/{number}/access_tokens",
                                    dict(base, Authorization=f"Bearer {jwt}", **{"Content-Type": "application/json"}),
                                    json.dumps({"permissions": {"metadata": "read"}}, separators=(",", ":")).encode(), MINT_SECONDS)
            if status != 201:
                return None, f"github_{status}", calls
            token = (json.loads(raw) or {}).get("token")
            if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
                return None, "github_answer", calls
            names = []
            for page in range(1, APP_READS_PAGES + 1):
                calls += 1
                status, raw = self.send("GET", f"{GITHUB_API}/installation/repositories?per_page=100&page={page}",
                                        dict(base, Authorization=f"Bearer {token}"), None, MINT_SECONDS)
                if status != 200:
                    return None, f"github_{status}", calls
                listed = json.loads(raw)
                repositories = listed.get("repositories") if isinstance(listed, dict) else None
                if not isinstance(repositories, list):
                    return None, "github_answer", calls
                for repository in repositories:
                    name = repository.get("name") if isinstance(repository, dict) else None
                    owner = ((repository.get("owner") or {}).get("login") or "") if isinstance(repository, dict) else ""
                    if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", name) and (not account or owner.lower() == account.lower()):
                        names.append(name)
                if len(repositories) < 100:
                    break
            token = None
        except MintError as error:
            return None, error.reason, calls
        except (ValueError, TypeError, AttributeError):
            return None, "github_answer", calls
        return ({"repositories": sorted(set(names), key=str.lower), "permissions": dict(sorted(permissions.items())), "selection": selection},
                "listed", calls)

    def app_held(self, business: str, org: str, now: float, app_dir: str | None = None) -> tuple:
        """Whether the business holds an egress App's id and key (the lab's
        copy of its entries), whether GitHub still knows that App, and where
        it is installed: for the owners' `bromigos connect github`, so a run
        resumes an App made before (its installation found and kept) instead
        of offering Create again, and replaces one that is gone.

          ({"held": False}, "no_app", 0)                        no id and key
          ({"held": True, "alive": False, "gone": github_404 | github_401, "app_id"}, why, calls)
                GitHub's own answer that the App is gone (404 or 401 to the
                App's correctly signed JWT on `GET /app`): nothing else ever
                says "gone"
          ({"held": True, "checked": False, "unreadable": app_files | app_key | app_key_not_rsa, "app_id"}, why, 0)
                the lab's copy of the App's id or key can't be read (a
                half-synced or cut file, say): GitHub was not asked, nothing
                is known about the App, and nothing may be retired on it
          ({"held": True, "alive": True, "app_id", "slug", "name",
            "installation": the id on `org` or None, "selection",
            "installation_held"}, why, calls)
          (None, why, calls)   GitHub couldn't be asked: a timeout, a network
                error, a 5xx, a rate limit (403 or 429): nothing is known

        Two calls at most with the App's own key: `GET /app` and
        `GET /app/installations`. Never a token, never the key. The App's id
        is not a secret (GitHub shows it on the App's page).

        With `app_dir`, the same for another App of the business whose files
        are there (the events App, `<events app dir>/<business>`), and the
        answer also says the App's permissions and its installation's
        (`permissions`, `installation_permissions`): an App made before a
        permission was added has it only once its owner changed the App, and
        its installation only once the owner accepted the change. It also
        says the events the App is subscribed to (`events`), so an App that
        still sends events the lab no longer takes is asked to drop them."""
        calls = 0
        base_dir = app_dir or self.app_dir
        app_id = self._read(base_dir, business, APP_FILES[0])
        key = self._read(base_dir, business, APP_FILES[2])
        held_installation = self._read(base_dir, business, APP_FILES[1]) is not None
        if app_id is None or key is None:
            return {"held": False}, "no_app", calls
        number = app_id.decode("ascii", "replace") if re.fullmatch(rb"[0-9]{1,12}", app_id) else ""
        if not number:
            return {"held": True, "checked": False, "unreadable": "app_files", "app_id": None}, "app_files", calls
        try:
            jwt = app_jwt(number, key, now)
        except MintError as error:
            return {"held": True, "checked": False, "unreadable": error.reason, "app_id": int(number)}, error.reason, calls
        except (ValueError, TypeError):
            return {"held": True, "checked": False, "unreadable": "app_key", "app_id": int(number)}, "app_key", calls
        key = None
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agent-broker",
                   "Authorization": f"Bearer {jwt}"}
        try:
            calls += 1
            status, raw = self.send("GET", f"{GITHUB_API}/app", headers, None, MINT_SECONDS)
            if status in (401, 404):
                # GitHub's own answer to the App's correctly signed JWT: no such App (deleted), or
                # its key isn't the App's any more. Only this says "gone".
                return {"held": True, "alive": False, "gone": f"github_{status}", "app_id": int(number)}, f"github_{status}", calls
            if status != 200:
                return None, f"github_{status}", calls      # 403/429 rate limits, 5xx: nothing is known
            app = json.loads(raw)
            slug, name = (app.get("slug"), app.get("name")) if isinstance(app, dict) else (None, None)
            if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", slug):
                return None, "github_answer", calls
            name = name if isinstance(name, str) and len(name) <= 80 and name.isprintable() else slug
            calls += 1
            status, raw = self.send("GET", f"{GITHUB_API}/app/installations?per_page=100", headers, None, MINT_SECONDS)
            if status != 200:
                return None, f"github_{status}", calls
            listed = json.loads(raw)
            if not isinstance(listed, list):
                return None, "github_answer", calls
        except MintError as error:
            return None, error.reason, calls
        except (ValueError, TypeError, AttributeError):
            return None, "github_answer", calls
        found = None
        for item in listed:
            login = ((item.get("account") or {}).get("login") or "") if isinstance(item, dict) else ""
            inst = item.get("id") if isinstance(item, dict) else None
            if (isinstance(login, str) and org and login.lower() == org.lower() and isinstance(inst, int) and not isinstance(inst, bool)
                    and 0 < inst < 10 ** 15 and not item.get("suspended_at")):
                found = item
                break
        answer = {"held": True, "alive": True, "app_id": int(number), "slug": slug, "name": name,
                  "installation": found["id"] if found else None,
                  "selection": found.get("repository_selection") if found and found.get("repository_selection") in ("all", "selected") else "",
                  "installation_held": held_installation}
        if app_dir:
            answer["permissions"] = _permissions(app.get("permissions"))
            answer["installation_permissions"] = _permissions(found.get("permissions")) if found else {}
            answer["events"] = sorted({e for e in (app.get("events") or []) if isinstance(e, str) and re.fullmatch(r"[a-z_]{1,60}", e)}) \
                if isinstance(app.get("events"), list) else []
        return answer, "found" if found else "not_installed", calls


def _permissions(found) -> dict:
    """GitHub's permissions map, names and levels of a fixed shape only."""
    if not isinstance(found, dict):
        return {}
    return {k: v for k, v in sorted(found.items()) if isinstance(k, str) and re.fullmatch(r"[a-z_]{1,60}", k) and v in ("read", "write", "admin")}


@dataclass
class EgressPort:
    """What the egress listener serves: POST /v1/egress/resolve and nothing
    else. 403 with one fixed body for anything about the token or the grant;
    why is in the log only."""
    desk: EgressDesk
    log: object

    def body_limit(self, method: str, target: str) -> int:
        return MAX_EGRESS_BODY

    def _audit(self, now: float, remote: str, decision: str, reason: str, grant: EgressGrant | None = None, **more) -> None:
        """One line per decision: never a grant, a token or a key."""
        line = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "event": "egress", "route": "resolve",
                "decision": decision, "reason": reason, "remote": remote, **more}
        if grant is not None:
            line.update(business=grant.business, run_id=grant.run_id, run_attempt=grant.run_attempt, purpose=grant.purpose,
                        repository=grant.repository or None)
        self.log(**line)

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        now = self.desk.clock()
        if target.split("?", 1)[0] != "/v1/egress/resolve":
            return NOT_FOUND
        if method != "POST":
            return NOT_ALLOWED
        match = _BEARER_RE.fullmatch(headers.get("authorization", "") or "")
        if match is None:
            self._audit(now, remote, "refused", "no_proxy_token")
            return FORBIDDEN
        business = self.desk.proxy_business(match.group(1))
        if business is None:
            self._audit(now, remote, "refused", "unknown_proxy_token")
            return FORBIDDEN
        try:
            data = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeDecodeError, ValueError):
            data = None
        value = data.get("grant") if isinstance(data, dict) and set(data) == {"grant"} else None
        if not isinstance(value, str) or not _GRANT_RE.fullmatch(value):
            self._audit(now, remote, "refused", "bad_request", business=business)
            return FORBIDDEN
        grant = self.desk.grants.find(value, now)
        if grant is None:
            self._audit(now, remote, "refused", "unknown_grant", business=business)
            return FORBIDDEN
        if grant.business != business:
            self._audit(now, remote, "refused", "other_business", grant, proxy_business=business)
            return FORBIDDEN
        token, why = self.desk.token_for(grant, now)
        answer = {"business": grant.business, "run": grant.run_id, "attempt": grant.run_attempt, "purpose": grant.purpose,
                  "repository": grant.repository, "push": False,
                  "branches": [f"agent/issue-{grant.issue}"] if grant.issue else [],
                  "expires_at": int(grant.expires_at)}
        if token:
            answer["github_token"] = token
            answer["token_expires_at"] = int(grant.token_expires_at)
        self._audit(now, remote, "resolved", why, grant, token=bool(token))
        return 200, answer
