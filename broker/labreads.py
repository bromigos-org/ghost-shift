"""The broker's side of the lab reads (docs/lab-reads.md): who may ask how the
lab is, about what, how often, and what is written down of it.

Three callers. Two ask on the listener they already have:

    POST /v1/lead/lab/read      the lead, for a stopped ticket the newest
                                status feed offers it
    POST /v1/session/lab/read   a ghost's run, for the ticket its grant names

    {"schema": 1, "op": "apps|pods|events|log", "args": {...}, "for": "<repo>#<n>"}
    -> the answer of `lab-read`, the small server in the lab that reads the
       cluster (its shape per op below). A run leaves `for` out.

A run has four more: `pod` (one pod described) and `app` (one application, and
what of it is unwell) from `lab-read`; `metric` and `alerts` from the lab's
Prometheus, which the broker asks itself ("numbers", below). A run names a
metric and its labels, never a query: the query is written here, so what is
outside the lists cannot be asked for.

The third is VECTOR's seat, which asks the session store; the broker's seat
reader takes the question from there (seatreads.py) and asks `seat` here.

404 when the lab gives no configuration, for another company than the lab's
own, and for a caller that is not switched on. 403 for a ticket, a target or
a run that may not. 429 past a limit. 503 when GitHub, the lab's forge or `lab-read` cannot be
asked, 504 when the lab was too slow.

What holds for the first two: the ticket's repository is on the list, is not a website's
(the status feed says which are, `site_repos`), and the place it lives, GitHub
or the lab's own forge, says at this very read that it is private. The lead
sees only what its ticket names. A run has to be in progress now, as the place
it runs says, and of a purpose on the list. What lives and runs on the forge is
asked there alone, so it reads the lab with GitHub away.

Each read is one line in the log, `lab_read`: never a word of what was read.
Standard library only.
"""

from __future__ import annotations

import calendar
import contextlib
import hashlib
import http.client
import json
import math
import re
import socket
import ssl
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

import egress
import labmask

_BUSINESS_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_CARD_RE = re.compile(r"([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})")
_PURPOSE_RE = re.compile(r"[a-z][a-z0-9-]{0,39}")
_NAMESPACE_RE = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")
_NAME_RE = re.compile(r"[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
_TIME_RE = re.compile(r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)?")
_REVISION_RE = re.compile(r"(?:[0-9a-f]{40}|v?[0-9]{1,5}(?:\.[0-9]{1,5}){2})?")

# The only words of the cluster's that go on, as `lab-read` has them: any other is OTHER.
SYNC = frozenset({"Synced", "OutOfSync", "Unknown"})
HEALTH = frozenset({"Healthy", "Progressing", "Degraded", "Suspended", "Missing", "Unknown"})
OPERATION = frozenset({"Running", "Succeeded", "Failed", "Error", "Terminating"})
PHASE = frozenset({"Pending", "Running", "Succeeded", "Failed", "Unknown"})
KINDS = frozenset({"Pod", "Deployment", "ReplicaSet", "StatefulSet", "DaemonSet", "Job", "CronJob", "Node", "Service", "Ingress",
                   "PersistentVolumeClaim", "HorizontalPodAutoscaler", "Certificate", "CertificateRequest", "ExternalSecret"})
REASONS = frozenset({
    # a container's
    "CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "ErrImageNeverPull", "InvalidImageName", "CreateContainerConfigError",
    "CreateContainerError", "RunContainerError", "PodInitializing", "ContainerCreating", "StartError", "ContainerCannotRun",
    "ContainerStatusUnknown", "OOMKilled", "Error", "Completed", "DeadlineExceeded", "Evicted", "Unknown",
    # a warning's
    "BackOff", "Unhealthy", "Failed", "FailedScheduling", "FailedMount", "FailedAttachVolume", "FailedCreatePodSandBox", "FailedCreate",
    "FailedKillPod", "FailedSync", "FailedPreStopHook", "FailedPostStartHook", "FailedToRetrieveImagePullSecret", "BackoffLimitExceeded",
    "UnexpectedJob", "Preempted", "TaintManagerEviction", "NodeNotReady", "SystemOOM", "ProvisioningFailed", "FailedBinding",
    "FailedGetResourceMetric", "FailedComputeMetricsReplicas", "UpdateFailed", "NetworkNotReady"})
OTHER = "other"
# One pod described, and one application (helm/lab-read has the same lists).
QOS = frozenset({"Guaranteed", "Burstable", "BestEffort"})
POD_CONDITIONS = frozenset({"PodScheduled", "Initialized", "ContainersReady", "Ready", "PodReadyToStartContainers", "DisruptionTarget"})
POD_REASONS = REASONS | {"Unschedulable", "SchedulerError", "SchedulingGated", "ContainersNotReady", "ContainersNotInitialized", "PodCompleted", "PodFailed",
                         "TerminationByKubelet", "PreemptionByScheduler", "EvictionByEvictionAPI", "DeletionByTaintManager"}
BLOCKS = ("cpu", "memory", "storage", "too_many_pods", "node_selector", "taint", "volume", "port", "pod_affinity")      # why no machine took it
APP_KINDS = KINDS | {"ConfigMap", "ServiceAccount", "Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding", "NetworkPolicy", "Namespace", "PersistentVolume",
                     "PodDisruptionBudget", "ResourceQuota", "LimitRange", "PriorityClass", "StorageClass", "CustomResourceDefinition", "ServiceMonitor", "PodMonitor",
                     "PrometheusRule", "Issuer", "ClusterIssuer", "ClusterSecretStore", "AutoscalingRunnerSet", "Application", "IngressRoute", "Middleware", "ValidatingWebhookConfiguration",
                     "MutatingWebhookConfiguration", "RuntimeClass"}
CONDITIONS = frozenset({"ComparisonError", "SyncError", "InvalidSpecError", "UnknownError", "OrphanedResourceWarning", "RepeatedResourceWarning", "SharedResourceWarning",
                        "ExcludedResourceWarning", "DeletionError"})
_IMAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,299}|")
_QUANTITY_RE = re.compile(r"[0-9]{1,15}(?:\.[0-9]{1,6})?[A-Za-z]{0,2}|")

MAX_BODY_BYTES = 4096
MAX_ANSWER_BYTES = 32 * 1024
FEED_SECONDS = 90 * 60              # an older feed does not say what is stopped now
CALL_SECONDS = 20.0                 # lab-read ends at 15
GITHUB_SECONDS = 10.0
DAY = 86400.0
PODS_SECONDS = 1800.0               # how long a pod `pods` named may have its log read by the lead
KEEP_SECONDS = 2 * DAY              # longer than a run lives; one started again later than that is new work
MAX_KEPT = 5000
# How much a caller may read: (logs, state reads). Not a limit on the work: they end a loop. Set by the builder of the lab
# reads on 2026-12-22, from what 207 builders' sessions read of the lab in the 14 days before (docs/lab-reads.md, "The
# counts"). To undo one: a larger pair here, nothing else holds it.
LEAD_READS = (30, 40)               # a ticket's in 24 hours: two whole looks, the second after a fix (95 of 100 looks were at most 15 and 18)
RUN_READS = (120, 170)              # a run's in all: 99 of 100 sessions read less
SEAT_READS = (400, 800)             # the seat's in 24 hours: all those sessions together read 379 and 710 on their busiest day
AT_ONCE = 2                         # of each caller's: the lead's other routes have 4 connections with this one, and `lab-read` answers 2
SEAT_WAIT_SECONDS = CALL_SECONDS    # with the call itself, within the store's 50
# All callers together. What `lab-read` can always serve: two at once, each 15 s at most (its AT_ONCE and WHOLE_SECONDS). Set on
# 2026-12-22 by the builder of the lab reads; to undo it, a larger number here once `lab-read` answers more at once.
READS_AN_HOUR = 2 * 3600 // 15      # 480
# A desk has a run and a grant too, and is never an ordinary ticket's run.
NEVER_PURPOSES = ("desk", "schedule", "schedule-local")
READ_PERMISSIONS = {"actions": "read"}
OPS = ("apps", "pods", "events", "log")
RUN_OPS = OPS + ("pod", "app", "metric", "alerts")      # a run's; the others' callers have the four
NUMBERS = ("metric", "alerts")                          # answered by Prometheus, and only when the configuration has it


