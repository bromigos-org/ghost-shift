"""The lab's pin bot's tokens, for the account broker (docs/lab-pins.md).

The lab keeps its images' pins in its infrastructure repository and moves
them to main's newest build with one pull request (that repository's
`lab-follows-main.yml`, "Lab follows main"). That workflow runs on the
lab's own runners and holds no credential of its own. Each round it asks
here, with the identity token GitHub signs for its job:

    POST /v1/lab-pins/token   Authorization: Bearer <the pin workflow's OIDC token>
    -> 200 {"repository", "write_token", "write_expires_at", "read_token", "read_expires_at", "reads"}
    -> 403 for any failed check (one fixed body); 404 when the lab gives no
       configuration; 503 when GitHub or the App's files can't be used

and gets two installation tokens, minted for this round alone:

  * `write_token`, of the business's lab-pins App (its files in
    BROKER_LAB_PINS_APP_DIR/<business>: `github_app_id`,
    `github_app_installation_id`, `github_app_private_key`, which `bromigos
    connect github --lab-pins` writes into the lab's secret store), for the
    infrastructure repository alone, with Contents: write and Pull requests:
    write and nothing else. It pushes the bot's branch and writes its pull
    request; it never merges (a person does, through the coordinator's gate);
  * `read_token`, of the business's events App (BROKER_EVENTS_APP_DIR, read
    only by construction), for the `reads` repositories alone (where the
    images are built), with Actions, Checks, Contents, Metadata and Pull
    requests: read. It finds the newest build, its digest and what changed.

What must hold before anything is minted, besides the signature, issuer,
audience and times every identity token here passes (broker.verify_token):

  * `repository_id`, `repository_owner_id` and `repository` are exactly the
    configured infrastructure repository's, and `ref` its default branch;
  * `job_workflow_ref` (and `workflow_ref`) is exactly the configured
    workflow file at that branch;
  * `event_name` is `schedule`, `workflow_dispatch` or `repository_dispatch`
    (the keeper's, below);
  * `runner_environment` is `self-hosted` (the lab's runners);
  * there is no `environment` claim (the job is in none);
  * this `jti` has not been seen.

The pin keeper is the bot's clock: GitHub's schedule can lag for hours, so
every KEEPER_SECONDS the broker sends the infrastructure repository a
`repository_dispatch` (`lab-follows-main`) with a lab-pins App token minted
for that one call (Contents: write is what GitHub asks for it). The
workflow's round that starts then asks for its tokens as above. No App: the
keeper waits.

GitHub's answer is checked as well: each token is for exactly the
repositories asked for, on the configured owner's account, with exactly
the permissions asked for. One JSON line per decision; never a token, the
key or the JWT.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import time
from dataclasses import dataclass, field

import egress

WRITE_PERMISSIONS = {"contents": "write", "pull_requests": "write"}
READ_PERMISSIONS = {"actions": "read", "checks": "read", "contents": "read", "metadata": "read", "pull_requests": "read"}
EVENTS = ("schedule", "workflow_dispatch", "repository_dispatch")
# The pin keeper (below): how often it starts the pin workflow's round, and the event it sends.
KEEPER_SECONDS = 15 * 60
DISPATCH_EVENT = "lab-follows-main"
RUNNER_ENVIRONMENT = "self-hosted"
MAX_READS = 10
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_DIGITS_RE = re.compile(r"[0-9]{1,20}")
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
_BRANCH_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_WORKFLOW_RE = re.compile(r"\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{20,255}")


class LabPinsConfigError(ValueError):
    pass


@dataclass(frozen=True)
class LabPinsConfig:
    business: str
    repository: str
    repository_id: str
    repository_owner_id: str
    default_branch: str
    workflow: str
    reads: tuple

    @property
    def ref(self) -> str:
        return f"refs/heads/{self.default_branch}"

    @property
    def workflow_ref(self) -> str:
        return f"{self.repository}/{self.workflow}@{self.ref}"

    @property
    def owner(self) -> str:
        return self.repository.split("/", 1)[0]


def parse_lab_pins_config(text: str, businesses) -> LabPinsConfig:
    """BROKER_LAB_PINS_CONFIG: one JSON object, strict. Every repository it
    names is the infrastructure repository's owner's."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise LabPinsConfigError("the lab-pins configuration is not JSON") from error
    keys = {"business", "repository", "repository_id", "repository_owner_id", "default_branch", "workflow", "reads"}
    if not isinstance(data, dict) or set(data) != keys:
        raise LabPinsConfigError(f"the lab-pins configuration has exactly {', '.join(sorted(keys))}")

    def shaped(name, regex):
        value = data[name]
        if not isinstance(value, str) or not regex.fullmatch(value):
            raise LabPinsConfigError(f"lab-pins `{name}` has an unexpected shape")
        return value
    business = shaped("business", _NAME_RE)
    if business not in set(businesses):
        raise LabPinsConfigError(f"lab-pins `business` {business} is not a business of this broker")
    repository = shaped("repository", _REPOSITORY_RE)
    reads = data["reads"]
    if not isinstance(reads, list) or not 1 <= len(reads) <= MAX_READS or len(set(reads)) != len(reads):
        raise LabPinsConfigError(f"lab-pins `reads` lists 1 to {MAX_READS} different repositories")
    owner = repository.split("/", 1)[0].lower()
    for name in reads:
        if not isinstance(name, str) or not _REPOSITORY_RE.fullmatch(name) or name.split("/", 1)[0].lower() != owner:
            raise LabPinsConfigError(f"lab-pins `reads` are repositories of {owner}")
    return LabPinsConfig(business, repository, shaped("repository_id", _DIGITS_RE), shaped("repository_owner_id", _DIGITS_RE),
                         shaped("default_branch", _BRANCH_RE), shaped("workflow", _WORKFLOW_RE), tuple(reads))


