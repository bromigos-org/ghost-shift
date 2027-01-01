"""How a model's job on the lab's own forge gets its credentials
(docs/security.md, "A model's run on the forge").

On GitHub a trusted job gets a one-time ticket and hands it to the model's job
as a file of the run. On the forge every job of a repository can read every
other run's inputs, outputs and artifacts (tried on 15.0.13, 22 December 2026),
so a ticket handed on that way would be anybody's. Nothing is handed on:

  1. The run's first job, the only one the forge signs identity tokens for,
     registers the run here (`POST /v1/ticket`, broker.py `prove_run`). It is
     told `registered`, and no ticket.
     It says which job of the run may claim.
  2. That job claims it in its first step, before a model runs
     (`POST /v1/redeem`), with two proofs: its pod's own ServiceAccount token,
     which the API server checks (TokenReview: this broker's audience, the one
     namespace and account the company's model pods run as, bound to a pod),
     and the token the forge gives every job, which the forge checks: which
     run and which job it is, running now (`job_of`).

Why both. A model can push a branch with a job of its own making, which gets a
fresh pod of the same kind: a pod's token alone would let it claim any waiting
run by its number. The forge's token alone would let it claim from anywhere.

A pod takes one job and is thrown away. So a pod claims once, whatever for, and
a run's job is claimed once. A machine where a model already runs has claimed,
and its tokens open nothing more. A second claim, or one for another run, is
refused and counted: `/v1/observe` says it (`forge_claims`), and the shift
doctor files it.

This module holds the configuration, the checks of the pod and the job, and
which pods and runs have claimed. What was registered is `Memory`'s, as every
ticket's. Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace

from deskservice import SA_CA_FILE, SA_TOKEN_FILE, DeskServiceConfig, TokenReviewer

__all__ = ["RunPods", "RunPodsConfig", "RunPodsConfigError", "RunSite", "parse_forge_runs_config", "held_as", "job_of", "CLAIM_KEEP_SECONDS"]

# How long a pod's or a run's one claim is remembered: far longer than a pod lives.
CLAIM_KEEP_SECONDS = 7 * 24 * 3600
MAX_CLAIMS = 50000
# The second claims kept for /v1/observe, a business.
ALARM_SECONDS = 24 * 3600
MAX_ALARMS = 50
_NAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_AUDIENCE_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,120}")
_NUMBER_RE = re.compile(r"[1-9][0-9]{0,8}")
_ATTEMPT_RE = re.compile(r"[1-9][0-9]{0,3}")
_PURPOSE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
JOB_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,59}")
_JWT_RE = re.compile(r"[A-Za-z0-9_-]{1,4096}\.([A-Za-z0-9_-]{1,4096})\.[A-Za-z0-9_-]{1,1024}")
# How the forge says "your token is good, that run isn't yours" (Forgejo 15.0.13, routers/api/actions/artifacts_utils.go).
_NOT_YOURS = b"run-id does not match"
# All the questions of one claim together: the job's step waits 15 s for the broker's answer.
FORGE_SECONDS = 6.0
MAX_FORGE_BYTES = 512 * 1024
TASK_PAGES = 4


class RunPodsConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RunSite:
    """Where one business's model pods run."""
    business: str
    namespace: str
    service_account: str
    audience: str       # the projected token's: this broker's, never the API server's
    lab_account: str = ""       # who the pods that read the lab run as (runchain.py, a step with `lab`); "": there are none
    arm64_account: str = ""     # who the pods on arm64 machines run as (runchain.py ARM64); "": there are none
    scan_account: str = ""      # who the scanners' pods run as (runchain.py, a step with `scanners`); "": there are none, and no scan is claimed


@dataclass(frozen=True)
class RunPodsConfig:
    sites: dict
    api_server: str = "https://kubernetes.default.svc"
    token_file: str = SA_TOKEN_FILE
    ca_file: str = SA_CA_FILE


