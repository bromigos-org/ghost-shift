"""VECTOR's desk as an always-on lab service (docs/desk-always-on.md,
"Credentials: grants that deskd renews"), for the account broker.

Off for every business but those this configuration names
(`BROKER_DESK_SERVICE_CONFIG`, a business here is `desk_service: true`).
For such a business the desk is a StatefulSet's pod, not a workflow run, and
it has no GitHub identity. It proves what it is with the token Kubernetes
projects into it for this broker (audience `agent-broker-<business>`, bound
to the pod), which the broker checks with the API server's TokenReview:

    POST /v1/desk/lease   Authorization: Bearer <the projected token>
                          -> {"grant", "expires_at"}            a stand-by grant
    POST /v1/desk/renew   Authorization: Bearer <the stand-by grant>
                          {"token": <the projected token, fresh>,
                           "session"?: <the call's session grant>, "media"?: <its media grant>}
                          -> the successors, each 15 minutes; the old ones stop at once
    GET  /v1/desk/offer   Authorization: Bearer <the stand-by grant>
                          -> {"offer": null | {"kind": "join"|"request", "id", "join"|"request": the id, "date", "meet"?, "mode"?, "end"?}}
                             (`end`: the calendar event's end, epoch seconds)
    POST /v1/desk/call    Authorization: Bearer <the stand-by grant>
                          {"join" | "request", "anchor"?}
                          -> what a desk ticket's redeem answers (token, session, media, ...)
    POST /v1/desk/end     Authorization: Bearer <the stand-by grant>  -> the call's grants stop
    GET  /v1/desk/profile Authorization: Bearer <the stand-by grant>
                          -> the seat's kept sign-in (docs/desk.md, "The profile's backup"), for a desk whose volume lost it
    POST /v1/desk/state   Authorization: Bearer <the stand-by grant>
                          {"seat", "health", "degraded"?, "restarts"?}   kept in memory, one log line

This module holds the configuration, the TokenReview and the leases (the
stand-by grants and the call each one has). The routes are the broker's
(broker.py `Broker.desk_*`), which hands out the call's grants exactly as a
desk ticket's redeem does.

What holds:
  * the token: authenticated by the API server; its audiences include this
    business's exactly; its user is `system:serviceaccount:<the business's
    lane namespace>:<its service account>`; it is bound to a pod (the pod's
    name and uid in the review's `extra`). Anything else is refused, and
    the API server unreachable is `unavailable`, never a grant;
  * one lease per business: a new lease replaces the earlier one at once
    (a new pod of the StatefulSet, or deskd started again);
  * a stand-by grant renews only with a fresh review naming the same pod;
    a call's grants renew only with it, while the call is live and before
    its cap, and never past the stand-by grant's own expiry, so they die
    with it;
  * a lease, and the call it has, are kept by their hashes across a restart
    (state.py), never a grant or a token.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

__all__ = ["DeskServiceConfig", "DeskServiceConfigError", "DeskSite", "Lease", "Leases", "TokenReviewer", "parse_desk_service_config", "with_lab_api",
           "LEASE_SECONDS", "SERVICE_RUN_RE", "service_run"]

LEASE_SECONDS = 900
# The always-on desk's run: a number like a workflow run's, for everything a call stores and hands on is kept, read and
# checked under one (storage keys, tickets, live items). Fifteen digits from nine hundred million million up: no run of
# GitHub's or of a forge's is near it.
SERVICE_RUN_RE = re.compile(r"9[0-9]{14}")
REVIEW_SECONDS = 5.0
MAX_TOKEN_BYTES = 8192
MAX_LEASES = 64
SEATS = ("signed_in", "signed_out", "signing_in", "unknown")
HEALTHS = ("ready", "degraded", "starting")
SA_TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
SA_CA_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
_NAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_UID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{20,8192}")
_AUDIENCE_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,120}")
MEET_CODE_RE = re.compile(r"[a-z]{3}-[a-z]{4}-[a-z]{3}")
_PART_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")


class DeskServiceConfigError(ValueError):
    pass


@dataclass(frozen=True)
class DeskSite:
    """One business whose desk is a service."""
    business: str
    namespace: str           # its lane namespace, where the StatefulSet runs
    service_account: str     # the desk's ServiceAccount there
    audience: str            # the projected token's audience
    account: int             # the Claude account a call's brain runs on
    call_hours: float        # one call's cap (desk.yml `hours`)
    meets: tuple = ()        # the Meet codes of the only calls it takes while it is tried out; empty: every call


@dataclass(frozen=True)
class DeskServiceConfig:
    sites: dict
    api_server: str = "https://kubernetes.default.svc"
    token_file: str = SA_TOKEN_FILE
    ca_file: str = SA_CA_FILE


def parse_desk_service_config(text: str, businesses) -> DeskServiceConfig:
    """`{"businesses": {"<name>": {"namespace", "service_account"?, "audience"?,
    "account", "call_hours"?, "meets"?}}, "api_server"?}`; a mistake stops the broker.
    `meets` (Meet codes, `abc-defg-hij`) is a trial: the always-on desk takes
    those calls and the seat's sign-in, and every other call stays the Desk
    workflow's (deskstarter.py `named`)."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise DeskServiceConfigError(f"not JSON: {error}") from None
    if not isinstance(data, dict) or set(data) - {"businesses", "api_server"} or not isinstance(data.get("businesses"), dict):
        raise DeskServiceConfigError('{"businesses": {...}, "api_server"?: "https://..."}')
    api = data.get("api_server", "https://kubernetes.default.svc")
    if not isinstance(api, str) or not re.fullmatch(r"https://[a-z0-9.-]{1,253}(:[0-9]{2,5})?", api):
        raise DeskServiceConfigError("api_server: the API server's https address")
    sites = {}
    for name, entry in data["businesses"].items():
        if name not in businesses:
            raise DeskServiceConfigError(f"businesses.{name}: not a business of this broker")
        if not isinstance(entry, dict) or set(entry) - {"namespace", "service_account", "audience", "account", "call_hours", "meets"}:
            raise DeskServiceConfigError(f"businesses.{name}: {{namespace, service_account?, audience?, account, call_hours?, meets?}}")
        namespace = entry.get("namespace")
        service_account = entry.get("service_account", "desk")
        audience = entry.get("audience", f"agent-broker-{name}")
        account, hours = entry.get("account"), entry.get("call_hours", 5)
        if not isinstance(namespace, str) or not _NAME_RE.fullmatch(namespace):
            raise DeskServiceConfigError(f"businesses.{name}.namespace: a namespace")
        if not isinstance(service_account, str) or not _NAME_RE.fullmatch(service_account):
            raise DeskServiceConfigError(f"businesses.{name}.service_account: a ServiceAccount's name")
        if not isinstance(audience, str) or not _AUDIENCE_RE.fullmatch(audience) or audience in ("https://kubernetes.default.svc", "kubernetes"):
            raise DeskServiceConfigError(f"businesses.{name}.audience: the broker's own audience, never the API server's")
        if isinstance(account, bool) or not isinstance(account, int) or not 1 <= account <= 99:
            raise DeskServiceConfigError(f"businesses.{name}.account: 1 to 99")
        if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 1 <= hours <= 5:
            raise DeskServiceConfigError(f"businesses.{name}.call_hours: 1 to 5")
        meets = entry.get("meets", [])
        if (not isinstance(meets, list) or ("meets" in entry and not 1 <= len(meets) <= 5)
                or not all(isinstance(m, str) and MEET_CODE_RE.fullmatch(m) for m in meets)):
            raise DeskServiceConfigError(f"businesses.{name}.meets: 1 to 5 Meet codes (abc-defg-hij); left out, the desk takes every call")
        sites[name] = DeskSite(name, namespace, service_account, audience, account, float(hours), tuple(meets))
    return DeskServiceConfig(sites, api)


