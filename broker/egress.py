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
                "token_expires_at"?, "missing"?, "expires_at"}
        -> 403 for a token or grant that is not right, one fixed body

    The proxy token (`<egress dir>/<business>/proxy_token`, read on every
    request) names the business; a grant of another business is refused.
    `github_token` is an installation token of the business's egress App
    (`<egress app dir>/<business>/github_app_id`, `github_app_installation_id`,
    `github_app_private_key`), minted for the grant's one repository and
    the configured permissions (reads today), kept for its hour and minted
    again near its end. Without the App the answer has no token, and the
    proxy adds none. When GitHub doesn't answer in time or fails, the rest
    of the answer goes without it, with `"missing": {"github_token": why}`.

A grant never allows a push to GitHub: an agent's commits are pushed by
the workflow's trusted job after review, never from the model's machine.
`push` is in the answer so that the proxy's contract does not change when a
later kind of run is given one, and `branches` names the run's own branch
and nothing else (`agent/issue-<N>`, from the issue its trusted ticket job
named): the proxy refuses a push to any other.

**Held credentials** (`held` in a business's entry). The run's
other keys need not enter the shell either. For each field of the redeem
answer the entry names (`token`, the Claude token; `gateway_key`;
`scout_key`) with the one host it is for, the job is given a **stand-in**
instead (the real value's prefix, e.g. `sk-ant-oat01-`, then random
characters: it opens nothing anywhere), and the grant keeps the real value,
in memory only. The resolve answer then carries

        "credentials": [{"field", "host", "stand_in", "value"}]

and the proxy, on a request of this grant's connection to `host` and to no
other, puts `value` where the client sent `stand_in`. The values are never
in the state file. What the state file keeps of each is its field, host and
stand-in, and the grant keeps the account its ticket named, so after a
restart the broker reads each value again from where the redeem read it
(the account's token file, the business's key file: `held_value`, set by
broker.py) at the grant's first resolve. Until 2026-12-14 a restart forgot
them: every run that crossed one sent its stand-in to Anthropic and ended
"401 OAuth access token is invalid", which the fleet read as the account
signed out (2026-12-13 02:36-03:57 UTC: eight runs on all four accounts,
each after one of the broker's restarts at 02:17, 03:04, 03:25 and 03:49).

**The lab forge** (forgetokens.py; docs/security.md, "The forge's token").
For a business whose forge takes its ghosts' work (`forge_work` in its
events entry, off by default), a writer's grant also names the run's forge
remote and branches in the job's answer (`forge`: `remote`, `user`, `wip`,
`handoff`; no token), and the resolve answer carries

        "forge": {"host", "user", "token", "repository", "branches": [wip, handoff]}

the run's own token for its ghost's forge user, minted at the first
resolve, kept with the grant (memory only, never the state file) and
revoked when the run ends (`end_forge`). The remote is the forge's working
copy, `<owner>-work/<name>` (`repository`; forgetokens.work_repository):
the read mirror takes no push. The proxy adds the token on the way to
`host`, for that repository's git paths alone, and lets a push through only
to those branches. Without the switch
neither answer changes by a byte.

**A repository that lives on the lab's forge** (homes.py: the tick says so;
docs/security.md, "A moved repository's runs"). Its runs' answer has
`"home": "forge"` and never a `github_token`: GitHub is not asked. It carries

        "forge_home": {"host", "user", "token", "repository"}

the run's own read-only token for that one repository. When the forge has not
given it, `missing` says why and the proxy refuses the run's reads: they never
fall back to GitHub. A grant keeps where its repository lived when it was made.
If that has changed since, or is not known any more, the answer says
`"home": "unknown"` and opens neither place.

broker.py imports it. Its one dependency is the broker's own (cryptography,
for the App's RS256 signature).
"""

from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

import forgetokens  # beside this file

EGRESS_LIMITS = {"request_seconds": 10.0, "idle_seconds": 3.0, "max_connections": 32, "max_per_source": 8}
MAX_EGRESS_BODY = 512
# The open web's count (lab-infra docs/open-web.md): what a run may send out in
# addresses for its whole life, handed to its proxy in slices.
WEB_SLICE_MAX = 72 * 1024
WEB_SLICE_REQUESTS = 100
WEB_SMALL_SLICE_REQUESTS = 20      # of a cap that was lowered: one slice must not take every request with a few of its bytes
# Which of its company's other repositories a run's git may read (docs/security.md): those anyone may, or all in the company's mirror.
READS = ("public", "company")
# Why a run's cap on the open web was lowered: it got private words of its company from outside its repository (a clone, or a read
# through the broker), or it read the lab
# (docs/lab-reads.md), which closes it. "after": it goes on from an earlier run, whose words may be in what it starts from. A
# later one of these counts for more than one before it.
WEB_WHY = ("after", "company", "lab")


def _gravity(why: str) -> int:
    """Its place in WEB_WHY; a later broker's own word counts as private words."""
    return WEB_WHY.index(why if why in WEB_WHY else "company")


# How long a proxy may use what it holds of a run's cap before it asks again whether the web is still open for the run. So
# long, at most, the run's first lab read waits.
WEB_SLICE_SECONDS = 5.0
_COMPANY_REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
WEB_KEPT_SECONDS = 31 * 86400      # a run's count is kept this long: GitHub starts a run again for 30 days
WEB_WHOLE = 2 ** 53                 # so much left is a cap that was never lowered: the run is only remembered (`WebEnds.told`)
TOLD_SECONDS = 16 * 86400          # the tick is told of a run this long: longer than it decides a run's tickets (planner GHOST_REQUEST_DAYS)
_WEB_SAVES = threading.BoundedSemaphore(4)    # a disk that hangs keeps this many of the listener's workers, and no more
MAX_EGRESS_GRANTS = 4096
GITHUB_API = "https://api.github.com"
MINT_SECONDS = 10.0
# How long a resolve waits for GitHub, counted from when its mint started. The
# lane's proxy gives a resolve 5 seconds (lab-infra helm/egress-proxy addon.py
# RESOLVE_TIMEOUT): past that it has nothing of the run, its held model key
# included. So the answer goes without the token instead, and says so
# (`missing`); the mint goes on, and the next resolve finds what it brought.
GITHUB_WAIT_SECONDS = 3.5
MINT_STUCK_SECONDS = 60            # a mint this old is given up on: the next resolve starts another
MAX_MINTS = 64                     # mints under way at once, given-up ones included; past that none is started
GITHUB_RETRY_SECONDS = 15          # GitHub failed: not asked again for this grant sooner
GITHUB_LIMIT_SECONDS = 60          # a rate limit that doesn't say how long: GitHub's own advice, a minute
HOMELESS_SECONDS, MAX_HOMELESS = 24 * 3600, 50     # runs given neither place, kept for /v1/observe
GITHUB_LIMIT_MAX = 3600            # and never longer than its window, an hour
TOKEN_LAST_USE = 120               # an older token still serves while GitHub is away, with at least this left
FORGE_RETRY_SECONDS = 60           # a forge mint that was refused is not tried again sooner
TOKEN_MARGIN = 600                 # mint again when a token has less than this left
PROXY_TOKEN_FILE = "proxy_token"
APP_FILES = ("github_app_id", "github_app_installation_id", "github_app_private_key")
APP_READS_PAGES = 10               # at most 1000 repositories in one listing (100 a page)
# How much of GitHub's answer the desk reads. One object (an installation, a
# token) fits in ANSWER_MAX; a page of a list does not: a repository in
# `/installation/repositories` is about 5-7 KB, so a page of 100 is 500-700 KB,
# and an installation in `/app/installations` 2-5 KB. A list's page gets
# LIST_ANSWER_MAX. An answer longer than its limit is never cut and parsed:
# it is MintError("github_answer", "github_answer_truncated").
ANSWER_MAX = 65536
LIST_ANSWER_MAX = 4 * 1024 * 1024
_GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_BEARER_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]{32,128})")
_PROXY_URL_RE = re.compile(r"http://[a-z0-9.-]{1,200}:[0-9]{1,5}")
_BUSINESS_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_PURPOSE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
# An installation token's shape. GitHub's stateless format (`ghs_<app id>_<JWT>`, the default for
# every newly minted installation token since its 2026 rollout) is about 520 characters and varies
# with what the JWT holds; the older one was 40 (`ghs_` and 36). GitHub's advice is to assume no
# fixed length: base64url and the JWT's dots, bounded well above what GitHub sends.
# https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app
TOKEN_MAX = 4096
_TOKEN_RE = re.compile(rf"[A-Za-z0-9_.-]{{20,{TOKEN_MAX}}}")
_PERMISSION_LEVELS = {"read", "write"}
_PERMISSIONS = {"contents", "metadata", "issues", "pull_requests"}
# What a business's `held` may name: fields of the redeem answer that are a
# model's credential, each held by the broker and added by the proxy.
HELD_FIELDS = ("token", "gateway_key", "scout_key")
_HELD_HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,62}\.)*[a-z0-9-]{1,63}(:[0-9]{1,5})?")
# A scheduled job's name (runchain.py WEB_JOBS).
_JOB_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}")
# The public prefixes a stand-in keeps, so a client that checks a key's shape
# takes it: Anthropic's OAuth and API keys, LiteLLM's. Anything after the
# prefix is the secret part, and nothing of it is kept.
STAND_IN_PREFIXES = ("sk-ant-oat01-", "sk-ant-api03-", "sk-")
STAND_IN_MIN = 32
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
    held: dict = field(default_factory=dict)   # name -> {answer field: host}
    web: dict = field(default_factory=dict)    # name -> (bytes, requests) a run may send out on the open web; no entry: off
    web_small: dict = field(default_factory=dict)    # name -> (bytes, requests) it may still send out once it cloned another private repository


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
    out, held, web, small = {}, {}, {}, {}
    for name, entry in raw.items():
        if name not in businesses:
            raise EgressConfigError(f"egress.businesses: {name!r} is not a business the broker serves")
        if not isinstance(entry, dict) or "purposes" not in entry or set(entry) - {"purposes", "held", "web"}:
            raise EgressConfigError(f"egress.businesses.{name}: an object with purposes (and held, web)")
        purposes = entry["purposes"]
        if not isinstance(purposes, list) or not purposes or not all(isinstance(p, str) and _PURPOSE_RE.fullmatch(p) for p in purposes):
            raise EgressConfigError(f"egress.businesses.{name}.purposes: a list of purposes")
        out[name] = tuple(purposes)
        if "held" in entry:
            hosts = entry["held"]
            if (not isinstance(hosts, dict) or not hosts or set(hosts) - set(HELD_FIELDS)
                    or not all(isinstance(h, str) and len(h) <= 200 and _HELD_HOST_RE.fullmatch(h) for h in hosts.values())):
                raise EgressConfigError(f"egress.businesses.{name}.held: some of {list(HELD_FIELDS)}, each the one host it is sent to")
            held[name] = dict(hosts)
        if "web" in entry:
            cap = entry["web"]
            if not isinstance(cap, dict) or set(cap) - {"small"} != {"bytes", "requests"}:
                raise EgressConfigError(f"egress.businesses.{name}.web: bytes and requests (and small), what one run may send out")
            web[name] = _web_cap(cap, f"egress.businesses.{name}.web")
            if "small" in cap:
                if not isinstance(cap["small"], dict) or set(cap["small"]) != {"bytes", "requests"}:
                    raise EgressConfigError(f"egress.businesses.{name}.web.small: bytes and requests")
                small[name] = _web_cap(cap["small"], f"egress.businesses.{name}.web.small")
                if small[name][0] > web[name][0] or small[name][1] > web[name][1]:
                    raise EgressConfigError(f"egress.businesses.{name}.web.small: no more than the whole cap")
    return EgressConfig(url, seconds, dict(permissions), out, held, web, small)