def parse_forge_runs_config(text: str, businesses) -> RunPodsConfig:
    """`{"businesses": {"<name>": {"namespace", "service_account"?,
    "audience"?, "lab_account"?, "arm64_account"?, "scan_account"?}}, "api_server"?}`; a mistake stops the broker."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise RunPodsConfigError(f"not JSON: {error}") from None
    if not isinstance(data, dict) or set(data) - {"businesses", "api_server"} or not isinstance(data.get("businesses"), dict):
        raise RunPodsConfigError('{"businesses": {...}, "api_server"?: "https://..."}')
    api = data.get("api_server", "https://kubernetes.default.svc")
    if not isinstance(api, str) or not re.fullmatch(r"https://[a-z0-9.-]{1,253}(:[0-9]{2,5})?", api):
        raise RunPodsConfigError("api_server: the API server's https address")
    # One broker, one company's model pods: which it is needs no asking, and a claim's checks stay within the 15 s a job waits.
    if len(data["businesses"]) > 1:
        raise RunPodsConfigError("businesses: at most one, this broker's own")
    sites = {}
    for name, entry in data["businesses"].items():
        if name not in businesses:
            raise RunPodsConfigError(f"businesses.{name}: not a business of this broker")
        if not isinstance(entry, dict) or set(entry) - {"namespace", "service_account", "audience", "lab_account", "arm64_account", "scan_account"}:
            raise RunPodsConfigError(f"businesses.{name}: {{namespace, service_account?, audience?, lab_account?, arm64_account?, scan_account?}}")
        namespace, account = entry.get("namespace"), entry.get("service_account", "forge-run")
        audience = entry.get("audience", "agent-broker-run")
        if not isinstance(namespace, str) or not _NAME_RE.fullmatch(namespace):
            raise RunPodsConfigError(f"businesses.{name}.namespace: a namespace")
        if not isinstance(account, str) or not _NAME_RE.fullmatch(account) or account == "default":
            raise RunPodsConfigError(f"businesses.{name}.service_account: the model pods' own ServiceAccount, never `default`")
        if not isinstance(audience, str) or not _AUDIENCE_RE.fullmatch(audience) or "kubernetes" in audience:
            raise RunPodsConfigError(f"businesses.{name}.audience: the broker's own audience, never the API server's")
        lab = entry.get("lab_account", "")
        if not isinstance(lab, str) or (lab and not _NAME_RE.fullmatch(lab)) or lab in ("default", account):
            raise RunPodsConfigError(f"businesses.{name}.lab_account: another ServiceAccount than the model pods' own, never `default`")
        arm = entry.get("arm64_account", "")
        if not isinstance(arm, str) or (arm and not _NAME_RE.fullmatch(arm)) or arm in ("default", account) or (arm and arm == lab):
            raise RunPodsConfigError(f"businesses.{name}.arm64_account: another ServiceAccount than the other pods', never `default`")
        scan = entry.get("scan_account", "")
        if not isinstance(scan, str) or (scan and not _NAME_RE.fullmatch(scan)) or scan in ("default", account) or (scan and scan in (lab, arm)):
            raise RunPodsConfigError(f"businesses.{name}.scan_account: another ServiceAccount than the other pods', never `default`")
        sites[name] = RunSite(name, namespace, account, audience, lab, arm, scan)
    return RunPodsConfig(sites, api)


def held_as(business: str, run_id: str, run_attempt: str, purpose: str, job: str) -> str:
    """The key a registered run is held under in `Memory`, beside the hashes
    of real tickets: of a text no ticket can be (a ticket is 43 characters)."""
    return hashlib.sha256(f"a run on the forge, for its own pod|{business}|{run_id}.{run_attempt}|{purpose}|{job}".encode("ascii")).hexdigest()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(url: str, token: str, timeout: float) -> tuple:
    """(status, bytes) of a GET at the forge: no redirect, no proxy, bounded in size and time."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-broker"})
    deadline = time.monotonic() + timeout
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        chunks, size = [], 0
        while chunk := response.read1(8192):        # what came, at once: an answer that trickles in meets the deadline
            size += len(chunk)
            if size > MAX_FORGE_BYTES or time.monotonic() > deadline:
                raise OSError("too large or too slow")
            chunks.append(chunk)
        return response.status, b"".join(chunks)