def with_lab_api(config: DeskServiceConfig, env) -> DeskServiceConfig:
    """Where the lab puts this pod's API token and the cluster's CA for it
    (BROKER_K8S_*, as the shift controller's review reads them): the pod
    mounts none at Kubernetes' usual place, and without them no desk gets a lease."""
    return DeskServiceConfig(config.sites, env.get("BROKER_K8S_API") or config.api_server,
                             env.get("BROKER_K8S_TOKEN_FILE") or config.token_file, env.get("BROKER_K8S_CA_FILE") or config.ca_file)


def _post_json(url: str, headers: dict, body: bytes, timeout: float, ca_file: str) -> tuple:
    context = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as answer:  # noqa: S310 - the API server's https address
            return answer.status, answer.read(65536)
    except urllib.error.HTTPError as error:
        return error.code, error.read(65536)


class TokenReviewer:
    """The API server's TokenReview, with the broker's own ServiceAccount
    token (its ClusterRoleBinding to `system:auth-delegator` allows exactly
    that). `send(url, headers, body, timeout)` -> (status, bytes), for tests."""

    def __init__(self, config: DeskServiceConfig, send=None):
        self.config = config
        self.send = send or (lambda url, headers, body, timeout: _post_json(url, headers, body, timeout, config.ca_file))

    def _own_token(self) -> str | None:
        try:
            with open(self.config.token_file, encoding="ascii") as handle:
                value = handle.read(MAX_TOKEN_BYTES).strip()
        except (OSError, UnicodeDecodeError):
            return None
        return value if _TOKEN_RE.fullmatch(value) else None

    def review(self, token: str, site: DeskSite) -> tuple:
        """({pod_name, pod_uid}, None), or (None, why not). Why is a word for
        the log: `unavailable` when the API server could not be asked."""
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            return None, "not_a_token"
        own = self._own_token()
        if own is None:
            return None, "unavailable"
        body = json.dumps({"apiVersion": "authentication.k8s.io/v1", "kind": "TokenReview",
                           "spec": {"token": token, "audiences": [site.audience]}}, separators=(",", ":")).encode("ascii")
        headers = {"Authorization": f"Bearer {own}", "Content-Type": "application/json", "Accept": "application/json"}
        try:
            status, raw = self.send(f"{self.config.api_server}/apis/authentication.k8s.io/v1/tokenreviews", headers, body, REVIEW_SECONDS)
        except (OSError, ValueError):
            return None, "unavailable"
        if status != 201 and status != 200:
            return None, "unavailable"
        try:
            answer = json.loads(raw)
        except (ValueError, TypeError):
            return None, "unavailable"
        found = answer.get("status") if isinstance(answer, dict) else None
        if not isinstance(found, dict) or found.get("authenticated") is not True:
            return None, "not_authenticated"
        if site.audience not in (found.get("audiences") or []):
            return None, "wrong_audience"
        user = found.get("user") if isinstance(found.get("user"), dict) else {}
        if user.get("username") != f"system:serviceaccount:{site.namespace}:{site.service_account}":
            return None, "not_the_desk"
        extra = user.get("extra") if isinstance(user.get("extra"), dict) else {}
        names, uids = extra.get("authentication.kubernetes.io/pod-name"), extra.get("authentication.kubernetes.io/pod-uid")
        name = names[0] if isinstance(names, list) and len(names) == 1 else None
        uid = uids[0] if isinstance(uids, list) and len(uids) == 1 else None
        if not (isinstance(name, str) and _NAME_RE.fullmatch(name) and isinstance(uid, str) and _UID_RE.fullmatch(uid)):
            return None, "not_bound_to_a_pod"
        return {"pod_name": name, "pod_uid": uid}, None


