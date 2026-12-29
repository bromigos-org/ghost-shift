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
    request; it never merges (the coordinator's merge queue does, below);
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

The keeper also sees the pull request through to its merge, by the
coordinator's merge queue like every other (`merge`, before each dispatch):
when the bot's own pull request (its branch, onto the default branch, opened
by an App, "Lab follows main: ...") has every check on its head finished
green, `validate` among them (it runs every chart's tests), and changes only
files that pins/sources.yaml or pins/after.yaml name, it gets the queue's
`enqueue` record and label, written with the lab-pins App's token. Never
while a desk of the business is in a call or about to start one
(DeskStarter.live), nor in the store's nightly dumps window, nor when the
broker cannot tell (no desk starter): then it waits for a later round. A
pin it queued that has not merged is taken out (its label removed, with a
comment) as soon as a call starts: every GUARD_SECONDS while one is queued.
One red goes on all the same (`_flaky`): a `validate` whose every failed step
passed when that same job ran it again. The queue runs the whole of `validate`
once more before it merges, so nothing lands on the first run's word.
The queue takes a head out on a red check or a conflict; after QUEUE_TRIES
of those for one head a person merges it.

It does not wait for the next round to do so (`PinKeeper.watch_once`). Until
2026-12-22 it looked every 15 minutes, and that night both heads that turned
green (07:35 and 08:01 UTC) were pushed over by the bot before the next look
(07:39 and 08:09). Now it looks ROUND_SECONDS after each of the workflow's
rounds (each asks here for its tokens), and while a head's checks run it asks
for them every GUARD_SECONDS, from WATCH_AFTER_SECONDS after it first saw them:
one GitHub call each time. A head held by a call or the window is looked at
again within a minute of its end, and a broker that just started looks at once.

GitHub's answer is checked as well: each token is for exactly the
repositories asked for, on the configured owner's account, with exactly
the permissions asked for. A reply that fails a check is `github_answer`
to the workflow (with `check`) and the keeper, and the log line names the
check (`github_answer_json`, `_fields`, `_token_shape`, `_expires`) with
safe facts only (egress.read_token_answer). One JSON line per decision;
never a token, the key or the JWT.
"""

from __future__ import annotations

import base64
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
# The pin pull request's merge (docs/lab-pins.md, "The merge"): the bot's branch and title
# (lab-infra scripts/pins/lab_pins.py BRANCH, title_for), the coordinator's merge queue label
# (its merge_queue.py; agents scripts/agentlib/mergequeue.py), the checks that must be green
# (lab-infra validate.yml: its `validate` job runs every chart's tests), and the files whose
# `file:` lines name what the bot may change.
PIN_BRANCH = "lab-follows-main"
PIN_TITLE = "Lab follows main"
QUEUE_LABEL = "merge-queue"
REQUIRED_CHECKS = ("validate",)
GOOD_CONCLUSIONS = ("success", "neutral", "skipped")
# A red `validate` whose failed steps all passed when run again (docs/lab-pins.md, "The merge"): the workflow, its last
# step and that step's one annotation (lab-infra scripts/pins/blame.py TITLE, and the four lists of its answer).
VALIDATE_WORKFLOW = ".github/workflows/validate.yml"
BLAME_STEP, BLAME_TITLE, BLAME_LISTS = "Which pin failed", "lab-pin-blame", ("red", "master", "unsure", "flaky")
PIN_FILES = ("pins/sources.yaml", "pins/after.yaml")
AFTER_FILE = "pins/after.yaml"
QUEUE_TRIES = 2                 # the queue took the same head out this often: a person merges it
GUARD_SECONDS = 60              # between rounds, while a queued pin may still merge: has a call started?
ROUND_SECONDS = 60              # from the pin workflow's token request to its push: it has always been under 40
WATCH_AFTER_SECONDS = 4 * 60    # `validate` has never passed in under five minutes: no question before that
WATCH_SECONDS = 45 * 60         # and none after: the bot moves on by then (lab-infra scripts/pins/leave.py LEAVE_MINUTES)
RETRY_SECONDS = 5 * 60          # a look GitHub refused or did not answer
TOKENS_SECONDS = 45 * 60        # how long the keeper uses its own two tokens (GitHub's are good for an hour)
QUIET_UTC = (11 * 60 + 25, 12 * 60 + 5)   # the store's nightly dumps (lab-infra docs/OPERATIONS.md, "Deploy"): no merge
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_FILE_LINE_RE = re.compile(r"\bfile:\s*[\"']?([A-Za-z0-9._/-]{1,200}?)[\"']?(?=[\s,}]|$)", re.M)
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_DIGITS_RE = re.compile(r"[0-9]{1,20}")
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
_BRANCH_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_WORKFLOW_RE = re.compile(r"\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml")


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
    # The pin pull request this broker queued, (number, head), until it merged or was
    # taken out; and how often it queued each head (QUEUE_TRIES), the newest 20.
    queued: tuple = ()
    tries: dict = field(default_factory=dict)
    # When the keeper looks next between its rounds (never set back, so a round that begins while
    # it looks is not lost), and the head whose checks it waits for: (sha, since when).
    look_at: float = 0.0
    watching: tuple = ()
    _own: tuple = field(default=(), repr=False)     # the keeper's own tokens, (minted at, them)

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
        # The token's checks (egress.read_token_answer): each its own check in the log line.
        answer, token, until = egress.read_token_answer(raw)
        try:
            account = (answer.get("account") or {}).get("login", "")
            granted = dict(answer.get("permissions") or {})
            given = sorted(r.get("name", "") for r in answer.get("repositories") or [])
            if not isinstance(account, str):
                raise TypeError
        except (ValueError, TypeError, AttributeError):
            raise egress.MintError("github_answer", "github_answer_fields", fields={"account_permissions_repositories": "unexpected_shape"}) from None
        if account and account.lower() != self.config.owner.lower():
            raise egress.MintError("other_account")
        # GitHub adds metadata: read to every token; nothing else may be more than asked.
        if {k: v for k, v in granted.items() if k != "metadata"} != {k: v for k, v in permissions.items() if k != "metadata"}:
            raise egress.MintError("other_permissions")
        if given != sorted(names):
            raise egress.MintError("other_repositories")
        return token, until

    def tokens(self, now: float, detail: dict | None = None) -> tuple:
        """({"write_token", "write_expires_at", "read_token", "read_expires_at"}, why) or (None, why).
        `detail`, when given, gets which check refused GitHub's answer and its
        safe facts (egress.MintError.detail), for the caller's log line."""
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
        which = "lab_pins"
        try:
            write_token, write_until = self._mint(jwt, installation.decode(), [cfg.repository], WRITE_PERMISSIONS)
            which = "events"
            number = self._events_installation.get(cfg.owner)
            if number is None:
                status, raw = self.send("GET", f"{egress.GITHUB_API}/orgs/{cfg.owner}/installation", self._headers(events_jwt), None,
                                        egress.MINT_SECONDS)
                if status != 200:
                    raise egress.MintError(f"events_installation_github_{status}")
                found = json.loads(raw).get("id")
                if isinstance(found, bool) or not isinstance(found, int) or not 0 < found < 10 ** 15:
                    raise egress.MintError("github_answer", "github_answer_installation_id")
                number = self._events_installation[cfg.owner] = found
            read_token, read_until = self._mint(events_jwt, str(number), list(cfg.reads), READ_PERMISSIONS)
        except egress.MintError as error:
            if error.reason.startswith("github_4"):
                self._events_installation.clear()
            if detail is not None:
                detail.update(error.detail(), **({"app": which} if error.check else {}))
            return None, error.reason
        except (ValueError, TypeError, AttributeError):
            return None, "github_answer"
        return {"write_token": write_token, "write_expires_at": write_until, "read_token": read_token, "read_expires_at": read_until}, "minted"

    def read_token(self, now: float) -> tuple:
        """(the events App's read-only token for `reads` alone, when it ends), or ("", why): for the pins at the forge
        (forgepins.py), which reads GitHub's builds with it itself. Nothing that writes is minted."""
        self._now, owner = now, self.config.owner
        jwt, why = self._jwt(self.events_app_dir)
        if jwt is None:
            return "", f"events_app_{why}"
        try:
            number = self._events_installation.get(owner)
            if number is None:
                status, raw = self.send("GET", f"{egress.GITHUB_API}/orgs/{owner}/installation", self._headers(jwt), None, egress.MINT_SECONDS)
                if status != 200:
                    raise egress.MintError(f"events_installation_github_{status}")
                number = self._events_installation[owner] = int(json.loads(raw)["id"])
            return self._mint(jwt, str(number), list(self.config.reads), READ_PERMISSIONS)
        except egress.MintError as error:
            self._events_installation.clear()
            return "", error.reason
        except (ValueError, TypeError, KeyError, AttributeError):
            return "", "github_answer"

    def dispatch(self, now: float, detail: dict | None = None) -> str:
        """Start the pin workflow's round: one `repository_dispatch` with a lab-pins App
        token for the infrastructure repository alone. Returns what happened, in a word;
        `detail`, when given, gets which check refused GitHub's answer (as tokens')."""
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
            if detail is not None:
                detail.update(error.detail())
            return error.reason
        return "dispatched" if status == 204 else f"github_{status}"


    # ---- the pin pull request's merge (docs/lab-pins.md, "The merge")

    def _github(self, method: str, path: str, token: str, body=None, limit: int = egress.ANSWER_MAX):
        """(status, the parsed answer or None) for one call with `token`."""
        headers = dict(self._headers(""), Authorization=f"Bearer {token}")
        raw_body = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
        status, raw = self.send(method, f"{egress.GITHUB_API}{path}", headers, raw_body, egress.MINT_SECONDS, limit)
        try:
            return status, (json.loads(raw) if raw else None)
        except ValueError:
            return status, None

    def _get(self, path: str, token: str, kind: type, limit: int = egress.ANSWER_MAX):
        status, answer = self._github("GET", path, token, limit=limit)
        if status != 200:
            raise egress.MintError(f"github_{status}")
        if not isinstance(answer, kind):
            raise egress.MintError("github_answer")
        return answer

    def _pin_pull(self, pull) -> bool:
        """Is this the pin bot's own pull request: its branch in this repository,
        onto the default branch, opened by an App, under the bot's title?"""
        cfg = self.config
        if not isinstance(pull, dict):
            return False
        head, base, user = pull.get("head") or {}, pull.get("base") or {}, pull.get("user") or {}
        return (head.get("ref") == PIN_BRANCH and (head.get("repo") or {}).get("full_name") == cfg.repository
                and base.get("ref") == cfg.default_branch and user.get("type") == "Bot" and not pull.get("draft")
                and str(pull.get("title") or "").startswith(PIN_TITLE + ":") and isinstance(pull.get("number"), int)
                and bool(_SHA_RE.fullmatch(str(head.get("sha") or ""))))

    def _pin_files(self, read: str) -> set:
        """The files the bot may change: every `file:` that pins/sources.yaml and
        pins/after.yaml name on the default branch, and pins/after.yaml itself."""
        cfg = self.config
        allowed = {AFTER_FILE}
        for path in PIN_FILES:
            answer = self._get(f"/repos/{cfg.repository}/contents/{path}?ref={cfg.default_branch}", read, dict, egress.LIST_ANSWER_MAX)
            text = base64.b64decode(str(answer.get("content") or "")).decode("utf-8", "replace")
            allowed.update(_FILE_LINE_RE.findall(text))
        return allowed

    def _own_tokens(self, now: float, detail: dict | None = None) -> tuple:
        """`tokens` for the keeper itself, used for TOKENS_SECONDS: a look costs its reads alone."""
        if self._own and 0 <= now - self._own[0] < TOKENS_SECONDS:
            return self._own[1], "kept"
        self._own = ()
        minted, why = self.tokens(now, detail)
        if minted is not None:
            self._own = (now, minted)
        return minted, why

    def finished(self, now: float) -> bool:
        """Have the checks of the head it waits for ended, `validate` among them, however they did?
        One call. A question GitHub did not answer is asked again, like one whose checks still run."""
        self._now = now
        minted, _why = self._own_tokens(now)
        if minted is None or not self.watching:
            return False
        try:
            runs = self._get(f"/repos/{self.config.repository}/commits/{self.watching[0]}/check-runs?per_page=100", minted["read_token"], dict,
                             egress.LIST_ANSWER_MAX).get("check_runs") or []
        except egress.MintError:
            self._own = ()
            return False
        return all(r.get("status") == "completed" for r in runs) and {r.get("name") for r in runs} >= set(REQUIRED_CHECKS)

    def look_again(self, at: float) -> None:
        self.look_at = max(self.look_at, at)

    def merge(self, now: float, live, detail: dict | None = None) -> str:
        """One look at the pin bot's pull request: queued for the coordinator's
        merge queue when it may merge, taken out of it when a call started.
        `live`: the businesses with a desk in a call (DeskStarter.live), None
        when that cannot be known. Returns what happened, in a word."""
        self._now = now
        cfg = self.config
        held = ("no_desk_state" if live is None else "live_call" if live else "quiet_window" if quiet(now) else "")
        if held:
            self.look_again(now)                    # as soon as nothing holds it
        if held and not self.queued:
            return f"held_{held}"
        minted, why = self._own_tokens(now, detail)
        if minted is None:
            if "github" in why:
                self.look_again(now + RETRY_SECONDS)
            return why
        write, read = minted["write_token"], minted["read_token"]
        try:
            word = self._merge(held, write, read, detail if detail is not None else {})
        except egress.MintError as error:
            word = error.reason
        except (ValueError, TypeError, AttributeError, KeyError):
            word = "github_answer"
        if "github" in word:
            self._own = ()                          # a refused token is not used again
            self.look_again(now + RETRY_SECONDS)
        return word

    def _flaky(self, red: list, sha: str, read: str) -> list:
        """The failed steps of the head's one red check, when it is `validate` and every one of them passed as its last step
        ran them again on the same machine; [] for any other red. The annotation says so, and any step of a job can print
        one: so what GitHub itself keeps of that job must agree. It ran validate.yml for this head, the last step ended
        well, there is one such annotation and no second, and it calls flaky exactly the steps GitHub has as failed."""
        cfg = self.config
        if len(red) != 1 or red[0].get("name") != "validate" or red[0].get("conclusion") != "failure" or type(red[0].get("id")) is not int:
            return []
        number = red[0]["id"]                       # a job's check run has the job's own number
        job = self._get(f"/repos/{cfg.repository}/actions/jobs/{number}", read, dict, egress.LIST_ANSWER_MAX)
        if job.get("id") != number or job.get("head_sha") != sha or job.get("conclusion") != "failure" or type(job.get("run_id")) is not int:
            return []
        steps = [(str(s.get("name")), s.get("conclusion")) for s in job.get("steps") or []]
        failed = [name for name, end in steps if end not in ("success", "skipped")]
        if not failed or any(end != "failure" for name, end in steps if name in failed) or [end for name, end in steps if name == BLAME_STEP] != ["success"]:
            return []
        run = self._get(f"/repos/{cfg.repository}/actions/runs/{job['run_id']}", read, dict, egress.LIST_ANSWER_MAX)
        if (run.get("path"), run.get("event"), run.get("head_sha"), run.get("head_branch")) != (VALIDATE_WORKFLOW, "pull_request", sha, PIN_BRANCH):
            return []
        notes = self._get(f"/repos/{cfg.repository}/check-runs/{number}/annotations?per_page=100", read, list, egress.LIST_ANSWER_MAX)
        said = [note.get("message") for note in notes if note.get("title") == BLAME_TITLE]
        if len(said) != 1 or len(notes) >= 100:
            return []
        try:
            found = json.loads(said[0])
        except (ValueError, TypeError):
            return []
        if not isinstance(found, dict) or set(found) != set(BLAME_LISTS) or found["red"] or found["master"] or found["unsure"]:
            return []
        flaky = found["flaky"]
        return failed if isinstance(flaky, list) and all(isinstance(name, str) for name in flaky) and sorted(flaky) == sorted(failed) else []

    def _merge(self, held: str, write: str, read: str, detail: dict) -> str:
        cfg = self.config
        pulls = self._get(f"/repos/{cfg.repository}/pulls?head={cfg.owner}:{PIN_BRANCH}&state=open&per_page=5", read, list,
                          egress.LIST_ANSWER_MAX)
        pull = next((p for p in pulls if self._pin_pull(p)), None)
        watched, self.watching = self.watching, ()
        labels = {str(label.get("name")) for label in (pull or {}).get("labels") or [] if isinstance(label, dict)}
        if held:
            # A call started (or the nightly window began) after this broker queued it: out of the
            # queue before it merges, and queued again by a later round. Not counted as a try.
            queued, self.queued = self.queued, ()
            if pull is None or pull["number"] != queued[0] or QUEUE_LABEL not in labels:
                return f"held_{held}"
            number = pull["number"]
            status, _ = self._github("DELETE", f"/repos/{cfg.repository}/issues/{number}/labels/{QUEUE_LABEL}", write)
            if status not in (200, 404):
                self.queued = queued
                return f"take_out_github_{status}"
            self.tries[queued[1]] = max(0, self.tries.get(queued[1], 1) - 1)
            why = {"live_call": "a call is on VECTOR's desk", "quiet_window": "the store's nightly dumps window began",
                   "no_desk_state": "the broker cannot tell whether a call is on"}[held]
            self._github("POST", f"/repos/{cfg.repository}/issues/{number}/comments", write,
                         {"body": f"Taken out of the merge queue: {why}, and a pin merged now would roll the lab under it. "
                                  "The broker's pin keeper queues it again once that is over."})
            return f"taken_out_{held}"
        if pull is None:
            self.queued = ()
            return "no_pull"
        number, sha = pull["number"], pull["head"]["sha"]
        if QUEUE_LABEL in labels:
            return "queued_already"
        if self.tries.get(sha, 0) >= QUEUE_TRIES:
            # The queue took this very head out QUEUE_TRIES times (red on master with the entries
            # ahead, a conflict): its dequeue record says why, and a person merges it.
            return "queue_took_it_out"
        runs = self._get(f"/repos/{cfg.repository}/commits/{sha}/check-runs?per_page=100", read, dict, egress.LIST_ANSWER_MAX)
        runs = [r for r in runs.get("check_runs") or [] if isinstance(r, dict)]
        pending = watched if watched and watched[0] == sha else (sha, self._now)
        if any(r.get("status") != "completed" for r in runs):
            self.watching = pending
            return "checks_pending"
        red = [r for r in runs if r.get("conclusion") not in GOOD_CONCLUSIONS]
        flaky = self._flaky(red, sha, read) if red else []
        if red and not flaky:
            return "checks_red"
        passed = {r.get("name") for r in runs if r.get("conclusion") == "success"} | ({"validate"} if flaky else set())
        if not all(name in passed for name in REQUIRED_CHECKS):
            self.watching = pending
            return "checks_pending"
        files = self._get(f"/repos/{cfg.repository}/pulls/{number}/files?per_page=100", read, list, egress.LIST_ANSWER_MAX)
        if not files or len(files) >= 100:
            return "files_unread"
        paths = set()
        for entry in files:
            paths.add(entry["filename"])
            if entry.get("previous_filename"):
                paths.add(entry["previous_filename"])
        if not paths <= self._pin_files(read):
            # Something besides pins and pins/after.yaml's edits: not the bot's own change; a person merges it.
            return "other_files"
        status, _ = self._github("POST", f"/repos/{cfg.repository}/issues/{number}/comments", write, {"body": queue_comment(sha, flaky)})
        if status != 201:
            return f"queue_github_{status}"
        status, _ = self._github("POST", f"/repos/{cfg.repository}/issues/{number}/labels", write, {"labels": [QUEUE_LABEL]})
        if status != 200:
            return f"queue_github_{status}"
        self.queued = (number, sha)
        if flaky:
            detail["flaky"] = flaky
        self.tries[sha] = self.tries.get(sha, 0) + 1
        while len(self.tries) > 20:
            self.tries.pop(next(iter(self.tries)))
        return "queued"


def quiet(now: float) -> bool:
    """Inside the store's nightly dumps window (QUIET_UTC), when no pin merges."""
    minute = int(now // 60) % (24 * 60)
    return QUIET_UTC[0] <= minute < QUIET_UTC[1]


def queue_comment(sha: str, flaky=()) -> str:
    """The enqueue record the coordinator's merge queue reads (its merge_queue.py;
    agents scripts/agentlib/mergequeue.py `record`, the same shape), and a line for people."""
    if not _SHA_RE.fullmatch(sha):
        raise ValueError("a full commit SHA")
    text = json.dumps({"op": "enqueue", "sha": sha, "by": "lab-pins"}, sort_keys=True, separators=(",", ":"))
    line = "<!-- merge-queue " + text.replace("<", "\\u003c").replace(">", "\\u003e") + " -->"
    steps = ", ".join(f"\"{re.sub(r'[^A-Za-z0-9 .,+()/_-]', '', name)[:120]}\"" for name in flaky)
    checks = (f"`validate` failed only at {steps}, which passed when the same job ran it again" if flaky
              else "`validate` (with the chart tests) is green")
    return (f"{line}\nAdded to the merge queue at `{sha[:12]}` by the broker's pin keeper: {checks}, every "
            "file it changes is a pin or pins/after.yaml's, and no desk is in a call. The queue tests it on the default branch with the "
            "entries ahead of it and merges it when every check there is green. A new push takes it out, and so does a call that starts "
            "before it merges.")


class PinKeeper:
    """Every KEEPER_SECONDS, `LabPinsDesk.merge` and then `LabPinsDesk.dispatch`,
    one JSON line each; every GUARD_SECONDS between, while a pin it queued has
    not merged, whether a call started (`live`, DeskStarter.live), and whether
    the pull request is ready to queue (`watch_once`). A daemon thread."""

    def __init__(self, desk: LabPinsDesk, log, clock=time.time, sleep=time.sleep, seconds: int = KEEPER_SECONDS, live=None,
                 guard: int = GUARD_SECONDS):
        self.desk, self.log, self.clock, self.sleep, self.seconds = desk, log, clock, sleep, seconds
        self.live, self.guard = live, guard
        self.looked = desk.look_at      # the look of that time is done

    def once(self) -> str:
        detail = {}
        try:
            word = self.desk.dispatch(self.clock(), detail)
        except Exception as error:  # the keeper never stops the broker
            word = f"error_{type(error).__name__}"
        self.log(event="lab_pins_keeper", result=word, **detail)
        return word

    def desks(self):
        """The businesses with a desk in a call, or None when that cannot be known
        (no desk starter, or it failed): then nothing merges."""
        if self.live is None:
            return None
        try:
            return sorted(self.live())
        except Exception:  # noqa: BLE001 - unknown is held, never merged blind
            return None

    def merge_once(self) -> str:
        detail = {}
        live = self.desks()
        try:
            word = self.desk.merge(self.clock(), live, detail)
        except Exception as error:  # the keeper never stops the broker
            word = f"error_{type(error).__name__}"
        self.log(event="lab_pins_merge", result=word, **({"live": live} if live else {}), **detail)
        return word

    def guard_once(self) -> str | None:
        """Between rounds: only while a pin it queued may still merge, and only
        when it must come out (a call, the window, no desk state)."""
        if not self.desk.queued:
            return None
        live = self.desks()
        if live is None or live or quiet(self.clock()):
            return self.merge_once()
        return None

    def watch_once(self) -> str | None:
        """Between rounds: a look when one is due (a round of the pin workflow, a start, the end of
        what held it), or when the checks of the head it waits for have ended. While a call or the
        window holds pins it asks GitHub nothing."""
        desk, now = self.desk, self.clock()
        at = desk.look_at
        due = at != self.looked and now >= at
        if not due and not (desk.watching and WATCH_AFTER_SECONDS <= now - desk.watching[1] < WATCH_SECONDS):
            return None
        live = self.desks()
        if live is None or live or quiet(now):
            return None
        if due:
            self.looked = at
        else:
            try:
                if not desk.finished(now):
                    return None
            except Exception:  # noqa: BLE001 - an answer of no known shape; the look says what it is
                pass
        return self.merge_once()

    def run(self) -> None:
        last = self.clock()
        self.desk.look_again(last)       # each new broker starts here, and the pins may have waited on the one before
        while True:
            self.sleep(min(self.guard, self.seconds))
            if self.clock() - last >= self.seconds:
                last = self.clock()
                self.merge_once()
                self.once()
            else:
                self.guard_once()
                self.watch_once()

    def start(self):
        import threading
        if self.desk.config is None:
            return None
        thread = threading.Thread(target=self.run, name="lab-pins-keeper", daemon=True)
        thread.start()
        return thread