def job_of(token: str, keys_url: str, repository: str, send=None) -> tuple:
    """((run id, job name), None) of the running job this forge token was
    given to (`ACTIONS_RUNTIME_TOKEN`, which every job has), or (None, why):
    `unavailable` when the forge did not say.

    The forge signs it with a secret of its own, so only the forge can check
    it. Asked for the artifacts of run 0, which nobody's is, it answers a good
    token of a running job with 400 and its own words, and any other token
    with 500; a wrong address gives 404 (tried on 15.0.13, 22 December 2026).
    What the token says of itself counts only after that. It names the job by
    a number; the forge's list of tasks, read with the same token, by name.
    A task is made when a runner takes the job, and the claim is the job's
    first step, so it is among the newest."""
    found = _JWT_RE.fullmatch(token) if isinstance(token, str) else None
    if found is None:
        return None, "not_a_job_token"
    send = send or _get
    base = keys_url.removesuffix("/api/actions/.well-known/keys")
    try:
        claims = json.loads(base64.urlsafe_b64decode(found.group(1) + "=" * (-len(found.group(1)) % 4)))
        run, task, job = (claims[name] for name in ("RunID", "TaskID", "JobID"))
    except (ValueError, KeyError, TypeError):
        return None, "not_a_job_token"
    if any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in (run, task, job)):
        return None, "not_a_job_token"
    until = time.monotonic() + FORGE_SECONDS

    def ask(path: str) -> tuple:
        left = until - time.monotonic()
        if left <= 0:
            raise OSError("too slow")
        return send(base + path, token, left)

    try:
        status, raw = ask("/api/actions_pipeline/_apis/pipelines/workflows/0/artifacts")
        # 500 is also the forge's own trouble: said as "not now", which spends nothing and lets nobody in.
        if status != 400 or _NOT_YOURS not in raw:
            return None, "unavailable"
        for page in range(1, TASK_PAGES + 1):
            status, raw = ask(f"/api/v1/repos/{repository}/actions/tasks?limit=50&page={page}")
            if status in (403, 404):
                return None, "another_repository"
            tasks = json.loads(raw)["workflow_runs"] if status == 200 else None
            if not isinstance(tasks, list):
                return None, "unavailable"
            name = next((t.get("name") for t in tasks if isinstance(t, dict) and t.get("id") == task), None)
            if name is not None:
                return ((str(run), name), None) if isinstance(name, str) and JOB_RE.fullmatch(name) else (None, "bad_job_name")
            if not tasks:
                return None, "another_repository"
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):      # an answer cut short is no OSError
        pass
    return None, "unavailable"


def claim_of(document) -> tuple | None:
    """((run id, attempt, purpose), the job's forge token) of a claim, or None."""
    if not isinstance(document, dict) or set(document) != {"run_id", "run_attempt", "purpose", "job_token"}:
        return None
    run, attempt, purpose, token = (document[name] for name in ("run_id", "run_attempt", "purpose", "job_token"))
    if not all(isinstance(value, str) for value in (run, attempt, purpose, token)):
        return None
    if not _NUMBER_RE.fullmatch(run) or not _ATTEMPT_RE.fullmatch(attempt) or not _PURPOSE_RE.fullmatch(purpose):
        return None
    return (run, attempt, purpose), token


