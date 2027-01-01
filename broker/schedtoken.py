"""The scheduled jobs' own GitHub tokens, for the account broker
(docs/schedules.md, "The scheduled jobs' own budget").

Every GitHub App installation has its own hourly allowance. Until this, the
control repository's scheduled jobs (schedule.yml) minted their tokens from
the fleet's App, whose one allowance the tick and every work run spend too:
a busy hour starved the jobs (8 of them failed on one day with `403 ... for
installation`), or the jobs starved the tick. The company's scheduled jobs'
App (`bromigos connect github --company NAME --schedule`, the connections
receiver; its files in BROKER_SCHEDULE_APP_DIR/<business>: `github_app_id`,
`github_app_private_key`, `github_app_installation_id`) is theirs alone.

A job that holds a GitHub token never holds an identity token as well
(docs/security.md), so it is two steps, as for a Claude token:

    POST /v1/schedule/ticket  Authorization: Bearer <the ledgers job's OIDC token>
    -> 200 {"ticket", "expires_at", "uses"}  one ticket for this run, sealed and handed
                                             to its prepare and file jobs
    -> 404 {"error": "no_app"}               no scheduled jobs' App: the jobs mint from
                                             the fleet's App, as before
    POST /v1/schedule/token   Authorization: Bearer <that ticket>
         {"permissions": {"issues": "write", ...}, "repositories": ["name", ...]?}
    -> 200 {"token", "expires_at", "app": "schedule"}
    -> 403 an unknown, spent or expired ticket; 400 a bad body; 503 when GitHub
       or the App's files can't be used (the job falls back to the fleet's App)

Who gets a ticket (broker.authorise_schedule_token): a job of the business's
own schedule.yml on its control repository, in the environment `agents`, on
a self-hosted runner, started by a dispatch; each identity token once. A
ticket is 256 random bits, kept here only as its SHA-256 with the business
and the run, good for TICKET_USES mints within TICKET_SECONDS. It outlives a
restart in the broker's state file (state.py, `ScheduleDesk.snapshot`): the
hash, the business, the owner, the run, the expiry and the uses left, never
the ticket. Until 2026-12-23 a restart forgot every ticket, and each run in
flight minted from the fleet's App instead, out of the tick's hour (7
refusals in 11 minutes after one restart). A token is for
the permissions asked, each at most SCHEDULE_PERMISSIONS', and for the
repositories named (of the business's owner), or, with none named, every
repository the installation covers (`owner` in create-github-app-token's
words). GitHub's answer is checked: the configured owner's account, exactly
the permissions asked, and exactly the repositories named. One JSON line per
decision; never a ticket, a token, the key or the JWT.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
from dataclasses import dataclass, field

import egress

# The scheduled jobs' App's permissions (sessions/connect.py GITHUB_SCHEDULE_PERMISSIONS):
# the most any token here gets.
SCHEDULE_PERMISSIONS = {"actions": "write", "checks": "read", "contents": "read", "issues": "write", "metadata": "read",
                        "pull_requests": "write", "statuses": "read"}
_LEVELS = {"read": 1, "write": 2}
MAX_REPOSITORIES = 100
# GitHub's answer to a token request describes every repository named, 5.2 to 6.0 KB each (measured on 35, 2026-12-28): the
# 17 that agents' forge tick names are some 95 KB, over the 64 KiB one object gets (egress.ANSWER_MAX), and every one was
# cut, so that tick had no plan. This is room for MAX_REPOSITORIES at 10 KB, and for this answer alone.
TOKEN_ANSWER_MAX = 1024 * 1024
# A run's ticket: its prepare job mints once, its file job up to three times; two spare.
TICKET_USES = 6
TICKET_SECONDS = 6 * 3600
MAX_TICKETS = 2000
TICKET_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_REPO_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_OWNER_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_RUN_RE = re.compile(r"[0-9]{1,20}")


class BadRequest(ValueError):
    pass


def read_request(body: dict) -> tuple:
    """(permissions, repositories) of a request body, strict; BadRequest otherwise.
    `repositories` is a sorted tuple of names, empty for every repository."""
    if not isinstance(body, dict) or set(body) - {"permissions", "repositories"} or "permissions" not in body:
        raise BadRequest("the body is {permissions, repositories?}")
    permissions = body["permissions"]
    if not isinstance(permissions, dict) or not permissions:
        raise BadRequest("permissions is an object of permission: read or write")
    for name, level in permissions.items():
        if name not in SCHEDULE_PERMISSIONS or level not in _LEVELS or _LEVELS[level] > _LEVELS[SCHEDULE_PERMISSIONS[name]]:
            raise BadRequest("a permission the scheduled jobs' App does not give")
    repositories = body.get("repositories") or []
    if (not isinstance(repositories, list) or len(repositories) > MAX_REPOSITORIES or len(set(repositories)) != len(repositories)
            or not all(isinstance(r, str) and _REPO_NAME_RE.fullmatch(r) for r in repositories)):
        raise BadRequest(f"repositories lists at most {MAX_REPOSITORIES} different repository names")
    return dict(permissions), tuple(sorted(repositories))


def _read(base: str, business: str, name: str, limit: int = 8192) -> bytes | None:
    if not base or not _NAME_RE.fullmatch(business):
        return None
    try:
        with open(os.path.join(base, business, name), "rb") as handle:
            raw = handle.read(limit + 1)
    except OSError:
        return None
    return raw.strip() if 0 < len(raw) <= limit else None


@dataclass
class ScheduleDesk:
    """The scheduled jobs' App's files, per business (no files: `no_app`), and
    the tickets this broker issued, by their SHA-256."""
    app_dir: str = ""
    send: object = egress._github_send
    jwt: object = None                 # egress.app_jwt; tests give a stand-in
    _tickets: dict = field(default_factory=dict)      # sha256 -> [business, owner, run_id, expires, uses left]
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def issue(self, business: str, owner: str, run_id: str, now: float) -> dict:
        """A new ticket for this run: {"ticket", "expires_at", "uses"}."""
        ticket = secrets.token_urlsafe(32)
        digest = hashlib.sha256(ticket.encode()).hexdigest()
        with self._lock:
            for old in [k for k, v in self._tickets.items() if v[3] <= now]:
                del self._tickets[old]
            while len(self._tickets) >= MAX_TICKETS:
                del self._tickets[next(iter(self._tickets))]
            self._tickets[digest] = [business, owner, run_id, now + TICKET_SECONDS, TICKET_USES]
        return {"ticket": ticket, "expires_at": int(now + TICKET_SECONDS), "uses": TICKET_USES}

    def redeem(self, ticket: str, now: float) -> tuple:
        """(business, owner, run_id) for a ticket good for one more mint, one
        use taken; or None (unknown, spent or expired)."""
        if not TICKET_RE.fullmatch(ticket or ""):
            return None
        digest = hashlib.sha256(ticket.encode()).hexdigest()
        with self._lock:
            held = self._tickets.get(digest)
            if held is None or held[3] <= now or held[4] <= 0:
                self._tickets.pop(digest, None)
                return None
            held[4] -= 1
            return held[0], held[1], held[2]

    def snapshot(self, now: float) -> dict:
        """The tickets still good, for the state file: each one's SHA-256, its
        business, owner and run, its expiry and its uses left; never a ticket."""
        with self._lock:
            return {"tickets": {digest: list(held) for digest, held in self._tickets.items() if held[3] > now and held[4] > 0}}

    def restore(self, data: dict, now: float) -> int:
        """The snapshot read back, each entry checked as if it were issued
        now; one out of shape, spent or expired is left out. How many came back."""
        found = {}
        for digest, held in ((data or {}).get("tickets") or {}).items():
            if not (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) and isinstance(held, list) and len(held) == 5):
                continue
            business, owner, run_id, expires, uses = held
            if not (isinstance(business, str) and _NAME_RE.fullmatch(business) and isinstance(owner, str) and _OWNER_RE.fullmatch(owner)
                    and isinstance(run_id, str) and _RUN_RE.fullmatch(run_id)):
                continue
            if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not now < expires <= now + TICKET_SECONDS:
                continue
            if type(uses) is not int or not 0 < uses <= TICKET_USES:
                continue
            found[digest] = [business, owner, run_id, float(expires), uses]
            if len(found) >= MAX_TICKETS:
                break
        with self._lock:
            self._tickets.update(found)
        return len(found)

    def held(self, business: str) -> bool:
        """Whether the business's App files are all there (not whether they work)."""
        return all(_read(self.app_dir, business, name, 32 if name != "github_app_private_key" else 8192) is not None
                   for name in ("github_app_id", "github_app_private_key", "github_app_installation_id"))

    def mint(self, business: str, owner: str, permissions: dict, repositories: tuple, now: float, detail: dict | None = None) -> tuple:
        """({"token", "expires_at"}, "minted") or (None, why): `no_app` when the
        business has no scheduled jobs' App (the job falls back to the fleet's)."""
        app_id = _read(self.app_dir, business, "github_app_id", 32)
        key = _read(self.app_dir, business, "github_app_private_key")
        installation = _read(self.app_dir, business, "github_app_installation_id", 32)
        if app_id is None or key is None:
            return None, "no_app"
        if installation is None:
            return None, "not_installed"
        if not re.fullmatch(rb"[0-9]{1,12}", app_id) or not re.fullmatch(rb"[0-9]{1,15}", installation):
            return None, "app_files"
        try:
            jwt = (self.jwt or egress.app_jwt)(app_id.decode(), key, now)
        except egress.MintError as error:
            return None, error.reason
        except (ValueError, TypeError):
            return None, "app_key"
        asked = {"permissions": permissions}
        if repositories:
            asked["repositories"] = list(repositories)
        headers = {"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "Content-Type": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.send("POST", f"{egress.GITHUB_API}/app/installations/{installation.decode()}/access_tokens", headers,
                                    json.dumps(asked, separators=(",", ":")).encode(), egress.MINT_SECONDS,
                                    limit=TOKEN_ANSWER_MAX)
            if status != 201:
                raise egress.MintError(f"github_{status}")
            answer, token, until = egress.read_token_answer(raw)
            try:
                account = (answer.get("account") or {}).get("login", "")
                granted = dict(answer.get("permissions") or {})
                given = sorted(r.get("name", "") for r in answer.get("repositories") or [])
                if not isinstance(account, str):
                    raise TypeError
            except (ValueError, TypeError, AttributeError):
                raise egress.MintError("github_answer", "github_answer_fields", fields={"account_permissions_repositories": "unexpected_shape"}) from None
            if account and account.lower() != owner.lower():
                raise egress.MintError("other_account")
            # GitHub adds metadata: read to every token; nothing else may be more than asked.
            if {k: v for k, v in granted.items() if k != "metadata"} != {k: v for k, v in permissions.items() if k != "metadata"}:
                raise egress.MintError("other_permissions")
            if repositories and given != list(repositories):
                raise egress.MintError("other_repositories")
        except egress.MintError as error:
            if detail is not None:
                detail.update(error.detail())
            return None, error.reason
        return {"token": token, "expires_at": until}, "minted"