class LabReadConfigError(ValueError):
    """The configuration is not one: said at the start, never half used."""


class Refused(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


@dataclass(frozen=True)
class LabReadConfig:
    business: str
    url: str
    repos: tuple
    purposes: tuple
    lead: bool = False
    runs: bool = False
    prometheus: str = ""            # its address in the cluster; "" for none, and then no `metric` and no `alerts`
    namespaces: tuple = ()          # whose numbers may be read
    applications: tuple = ()        # and which Argo CD applications'
    seat: bool = False


def parse_lab_read_config(text: str, businesses) -> LabReadConfig:
    """BROKER_LAB_READ_CONFIG, one strict JSON object. Every repository is of one
    owner; `LabReads.start` holds that owner to the business's own."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise LabReadConfigError("the lab-read configuration is not JSON") from error
    if not isinstance(data, dict) or set(data) - {"numbers", "seat"} != {"business", "url", "repos", "purposes", "lead", "runs"}:
        raise LabReadConfigError("the lab-read configuration has exactly business, url, repos, purposes, lead and runs, and may have numbers and seat")
    business, url, repos, purposes = data["business"], data["url"], data["repos"], data["purposes"]
    if not isinstance(business, str) or business not in businesses:
        raise LabReadConfigError("lab-read `business` is not a business of this broker")
    parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
    if parts is None or parts.scheme != "https" or not re.fullmatch(r"[a-z0-9.-]{1,120}(?::[0-9]{1,5})?", parts.netloc) or parts.path or parts.query or parts.fragment:
        raise LabReadConfigError("lab-read `url` is https:// and a name in the cluster, nothing after it")
    if (not isinstance(repos, list) or not 1 <= len(repos) <= 50
            or not all(isinstance(r, str) and _REPOSITORY_RE.fullmatch(r) for r in repos)
            or len({r.split("/", 1)[0].lower() for r in repos}) != 1
            or len({r.lower() for r in repos}) != len(repos)):
        raise LabReadConfigError("lab-read `repos` are 1 to 50 different repositories of one owner")
    if not isinstance(purposes, list) or not purposes or not all(isinstance(p, str) and _PURPOSE_RE.fullmatch(p) and p not in NEVER_PURPOSES for p in purposes):
        raise LabReadConfigError(f"lab-read `purposes` are an ordinary ticket's runs, never {', '.join(NEVER_PURPOSES)}")
    if not all(type(data.get(caller, False)) is bool for caller in ("lead", "runs", "seat")):
        raise LabReadConfigError("lab-read `lead`, `runs` and `seat` are true or false")
    return LabReadConfig(business, url, tuple(r.lower() for r in repos), tuple(purposes), data["lead"], data["runs"], *_numbers_config(data.get("numbers")), seat=data.get("seat", False))


def _numbers_config(data) -> tuple:
    """(Prometheus's address, the namespaces, the applications) of `numbers`, or ("", (), ()) without it."""
    if data is None:
        return "", (), ()
    if not isinstance(data, dict) or set(data) != {"prometheus", "namespaces", "applications"}:
        raise LabReadConfigError("lab-read `numbers` has exactly prometheus, namespaces and applications")
    if not isinstance(data["prometheus"], str) or not re.fullmatch(r"http://[a-z0-9.-]{1,200}(?::[0-9]{1,5})?", data["prometheus"]):
        raise LabReadConfigError("lab-read `numbers.prometheus` is http:// and a name in the cluster, nothing after it")
    for key in ("namespaces", "applications"):
        names_ = data[key]
        if not isinstance(names_, list) or not 1 <= len(names_) <= 100 or not all(isinstance(n, str) and _NAMESPACE_RE.fullmatch(n) for n in names_) or len(set(names_)) != len(names_):
            raise LabReadConfigError(f"lab-read `numbers.{key}` are 1 to 100 different names")
    return data["prometheus"], tuple(data["namespaces"]), tuple(data["applications"])


class Counts:
    """What each ticket and each run read, and when, across a restart (state.py)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._times: dict = {}

    def take(self, who: str, log: bool, now: float) -> str:
        """Count one read, or say which limit it is past ("" when none)."""
        caller = who.partition(":")[0]
        run, most = caller == "run", {"run": RUN_READS, "lead": LEAD_READS, "seat": SEAT_READS}[caller][0 if log else 1]
        key = f"{who}/{'log' if log else 'state'}"
        with self._lock:
            if any(t > now for t in self._times.get("held/until", ())):
                return "counts_lost"
            self._times = {k: kept for k, held in self._times.items() if (kept := [t for t in held if t > now - KEEP_SECONDS])}
            if sum(t > now - 3600 for held in self._times.values() for t in held) >= READS_AN_HOUR:
                return "company_hour"
            mine = self._times.get(key, [])
            if sum(run or t > now - DAY for t in mine) >= most:
                return {"run": "run_limit", "lead": "ticket_limit", "seat": "day_limit"}[caller]
            if key not in self._times and len(self._times) >= MAX_KEPT:
                return "company_hour"
            self._times[key] = [*mine, now]
            return ""

    def lost(self, now: float) -> None:
        """What was counted before could not be read back: no read until every count of before would have ended."""
        with self._lock:
            self._times["held/until"] = [now + KEEP_SECONDS]

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {k: list(held) for k, held in self._times.items() if any(t > now - KEEP_SECONDS for t in held)}

    def restore(self, data: dict, now: float) -> int:
        found = {}
        for key, held in data.items():
            if key == "held/until" and isinstance(held, list) and len(held) == 1 and type(held[0]) in (int, float) and held[0] <= now + KEEP_SECONDS:
                found[key] = held
                continue
            if not re.fullmatch(r"(?:run:[0-9]{1,20}|seat:[a-z0-9-]{1,41}|lead:[a-z0-9._-]{1,100}#[0-9]{1,9})/(?:log|state)", key) or not isinstance(held, list) or len(held) > 2 * SEAT_READS[1] \
                    or not all(type(t) in (int, float) and 0 < t <= now + 300 for t in held):
                raise ValueError("not lab reads")
            times = [float(t) for t in held if t > now - KEEP_SECONDS]
            if times:
                found[key] = times
        with self._lock:
            self._times.update(found)
        return len(found)


def switched_on(reads: "LabReads", path: str, businesses) -> None:
    """`reads` with the configuration at `path`; `businesses` are the broker's own (name, repository)."""
    with open(path, encoding="utf-8") as handle:
        found = parse_lab_read_config(handle.read(), {b.name for b in businesses})
    reads.start(found, next(b.repository for b in businesses if b.name == found.business))


def _question(body: bytes, lead: bool, ops: tuple = OPS) -> tuple:
    """(op, args, for) of a request, or Refused. What is inside `args` is held to its shape here and again by `lab-read`."""
    try:
        data = json.loads(body) if len(body) <= MAX_BODY_BYTES else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or set(data) != ({"schema", "op", "args", "for"} if lead else {"schema", "op", "args"}) or type(data["schema"]) is not int \
            or data["schema"] != 1 or data["op"] not in ops or not isinstance(data["args"], dict):
        raise Refused(400, "bad_request")
    op, args = data["op"], data["args"]
    if op == "metric":
        return op, _metric_args(args), ""
    allowed = {"apps": set(), "alerts": set(), "app": {"name"}, "pod": {"namespace", "pod"},
               "log": {"namespace", "pod", "container", "previous", "since_minutes"}}.get(op, {"namespace"})
    if op == "app" and (not isinstance(args.get("name"), str) or not _NAMESPACE_RE.fullmatch(args["name"])):
        raise Refused(400, "bad_request")
    if set(args) - allowed or ("namespace" in allowed and not (isinstance(args.get("namespace"), str) and _NAMESPACE_RE.fullmatch(args["namespace"]))):
        raise Refused(400, "bad_request")
    if op in ("log", "pod") and (not isinstance(args.get("pod"), str) or not _NAME_RE.fullmatch(args["pod"]) or ".." in args["pod"]):
        raise Refused(400, "bad_request")
    if op == "log" and (not isinstance(args.get("container", "x"), str) or not _NAMESPACE_RE.fullmatch(args.get("container", "x"))
                        or type(args.get("previous", False)) is not bool or type(args.get("since_minutes", 1)) is not int or not 1 <= args.get("since_minutes", 1) <= 60):
        raise Refused(400, "bad_request")
    ticket = data.get("for", "")
    if lead and (not isinstance(ticket, str) or not _CARD_RE.fullmatch(ticket)):
        raise Refused(400, "bad_request")
    return op, args, ticket


def _once(pairs: list) -> dict:
    """An object that says a thing twice says nothing."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key twice")
    return out


def names(text: str, target: str) -> bool:
    """Whether the text has the target's name as a whole word."""
    return re.search(rf"(?<![\w-]){re.escape(target)}(?![\w-])", text, re.IGNORECASE) is not None


def shaped(op: str, raw: bytes) -> dict:
    """`lab-read`'s answer, every field of it held to its shape, or ValueError:
    a server that was taken over can write a log line, and nothing more."""
    if len(raw) > MAX_ANSWER_BYTES:
        raise ValueError("too large")
    data = json.loads(raw, object_pairs_hook=_once)

    def one(value, keys) -> dict:
        if not isinstance(value, dict) or set(value) != set(keys):
            raise ValueError("another shape")
        return value

    def many(value, most: int) -> list:
        if not isinstance(value, list) or len(value) > most:
            raise ValueError("not a list of that size")
        return value

    def text(value, pattern) -> str:
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError("another word")
        return value

    def word(value, known) -> str:
        if not isinstance(value, str):
            raise ValueError("not a word")
        return value if value in known or value == "" else OTHER

    def number(value, least: int = 0) -> int:
        if type(value) is not int or not least <= value < 10 ** 9:
            raise ValueError("not a number")
        return value

    def truth(value) -> bool:
        if type(value) is not bool:
            raise ValueError("not true or false")
        return value

    def name(value) -> str:
        return "" if value == "" else text(value, _NAME_RE)
    if op == "apps":
        return {"more": truth(one(data, ("apps", "more"))["more"]), "apps": [{"name": text(a["name"], _NAME_RE), "sync": word(a["sync"], SYNC), "health": word(a["health"], HEALTH), "phase": word(a["phase"], OPERATION), "revision": text(a["revision"], _REVISION_RE),
                          "since": text(a["since"], _TIME_RE)}
                         for a in (one(x, ("name", "sync", "health", "phase", "revision", "since")) for x in many(data["apps"], 100))]}
    if op == "pods":
        return {"more": truth(one(data, ("pods", "more"))["more"]), "pods": [
            {"name": name(p["name"]), "trouble": truth(p["trouble"]), "phase": word(p["phase"], PHASE), "containers": [
                {"name": name(c["name"]), "ready": truth(c["ready"]), "restarts": number(c["restarts"]), "reason": word(c["reason"], REASONS),
                 "exit_code": None if c["exit_code"] is None else number(c["exit_code"], -1000)}
                for c in (one(x, ("name", "ready", "restarts", "reason", "exit_code")) for x in many(p["containers"], 20))]}
            for p in (one(x, ("name", "trouble", "phase", "containers")) for x in many(data["pods"], 40))]}
    if op == "events":
        return {"more": truth(one(data, ("events", "more"))["more"]), "events": [
            {"reason": word(e["reason"], REASONS), "kind": word(e["kind"], KINDS), "count": number(e["count"])}
            for e in (one(x, ("reason", "kind", "count")) for x in many(data["events"], 40))]}
    if op == "app":
        one(data, ("app", "conditions", "unwell", "more"))
        a = one(data["app"], ("name", "sync", "health", "phase", "revision", "since"))
        return {"app": {"name": text(a["name"], _NAME_RE), "sync": word(a["sync"], SYNC), "health": word(a["health"], HEALTH), "phase": word(a["phase"], OPERATION),
                        "revision": text(a["revision"], _REVISION_RE), "since": text(a["since"], _TIME_RE)},
                "unwell": [{"kind": word(r["kind"], APP_KINDS), "namespace": name(r["namespace"]), "name": name(r["name"]), "sync": word(r["sync"], SYNC),
                            "health": word(r["health"], HEALTH), "hook": word(r["hook"], OPERATION), "failed": truth(r["failed"])}
                           for r in (one(x, ("kind", "namespace", "name", "sync", "health", "hook", "failed")) for x in many(data["unwell"], 40))],
                "conditions": [word(c, CONDITIONS) for c in many(data["conditions"], 20)],
                "more": truth(data["more"])}
    if op == "pod":
        one(data, ("pod", "conditions", "containers", "events", "more"))
        p = one(data["pod"], ("name", "phase", "reason", "node", "owner_kind", "owner", "qos", "created", "started"))
        return {"pod": {"name": text(p["name"], _NAME_RE), "phase": word(p["phase"], PHASE), "reason": word(p["reason"], REASONS), "node": name(p["node"]),
                        "owner_kind": word(p["owner_kind"], KINDS), "owner": name(p["owner"]), "qos": word(p["qos"], QOS),
                        "created": text(p["created"], _TIME_RE), "started": text(p["started"], _TIME_RE)},
                "containers": [{"name": name(c["name"]), "init": truth(c["init"]), "ready": truth(c["ready"]), "restarts": number(c["restarts"]), "image": text(c["image"], _IMAGE_RE),
                                "reason": word(c["reason"], REASONS), "exit_code": None if c["exit_code"] is None else number(c["exit_code"], -1000),
                                "ended": text(c["ended"], _TIME_RE),
                                **{k: {r: text(v, _QUANTITY_RE) for r, v in one(c[k], ("cpu", "memory")).items()} for k in ("requests", "limits")}}
                               for c in (one(x, ("name", "init", "ready", "restarts", "image", "reason", "exit_code", "ended", "requests", "limits")) for x in many(data["containers"], 20))],
                "conditions": [{"type": word(c["type"], POD_CONDITIONS), "ok": truth(c["ok"]), "reason": word(c["reason"], POD_REASONS), "since": text(c["since"], _TIME_RE),
                                "blocked_by": [word(b, BLOCKS) for b in many(c["blocked_by"], len(BLOCKS))]}
                               for c in (one(x, ("type", "ok", "reason", "since", "blocked_by")) for x in many(data["conditions"], 10))],
                "events": [{"reason": word(e["reason"], REASONS), "count": number(e["count"]), "last": text(e["last"], _TIME_RE)}
                           for e in (one(x, ("reason", "count", "last")) for x in many(data["events"], 40))],
                "more": truth(data["more"])}
    one(data, ("lines", "cut", "masked"))
    lines = many(data["lines"], labmask.MAX_LINES)
    if not all(isinstance(line, str) and not _CONTROL_RE.search(line) and len(line) <= labmask.LINE_CHARS for line in lines):
        raise ValueError("not lines")
    kept, more = labmask.again(lines)
    kept, short = labmask.cut("\n".join(kept))
    return {"lines": kept, "cut": truth(data["cut"]) or short, "masked": number(data["masked"]) + more}


# --- numbers: the lab's Prometheus ---
#
# It holds every company's numbers side by side, so nobody hands in a query. A
# run names one metric of these families, some of its labels, a window and a
# sum, and `query` writes the PromQL, with the namespaces of the configuration
# in it. Only the labels listed with a family come back, so an address, a uid
# or a label a program made up does not. Metrics about Secrets and ConfigMaps,
# and those that carry an object's own labels or annotations, are of no family.

_WORKLOADS = {"deployment": "deployment", "statefulset": "statefulset", "daemonset": "daemonset", "replicaset": "replicaset", "job": "job_name", "cronjob": "cronjob",
              "persistentvolumeclaim": "persistentvolumeclaim", "poddisruptionbudget": "poddisruptionbudget", "resourcequota": "resourcequota",
              "horizontalpodautoscaler": "horizontalpodautoscaler"}
_POD_LABELS = ("namespace", "pod", "container", "reason", "resource", "unit", "image")
# (the metric's name, how it is held to the lists, the labels that come back)
FAMILIES = (
    (r"kube_pod_(?:init_)?container_[a-z_]+", "namespace", _POD_LABELS),
    (r"kube_pod_(?:info|owner|created|start_time|completion_time|status_[a-z_]+)", "namespace",
     ("namespace", "pod", "node", "phase", "reason", "condition", "qos_class", "created_by_kind", "created_by_name", "owner_kind", "owner_name")),
    *((rf"kube_{kind}(?:_[a-z_]+)?", "namespace", ("namespace", label, "condition", "status", "reason", "type", "phase", "resource", "storageclass", "owner_kind", "owner_name"))
      for kind, label in _WORKLOADS.items()),
    (r"container_(?:cpu|memory|fs|network|pressure|oom|processes|threads|start_time|spec)_?[a-z_0-9]*", "namespace", ("namespace", "pod", "container", "node", "interface", "device")),
    (r"kubelet_volume_stats_[a-z_]+", "namespace", ("namespace", "persistentvolumeclaim", "node")),
    (r"certmanager_certificate_[a-z_]+", "namespace", ("namespace", "name", "condition")),
    (r"gha_(?:assigned|running|desired|busy|idle|registered|max|min)_(?:jobs|runners)", "namespace", ("namespace", "name")),
    (r"arc_runner:[a-z_]+", "namespace", ("namespace", "pool", "node", "resource", "what")),
    (r"up", "namespace", ("namespace", "job", "pod", "node")),
    (r"argocd_app_(?:info|sync_total)", "application", ("name", "health_status", "sync_status", "dest_namespace", "phase")),
    (r"kube_node_(?:info|created|role|spec_taint|spec_unschedulable|status_condition|status_capacity|status_allocatable)", "machine",
     ("node", "condition", "status", "resource", "unit", "role", "key", "effect", "kubelet_version", "kernel_version", "os_image")),
    (r"node_(?!uname)[a-zA-Z0-9_]+", "exporter", ("nodename", "mountpoint", "device", "fstype", "mode", "cpu")),
    (r"DCGM_FI_[A-Z0-9_]+", "machine", ("hostname", "gpu", "modelName")),
)
_NEVER_METRIC_RE = re.compile(r".*(?:_labels|_annotations|secret|token|credential).*", re.IGNORECASE)
HOWS = {"now": "{}", "min": "min_over_time({}[{}m])", "max": "max_over_time({}[{}m])", "avg": "avg_over_time({}[{}m])", "p95": "quantile_over_time(0.95, {}[{}m])",
        "rate": "rate({}[{}m])", "increase": "increase({}[{}m])"}
SUMS = ("sum", "max", "min", "avg", "count")
MAX_OVER = 30 * 24 * 60             # minutes: what the lab's Prometheus keeps (measured 2026-12-22, 30 days)
MAX_SERIES = 40
PROMETHEUS_SECONDS = 15.0
PROMETHEUS_BYTES = 2 * 1024 * 1024
_METRIC_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]{0,119}")
_WHERE_RE = re.compile(r"[A-Za-z0-9._/:@*~-]{1,200}")
_LABEL_VALUE_RE = re.compile(r"[A-Za-z0-9._/:@+=(), -]{0,300}")
_MOMENT_METRIC_RE = re.compile(r".*(?:_time|_timestamp|_created|_timestamp_seconds|_time_seconds)")
# What an alert may say: which, how bad, about what, since when. Its words (annotations) are not in Prometheus's series at all.
ALERT_LABELS = ("alertname", "severity", "namespace", "pod", "container", "deployment", "statefulset", "daemonset", "job_name", "cronjob", "persistentvolumeclaim",
                "horizontalpodautoscaler", "poddisruptionbudget", "node", "nodename", "reason", "condition", "mountpoint", "device", "pool")
FIRING = 'ALERTS_FOR_STATE and ignoring (alertstate) ALERTS{alertstate="firing", severity!="none"}'
NODENAMES = "max by (instance, nodename) (last_over_time(node_uname_info[1d]))"      # a machine that is down still has its name
NOT_A_MACHINES_MOUNT = "/run/.*|.*/kubelet/.+|.*/containers/.+|.*/k3s/.+|.*kubernetes.io.*"


def _family(metric: str) -> tuple | None:
    """(how it is held to the lists, its labels), or None for a metric that is of no family."""
    if _NEVER_METRIC_RE.fullmatch(metric):
        return None
    return next(((scope, labels) for pattern, scope, labels in FAMILIES if re.fullmatch(pattern, metric)), None)


def _metric_args(args: dict) -> dict:
    """`metric`'s arguments, whole and held to their shape, or Refused."""
    out = {"where": {}, "how": "now", "over_minutes": 0, "sum": "max", "by": None, "order": "top", **args}
    metric = out.get("name")
    if set(args) - {"name", "where", "how", "over_minutes", "sum", "by", "order"} or not isinstance(metric, str) or not _METRIC_RE.fullmatch(metric):
        raise Refused(400, "bad_request")
    found = _family(metric)
    if found is None:
        raise Refused(403, "not_a_metric_of_the_list")
    where, by, over = out["where"], out["by"], out["over_minutes"]
    if (not isinstance(where, dict) or not all(k in found[1] and isinstance(v, str) and _WHERE_RE.fullmatch(v) for k, v in where.items())
            or not all(isinstance(out[k], str) and out[k] in known for k, known in (("how", HOWS), ("sum", SUMS), ("order", ("top", "bottom"))))
            or type(over) is not int or (not 1 <= over <= MAX_OVER if out["how"] != "now" else over != 0)
            or (out["how"] in ("rate", "increase") and not metric.endswith("_total"))
            or not (by is None or (isinstance(by, list) and len(set(map(str, by))) == len(by) and all(isinstance(b, str) and b in found[1] for b in by)))):
        raise Refused(400, "bad_request")
    return out


def query(args: dict, namespaces: tuple, applications: tuple) -> str:
    """The PromQL of one `metric` question. Everything a run may write in it is a listed word or held to _WHERE_RE, which has no quote and no backslash."""
    scope, labels = _family(args["name"])
    where = dict(args["where"])

    def among(values) -> str:
        return "|".join(re.escape(v).replace("\\", "\\\\") for v in values)

    def match(label: str, value: str) -> str:
        return f'{label}=~"{".*".join(among([part]) for part in value.split("*"))}"'
    held, joined = [], ""
    if scope == "namespace":
        # Kubernetes' names have no wildcard here: one of the list, or all of the list. `exported_namespace` is there when the series is about another place than it says.
        named = where.pop("namespace", None)
        if named is not None and named not in namespaces:
            raise Refused(403, "not_on_the_list")
        held = [f'namespace=~"{among([named] if named else namespaces)}"', 'exported_namespace=""']
    elif scope == "application":
        held = [f'name=~"{among(applications)}"']
    elif scope == "exporter":
        # A machine also reports what its pods mount, by volume name: every company's (seen on 2026-12-22).
        held = [f'mountpoint!~"{NOT_A_MACHINES_MOUNT}"']
        name = where.pop("nodename", None)
        machines = f"node_uname_info{{{match('nodename', name)}}}" if name else "node_uname_info"
        joined = f" * on (instance) group_left (nodename) max by (instance, nodename) ({machines})"
    series = f"{args['name']}{{{', '.join(held + [match(k, v) for k, v in where.items()])}}}"
    value = f"{HOWS[args['how']].format(series, args['over_minutes'])}{joined}"
    kept = labels if args["by"] is None else args["by"]
    return f"{'topk' if args['order'] == 'top' else 'bottomk'}({MAX_SERIES + 1}, {args['sum']} by ({', '.join(kept)}) ({value}))"


def _series(raw: bytes) -> list:
    """Prometheus's answer to an instant query: [(labels, number)], or ValueError."""
    if len(raw) > PROMETHEUS_BYTES:
        raise ValueError("too large")
    data = json.loads(raw)
    if data["status"] != "success" or data["data"]["resultType"] != "vector":
        raise ValueError("not a vector")
    out = []
    for item in data["data"]["result"]:
        value = float(item["value"][1])
        if math.isfinite(value) and all(isinstance(v, str) for v in item["metric"].values()):
            value = float(f"{value:.12g}")
            out.append((item["metric"], int(value) if value.is_integer() and abs(value) < 2 ** 53 else value))
    return out


def _said(labels: dict, kept) -> dict:
    """The labels that may be said, each masked as a word of a log line is; a value
    of another shape is `other`. An alert's name is from the lab's own rules."""
    out = {}
    for key in kept:
        value = labels.get(key) or ""
        if not value:
            continue
        if not _LABEL_VALUE_RE.fullmatch(value):
            value = OTHER
        elif key != "alertname":
            [line], _ = labmask.again([f"is {value}"])
            value = line.removeprefix("is ")
        out[key] = value
    return out


def _stamp(value: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))