@dataclass
class RunPods:
    """No configuration: no run on the forge gets credentials here."""
    config: RunPodsConfig | None = None
    send: object = None         # TokenReviewer's send; tests give a stand-in
    ask_forge: object = None    # job_of's send; the same
    _pods: dict = field(default_factory=dict)       # a pod's uid -> until
    _runs: dict = field(default_factory=dict)       # held_as key -> until
    _alarms: dict = field(default_factory=dict)     # business -> [(at, why, run, purpose, pod)]
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def who(self, token: str) -> tuple:
        """(site, {pod_name, pod_uid, lab, arm64, scan}, None) for a pod's token of one
        configured business; (None, None, why) otherwise, `unavailable` when
        the API server could not be asked. Asked every time, never kept."""
        if self.config is None or not self.config.sites:
            return None, None, "no_forge_runs"
        cfg, why = self.config, "not_a_run_pod"
        reviewer = TokenReviewer(DeskServiceConfig({}, cfg.api_server, cfg.token_file, cfg.ca_file), send=self.send)
        for site, kind in [(replace(s, service_account=account), kind) for s in cfg.sites.values()
                           for account, kind in ((s.service_account, ""), (s.lab_account, "lab"), (s.arm64_account, "arm64"), (s.scan_account, "scan")) if account]:
            pod, refused = reviewer.review(token, site)
            if pod is not None:
                return cfg.sites[site.business], {**pod, "lab": kind == "lab", "arm64": kind == "arm64", "scan": kind == "scan"}, None
            if refused == "unavailable":
                return None, None, "unavailable"
            if refused == "not_bound_to_a_pod":
                why = refused
        return None, None, why

    def claim(self, memory, business: str, run: tuple, job: tuple, pod: dict, now: float) -> tuple:
        """(what was registered, None), or (None, why), for a pod and a job
        both checked (`who`, `job_of`). Under one lock, so that of two claims
        at once one gets it."""
        key = held_as(business, *run, job[1])
        with self._lock:
            self._pods = {k: until for k, until in self._pods.items() if until > now}
            self._runs = {k: until for k, until in self._runs.items() if until > now}
            second = ("another_run" if job[0] != run[0] else "pod_claimed_before" if pod["pod_uid"] in self._pods
                      else "run_claimed_before" if key in self._runs else "")
            if second:
                kept = [a for a in self._alarms.get(business, []) if a[0] > now - ALARM_SECONDS]
                self._alarms[business] = (kept + [(now, second, f"{run[0]}.{run[1]}", run[2], pod["pod_name"])])[-MAX_ALARMS:]
                return None, second
            if len(self._pods) + len(self._runs) >= MAX_CLAIMS:
                return None, "memory_full"
            ticket, why = memory.redeem_held(key, now)
            if ticket is None:
                return None, "not_registered" if why == "unknown_or_used_ticket" else why
            self._pods[pod["pod_uid"]] = self._runs[key] = now + CLAIM_KEEP_SECONDS
            return ticket, None

    def observed(self, business: str, now: float) -> dict:
        """For /v1/observe: the second claims of the last day."""
        with self._lock:
            alarms = [a for a in self._alarms.get(business, []) if a[0] > now - ALARM_SECONDS]
        return {"schema": 1, "seconds": [{"at": int(at), "why": why, "run": run, "purpose": purpose, "pod": pod} for at, why, run, purpose, pod in alarms]}

    # ---- across a restart (state.py): who has claimed. Never a token.

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {"pods": {k: v for k, v in self._pods.items() if v > now}, "runs": {k: v for k, v in self._runs.items() if v > now},
                    "alarms": {business: [list(a) for a in alarms] for business, alarms in self._alarms.items()}}

    def restore(self, data: dict, now: float) -> int:
        def kept(part) -> dict:
            out = {}
            for key, until in (data.get(part) or {}).items():
                if not isinstance(key, str) or not 1 <= len(key) <= 64 or isinstance(until, bool) or not isinstance(until, (int, float)):
                    raise ValueError("not a claim")
                if until > now:
                    out[key] = float(until)
            return out
        pods, runs, alarms = kept("pods"), kept("runs"), {}
        for business, rows in (data.get("alarms") or {}).items():
            for at, why, run, purpose, pod in rows:
                if isinstance(at, bool) or not isinstance(at, (int, float)) or not all(isinstance(text, str) and len(text) <= 260 for text in (why, run, purpose, pod)):
                    raise ValueError("not a second claim")
                alarms.setdefault(business, []).append((float(at), why, run, purpose, pod))
        with self._lock:
            self._pods, self._runs, self._alarms = pods, runs, alarms
        return len(pods) + len(runs)