def _web_cap(cap: dict, where: str) -> tuple:
    if type(cap["bytes"]) is not int or type(cap["requests"]) is not int or not 1024 <= cap["bytes"] <= 16 * 1024 * 1024 or not 1 <= cap["requests"] <= 100000:
        raise EgressConfigError(f"{where}: bytes (1024 to 16 MB) and requests (1 to 100000)")
    return cap["bytes"], cap["requests"]


def stand_in_for(real: str) -> str:
    """A stand-in for a held credential: the real value's public prefix, when
    it has one of STAND_IN_PREFIXES, then random characters, as long as the
    real value's rest and never shorter than STAND_IN_MIN. Nothing of the
    secret part is in it."""
    prefix = next((p for p in STAND_IN_PREFIXES if real.startswith(p) and len(real) > len(p)), "")
    length = max(len(real) - len(prefix), STAND_IN_MIN)
    while True:
        rest = secrets.token_urlsafe(length)[:length]
        if prefix + rest != real:
            return prefix + rest


def _forge_away(why: str) -> bool:
    """The forge could not be asked, or failed: it may give a token soon."""
    return why in ("slow", "away", "busy", "error") or why.startswith("forge_5")


class _Mint:
    """One mint of a grant's token, GitHub's or the forge's, under way in a
    thread of its own."""

    def __init__(self, now: float):
        self.ended_at = now                     # when it ended, by the desk's clock
        self.began = time.monotonic()
        self.done = threading.Event()
        self.answer = ("", 0.0, "github_error")     # what _mint_token said; this if it raised
        self.detail: dict = {}

    def end(self, answer: tuple) -> None:
        self.answer = answer
        self.done.set()

    def start(self, slots: threading.BoundedSemaphore, ask, busy: tuple) -> _Mint:
        """`ask()` in the background, which sets `answer`; `busy` when no
        more can be under way."""
        def run():
            try:
                ask()
            finally:
                slots.release()
                self.done.set()

        if not slots.acquire(blocking=False):
            self.end(busy)
            return self
        try:
            threading.Thread(target=run, name="egress-mint", daemon=True).start()
        except RuntimeError:                # no thread to be had
            slots.release()
            self.end(busy)
        return self

    def under_way(self) -> bool:
        return not self.done.is_set() and time.monotonic() - self.began < MINT_STUCK_SECONDS

    def wait(self) -> bool:
        """It ended within the time a resolve has, counted from its start: a
        resolve that finds an old one still under way does not wait again."""
        return self.done.wait(max(0.0, self.began + GITHUB_WAIT_SECONDS - time.monotonic()))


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
    # The run's held credentials: (field, host, stand-in, value). The value
    # is memory only: a grant restored after a restart has "" until
    # `EgressDesk.refill` reads it again (`held_value`).
    held: tuple = field(default=(), repr=False)
    # The Claude account its ticket named (0: none), so a held token can be
    # read again after a restart.
    account: int = 0
    # The run's forge token (forgetokens.py): its name and value, memory
    # only; when a mint last failed, and whether the run said it ended.
    forge_name: str = ""
    forge_token: str = field(default="", repr=False)
    forge_minting: _Mint | None = field(default=None, repr=False)
    forge_ended: bool = False
    # Where the repository lived when the grant was made: "github" or "forge". And a moved one's read token there, as the
    # push token above.
    home: str = "github"
    home_name: str = ""
    home_token: str = field(default="", repr=False)
    home_minting: _Mint | None = field(default=None, repr=False)
    # May this run read the open web? What it sent out there is counted for the
    # run, whichever of its grants asks (`EgressGrants.take_web`).
    web: bool = False
    # One of READS, or "": its own repository alone.
    reads: str = ""
    # The scheduled job that has this web by its name (runchain.py WEB_JOBS), for the proxy's log; "" for a writer's run.
    web_job: str = ""
    # The mint of `token` under way, so that resolves at once share one.
    minting: object = field(default=None, repr=False)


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

    def has_web(self, business: str, run_id: str, now: float) -> bool:
        """Has the run, in any attempt, a live grant with the open web?"""
        with self._lock:
            return any(g.web and (g.business, g.run_id) == (business, run_id) and g.expires_at > now for g in self._grants.values())

    def of_run(self, business: str, run_id: str, run_attempt: str) -> list:
        with self._lock:
            return [g for g in self._grants.values() if (g.business, g.run_id, g.run_attempt) == (business, run_id, run_attempt)]

    def snapshot(self, now: float) -> dict:
        """Each live grant's hash, what it is bound to and its expiry; never a
        grant, and never the repository token minted for it (state.py: it
        is minted again after a restart)."""
        with self._lock:
            return {key: {"business": g.business, "run_id": g.run_id, "run_attempt": g.run_attempt, "purpose": g.purpose, "repository": g.repository,
                          "issue": g.issue, "expires_at": g.expires_at, "account": g.account, "home": g.home,
                          **({"web": True} if g.web else {}), **({"reads": g.reads} if g.reads else {}),
                          **({"web_job": g.web_job} if g.web_job else {}),
                          # Each held credential's field, host and stand-in: never its value.
                          "held": [[name, host, stand_in] for name, host, stand_in, _value in g.held],
                          # Its forge tokens by name, never the value, so that they still end with the run; and that it has ended.
                          "forge_names": [g.forge_name, g.home_name], "forge_ended": g.forge_ended}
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
            account = g.get("account", 0)
            if isinstance(account, bool) or not isinstance(account, int) or not 0 <= account <= 99:
                raise ValueError("not an account")
            home = g.get("home", "github")          # a file from before homes.py says none
            if home not in ("github", "forge", "unknown"):
                raise ValueError("not a home")
            names, ended = g.get("forge_names", ["", ""]), g.get("forge_ended", False)
            if not isinstance(names, list) or len(names) != 2 or not all(n == "" or isinstance(n, str) and forgetokens.NAME_RE.fullmatch(n) for n in names) or not isinstance(ended, bool):
                raise ValueError("not a forge token's name")
            job = g.get("web_job", "")
            if job and not (isinstance(job, str) and _JOB_RE.fullmatch(job)):
                raise ValueError("not a job")
            held = []
            for entry in g.get("held") or []:
                # A file from before 2026-12-14 has none: its grants restore with nothing held, as before.
                if (not isinstance(entry, list) or len(entry) != 3 or entry[0] not in HELD_FIELDS
                        or not all(isinstance(part, str) and 0 < len(part) <= TOKEN_MAX for part in entry[1:])
                        or not _HELD_HOST_RE.fullmatch(entry[1])):
                    raise ValueError("not a held credential")
                held.append((entry[0], entry[1], entry[2], ""))
            grants[key] = EgressGrant(g["business"], g["run_id"], g["run_attempt"], g["purpose"], g["repository"], g["issue"], float(g["expires_at"]),
                                      held=tuple(held), account=account, home=home, forge_name=names[0], home_name=names[1], forge_ended=ended,
                                      web=g.get("web") is True, reads=g.get("reads") if g.get("reads") in READS else "", web_job=job)
        with self._lock:
            self._grants.update(grants)
        return len(grants)


class WebCount:
    """What each run was handed of its cap on the open web (lab-infra
    docs/open-web.md), for the whole run: whichever of its grants asked, after
    they ended, and over a restart (a store of its own in state.py). `ends`
    (WebEnds) is where a run's cap was lowered to, a store beside it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._runs: dict = {}        # "<business>/<run>" -> [bytes, requests, kept until]
        self.ends = WebEnds()
        # "<business>/<run>" -> until when a proxy may use what it holds, on `monotonic`; memory only. What a broker
        # before this one said in its last seconds is not known: `_before` counts for every run.
        self.monotonic = time.monotonic
        self._good: dict = {}
        self._before = self.monotonic() + WEB_SLICE_SECONDS

    def held_for(self, business: str, run_id: str) -> float:
        """For how many seconds more a proxy may still send out something of
        this run; inf when one holds a slice it was given without an end."""
        with self._lock:
            return max(0.0, max(self._before, self._good.get(f"{business}/{run_id}", 0.0)) - self.monotonic())

    def lower(self, business: str, run_id: str, left: tuple, why: str, now: float) -> bool:
        """What the run may still be handed is at most `left` (bytes,
        requests) from here on; never more than it was. Did it change?"""
        run = f"{business}/{run_id}"
        with self._lock:
            row = self._runs.get(run)
            spent = row[:2] if row is not None and row[2] > now else [0, 0]
            return self.ends.lower(run, (spent[0] + left[0], spent[1] + left[1]), why, now)

    def take(self, grant: EgressGrant, need: int, cap: tuple, now: float, timed: bool = False) -> tuple:
        """(bytes, requests, is there more): at most `need` bytes and
        WEB_SLICE_REQUESTS requests (WEB_SMALL_SLICE_REQUESTS once the cap
        was lowered), taken off for good. `timed`: the proxy uses what it
        holds of the run for WEB_SLICE_SECONDS from before it asked, and may
        ask for 0 bytes to go on."""
        run = f"{grant.business}/{grant.run_id}"
        with self._lock:
            if self.ends.closed(run, now):
                return 0, 0, False
            end = self.ends.of(run, now)
            cap = (min(cap[0], end[0]), min(cap[1], end[1])) if end else cap
            self._runs = {run: row for run, row in self._runs.items() if row[2] > now}
            row = self._runs.setdefault(run, [0, 0, 0])
            # Noted in the same step, so whoever closes the web after this knows of it.
            at = self.monotonic()
            self._good = {name: until for name, until in self._good.items() if until > at and name in self._runs}
            self._good[run] = max(self._good.get(run, 0.0), at + WEB_SLICE_SECONDS if timed else math.inf)
            row[2] = int(now) + WEB_KEPT_SECONDS
            left = [max(0, cap[0] - row[0]), max(0, cap[1] - row[1])]
            got = (min(need, left[0]), min(WEB_SMALL_SLICE_REQUESTS if end else WEB_SLICE_REQUESTS, left[1])) if need and all(left) else (0, 0)
            row[0] += got[0]
            row[1] += got[1]
            return got[0], got[1], left[0] > got[0] and left[1] > got[1]

    def spent(self, grant: EgressGrant) -> tuple:
        with self._lock:
            return tuple(self._runs.get(f"{grant.business}/{grant.run_id}", (0, 0)))[:2]

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {run: list(row) for run, row in self._runs.items() if row[2] > now}

    def restore(self, data: dict, now: float) -> int:
        runs = {}
        for run, row in data.items():
            if not isinstance(row, list) or len(row) != 3 or any(type(n) is not int or n < 0 for n in row) or len(run) > 200:
                raise ValueError("not a count")
            if row[2] > now:
                runs[run] = row
        with self._lock:
            self._runs.update(runs)
            self._before = self.monotonic() + WEB_SLICE_SECONDS
        return len(runs)


class WebEnds:
    """Where a run's cap was lowered to: "<business>/<run>" -> [all it may
    ever be handed: bytes, requests; kept until; why]. The lowest wins, so
    lowering twice lowers once. One lowered for "lab" is closed, whatever its
    numbers and the count say. A store of its own: a broker from before it
    still reads the counts."""

    LOST = "*"      # no run's name: since when the lowered caps of the runs before are not known

    def __init__(self):
        self._lock = threading.Lock()
        self._runs: dict = {}

    def lower(self, run: str, end: tuple, why: str, now: float) -> bool:
        if why not in WEB_WHY:
            raise ValueError(f"why a run's cap is lowered: one of {WEB_WHY}")
        with self._lock:
            self._runs = {name: row for name, row in self._runs.items() if row[2] > now}
            old = self._runs.get(run)
            new = [min(old[0], end[0]), min(old[1], end[1])] if old else list(end)
            changed = old is None or new != old[:2]
            # It outlives the count, which every slice keeps for longer.
            self._runs[run] = [*new, int(now) + 2 * WEB_KEPT_SECONDS, max(why, old[3], key=_gravity) if old else why]
            return changed

    def closed(self, run: str, now: float) -> bool:
        return self.of(run, now)[2:] == ("lab",)

    def lost(self, now: float) -> None:
        """What was lowered could not be read back, and the runs' grants may
        have been: every grant made before this gets nothing more."""
        with self._lock:
            self._runs[self.LOST] = [0, 0, int(now) + 2 * WEB_KEPT_SECONDS, "lost"]

    def forgotten(self, expires_at: float, grant_seconds: float) -> bool:
        """Is this a grant from before the lowered caps were lost?"""
        with self._lock:
            row = self._runs.get(self.LOST)
            return row is not None and expires_at - grant_seconds <= row[2] - 2 * WEB_KEPT_SECONDS + 1

    def why(self, runs: list, now: float) -> str:
        """The gravest reason one of these runs was lowered for, also where
        that took nothing off its cap; "" when none was."""
        with self._lock:
            rows = [self._runs.get(run) for run in runs]
        return max((row[3] for row in rows if row is not None and row[2] > now), key=_gravity, default="")

    def of(self, run: str, now: float) -> tuple:
        """(bytes, requests, why), or () for a run whose cap is whole."""
        with self._lock:
            row = self._runs.get(run)
            return (row[0], row[1], row[3]) if row is not None and row[2] > now and row[0] < WEB_WHOLE else ()

    def told(self, business: str, now: float) -> dict:
        """The company's runs that were given what a public page must never
        hold, whatever became of their web: {"company": [run ids], "lab": [run
        ids]}, and `lost_at` when those from before it are not known. For the
        tick (scripts/agentlib/planner.py `private_reading`). One that only
        goes on from an earlier run isn't named: nobody knows of a word."""
        since, out = now + 2 * WEB_KEPT_SECONDS - TOLD_SECONDS, {why: [] for why in WEB_WHY if why != "after"}
        with self._lock:
            for run, row in self._runs.items():
                if row[2] < since:
                    continue
                if run == self.LOST:
                    out["lost_at"] = row[2] - 2 * WEB_KEPT_SECONDS
                elif run.startswith(f"{business}/") and row[3] in out:
                    out[row[3]].append(run[len(business) + 1:])
        return out

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {run: list(row) for run, row in self._runs.items() if row[2] > now}

    def restore(self, data: dict, now: float) -> int:
        runs = {}
        for run, row in data.items():
            if not isinstance(row, list) or len(row) != 4 or any(type(n) is not int or n < 0 for n in row[:3]) or not isinstance(row[3], str) or not re.fullmatch("[a-z]{3,20}", row[3]) or len(run) > 200:
                raise ValueError("not a lowered cap")
            if row[2] > now:
                runs[run] = row
        with self._lock:
            self._runs.update(runs)
        return len(runs)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class MintError(Exception):
    """Why a token could not be had. `reason` is the word callers and the
    answer carry (`github_answer` for any reply of GitHub's that a check
    refused); `check` names the one check, and `facts` are safe facts about
    what failed it (never a token): `detail()` is both, for the log line."""

    def __init__(self, reason: str, check: str = "", **facts):
        super().__init__(reason)
        self.reason = reason
        self.check = check
        self.facts = facts

    def detail(self) -> dict:
        return {"check": self.check, **self.facts} if self.check else {}