def service_run(pod_uid: str) -> str:
    """The run a pod's calls are kept under: the same for the pod's life,
    also across a restart of the broker."""
    return "9" + f"{int(hashlib.sha256(pod_uid.encode('utf-8')).hexdigest(), 16) % 10 ** 14:014d}"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


@dataclass
class Lease:
    """A stand-by grant: the desk's pod, its expiry, how many calls it had,
    and the call it has now (the hashes of that call's session and media
    grants, its cap). Kept under the grant's hash; never the grant."""
    business: str
    pod_uid: str
    pod_name: str
    expires_at: float
    calls: int = 0
    call: dict = field(default_factory=dict)   # {attempt, id, kind, date, cap_at, session, media}

    @property
    def run_id(self) -> str:
        return service_run(self.pod_uid)


class Leases:
    """The live leases, one per business, in memory and (state.py) across a
    restart."""

    def __init__(self, max_entries: int = MAX_LEASES):
        self._lock = threading.Lock()
        self._leases: dict = {}
        self._max = max_entries
        self.states: dict = {}     # business -> what the desk said of itself last (in memory only)

    def issue(self, business: str, pod_uid: str, pod_name: str, now: float, calls: int = 0) -> tuple:
        """(the grant, its lease). Any earlier lease of the business stops."""
        with self._lock:
            earlier = [k for k, lease in self._leases.items() if lease.business == business or lease.expires_at <= now]
            carried = 0
            for key in earlier:
                old = self._leases.pop(key)
                if old.business == business and old.pod_uid == pod_uid:
                    carried = max(carried, old.calls)
            if len(self._leases) >= self._max:
                return None, None
            value = secrets.token_urlsafe(32)
            lease = Lease(business, pod_uid, pod_name, now + LEASE_SECONDS, max(calls, carried))
            self._leases[_hash(value)] = lease
            return value, lease

    def find(self, value: str, now: float) -> Lease | None:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
            return None
        with self._lock:
            lease = self._leases.get(_hash(value))
            return lease if lease is not None and lease.expires_at > now else None

    def renew(self, value: str, now: float) -> tuple:
        """(the successor, its lease): the same lease under a new grant, 15
        minutes from now; the old grant stops at once."""
        with self._lock:
            lease = self._leases.pop(_hash(value), None)
            if lease is None or lease.expires_at <= now:
                return None, None
            successor = secrets.token_urlsafe(32)
            lease.expires_at = now + LEASE_SECONDS
            self._leases[_hash(successor)] = lease
            return successor, lease

    def of(self, business: str, now: float) -> Lease | None:
        with self._lock:
            return next((lease for lease in self._leases.values() if lease.business == business and lease.expires_at > now), None)

    def start_call(self, lease: Lease, call: dict) -> int:
        with self._lock:
            lease.calls += 1
            lease.call = dict(call, attempt=lease.calls)
            return lease.calls

    def set_call(self, lease: Lease, **changes) -> None:
        with self._lock:
            if lease.call:
                lease.call.update(changes)

    def end_call(self, lease: Lease) -> dict:
        with self._lock:
            call, lease.call = lease.call, {}
            return call

    def say(self, business: str, state: dict, now: float) -> None:
        with self._lock:
            self.states[business] = dict(state, at=now)

    def observed(self, business: str, now: float, namespace: str = "") -> dict:
        """The broker's observe block for the shift doctor's `desk_service`
        check (docs/shift-doctor.md): whether the business's always-on desk
        holds a lease now, whether a call is on, how many calls its pod has
        taken, and what it last said of itself (seat, health, degraded parts,
        restarts) with how many seconds ago. Nothing of a call or a grant."""
        lease = self.of(business, now)
        with self._lock:
            state = dict(self.states.get(business) or {})
            call = bool(lease.call) if lease is not None else False
            calls = lease.calls if lease is not None else 0
        said = None
        if state:
            said = {"seat": state.get("seat"), "health": state.get("health"), "degraded": list(state.get("degraded") or []),
                    "restarts": dict(state.get("restarts") or {}), "age_s": max(0, int(now - float(state.get("at") or now)))}
        return {"schema": 1, "service": True, "namespace": namespace, "lease": lease is not None, "call": call, "calls": calls, "state": said}

    # ---- state.py

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {key: {"business": lease.business, "pod_uid": lease.pod_uid, "pod_name": lease.pod_name, "expires_at": lease.expires_at,
                          "calls": lease.calls, "call": dict(lease.call)}
                    for key, lease in self._leases.items() if lease.expires_at > now}

    def restore(self, data: dict, now: float) -> int:
        leases = {}
        for key, entry in data.items():
            if not (isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)) or not isinstance(entry, dict):
                raise ValueError("not a lease")
            expires = entry.get("expires_at")
            if isinstance(expires, bool) or not isinstance(expires, (int, float)) or expires <= now:
                continue
            business, uid, name, calls, call = (entry.get("business"), entry.get("pod_uid"), entry.get("pod_name"), entry.get("calls"),
                                                entry.get("call"))
            if not (isinstance(business, str) and _NAME_RE.fullmatch(business) and isinstance(uid, str) and _UID_RE.fullmatch(uid)
                    and isinstance(name, str) and _NAME_RE.fullmatch(name) and isinstance(calls, int) and not isinstance(calls, bool)
                    and 0 <= calls < 10 ** 6 and isinstance(call, dict)):
                raise ValueError("not a lease")
            leases[key] = Lease(business, uid, name, float(expires), calls, _restored_call(call))
        with self._lock:
            self._leases.update(leases)
        return len(leases)