def _fits(out: dict, key: str) -> dict:
    """The answer in at most MAX_ANSWER_BYTES: the last items are left out, and it says so."""
    while out[key] and len(json.dumps(out)) > MAX_ANSWER_BYTES - 1024:
        out[key].pop()
        out["more"] = True
    return out


def metric(ask, config: LabReadConfig, args: dict) -> dict:
    """One metric's series, at most MAX_SERIES. `ask` is a query -> its answer's bytes."""
    found = _series(ask(query(args, config.namespaces, config.applications)))
    found.sort(key=lambda one: one[1], reverse=args["order"] == "top")
    kept = _family(args["name"])[1] if args["by"] is None else args["by"]
    a_time = args["how"] in ("now", "min", "max") and args["sum"] in ("min", "max") and _MOMENT_METRIC_RE.fullmatch(args["name"])
    return _fits({"series": [{"labels": _said(labels, kept), "value": value, **({"when": _stamp(value)} if a_time and 1e9 < value < 4e9 else {})}
                             for labels, value in found[:MAX_SERIES]], "more": len(found) > MAX_SERIES}, "series")


def alerts(ask, config: LabReadConfig, args: dict) -> dict:
    """The alerts that fire now, those about a listed place or application, and those
    about no namespace (the lab as a whole) by their name alone. The others are
    counted (`elsewhere`), never named. Whether somebody silenced one, only Alertmanager knows."""
    found, shown, elsewhere = _series(ask(FIRING)), [], 0
    machines = {labels.get("instance"): labels.get("nodename") for labels, _ in _series(ask(NODENAMES))} if any("instance" in labels for labels, _ in found) else {}
    for labels, since in sorted(found, key=lambda one: -one[1]):
        place = labels.get("namespace") or labels.get("exported_namespace") or ""
        if labels.get("exported_namespace", place) not in (place, ""):
            place = labels["exported_namespace"]
        application = labels.get("name", "") if place == "argocd" else ""
        if not place:
            kept = {k: labels[k] for k in ("alertname", "severity") if k in labels}
        elif place in config.namespaces or application in config.applications:
            # An alert about a Job or a Deployment carries the pod that exports its numbers, which is not in trouble.
            exporter = ("pod", "container") if labels.get("container") == "kube-state-metrics" and place != "monitoring" else ()
            kept = {**{k: v for k, v in labels.items() if k not in exporter and not (k == "mountpoint" and re.fullmatch(NOT_A_MACHINES_MOUNT, v))}, "nodename": labels.get("nodename") or machines.get(labels.get("instance")) or "", **({"application": application} if application else {})}
        else:
            elsewhere += 1
            continue
        shown.append({**_said(kept, (*ALERT_LABELS, "application")), "since": _stamp(since)})
    return _fits({"alerts": shown[:MAX_SERIES], "elsewhere": elsewhere, "more": len(shown) > MAX_SERIES}, "alerts")