class Refused(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def authorise(claims: dict, config: LabPinsConfig) -> tuple:
    """(run_id, run_attempt) when these (verified) claims are the pin
    workflow's job; Refused otherwise. Every claim a string, exactly."""
    def claim(name: str) -> str:
        value = claims.get(name)
        return value if isinstance(value, str) else ""

    if claim("repository_id") != config.repository_id:
        raise Refused("unknown_repository")
    if claim("repository_owner_id") != config.repository_owner_id:
        raise Refused("wrong_owner")
    if claim("repository") != config.repository:
        raise Refused("wrong_repository_name")
    if claim("ref") != config.ref:
        raise Refused("wrong_ref")
    if claim("job_workflow_ref") != config.workflow_ref:
        raise Refused("wrong_workflow")
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow")
    if claim("event_name") not in EVENTS:
        raise Refused("wrong_event")
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner")
    if claims.get("environment") is not None:
        raise Refused("bad_environment")
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run")
    return claim("run_id"), claim("run_attempt")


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
class LabPinsDesk:
    """The configuration and the two Apps' files. No configuration: no route."""
    config: LabPinsConfig | None = None
    app_dir: str = ""
    events_app_dir: str = ""
    send: object = egress._github_send
    jwt: object = None                 # egress.app_jwt; tests give a stand-in
    # The events App's installation on the owner, found once with its JWT.
    _events_installation: dict = field(default_factory=dict)

    def _headers(self, jwt: str) -> dict:
        return {"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json", "User-Agent": "agent-broker"}

    def _jwt(self, base: str) -> tuple:
        app_id, key = _read(base, self.config.business, "github_app_id"), _read(base, self.config.business, "github_app_private_key")
        if app_id is None or key is None:
            return None, "no_app"
        if not re.fullmatch(rb"[0-9]{1,12}", app_id):
            return None, "app_files"
        try:
            return (self.jwt or egress.app_jwt)(app_id.decode(), key, self._now), "ok"
        except egress.MintError as error:
            return None, error.reason
        except (ValueError, TypeError):
            return None, "app_key"

    def _mint(self, jwt: str, installation: str, repositories: list, permissions: dict) -> tuple:
        """(token, expires_at) or raise egress.MintError: exactly these repositories and permissions."""
        names = [r.split("/", 1)[1] for r in repositories]
        body = json.dumps({"repositories": names, "permissions": permissions}, separators=(",", ":")).encode()
        status, raw = self.send("POST", f"{egress.GITHUB_API}/app/installations/{installation}/access_tokens", self._headers(jwt), body,
                                egress.MINT_SECONDS)
        if status != 201:
            raise egress.MintError(f"github_{status}")
        try:
            answer = json.loads(raw)
            token, expires = answer["token"], answer["expires_at"]
            account = (answer.get("account") or {}).get("login", "")
            granted = answer.get("permissions") or {}
            given = sorted(r.get("name", "") for r in answer.get("repositories") or [])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise egress.MintError("github_answer") from None
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token) or not isinstance(expires, str):
            raise egress.MintError("github_answer")
        if account and account.lower() != self.config.owner.lower():
            raise egress.MintError("other_account")
        # GitHub adds metadata: read to every token; nothing else may be more than asked.
        if {k: v for k, v in granted.items() if k != "metadata"} != {k: v for k, v in permissions.items() if k != "metadata"}:
            raise egress.MintError("other_permissions")
        if given != sorted(names):
            raise egress.MintError("other_repositories")
        try:
            until = calendar.timegm(time.strptime(expires, "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError:
            raise egress.MintError("github_answer") from None
        return token, until

    def tokens(self, now: float) -> tuple:
        """({"write_token", "write_expires_at", "read_token", "read_expires_at"}, why) or (None, why)."""
        self._now = now
        cfg = self.config
        jwt, why = self._jwt(self.app_dir)
        if jwt is None:
            return None, f"lab_pins_app_{why}"
        installation = _read(self.app_dir, cfg.business, "github_app_installation_id", 32)
        if installation is None or not re.fullmatch(rb"[0-9]{1,15}", installation):
            return None, "lab_pins_app_not_installed"
        events_jwt, why = self._jwt(self.events_app_dir)
        if events_jwt is None:
            return None, f"events_app_{why}"
        try:
            write_token, write_until = self._mint(jwt, installation.decode(), [cfg.repository], WRITE_PERMISSIONS)
            number = self._events_installation.get(cfg.owner)
            if number is None:
                status, raw = self.send("GET", f"{egress.GITHUB_API}/orgs/{cfg.owner}/installation", self._headers(events_jwt), None,
                                        egress.MINT_SECONDS)
                if status != 200:
                    raise egress.MintError(f"events_installation_github_{status}")
                found = json.loads(raw).get("id")
                if isinstance(found, bool) or not isinstance(found, int) or not 0 < found < 10 ** 15:
                    raise egress.MintError("github_answer")
                number = self._events_installation[cfg.owner] = found
            read_token, read_until = self._mint(events_jwt, str(number), list(cfg.reads), READ_PERMISSIONS)
        except egress.MintError as error:
            if error.reason.startswith("github_4"):
                self._events_installation.clear()
            return None, error.reason
        except (ValueError, TypeError, AttributeError):
            return None, "github_answer"
        return {"write_token": write_token, "write_expires_at": write_until, "read_token": read_token, "read_expires_at": read_until}, "minted"

    def dispatch(self, now: float) -> str:
        """Start the pin workflow's round: one `repository_dispatch` with a lab-pins App
        token for the infrastructure repository alone. Returns what happened, in a word."""
        self._now = now
        cfg = self.config
        jwt, why = self._jwt(self.app_dir)
        if jwt is None:
            return f"lab_pins_app_{why}"
        installation = _read(self.app_dir, cfg.business, "github_app_installation_id", 32)
        if installation is None or not re.fullmatch(rb"[0-9]{1,15}", installation):
            return "lab_pins_app_not_installed"
        try:
            token, _until = self._mint(jwt, installation.decode(), [cfg.repository], {"contents": "write"})
            headers = dict(self._headers(""), Authorization=f"Bearer {token}")
            body = json.dumps({"event_type": DISPATCH_EVENT}, separators=(",", ":")).encode()
            status, _raw = self.send("POST", f"{egress.GITHUB_API}/repos/{cfg.repository}/dispatches", headers, body, egress.MINT_SECONDS)
        except egress.MintError as error:
            return error.reason
        return "dispatched" if status == 204 else f"github_{status}"


class PinKeeper:
    """Every KEEPER_SECONDS, `LabPinsDesk.dispatch`, one JSON line each. A daemon thread."""

    def __init__(self, desk: LabPinsDesk, log, clock=time.time, sleep=time.sleep, seconds: int = KEEPER_SECONDS):
        self.desk, self.log, self.clock, self.sleep, self.seconds = desk, log, clock, sleep, seconds

    def once(self) -> str:
        try:
            word = self.desk.dispatch(self.clock())
        except Exception as error:  # the keeper never stops the broker
            word = f"error_{type(error).__name__}"
        self.log(event="lab_pins_keeper", result=word)
        return word

    def run(self) -> None:
        while True:
            self.sleep(self.seconds)
            self.once()

    def start(self):
        import threading
        if self.desk.config is None:
            return None
        thread = threading.Thread(target=self.run, name="lab-pins-keeper", daemon=True)
        thread.start()
        return thread