def _restored_call(call: dict) -> dict:
    if not call:
        return {}
    keys = {"attempt", "id", "kind", "date", "cap_at", "session", "media"}
    if set(call) - keys or not isinstance(call.get("attempt"), int) or call.get("kind") not in ("join", "request"):
        raise ValueError("not a call")
    for name in ("session", "media"):
        if call.get(name) not in (None, "") and not (isinstance(call[name], str) and re.fullmatch(r"[0-9a-f]{64}", call[name])):
            raise ValueError("not a call")
    if isinstance(call.get("cap_at"), bool) or not isinstance(call.get("cap_at"), (int, float)):
        raise ValueError("not a call")
    if not (isinstance(call.get("id"), str) and re.fullmatch(r"ds[rj]_[0-9a-f]{24}", call["id"])):
        raise ValueError("not a call")
    if not (isinstance(call.get("date"), str) and re.fullmatch(r"(20[0-9]{2}-[0-9]{2}-[0-9]{2})?", call["date"])):
        raise ValueError("not a call")
    return dict(call)


def parse_state(body: bytes) -> dict | None:
    """`POST /v1/desk/state`'s body: {schema?, seat, health, degraded?, restarts?}, or None."""
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) - {"schema", "seat", "health", "degraded", "restarts"}:
        return None
    if data.get("seat") not in SEATS or data.get("health") not in HEALTHS:
        return None
    degraded = data.get("degraded", [])
    restarts = data.get("restarts", {})
    if not isinstance(degraded, list) or len(degraded) > 10 or not all(isinstance(p, str) and _PART_RE.fullmatch(p) for p in degraded):
        return None
    if (not isinstance(restarts, dict) or len(restarts) > 10
            or not all(isinstance(p, str) and _PART_RE.fullmatch(p) and isinstance(n, int) and not isinstance(n, bool) and 0 <= n < 10 ** 6
                       for p, n in restarts.items())):
        return None
    return {"seat": data["seat"], "health": data["health"], "degraded": list(degraded), "restarts": dict(restarts)}


def now_stamp(moment: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if moment is None else moment))