def _lab_send(url: str, ca_file: str, token: str, body: bytes, seconds: float) -> tuple:
    """(status, the answer's bytes) of one question. TLS by the lab's own CA and
    no other, for the name in `url`; the whole of it ends in `seconds`."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=ca_file)
    return _bounded(url, "POST", "/v1/read", body, {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Connection": "close"},
                    MAX_ANSWER_BYTES, seconds, context)


def _prometheus_send(url: str, promql: str, seconds: float) -> tuple:
    """(status, the answer's bytes) of one instant query. Prometheus is told to stop before we do, so a heavy query does not go on without its reader."""
    asked = urllib.parse.urlencode({"query": promql, "timeout": f"{max(1, int(seconds) - 2)}s"}).encode()
    return _bounded(url, "POST", "/api/v1/query", asked, {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json", "Connection": "close"},
                    PROMETHEUS_BYTES, seconds)


def _bounded(url: str, method: str, path: str, body: bytes, headers: dict, most: int, seconds: float, context=None) -> tuple:
    """One request, over TLS with a context. No redirect is followed, and the whole of it ends in `seconds`."""
    parts = urllib.parse.urlsplit(url)
    end, stopped, held = time.monotonic() + seconds, threading.Event(), []
    port = parts.port or (443 if context is not None else 80)

    def stop() -> None:             # a socket's timeout is for each read; this is for all of them
        stopped.set()
        for sock in held:
            with contextlib.suppress(OSError):
                socket.socket.shutdown(sock, socket.SHUT_RDWR)
    timer = threading.Timer(seconds, stop)
    timer.daemon = True
    timer.start()
    connection = http.client.HTTPConnection(parts.hostname, port)
    try:
        plain = socket.create_connection((parts.hostname, port), timeout=seconds)
        connection.sock = plain if context is None else context.wrap_socket(plain, server_hostname=parts.hostname, do_handshake_on_connect=False)
        held.append(connection.sock)
        if stopped.is_set():
            raise TimeoutError
        if context is not None:
            connection.sock.do_handshake()
        connection.request(method, path, body, headers)
        answer, out = connection.getresponse(), bytearray()
        while len(out) <= most:
            part = answer.read1(65536)
            if not part:
                if answer.length:
                    raise ConnectionError("it ended early")
                break
            out += part
        if stopped.is_set() or time.monotonic() > end:
            raise TimeoutError
        return answer.status, bytes(out)
    except (OSError, ValueError, http.client.HTTPException):
        if stopped.is_set():
            raise TimeoutError from None
        raise
    finally:
        timer.cancel()
        connection.close()


@dataclass
class LabReads:
    """The configuration, the counts and the calls. No configuration: 404."""
    config: LabReadConfig | None = None
    control: str = ""               # the business's control repository, whose runs the grants are for
    feeds: object = None            # broker.Feeds
    events_app_dir: str = ""        # the read-only App of the business (docs/security.md, "The events App")
    token_file: str = "/var/run/secrets/lab-read/token"
    ca_file: str = "/lab-read-ca/ca.crt"
    log: object = None
    clock: object = time.time
    github: object = egress._github_send
    lab: object = _lab_send
    prometheus: object = _prometheus_send
    jwt: object = None              # egress.app_jwt; tests give a stand-in
    counts: Counts = field(default_factory=Counts)
    # Writes the counts to the state file now; True when the file has them. Without one no read is made: a restart would give every limit back.
    keep: object = None
    # (business, run) -> "" once the open web is closed for the rest of that run, on disk, and no proxy still sends out
    # anything of it; otherwise why not (egress.py `close_web`). None: no run reads the lab.
    close_web: object = None
    # Where a repository lives: (business, repository) -> "github", "forge", or None for not known (egress.py `home_of`). None: all on GitHub.
    home_of: object = None
    # The lab's own forge, asked for what lives or runs there, and GitHub never: (business, repository) -> is it private
    # (forgelogs.py), and (business, repository, run) -> is it running now (runchain.py `ForgeLook`). Each True, False, or
    # None when the forge did not say. Without the second no run on the forge reads the lab.
    forge_private: object = None
    forge_run: object = None
    _pods: dict = field(default_factory=dict)       # (ticket, namespace) -> (the pods the newest `pods` gave the lead, when, of which stop, its place in the order asked)
    _asked: int = 0
    _places: dict = field(default_factory=lambda: {caller: threading.BoundedSemaphore(AT_ONCE) for caller in ("lead", "run", "seat")})
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self, config: LabReadConfig, control: str) -> None:
        """Switch on for the configuration's business, whose control repository is `control`."""
        if config.repos[0].split("/", 1)[0] != control.split("/", 1)[0].lower():
            raise LabReadConfigError("lab-read `repos` are not the business's own")
        self.config, self.control = config, control

    # --- the callers ---

    def lead(self, business: str, body: bytes, remote: str = "") -> tuple:
        """One question of the lead's, about a ticket the newest feed offers it."""
        now, note = self.clock(), {"business": business, "caller": "lead"}
        if self.config is None or not self.config.lead or business != self.config.business:
            return 404, {"error": "not found"}

        def ask():
            op, args, ticket = _question(body, lead=True)
            note.update(self._about(op, args), ticket=ticket)
            feed = self._feed(now)
            repo, issue = _CARD_RE.fullmatch(ticket).groups()
            ticket_key, place = f"{repo.lower()}#{int(issue)}", (f"{repo.lower()}#{int(issue)}", args.get("namespace"))

            def offered(feed: dict) -> tuple:
                """The ticket's words and its stop's own mark, in this feed."""
                card = next((c for c in feed.get("for_unstick") or [] if isinstance(c, dict) and str(c.get("card")).lower() == ticket.lower()), None)
                if card is None:
                    raise Refused(403, "not_a_stopped_ticket")
                said, findings = [card.get(k) or "" for k in ("title", "text", "stop")], card.get("findings") or []
                if not isinstance(findings, list) or not all(isinstance(part, str) for part in (*said, *findings)):
                    raise Refused(503, "bad_feed")
                words = "\n".join((*said, *findings))
                if op != "apps" and not names(words, args["namespace"]):
                    raise Refused(403, "not_named")
                # Another stop of the same ticket, even in the same words: look again (`key` is its hour, `state` its pull request and comments).
                return words, hashlib.sha256(json.dumps([card.get(k) for k in ("key", "state", "stop", "starts")], default=str).encode()).hexdigest()
            words, stop = offered(feed)
            with self._lock:
                self._asked += 1
                asked = self._asked
                seen, at, of, _ = self._pods.get(place, ((), 0.0, "", 0))
                seen = seen if of == stop else ()
                if op == "log" and (args["pod"] not in seen or at <= now - PODS_SECONDS):
                    raise Refused(403, "not_a_pod_in_trouble")
            full = f"{self.control.split('/', 1)[0]}/{repo}"
            self._listed(full, feed)
            self._count(f"lead:{ticket_key}", op, now)
            self._private(full, now)

            def still() -> None:        # the feed may be another by now, and another `pods` may have answered
                newest = self._feed(self.clock())
                self._listed(full, newest)
                if offered(newest) != (words, stop):
                    raise Refused(403, "not_the_same_stop")
                with self._lock:
                    seen, at, of, _ = self._pods.get(place, ((), 0.0, "", 0))
                    if op == "log" and (args["pod"] not in seen or of != stop or at <= self.clock() - PODS_SECONDS):
                        raise Refused(403, "not_a_pod_in_trouble")
            out = self._read(op, args, f"{full}#{int(issue)}", note, still)
            if op == "apps":
                out["apps"] = [a for a in out["apps"] if names(words, a["name"])]
                out["more"] = out["more"] and bool(out["apps"])
            if op == "pods":
                sick = [p for p in out["pods"] if p["trouble"]]
                # Those in trouble come first: with a well one among them, `more` speaks of well ones only.
                out["pods"], out["more"] = sick, out["more"] and len(sick) == len(out["pods"])
                with self._lock:
                    self._pods = {k: v for k, v in self._pods.items() if v[1] > now - PODS_SECONDS}
                    if asked > self._pods.get(place, (0, 0, 0, 0))[3]:      # the newest question's answer alone: a pod that is well again is not on it
                        self._pods[place] = ({p["name"] for p in out["pods"]}, now, stop, asked)
            return out
        return self._answer(ask, note, remote)

    @property
    def run_ops(self) -> tuple:
        """What a run may ask here: without Prometheus in the configuration, no numbers."""
        return tuple(op for op in RUN_OPS if op not in NUMBERS or self.config.prometheus)

    def offered(self, business: str, repository: str, issue: int, purpose: str, room: str = "") -> tuple:
        """What a run on this work is told it may ask, () for none. Each read checks again, and more. `room`: the forge's
        repository the run is in, "" for a run on GitHub."""
        config = self.config
        if room and self.forge_run is None:
            return ()
        if config is None or not config.runs or business != config.business or not issue or purpose not in config.purposes or repository.lower() not in config.repos:
            return ()
        return self.run_ops

    def run(self, grant, body: bytes, remote: str = "") -> tuple:
        """One question of a ghost's run, about the ticket its grant names. The
        answer's third part is what the run's session is told of a read that was
        tried, or "" (a question refused before that is a line of the log only)."""
        now, note = self.clock(), {"business": grant.business, "caller": "run", "run_id": grant.run_id, "run_attempt": grant.run_attempt}
        repository, issue = getattr(grant, "repository", ""), getattr(grant, "issue", 0)
        if (self.config is None or not self.config.runs or grant.business != self.config.business or not repository or not issue
                or not getattr(grant, "run_purpose", "")):
            return 404, {"error": "not found"}, ""

        def ask():
            note["ticket"] = f"{repository.split('/', 1)[1]}#{issue}"
            if grant.run_purpose not in self.config.purposes:
                raise Refused(403, "not_a_tickets_run")
            op, args, _ = _question(body, lead=False, ops=self.run_ops)
            note.update(self._about(op, args))
            feed = self._feed(now)
            self._listed(repository, feed)
            if op == "metric":
                query(args, self.config.namespaces, self.config.applications)       # refused before anything is asked or counted
            self._count(f"run:{grant.run_id}", op, now)         # all its attempts: a run started again gets no more
            self._private(repository, now, grant)
            # Last, and before anything is asked of the lab: what the run learns now cannot leave in an address.
            held = self.close_web(grant.business, grant.run_id) if self.close_web is not None else "web_not_closed"
            if held:
                raise Refused(503, held)

            def still() -> None:
                self._listed(repository, self._feed(self.clock()))
                if grant.expires_at <= self.clock():
                    raise Refused(403, "the_grant_ended")
            return self._read(op, args, f"{repository}#{issue}", note, still)
        status, out = self._answer(ask, note, remote)
        return status, out, self._told(note, status, out) if note.get("tried") else ""

    def seat(self, business: str, op: str, args: dict) -> tuple:
        """One question of VECTOR's seat, which the session store checked and handed over. It is about no ticket."""
        note = {"business": business, "caller": "seat", "by": "coordinator"}
        if self.config is None or not self.config.seat or business != self.config.business:
            return 404, {"error": "not found", "reason": "not_on"}

        def ask():
            _question(json.dumps({"schema": 1, "op": op, "args": args}).encode(), lead=False)
            note.update(self._about(op, args))
            self._count(f"seat:{business}", op, self.clock())       # after the wait for a place
            return self._read(op, args, "seat", note, lambda: None)
        return self._answer(ask, note, "")

    # --- the checks ---

    @staticmethod
    def _about(op: str, args: dict) -> dict:
        about = {k: args[k] for k in ("namespace", "pod", "container", "previous", "since_minutes", "how", "over_minutes") if args.get(k)}
        if op in ("metric", "app"):         # under names of their own: a log line has a `name` already
            about["metric" if op == "metric" else "app"] = args["name"]
        if op == "metric" and args["where"].get("namespace"):
            about["namespace"] = args["where"]["namespace"]
        return {"op": op, **about}

    def _feed(self, now: float) -> dict:
        """The business's newest status feed, or Refused when it is too old to say what is stopped or which repositories are a website's."""
        try:
            [held] = json.loads(self.feeds.document(self.config.business))["feeds"]
            feed = held["feed"]
            ages = [now - calendar.timegm(time.strptime(at, "%Y-%m-%dT%H:%M:%SZ")) for at in (held["received_at"], feed["generated_at"])]
        except (ValueError, KeyError, TypeError):
            raise Refused(503, "no_feed") from None
        if not all(-300 <= age < FEED_SECONDS for age in ages):          # written lately, not only brought lately
            raise Refused(503, "old_feed")
        return feed

    def _listed(self, repository: str, feed: dict) -> None:
        """Refused unless the repository is on the list and, by this feed, no website's."""
        if repository.lower() not in self.config.repos:
            raise Refused(403, "repository_not_listed")
        sites = feed.get("site_repos")
        if not isinstance(sites, list) or not all(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", s) for s in sites):
            raise Refused(503, "sites_not_known")
        if repository.split("/", 1)[1].lower() in {s.lower() for s in sites}:
            raise Refused(403, "a_websites_repository")

    def _private(self, repository: str, now: float, grant=None) -> None:
        """Refused unless the repository is private now where it lives; and, with a run's grant, unless that run is in
        progress where it runs. Whichever of the two is on the lab's forge is asked there, and not at GitHub."""
        business = self.config.business
        home = self.home_of(business, repository) if self.home_of is not None else "github"
        if home == "forge":
            self._forge(self.forge_private, "not_private", business, repository)
        elif home != "github":
            raise Refused(503, "home_not_known")
        else:
            found = self._github(repository, f"/repos/{repository}", {"metadata": "read"}, now)
            if found.get("private") is not True or found.get("visibility") != "private" or str(found.get("full_name")).lower() != repository.lower():
                raise Refused(403, "not_private")
        if grant is not None and grant.room:
            self._forge(self.forge_run, "run_not_in_progress", business, grant.room, str(grant.run_id))
        elif grant is not None:
            if not re.fullmatch(r"[1-9][0-9]{0,19}", str(grant.run_id)) or not re.fullmatch(r"[1-9][0-9]{0,5}", str(grant.run_attempt)):
                raise Refused(403, "not_a_run")
            run = self._github(self.control, f"/repos/{self.control}/actions/runs/{grant.run_id}", READ_PERMISSIONS, now)
            if str(run.get("id")) != str(grant.run_id) or str(run.get("run_attempt")) != str(grant.run_attempt) or run.get("status") != "in_progress":
                raise Refused(403, "run_not_in_progress")

    @staticmethod
    def _forge(ask, no: str, *about) -> None:
        """One question to the lab's forge. Refused as `no` when it says no, and as a 503 when it does not say: not known is not yes."""
        said = ask(*about) if ask is not None else None
        if said is not True:
            raise Refused(403, no) if said is False else Refused(503, "forge_unavailable")

    def _github(self, repository: str, path: str, permissions: dict, now: float) -> dict:
        """One object of GitHub's, asked now with a token of the read-only App
        for that repository alone. Whatever goes wrong is a 503: not known is not private."""
        try:
            token = self._token(repository, permissions, now)
            status, raw = self.github("GET", egress.GITHUB_API + path, self._headers(token), None, GITHUB_SECONDS)
            if status in (401, 403):
                with self._lock:
                    self._tokens.clear()
            data = json.loads(raw, object_pairs_hook=_once) if status == 200 else None
        except (egress.MintError, OSError, ValueError, TypeError, KeyError, AttributeError):
            data = None
        if not isinstance(data, dict):
            raise Refused(503, "github_unavailable")
        return data

    _tokens: dict = field(default_factory=dict)     # (repository, permissions) -> (token, until)
    _installation: dict = field(default_factory=dict)

    @staticmethod
    def _headers(token: str) -> dict:
        return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json", "User-Agent": "agent-broker"}

    def _token(self, repository: str, permissions: dict, now: float) -> str:
        key = (repository.lower(), tuple(sorted(permissions)))
        with self._lock:
            held = self._tokens.get(key)
        if held is not None and held[1] - now > egress.TOKEN_MARGIN:
            return held[0]
        owner, name = repository.split("/", 1)
        files = [_file(f"{self.events_app_dir}/{self.config.business}/{n}") for n in ("github_app_id", "github_app_private_key")]
        if None in files or not re.fullmatch(rb"[0-9]{1,12}", files[0]):
            raise egress.MintError("no_app")
        signed = (self.jwt or egress.app_jwt)(files[0].decode(), files[1], now)
        number = self._installation.get(owner.lower())
        if number is None:
            status, raw = self.github("GET", f"{egress.GITHUB_API}/orgs/{owner}/installation", self._headers(signed), None, GITHUB_SECONDS)
            number = json.loads(raw).get("id") if status == 200 else None
            if type(number) is not int or not 0 < number < 10 ** 15:
                raise egress.MintError("not_installed")
            self._installation[owner.lower()] = number
        status, raw = self.github("POST", f"{egress.GITHUB_API}/app/installations/{number}/access_tokens", self._headers(signed),
                                  json.dumps({"repositories": [name], "permissions": permissions}, separators=(",", ":")).encode(), GITHUB_SECONDS)
        if status != 201:
            self._installation.clear()
            raise egress.MintError(f"github_{status}")
        answer, token, until = egress.read_token_answer(raw)
        given = answer.get("permissions") or {}
        if [str(r.get("name")).lower() for r in answer.get("repositories") or []] != [name.lower()] or any(
                v != "read" or k not in {*permissions, "metadata"} for k, v in given.items()):
            raise egress.MintError("other_token")
        with self._lock:
            self._tokens[key] = (token, until)
        return token

    # --- the read ---

    def _count(self, who: str, op: str, now: float) -> None:
        """Count the read, or Refused past a limit: before GitHub is asked, so
        that a loop ends there too. One that then fails stays counted."""
        past = self.counts.take(who, op == "log", now)
        if past:
            raise Refused(503 if past == "counts_lost" else 429, past)
        if self.keep is None or not self.keep():
            raise Refused(503, "not_counted")

    def _read(self, op: str, args: dict, ticket: str, note: dict, still) -> dict:
        note["tried"] = True
        if op in NUMBERS:
            return self._numbers(op, args, still)
        token = _file(self.token_file)
        if token is None:
            raise Refused(503, "no_token")
        still()
        try:
            status, raw = self.lab(self.config.url, self.ca_file, token.decode("ascii"),
                                   json.dumps({"schema": 1, "op": op, "args": args, "for": ticket}, separators=(",", ":")).encode(), CALL_SECONDS)
        except TimeoutError:
            raise Refused(504, "lab_slow") from None
        except (OSError, ValueError, http.client.HTTPException):
            raise Refused(503, "lab_unavailable") from None
        if status != 200:
            raise Refused({400: 400, 403: 403, 404: 404, 504: 504}.get(status, 503), {400: "lab_bad_request", 403: "not_on_the_list", 404: "lab_not_found",
                                                                                      504: "lab_slow"}.get(status, "lab_unavailable"))
        still()
        try:
            return shaped(op, raw)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise Refused(503, "lab_bad_answer") from None

    def _numbers(self, op: str, args: dict, still) -> dict:
        """`metric` or `alerts`, from Prometheus. It needs no login; the broker's NetworkPolicy lets it there (docs/shift-doctor.md)."""
        end = time.monotonic() + PROMETHEUS_SECONDS

        def ask(promql: str) -> bytes:
            if (left := end - time.monotonic()) <= 1:
                raise TimeoutError
            status, raw = self.prometheus(self.config.prometheus, promql, left)
            if status in (422, 503):            # Prometheus's own words for "it took too long or too much"
                raise TimeoutError
            if status != 200:
                raise ConnectionError(f"status {status}")
            return raw
        still()
        try:
            out = (metric if op == "metric" else alerts)(ask, self.config, args)
        except TimeoutError:
            raise Refused(504, "lab_slow") from None
        except (OSError, http.client.HTTPException):
            raise Refused(503, "lab_unavailable") from None
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
            raise Refused(503, "lab_bad_answer") from None
        still()
        return out

    def _answer(self, ask, note: dict, remote: str) -> tuple:
        began, place = time.monotonic(), False
        try:
            # The seat asks several at once and has a thread for each: it waits for its place. The others are told.
            place = self._places[note["caller"]].acquire(timeout=SEAT_WAIT_SECONDS) if note["caller"] == "seat" else self._places[note["caller"]].acquire(blocking=False)
            if not place:
                raise Refused(503, "busy")
            out = ask()
            status, reason = 200, "ok"
            if "lines" in out:
                note.update(lines=len(out["lines"]), bytes=sum(len(line.encode("utf-8", "replace")) + 1 for line in out["lines"]), masked=out["masked"])
            else:
                note["items"] = len(next(v for v in out.values() if isinstance(v, list)))
        except Refused as refused:
            status, reason, out = refused.status, refused.reason, {"error": {404: "not found", 429: "too many", 503: "unavailable", 504: "too slow"}.get(
                refused.status, "bad_request" if refused.status == 400 else "forbidden"), "reason": refused.reason}
        finally:
            if place:
                self._places[note["caller"]].release()
        self.log(event="lab_read", remote=remote, status=status, result=reason, seconds=round(time.monotonic() - began, 2), **{k: v for k, v in note.items() if k != "tried"})
        return status, out

    @staticmethod
    def _told(note: dict, status: int, out: dict) -> str:
        """The one line in the run's session: what it looked at, never what it saw."""
        where = " ".join(filter(None, (note.get("metric"), note.get("app"), note.get("namespace"), note.get("pod"), note.get("container"))))
        what = f"Lab read for {note['ticket']}: {note['op']}{' of ' + where if where else ''}"
        if status != 200:
            return f"{what}. Not answered ({out['reason']})."
        if note["op"] == "log":
            return f"{what}. {note['lines']} lines, {note['bytes']} bytes, {note['masked']} masked."
        return f"{what}. {note['items']} found."


def _file(path: str, limit: int = 8192) -> bytes | None:
    try:
        with open(path, "rb") as handle:
            raw = handle.read(limit + 1).strip()
    except OSError:
        return None
    return raw if 0 < len(raw) <= limit else None