def _char_class(ch: str) -> str:
    if ord(ch) > 127:
        return "non_ascii"
    if ch.isspace():
        return "space"
    if not ch.isprintable():
        return "control"
    return {"/": "slash", "+": "plus", "=": "equals", ":": "colon", "%": "percent"}.get(ch, "other_punctuation")


def token_shape(token: str) -> dict:
    """Safe facts about a token that failed _TOKEN_RE: its length, its
    prefix up to and including the first `_` (only when that is within the
    first 8 characters, as in `ghs_`), and the classes of the characters
    outside the allowed set. Never a character's position or the token."""
    cut = token.find("_")
    return {"token_length": len(token), "token_prefix": token[:cut + 1] if 0 <= cut < 8 and token[:cut].isalnum() and token[:cut].isascii() else "",
            "token_outside": sorted({_char_class(ch) for ch in token if not re.fullmatch(r"[A-Za-z0-9_.-]", ch)})}


def expires_shape(value: str) -> str:
    """A timestamp's shape: digits as 9, ASCII letters and punctuation kept,
    anything else as `?`, at most 40 characters."""
    return "".join("9" if ch.isdigit() and ch.isascii() else ch if ch.isascii() and ch.isprintable() else "?" for ch in value[:40])


def read_token_answer(raw) -> tuple:
    """GitHub's 201 answer to an installation-token mint: (answer, token,
    expires at as epoch seconds). Any check that fails raises
    MintError("github_answer", check) with the check's own name:
    github_answer_json (not a JSON object), github_answer_fields (`token`
    or `expires_at` missing or not a string), github_answer_token_shape,
    github_answer_expires (not GitHub's `YYYY-MM-DDTHH:MM:SSZ`)."""
    try:
        answer = json.loads(raw)
    except ValueError:
        raise MintError("github_answer", "github_answer_json") from None
    if not isinstance(answer, dict):
        raise MintError("github_answer", "github_answer_json", answer_type=type(answer).__name__)
    token, expires = answer.get("token"), answer.get("expires_at")
    if not isinstance(token, str) or not isinstance(expires, str):
        raise MintError("github_answer", "github_answer_fields",
                        fields={name: "missing" if name not in answer else type(answer[name]).__name__ for name in ("token", "expires_at")})
    if not _TOKEN_RE.fullmatch(token):
        raise MintError("github_answer", "github_answer_token_shape", **token_shape(token))
    try:
        until = calendar.timegm(time.strptime(expires, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        raise MintError("github_answer", "github_answer_expires", expires_shape=expires_shape(expires)) from None
    return answer, token, until


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def read_whole(response, limit: int) -> bytes:
    """All of an answer, at most `limit` bytes. One byte more says the
    answer was longer: MintError("github_answer", "github_answer_truncated")
    rather than a cut answer that fails to parse as a bare github_answer."""
    raw = response.read(limit + 1)
    if len(raw) > limit:
        raise MintError("github_answer", "github_answer_truncated", answer_limit=limit)
    return raw


def limited_for(status: int, headers, now: float) -> int:
    """How many seconds GitHub's rate limit asks to wait, or 0 when this
    answer is not one. A 429 always is; a 403 is when its headers say so
    (`retry-after`, or none of the hour's requests left). Without either it
    is GitHub's refusal."""
    def number(name: str) -> int | None:
        value = str(headers.get(name) or "").strip()
        return int(value) if re.fullmatch(r"[0-9]{1,12}", value) else None
    said, left, reset = headers.get("retry-after"), number("x-ratelimit-remaining"), number("x-ratelimit-reset")
    if status != 429 and not (status == 403 and (said or left == 0)):
        return 0
    wait = number("retry-after")
    if wait is None and said:
        try:                    # HTTP allows a date too
            wait = math.ceil(parsedate_to_datetime(said).timestamp() - now)
        except (TypeError, ValueError, OverflowError):
            pass
    if wait is None:
        wait = math.ceil(reset - now) if left == 0 and reset is not None else GITHUB_LIMIT_SECONDS
    return max(GITHUB_RETRY_SECONDS, min(wait, GITHUB_LIMIT_MAX))


def _github_send(method: str, url: str, headers: dict, body: bytes | None, timeout: float, limit: int = ANSWER_MAX) -> tuple:
    """(status, the answer's bytes). `limit`: ANSWER_MAX for one object,
    LIST_ANSWER_MAX for a page of a list. An error's body is not read: its
    status says it, nobody uses the text, and waiting for one that stalls
    would keep a refusal from the caller. A rate limit is no answer to what
    was asked: MintError("github_limited"), with how long to `wait`."""
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, read_whole(response, limit)
    except urllib.error.HTTPError as error:
        error.close()
        wait = limited_for(error.code, error.headers, time.time())
        if wait:
            raise MintError("github_limited", "github_limited", status=error.code, wait=wait) from error
        return error.code, b""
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


_MINTS_LOCK = threading.Lock()     # a grant's GitHub token, and which mint of it is under way
_MINTS = threading.BoundedSemaphore(MAX_MINTS)
_FORGE_MINTS = threading.BoundedSemaphore(MAX_MINTS)   # its own: a GitHub that hangs keeps no run from the forge


def _away(why: str) -> bool:
    """GitHub could not be asked, or failed: not its word on the App."""
    return why in ("github_slow", "github_unreachable", "github_error", "github_busy", "github_limited", "github_429") or re.fullmatch(r"github_5[0-9]{2}", why) is not None


@dataclass
class EgressDesk:
    """The broker's egress side: the configuration, the live grants, and how
    a run's GitHub token is minted. No configuration: no grant, and the
    egress port refuses everything."""
    config: EgressConfig | None = None
    token_dir: str = ""
    app_dir: str = ""
    grants: EgressGrants = field(default_factory=EgressGrants)
    web_count: WebCount = field(default_factory=WebCount)
    send: object = _github_send
    clock: object = time.time
    # (business, "org/name") -> True for a repository no shell's token may
    # name: the company's control repository when its project list doesn't
    # include it as a work repository (the broker sets it from the status
    # feed). None: nothing is held back.
    held_back: object = None
    # forgetokens.ForgeTokens of the businesses whose forge takes their
    # ghosts' work (relay.py `forge_work`); None: no run is told of a forge.
    forge: object = None
    # (business, account, purpose, field) -> the held credential's value, read
    # again where the redeem read it (broker.py `held_credential`), or None.
    # For a grant restored after a restart; None: nothing is read again.
    held_value: object = None
    # () -> is the state of this moment on disk (state.py `save`)? None:
    # this broker keeps no state, and hands out nothing of the open web.
    save: object = None
    sleep: object = time.sleep
    # Called with the grant before its run clones another private repository: it closes the run's words
    # for other runs (broker.py `SessionDesk.read_elsewhere`). None: nobody listens.
    on_read: object = None
    # business -> until when GitHub's rate limit asks its App to wait.
    limited: dict = field(default_factory=dict)
    # homes.Homes: where each repository lives, as the tick last said it. None: everything is on GitHub.
    homes: object = None
    # business -> the last times a run was given neither place, [(at, why, run, repository)], for /v1/observe.
    homeless: dict = field(default_factory=dict)

    def lower_web(self, business: str, run_id: str, left: tuple, why: str, now: float) -> bool:
        """From here on the run may be handed at most `left` (bytes, requests)
        more of the open web, whichever grant asks: (0, 0) closes it. Is that
        on disk? Whoever is about to give the run something asks first, and
        gives nothing on False. A slice a proxy already holds isn't called
        back: at most 4 KB for each of its copies (`close_web` waits for it)."""
        if self.save is None or not _WEB_SAVES.acquire(timeout=2.0):
            return False
        try:
            self.web_count.lower(business, run_id, left, why, now)
            return bool(self.save())
        except OSError:
            return False
        finally:
            _WEB_SAVES.release()

    def company_words(self, business: str, run_id: str) -> bool:
        """The run is about to get private words of its company from outside
        its repository: its web falls to the small cap first. False: that
        isn't on disk, and it gets nothing. A lab with no small cap lowers
        nothing, and only remembers the run (`WebEnds.told`)."""
        small = self.config.web_small.get(business) if self.config is not None else None
        if small is None:
            self.web_count.lower(business, run_id, (WEB_WHOLE, WEB_WHOLE), "company", self.clock())
            return True
        return self.lower_web(business, run_id, small, "company", self.clock())

    def may_have_words(self, business: str, run_id: str) -> bool:
        """`company_words` for what the broker itself reads for a run: a disk
        that fails stops only a run that has the open web now. For any other
        (VECTOR's desk in a call, a run without the switch) nothing goes out."""
        return self.company_words(business, run_id) or not self.grants.has_web(business, run_id, self.clock())

    def goes_on(self, business: str, run_id: str, after: tuple | None) -> bool:
        """This run goes on from earlier ones (`after`, their ids; None: from
        some, and nobody can say which), so it can hold what they read: the
        conversation, the commits, a note. The caps are counted for each run,
        and a new run would have a whole one. It gets the small cap from its
        start; none when the web of one of them was closed. False: that isn't
        on disk, and it gets no open web."""
        if self.config is None or business not in self.config.web:
            return True                 # there is none to lower
        now = self.clock()
        why = self.web_count.ends.why([f"{business}/{run}" for run in after or ()], now) or "after"
        small = self.config.web_small.get(business)
        if small is None and why != "lab":
            self.web_count.lower(business, run_id, (WEB_WHOLE, WEB_WHOLE), why, now)
            return True
        return self.lower_web(business, run_id, (0, 0) if why == "lab" else small, why, now)

    def close_web(self, business: str, run_id: str) -> str:
        """The open web is closed for the rest of this run, on disk, and no
        proxy sends out anything of it any more: "". Otherwise why not, and
        the run gets nothing it could carry out (labreads.py). Waits until
        what the proxies hold has run out: WEB_SLICE_SECONDS at most."""
        if not self.lower_web(business, run_id, (0, 0), "lab", self.clock()):
            return "web_not_closed"
        left = self.web_count.held_for(business, run_id)
        if left == math.inf:
            return "web_held"           # by a proxy from before slices had an end
        while left > 0:
            self.sleep(left)
            left = self.web_count.held_for(business, run_id)
        return ""

    def purposes(self, business: str) -> tuple:
        if self.config is None:
            return ()
        return self.config.businesses.get(business, ())

    def grant_for(self, ticket, now: float, answer: dict | None = None) -> dict | None:
        """A grant for this ticket's run, when its purpose has one. With the
        business's `held` hosts, each credential of `answer` they name is
        swapped for a stand-in here, and the grant keeps the real value for
        the proxy: the job, and so the shell, never holds it. A purpose with
        no grant leaves `answer` as it is; a grant the store cannot take
        leaves out the credentials that would have been held."""
        # A scheduled job that reads the web by its name has one too (runchain.py WEB_JOBS), and no other scheduled job.
        job = getattr(ticket, "web_job", "") if self.config is not None and ticket.business in self.config.web else ""
        if ticket.purpose not in self.purposes(ticket.business) and not job:
            return None
        expires_at = now + self.config.grant_seconds
        grant = EgressGrant(ticket.business, ticket.run_id, ticket.run_attempt, ticket.purpose,
                            getattr(ticket, "repository", ""), getattr(ticket, "issue", 0), expires_at,
                            account=int(getattr(ticket, "account", 0) or 0), home=self.home_of(ticket.business, getattr(ticket, "repository", ""), now) or "unknown",
                            web=getattr(ticket, "web", False) is True and ticket.business in self.config.web,
                            reads=getattr(ticket, "reads", "") if getattr(ticket, "repository", "") else "", web_job=job)
        hosts = self.config.held.get(ticket.business, {})
        held = []
        if answer is not None:
            for name in HELD_FIELDS:
                real = answer.get(name)
                if name in hosts and isinstance(real, str) and real:
                    held.append((name, hosts[name], stand_in_for(real), real))
        grant.held = tuple(held)
        value = self.grants.issue(grant, now)
        if value is None:
            # No grant, so no proxy that could add them: the held credentials
            # are not handed out either (the run fails for want of its token).
            for name, *_ in held:
                answer.pop(name, None)
            return None
        for name, _host, stand_in, _real in held:
            answer[name] = stand_in
        out = {"grant": value, "proxy": self.config.proxy_url, "expires_at": int(expires_at)}
        if held:
            out["held"] = [name for name, *_ in held]
        if grant.home == "forge":
            out["home"] = "forge"           # its read token there ends with the run too (forgework.py `to_end`)
        if grant.web:
            out["web"] = True
        user = forgetokens.user_for(grant.purpose)
        work = forgetokens.work_repository(grant.repository)
        if self.forge is not None and self.forge.works(grant.business, grant.repository) and user and work and grant.issue:
            wip, handoff = forgetokens.branches(grant.issue, grant.run_id, grant.run_attempt)
            out["forge"] = {"remote": f"{self.forge.urls[grant.business]}/{work}.git", "user": user, "wip": wip, "handoff": handoff}
        return out

    def home_of(self, business: str, repository: str, now: float) -> str | None:
        """Where a run's repository lives: "github", "forge", or None for not
        known. A business whose tick never said it has moved nothing. While
        none of a business's has moved, not known is GitHub, as before
        homes.py: a tick that is late must not stop its work."""
        if not repository or self.homes is None or not self.homes.told(business):
            return "github"
        home = self.homes.home_of(business, repository, now)
        return home if home is not None or self.homes.said(business, now)["moved"] else "github"

    def no_place(self, business: str, repository: str, now: float, made: str | None = None) -> str:
        """Why a run of this repository can be opened neither place now, or
        "". `made`: where it lived when the run's grant was made."""
        home = self.home_of(business, repository, now)
        if home is None:
            return "home_not_known"
        if made is not None and home != made:
            return "home_changed"
        return "home_without_forge" if home == "forge" and (self.forge is None or not self.forge.works(business)) else ""

    def tell_homeless(self, business: str, why: str, run: str, repository: str, now: float) -> None:
        """Kept for /v1/observe: a switch done by halves is seen in minutes."""
        with _MINTS_LOCK:
            kept = [entry for entry in self.homeless.get(business, []) if entry[0] > now - HOMELESS_SECONDS and entry[1:] != (why, run, repository)]
            self.homeless[business] = [*kept, (now, why, run, repository)][-MAX_HOMELESS:]

    def observed_homes(self, business: str, now: float) -> dict:
        """For /v1/observe: what the tick last said, and the runs of the last day given neither place."""
        with _MINTS_LOCK:
            lost = [entry for entry in self.homeless.get(business, []) if entry[0] > now - HOMELESS_SECONDS]
        said = self.homes.said(business, now) if self.homes is not None else {"told": False}
        return {"schema": 1, **said, "homeless": [{"at": int(at), "why": why, "run": run, "repository": repository} for at, why, run, repository in lost]}

    def refill(self, grant: EgressGrant) -> tuple:
        """(the held credentials read again, those that could not be): for a
        grant restored after a restart, whose values are "" (the state file
        never has one). Each is read where the redeem read it (`held_value`)
        and kept with the grant, so it is read once. One that cannot be read
        (its file gone, no reader) stays out of the answer: the proxy then
        adds nothing, as before this was kept."""
        missing = [entry for entry in grant.held if not entry[3]]
        if not missing:
            return (), ()
        filled, lost, held = [], [], []
        for name, host, stand_in, value in grant.held:
            if not value:
                try:
                    value = self.held_value(grant.business, grant.account, grant.purpose, name) if self.held_value is not None else None
                except (OSError, ValueError):
                    value = None
                value = value if isinstance(value, str) and value else ""
                (filled if value else lost).append(name)
            held.append((name, host, stand_in, value))
        grant.held = tuple(held)
        return tuple(filled), tuple(lost)

    def start_forge(self, grant: EgressGrant, now: float) -> _Mint | None:
        """The forge asked for the run's own token in the background, or None
        when there is nothing to ask: no forge for this run, its token is
        there, or the run has ended. One mint at a time per grant; one that
        failed is tried again FORGE_RETRY_SECONDS later at the soonest, or
        GITHUB_RETRY_SECONDS when the forge was only away."""
        user = forgetokens.user_for(grant.purpose)
        if not self._forge_work(grant):
            return None
        with _MINTS_LOCK:
            if grant.forge_token or grant.forge_ended:
                return None
            mint = grant.forge_minting
            if mint is not None and (mint.under_way() or mint.done.is_set()
                                     and now - mint.ended_at < (GITHUB_RETRY_SECONDS if _forge_away(mint.answer[2]) else FORGE_RETRY_SECONDS)):
                return mint
            mint = grant.forge_minting = _Mint(now)
            mint.answer = ("", "", "error")

        only = {"only": forgetokens.work_repository(grant.repository)} if grant.home == "forge" or grant.business in self.forge.repos else {}

        def ask():
            token, name, why = mint.answer = self.forge.mint(grant.business, user, grant.expires_at, f"{grant.run_id}.{grant.run_attempt}", **only)
            mint.ended_at = self.clock()
            with _MINTS_LOCK:
                kept = bool(token) and mint is grant.forge_minting and not grant.forge_ended and grant.expires_at > mint.ended_at
                last = grant.forge_name if kept else ""
                if kept:
                    grant.forge_token, grant.forge_name = token, name
            mint.done.set()                         # nobody waits for the tidying
            if token and not kept:
                # The run or its grant ended while the forge made it, or a newer one is there: this one is nobody's.
                self.forge.revoke(grant.business, user, name)
            if last:
                self.forge.revoke(grant.business, user, last)       # the one from before a restart
            self.forge.reap(grant.business, user)

        return mint.start(_FORGE_MINTS, ask, ("", "", "busy"))

    def start_home(self, grant: EgressGrant, now: float) -> _Mint | None:
        """The forge asked, in the background, for the run's read token of
        its moved repository; None when there is nothing to ask. As
        `start_forge`, which tidies."""
        if grant.home != "forge" or self._no_token(grant):
            return None
        user = forgetokens.reader_for(grant.purpose)
        with _MINTS_LOCK:
            if grant.home_token or grant.forge_ended:
                return None
            mint = grant.home_minting
            if mint is not None and (mint.under_way() or mint.done.is_set()
                                     and now - mint.ended_at < (GITHUB_RETRY_SECONDS if _forge_away(mint.answer[2]) else FORGE_RETRY_SECONDS)):
                return mint
            mint = grant.home_minting = _Mint(now)
            mint.answer = ("", "", "error")

        def ask():
            token, name, _why = mint.answer = self.forge.mint(grant.business, user, grant.expires_at, f"{grant.run_id}.{grant.run_attempt}",
                                                              only=grant.repository, scopes=forgetokens.READ_SCOPES)
            mint.ended_at = self.clock()
            with _MINTS_LOCK:
                kept = bool(token) and mint is grant.home_minting and not grant.forge_ended and grant.expires_at > mint.ended_at
                last = grant.home_name if kept else ""
                if kept:
                    grant.home_token, grant.home_name = token, name
            mint.done.set()
            if token and not kept:
                self.forge.revoke(grant.business, user, name)
            if last:
                self.forge.revoke(grant.business, user, last)
            if not self._forge_work(grant):
                self.forge.reap(grant.business, user)

        return mint.start(_FORGE_MINTS, ask, ("", "", "busy"))

    def wait_home(self, grant: EgressGrant, mint: _Mint | None) -> tuple:
        """(the resolve answer's `forge_home` or None, why), waiting for `mint` as `wait_token` does."""
        why = self._no_token(grant)
        if why:
            return None, why
        done = mint is None or mint.wait()
        with _MINTS_LOCK:
            token, ended = grant.home_token, grant.forge_ended
        if ended:
            return None, "ended"
        if not token:
            return None, "slow" if not done else mint.answer[2] if mint is not None else "waiting"
        return {"host": forgetokens.host_of(self.forge.urls[grant.business]), "user": forgetokens.reader_for(grant.purpose), "token": token,
                "repository": grant.repository}, "minted"

    def _forge_work(self, grant: EgressGrant) -> str:
        """The working copy the run pushes to, or "" for no forge."""
        work = forgetokens.work_repository(grant.repository)
        return work if self.forge is not None and self.forge.works(grant.business, grant.repository) and forgetokens.user_for(grant.purpose) and grant.issue else ""

    def wait_forge(self, grant: EgressGrant, mint: _Mint | None) -> tuple:
        """(the resolve answer's `forge` or None, why), waiting for `mint` as
        `wait_token` does. Resolves at once share it, and each gets the token
        (brodec#997, run 49788578024: one that was told `waiting` instead
        had its pushes refused for a minute, and its work went to GitHub)."""
        work = self._forge_work(grant)
        if not work:
            return None, "off"
        done = mint is None or mint.wait()
        with _MINTS_LOCK:
            token, ended = grant.forge_token, grant.forge_ended
        if ended:
            return None, "ended"
        if not token:
            return None, "slow" if not done else mint.answer[2] if mint is not None else "waiting"
        return {"host": forgetokens.host_of(self.forge.urls[grant.business]), "user": forgetokens.user_for(grant.purpose), "token": token, "repository": work,
                "branches": list(forgetokens.branches(grant.issue, grant.run_id, grant.run_attempt))}, "minted"

    def end_forge(self, business: str, run_id: str, run_attempt: str) -> str:
        """The run ended (its last step said so, through the media port):
        its forge tokens are revoked and none is minted for it again."""
        if self.forge is None or not self.forge.works(business):
            return "off"
        said = []
        for grant in self.grants.of_run(business, run_id, run_attempt):
            with _MINTS_LOCK:
                # One still being made is revoked as it comes (`start_forge`).
                # By name: a token from before a restart has nothing else here.
                grant.forge_ended, grant.forge_token, grant.home_token = True, "", ""
                push, read = grant.forge_name, grant.home_name
            if read:
                said.append(self.forge.revoke(business, forgetokens.reader_for(grant.purpose), read))
                if said[-1] in ("revoked", "gone"):
                    grant.home_name = ""
            if push:
                said.append(self.forge.revoke(business, forgetokens.user_for(grant.purpose), push))
                if said[-1] in ("revoked", "gone"):
                    grant.forge_name = ""
        # One that could not be revoked is the word, whatever the others said.
        return next((why for why in said if why not in ("revoked", "gone")), said[-1] if said else "no_token")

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

    def token_for(self, grant: EgressGrant, now: float, detail: dict | None = None) -> tuple:
        """(the grant's GitHub token or "", why there is none). Minted for
        the grant's one repository; kept with the grant until near its end.
        `detail`, when given, gets which check refused GitHub's answer and
        its safe facts (MintError.detail), for the caller's log line."""
        why = self._no_token(grant)
        if why:
            return "", why
        if grant.token and grant.token_expires_at - now > TOKEN_MARGIN:
            return grant.token, "cached"
        token, until, why = self._mint_token(grant, now, detail)
        if token:
            grant.token, grant.token_expires_at = token, until
        return token, why

    def _ask(self, business: str, *request, **more) -> tuple:
        """`send` as the business's App. GitHub's rate limit is the App's, so
        one call that meets it pauses them all, for as long as GitHub said:
        until then nothing is sent."""
        left = self.limited.get(business, 0.0) - self.clock()
        if left > 0:
            raise MintError("github_limited", "github_limited", wait=math.ceil(left))
        try:
            return self.send(*request, **more)
        except MintError as error:
            if error.reason == "github_limited":
                with _MINTS_LOCK:           # of two at once, the longer
                    self.limited[business] = max(self.limited.get(business, 0.0), self.clock() + error.facts["wait"])
            raise

    def _no_token(self, grant: EgressGrant) -> str:
        """Why this grant may have no GitHub token at all now, or ""."""
        return self.held(grant.business, grant.repository) if grant.repository else "no_repository"

    def held(self, business: str, repository: str) -> str:
        """Why nobody's token may name this repository, wherever it lives, or ""."""
        return "control_repository" if self.held_back is not None and self.held_back(business, repository) else ""

    def _mint_token(self, grant: EgressGrant, now: float, detail: dict | None) -> tuple:
        """(a new token or "", when it ends, why). The grant is not changed."""
        files = [self._read(self.app_dir, grant.business, name) for name in APP_FILES]
        if None in files:
            return "", 0.0, "no_app"
        app_id, installation, key = files
        if not re.fullmatch(rb"[0-9]{1,12}", app_id) or not re.fullmatch(rb"[0-9]{1,15}", installation):
            return "", 0.0, "app_files"
        try:
            jwt = app_jwt(app_id.decode(), key, now)
        except MintError as error:
            return "", 0.0, error.reason
        except (ValueError, TypeError):
            return "", 0.0, "app_key"
        owner, name = grant.repository.split("/", 1)
        body = json.dumps({"repositories": [name], "permissions": self.config.permissions}, separators=(",", ":")).encode()
        headers = {"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "Content-Type": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self._ask(grant.business, "POST", f"{GITHUB_API}/app/installations/{installation.decode()}/access_tokens", headers, body, MINT_SECONDS)
        except MintError as error:
            if detail is not None:
                detail.update(error.detail())
            return "", 0.0, error.reason
        if status != 201:
            return "", 0.0, f"github_{status}"
        try:
            answer, token, until = read_token_answer(raw)
            account = (answer.get("account") or {}).get("login", "")
            if not isinstance(account, str):
                raise TypeError
        except MintError as error:
            if detail is not None:
                detail.update(error.detail())
            return "", 0.0, error.reason
        except (TypeError, AttributeError):
            if detail is not None:
                detail.update(check="github_answer_fields", fields={"account": "not_an_object"})
            return "", 0.0, "github_answer"
        # The installation must be the repository's owner: a token for a
        # repository of another account is never asked for, but a misfiled
        # App would be caught here too.
        if account and account.lower() != owner.lower():
            return "", 0.0, "other_account"
        return token, until, "minted"

    def start_token(self, grant: EgressGrant, now: float) -> _Mint | None:
        """GitHub asked for the grant's token in a thread of its own, or None
        when there is nothing to ask. The mint already under way for this
        grant when there is one, and one GitHub failed a moment ago."""
        if self._no_token(grant):
            return None
        with _MINTS_LOCK:
            if grant.token and grant.token_expires_at - now > TOKEN_MARGIN:
                return None
            mint = grant.minting
            if mint is not None:
                if mint.under_way():
                    return mint
                if mint.done.is_set() and not mint.answer[0] and mint.answer[2].startswith("github_") and mint.answer[2] != "github_limited" and now - mint.ended_at < GITHUB_RETRY_SECONDS:
                    return mint
            mint = grant.minting = _Mint(now)

        def ask():
            token, until, why = mint.answer = self._mint_token(grant, now, mint.detail)
            mint.ended_at = self.clock()
            with _MINTS_LOCK:
                if token and mint is grant.minting:         # never one that a newer mint replaced
                    grant.token, grant.token_expires_at = token, until
                elif not token and not _away(why):          # a refusal ends what there was, however late it comes
                    grant.token, grant.token_expires_at = "", 0.0

        return mint.start(_MINTS, ask, ("", 0.0, "github_busy"))

    def wait_token(self, grant: EgressGrant, mint: _Mint | None) -> tuple:
        """(the token or "", when it ends, why, its detail), waiting for
        `mint` until GITHUB_WAIT_SECONDS after it started: a resolve that
        finds an old one still under way does not wait again. What the grant
        holds by then is the answer (the mint puts it there): its new token,
        or while GitHub is away the earlier one to its end (`kept`)."""
        done = mint is None or mint.wait()
        why = self._no_token(grant)
        if why:
            return "", 0.0, why, {}
        now = self.clock()
        with _MINTS_LOCK:
            if mint is None:
                new, why, detail = "", "cached", {}
            elif done:
                new, why, detail = mint.answer[0], mint.answer[2], dict(mint.detail)
            else:
                new, why, detail = "", "github_slow", {}
            token, until = grant.token, grant.token_expires_at
        if token and mint is not None and token != new and None in [self._read(self.app_dir, grant.business, name) for name in APP_FILES]:
            return "", 0.0, "no_app", detail        # the App was taken away meanwhile: nothing of it is kept in use
        if token and until - now > TOKEN_LAST_USE:
            return token, until, *((why, detail) if token == new or mint is None else ("kept", {**detail, "github": why}))
        # No token to give after all, though none was refused: its time is up, and the next resolve asks for another.
        return "", 0.0, "github_slow" if why in ("cached", "minted") else why, detail

    def app_reads(self, business: str, now: float, detail: dict | None = None) -> tuple:
        """What the business's egress App can read, from GitHub's own
        answers: ({"repositories": [names], "permissions": {name: level}},
        why, GitHub calls made), or (None, why, calls) without an answer.

        Three kinds of call, with the App's own key: the installation
        (`GET /app/installations/{id}`, its permissions and its account),
        a token minted for this listing alone with `metadata: read` and
        nothing more, and its repositories (`GET /installation/repositories`,
        a page of 100 at a time, at most APP_READS_PAGES pages, each read
        whole up to LIST_ANSWER_MAX). The token is
        used for those pages and dropped: it is never kept, answered or
        logged. Repository names only, never another field of them. `detail`,
        when given, gets which check refused the token's answer (as
        token_for's). For the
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
            status, raw = self._ask(business, "GET", f"{GITHUB_API}/app/installations/{number}", dict(base, Authorization=f"Bearer {jwt}"), None, MINT_SECONDS)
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
            status, raw = self._ask(business, "POST", f"{GITHUB_API}/app/installations/{number}/access_tokens",
                                    dict(base, Authorization=f"Bearer {jwt}", **{"Content-Type": "application/json"}),
                                    json.dumps({"permissions": {"metadata": "read"}}, separators=(",", ":")).encode(), MINT_SECONDS)
            if status != 201:
                return None, f"github_{status}", calls
            _answer, token, _until = read_token_answer(raw)
            names = []
            for page in range(1, APP_READS_PAGES + 1):
                calls += 1
                status, raw = self._ask(business, "GET", f"{GITHUB_API}/installation/repositories?per_page=100&page={page}",
                                        dict(base, Authorization=f"Bearer {token}"), None, MINT_SECONDS, limit=LIST_ANSWER_MAX)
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
            if detail is not None:
                detail.update(error.detail())
            return None, error.reason, calls
        except (ValueError, TypeError, AttributeError):
            return None, "github_answer", calls
        return ({"repositories": sorted(set(names), key=str.lower), "permissions": dict(sorted(permissions.items())), "selection": selection},
                "listed", calls)

    def app_held(self, business: str, org: str, now: float, app_dir: str | None = None, detail: dict | None = None) -> tuple:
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
        is not a secret (GitHub shows it on the App's page). The list of
        installations is read whole up to LIST_ANSWER_MAX. `detail`, when
        given, gets which check refused GitHub's answer (as app_reads').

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
            status, raw = self.send("GET", f"{GITHUB_API}/app/installations?per_page=100", headers, None, MINT_SECONDS, limit=LIST_ANSWER_MAX)
            if status != 200:
                return None, f"github_{status}", calls
            listed = json.loads(raw)
            if not isinstance(listed, list):
                return None, "github_answer", calls
        except MintError as error:
            if detail is not None:
                detail.update(error.detail())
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
    """What the egress listener serves: POST /v1/egress/resolve and
    /v1/egress/web (a slice of a run's cap on the open web), and
    /v1/egress/read (a run is about to clone another of its company's
    repositories), nothing else. 403 with one fixed body for anything about the token or the grant;
    why is in the log only."""
    desk: EgressDesk
    log: object

    def body_limit(self, method: str, target: str) -> int:
        return MAX_EGRESS_BODY

    def _audit(self, now: float, remote: str, decision: str, reason: str, grant: EgressGrant | None = None, **more) -> None:
        """One line per decision: never a grant, a token or a key."""
        line = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "event": "egress", "route": more.pop("route", "resolve"),
                "decision": decision, "reason": reason, "remote": remote, **more}
        if grant is not None:
            line.update(business=grant.business, run_id=grant.run_id, run_attempt=grant.run_attempt, purpose=grant.purpose,
                        repository=grant.repository or None, **({"job": grant.web_job} if grant.web_job else {}))
        self.log(**line)

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        now = self.desk.clock()
        route = {"/v1/egress/resolve": "resolve", "/v1/egress/web": "web", "/v1/egress/read": "read"}.get(target.split("?", 1)[0])
        if route is None:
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
        value = data.get("grant") if isinstance(data, dict) and set(data) - ({"timed"} if route == "web" else set()) == {"grant", *{"web": ("bytes",), "read": ("repository",)}.get(route, ())} else None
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
        if route == "web":
            return self._web(grant, data["bytes"], data.get("timed", False), now, remote)
        if route == "read":
            return self._read(grant, data["repository"], now, remote)
        # GitHub is asked beside the rest, and waited for last: when it doesn't
        # answer, the run still has its repository's name, its model key and
        # its forge, and the answer says what is missing.
        # A moved repository's run asks the forge alone, and one whose
        # repository's place is not known, or changed, asks nobody.
        homeless = self.desk.no_place(grant.business, grant.repository, now, grant.home)
        moved = grant.home == "forge"
        mint = None if homeless or moved else self.desk.start_token(grant, now)
        forge_mint = None if homeless else self.desk.start_forge(grant, now)
        home_mint = None if homeless else self.desk.start_home(grant, now)
        detail, missing = {}, {}
        answer = {"business": grant.business, "run": grant.run_id, "attempt": grant.run_attempt, "purpose": grant.purpose,
                  "repository": grant.repository, "push": False,
                  "branches": [f"agent/issue-{grant.issue}"] if grant.issue else [],
                  "expires_at": int(grant.expires_at), **({"web": True} if grant.web and self.desk.config is not None and grant.business in self.desk.config.web else {}),
                  **({"job": grant.web_job} if grant.web_job else {}),
                  **({"reads": grant.reads} if grant.reads and grant.repository else {}),
                  # Whoever serves the clone asks here first (`_read`).
                  **({"tell_reads": True} if grant.reads == "company" and grant.repository else {})}
        if (grant.reads or grant.web) and self.desk.homes is not None:
            # Which of the company's repositories have moved: a run that reads one at GitHub is told so there.
            places = self.desk.homes.places(grant.business, now)
            if places is not None:
                answer["company_homes"] = places
        refilled, lost = self.desk.refill(grant)
        if refilled:
            detail["refilled"] = list(refilled)
        if lost:
            detail["held_lost"] = list(lost)
        credentials = [{"field": name, "host": host, "stand_in": stand_in, "value": real}
                       for name, host, stand_in, real in grant.held if real]
        if credentials:
            answer["credentials"] = credentials
        # Both first, and only then what the grant holds: what ended meanwhile does not go out.
        for asked in (mint, forge_mint, home_mint):
            if asked is not None:
                asked.wait()
        # Asked again now: the tick may have said otherwise while this waited.
        homeless = homeless or self.desk.no_place(grant.business, grant.repository, self.desk.clock(), grant.home)
        token, until, why, minted = ("", 0.0, homeless or "on_the_forge", {}) if homeless or moved else self.desk.wait_token(grant, mint)
        detail.update(minted)
        if homeless:
            answer["home"], missing["home"] = "unknown", homeless
            self.desk.tell_homeless(grant.business, homeless, f"{grant.run_id}.{grant.run_attempt}", grant.repository, now)
        elif moved:
            answer["home"] = "forge"
            there, home_why = self.desk.wait_home(grant, home_mint)
            if there is not None:
                answer["forge_home"] = there
            else:
                missing["forge_home"] = home_why
            detail["home"] = home_why
        if token:
            answer["github_token"] = token
            answer["token_expires_at"] = int(until)
        elif why.startswith("github_"):
            # GitHub's own failure, which the next resolve may find mended: the
            # proxy asks again soon, and tells the run why its read has no token.
            missing["github_token"] = why
        forge, forge_why = (None, "off") if homeless else self.desk.wait_forge(grant, forge_mint)
        if forge is not None:
            answer["forge"] = forge
        elif _forge_away(forge_why):
            missing["forge"] = forge_why
        if forge_why != "off":
            detail["forge"] = forge_why
        if missing:
            answer["missing"] = missing
        if grant.expires_at <= self.desk.clock():
            # It ended while this waited: nothing of the run goes out any more.
            self._audit(now, remote, "refused", "unknown_grant", business=business)
            return FORBIDDEN
        self._audit(now, remote, "resolved", why, grant, token=bool(token), held=[name for name, *_, real in grant.held if real], **detail)
        return 200, answer

    def _web(self, grant: EgressGrant, need, timed, now: float, remote: str) -> tuple:
        """A slice of what the run may still send out in addresses. It is taken
        off the run's cap and on disk before it is answered, so it is handed
        out once, whichever proxy asks and whoever restarts. A proxy that says
        `timed` is told for how many `seconds` it may use what it holds, from
        before it asked: 0 once the run's web is closed."""
        cap = self.desk.config.web.get(grant.business) if self.desk.config is not None else None
        ends = self.desk.web_count.ends
        if not grant.web or cap is None or type(need) is not int or type(timed) is not bool or not (0 if timed else 1) <= need <= WEB_SLICE_MAX:
            self._audit(now, remote, "refused", "bad_request" if grant.web and cap else "no_open_web", grant, route="web")
            return FORBIDDEN
        if ends.forgotten(grant.expires_at, self.desk.config.grant_seconds):
            self._audit(now, remote, "used_up", "caps_lost", grant, route="web")
            return 200, {"bytes": 0, "requests": 0, "more": False, "why": "lost", **({"seconds": 0} if timed else {})}
        count = self.desk.web_count
        if not _WEB_SAVES.acquire(timeout=2.0):
            self._audit(now, remote, "unavailable", "disk_busy", grant, route="web")
            return 503, {"error": "unavailable"}
        try:
            if self.desk.save is None:
                # This broker keeps no state (none set, or another one holds it): a restart would give the cap back.
                self._audit(now, remote, "unavailable", "no_state", grant, route="web")
                return 503, {"error": "unavailable"}
            got, requests, more = count.take(grant, need, cap, now, timed)
            kept = not got or self.desk.save()
        except OSError:
            kept = False
        finally:
            _WEB_SAVES.release()
        spent = count.spent(grant)
        if not kept:
            self._audit(now, remote, "unavailable", "not_on_disk", grant, route="web", bytes=got, spent=spent[0])
            return 503, {"error": "unavailable"}
        lowered = ends.of(f"{grant.business}/{grant.run_id}", now)
        closed = lowered[2:] == ("lab",)
        if need or closed:              # "still open" every few seconds is no line of the log
            self._audit(now, remote, "taken" if got else "closed" if closed else "used_up", "ok" if got else "lab" if closed else "cap", grant, route="web",
                        bytes=got, requests=requests, spent=spent[0], spent_requests=spent[1])
        return 200, {"bytes": got, "requests": requests, "more": more, **({"why": lowered[2]} if lowered else {}),
                     **({"seconds": 0 if closed else WEB_SLICE_SECONDS} if timed else {})}

    def _read(self, grant: EgressGrant, repository, now: float, remote: str) -> tuple:
        """The run is about to clone this other repository of its company. When
        it is a private one, what the run may still send out on the open web
        falls to the small cap, on disk before the answer. One nobody said is
        public counts as private."""
        if grant.reads != "company" or not isinstance(repository, str) or not _COMPANY_REPOSITORY_RE.fullmatch(repository):
            self._audit(now, remote, "refused", "bad_request" if grant.reads == "company" else "no_company_reads", grant, route="read")
            return FORBIDDEN
        repository = repository.lower()
        homes = self.desk.homes
        if repository == grant.repository.lower() or (homes is not None and homes.public(grant.business, repository, now)):
            self._audit(now, remote, "answered", "public", grant, route="read", read=repository)
            return 200, {"private": False}
        small = self.desk.config.web_small.get(grant.business) if self.desk.config is not None else None
        if not self.desk.company_words(grant.business, grant.run_id):
            self._audit(now, remote, "unavailable", "not_on_disk", grant, route="read", read=repository)
            return 503, {"error": "unavailable"}
        if self.desk.on_read is not None:
            self.desk.on_read(grant)
        self._audit(now, remote, "answered", "private", grant, route="read", read=repository, small=small[0] if small else None)
        return 200, {"private": True}
