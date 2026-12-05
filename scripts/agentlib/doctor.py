"""The shift doctor's checks (docs/shift-doctor.md).

Plain functions of the data one run collected: GitHub's records (gathered by
scripts/doctor.py in the schedule's prepare job) and the lab's numbers (the
account broker's `POST /v1/observe`, in its observe job). No network, no
clock of their own (the collection's `taken_at` is "now"), no model: the same
input gives the same findings, so the file job can work them out again from
the same handed-over files and act on its own result, never on anything the
model's job wrote.

Every finding has a stable `key` (for repeats), a `fingerprint` of the facts
that matter (a change re-reports it), its evidence, and exactly one action:

    rerun    rerun the run's failed jobs, once (a known infrastructure flake)
    rearm    switch a scheduled workflow of the control repository back on,
             after GitHub switched it off for inactivity (never one a person
             switched off)
    pr       a ticket with the start label: a coding ghost opens the pull
             request the normal way (reviewers, merge when green)
    ticket   a ticket without it: a person decides
    none     reported only

Standard library only.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from . import quiet  # the rule every scheduled job shares: free when nothing moved
from . import verdict as verdict_mod
from . import copilot as copilot_mod
from .media import RESHOOT_BRANCH

__all__ = ["Finding", "FLAKE_SIGNATURES", "LAB_QUERIES", "OPTIONAL_LAB_QUERIES", "parse_business_lanes", "check_failed_runners", "check_listeners", "BUSINESS_DIR", "run_checks", "check_lanes", "check_stuck", "check_flakes", "check_stranded", "check_pins",
           "check_argo", "check_outages", "check_tags", "check_channel", "check_egress", "check_failed_workloads", "check_workflows", "check_credentials", "check_gcp", "check_spend", "check_copilot", "check_media", "check_arch", "flake_signature", "extract_digest", "pin_safety", "scheduling_hints", "node_archs", "parse_platforms", "parse_lanes", "parse_pins", "lane_stats", "update_state", "plan_readings", "runner_sizes", "render_receipt",
           "render_issue", "render_report", "PUBLIC_SAFE", "check_paid_runners", "PAID_RUNNER_PREFIXES", "check_unpublished", "publishing", "PUBLISHING", "RUNNER_STOPPED", "ARC_RUNNER_SHAPE", "lab_runner", "runner_stopped", "recent_preempted", "check_mirrors", "STATE_START", "STATE_END", "read_state", "TITLE_PREFIX",
           "check_ci_gap", "check_silent_schedules", "check_tick_gaps", "workflow_triggers", "workflow_jobs", "ci_gaps", "runs_on_push", "runs_on_pull_requests",
           "findings_digest", "write_up_due", "CONTROL_REPO_CHECKS", "WRITE_UP_HOURS", "check_github_cost", "github_cost_state",
           "check_cards_waiting_on_nobody", "flow_lines", "flow_summary", "check_stalled_pulls", "check_silent_waits", "stalled_count",
           "STALL_NO_CHECKS_MINUTES"]

GIB = 1024 ** 3
TITLE_PREFIX = "Shift doctor: "
# Checks whose findings carry only the repository's own facts (its pull
# requests, runs, releases): the only ones that may file in a public one.
PUBLIC_SAFE = ("stranded", "flakes", "tags", "channel", "workflows", "media", "ci_gap", "unpublished")
# Checks whose findings are about the control repository itself, and file
# their tickets there (it is never in scope for agents).
CONTROL_REPO_CHECKS = ("cards_waiting_on_nobody", "mirrors", "arch", "silent_schedules", "paid_runners", "same_family", "sandbox", "copilot", "watchdog", "friction", "skill_blocks",
                       "decision_records", "review_rules", "github_cost", "skill_use", "house_rules", "broker_restarts", "silent_waits")

# Lanes (the lab repository's docs/ci-runners.md, "Growing").
LANE_MIN_JOBS = 10
LANE_P50_MINUTES = 5.0
LANE_P90_MINUTES = 20.0
LANE_SETTLE_MINUTES = 10          # Argo applies a change to values.yaml within this
IDLE_CPU_AVG = 0.50
IDLE_CPU_P95 = 0.85
MEM_FLOOR_GIB = 10.0              # 4 GiB floor + 6 GiB service-restart transient (2026-10-28)
PENDING_LIMIT_MINUTES = 15
MAX_ADD_SLOTS = 2
# Stuck queues.
STUCK_MIN_MINUTES = 30.0
STUCK_TIMES_P90 = 3.0
# Rollouts.
PIN_LAG_HOURS = 2.0
ARGO_BAD_SHARE = 0.95
RC_STALE_DAYS = 3.0
STRANDED_FOUND_SHARE = 0.9
MAX_RERUNS = 5
# Outages: more than this many minutes of the last 15.
OUTAGE_MINUTES = 10
ARCHS = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
# Credentials (the broker's `credentials` block): warn this many days before
# one expires, and on any refusal in the last day.
CREDENTIAL_WARN_DAYS = 7
CREDENTIAL_REFUSAL_HOURS = 24
_CREDENTIAL_NAME = re.compile(r"[a-z][a-z0-9_]{0,40}")
_CREDENTIAL_WORD = re.compile(r"[a-z0-9_]{1,40}")
# What a person does about each service's credential (never a value: the
# finding carries names, dates and the broker's reason words only).
CREDENTIAL_HOW = {
    "claude": "Make a new setup token on a machine signed in to that subscription (`claude setup-token`) and store it with "
              "`python3 scripts/add_account.py <business> <n>` (docs/accounts.md), which also records when it was issued.",
    "plane": "Make a new API token for the bot member in Plane, put it in the lab's secret store where the broker reads it "
             "(docs/plane.md), and its expiry beside it as `plane_token_expires`.",
    "linear": "Check the workspace's OAuth app (or the personal key) in Linear's settings, API, and put the new client secret or key in "
              "the lab's secret store where the broker reads it (docs/linear.md), with its expiry beside it if it has one.",
}

# The lab's numbers the doctor reads, by the names the lab repository's broker
# configuration gives its Prometheus queries (helm/agent-broker `observe`).
# Each is an instant vector; the labels each one keeps are listed.
LAB_QUERIES = {
    "node_cpu_busy_avg_24h": ("nodename",),
    "node_cpu_busy_p95_24h": ("nodename",),
    "node_mem_available_min_24h": ("nodename",),
    "node_mem_available_min_7d": ("nodename",),
    "runner_nodes_24h": ("namespace", "node"),
    "runner_pod_peak_working_set_7d": ("namespace",),
    "runner_pods_running_peak_24h": ("namespace",),
    "runner_unschedulable_minutes_24h": ("namespace",),
    "runner_pods_unschedulable_now": ("namespace",),
    "argocd_apps": ("name", "sync_status", "health_status"),
    "argocd_app_status_samples_45m": ("name", "sync_status", "health_status"),
    # Which architecture each Kubernetes node is (node_uname_info's `machine`).
    "node_arch": ("nodename", "machine"),
    # Minutes of the last 15 a Deployment that wants replicas had none
    # available; minutes a pod's container waited on a bad reason.
    "deploy_unavailable_minutes_15m": ("namespace", "deployment"),
    "pods_waiting_bad_minutes_15m": ("namespace", "pod", "reason"),
    # The lanes' egress proxies: what they refused in the last hour that was
    # not a self-check, the enforce preview or a refusal by design (the
    # lab's helm/egress-proxy `expected`): value = how many times.
    "egress_refusals_1h": ("lane", "decision", "reason", "host", "who"),
    # Workloads that failed and stayed failed: Failed pods older than an
    # hour (value: age in seconds) with their owner and their reason, and per
    # CronJob its jobs' creation times, which jobs failed and its last success.
    "failed_pods_1h": ("namespace", "pod", "owner_kind", "owner_name"),
    "failed_pod_reasons": ("namespace", "pod", "reason"),
    "cronjob_jobs_created": ("namespace", "owner_name", "job_name"),
    "jobs_failed": ("namespace", "job_name"),
    "cronjob_last_success": ("namespace", "cronjob"),
    # The business lanes (the lab's helm/business): per runner pool, keyed
    # by namespace AND pool (the scale set's name; a business's pools share
    # one namespace). Pod-level memory: a lane pod runs in a Kata VM, which
    # has only the pod's series, the whole machine.
    "lane_unschedulable_minutes_24h": ("namespace", "pool"),
    "lane_pods_unschedulable_now": ("namespace", "pool"),
    "lane_pod_peak_working_set_7d": ("namespace", "pool"),
    "lane_pods_running_peak_24h": ("namespace", "pool"),
    # Memory requested on each node over its allocatable (app containers,
    # sidecars and pod overhead, as the scheduler counts them).
    "node_memory_requested_ratio": ("node",),
}
# Queries a newer lab's broker answers: read when they are there, never
# reported missing (a lab without them is not broken). Pools holding Failed
# runners (ARC's metrics): gha_controller_failed_ephemeral_runners.
OPTIONAL_LAB_QUERIES = {
    "lane_failed_runners": ("namespace", "name"),
    # The lab's CI pools (helm/arc-runners; ARC's listener metrics, assigned
    # less running), by namespace and pool (the scale set's name): jobs
    # waiting for a runner now (only pools above 0), the pools that had one
    # waiting at every minute of the last 15 (the lab's `CIJobsQueued` alarm;
    # value = the fewest waiting then), and minutes in 24 h with one waiting.
    "ci_jobs_waiting_now": ("namespace", "pool"),
    "ci_jobs_queued_15m": ("namespace", "pool"),
    "ci_jobs_waiting_minutes_24h": ("namespace", "pool"),
    # CI runner pods the scheduler preempted in 24 h (the business lanes take
    # a full node's room from them): one number, no labels.
    "ci_runners_preempted_24h": (),
    # How many listener pods each pool had in the last 10 minutes (ARC's pod
    # in arc-systems, `<pool>-<hash>-listener`; one when healthy, each pod
    # made again is another), by pool: every pool of every business and CI. A listener that names a
    # runner set which no longer exists fails at once and is remade every few
    # seconds, and no runner of that pool ever starts (2026-11-30, the
    # sandbox's timer pool: 143 times in ten minutes).
    "lane_listener_remade_10m": ("pool",),
    # Minutes in the last 10 with no ready listener, by pool, of listeners
    # that exist (their config Secret; a pool removed on purpose is never
    # counted): a pod gone, Pending or failing, as after a node restart.
    # The lab's RunnerListenerNotReady alarm is the same test in minutes.
    "lane_listener_unready_minutes_10m": ("pool",),
    # The owner's Copilot plan through the gateway (docs/copilot.md): credits
    # used this calendar month (UTC), by gateway route and key. LiteLLM prices
    # each request with GitHub's published per-token rates; the lab's query
    # sums its spend counter hour by hour since the month began and turns
    # dollars into credits (100 a dollar). An estimate: not GitHub's meter.
    "copilot_credits_month": ("requested_model", "api_key_alias"),
}
# A listener remade this many times in ten minutes is stuck, not restarting.
LISTENER_REMADE_LIMIT = 5
# A listener with no ready pod for this many of the last ten minutes is down.
LISTENER_UNREADY_MINUTES = 5
# A node whose memory requests are at least this share of its allocatable
# is full: a pod that does not fit waits Pending, and more slots only queue.
NODE_FULL_RATIO = 0.95
# helm/business/values.yaml's defaults, for a pool whose file leaves
# maxRunners out; the timer pool is one pod, fixed by the chart.
BUSINESS_POOL_DEFAULTS = {"runners": 3, "timer": 1, "shell": 2}
BUSINESS_DIR = "helm/business/businesses"

# A CI job whose lab runner was stopped (preempted for ghost work, evicted,
# or its node went down): GitHub writes one of these lines as the runner's own
# `##[error]` line in the job's log (and sometimes as an annotation; often the
# annotation only says "The operation was canceled.") only when the runner
# process itself was stopped, never for a test or build failure. Such a job is
# re-run once by itself (`check_flakes`), only on a runner of the lab's CI
# lanes: an ARC runner pod's name, `<scale set>-<5>-runner-<5>`, whose scale
# set is a CI lane's label. The product repositories' own re-run workflow does
# the same within a minute; the doctor is the backstop.
RUNNER_STOPPED = ("The runner has received a shutdown signal", "lost communication with the server")
_RUNNER_STOPPED_LINE = re.compile(r"^(?:\S+Z )?##\[error\](.*(?:The runner has received a shutdown signal|lost communication with the server).*)$", re.M)
ARC_RUNNER_SHAPE = _ARC_RUNNER = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]*)-[a-z0-9]{5}-runner-[a-z0-9]{5}$")

# Known infrastructure flakes: (id, what it is, pattern). A failed job counts
# as a flake only when its log matches one of these; the run is rerun only
# when every failed job of it does.
FLAKE_SIGNATURES = (
    ("gradle-transform", "Gradle could not transform a dependency (nativeruntime-dist-compat)",
     re.compile(r"Failed to transform [^\n]*nativeruntime-dist-compat")),
    ("self-suppression", "Gradle's \"Self-suppression not permitted\" during the release bundle",
     re.compile(r"Self-suppression not permitted")),
    ("apt-mirror", "an apt mirror timed out or could not be reached",
     re.compile(r"(?:Failed to fetch|Could not connect to|Unable to connect to)[^\n]*(?:archive|security|ports|mirror|deb)[^\n]*"
                r"(?:timed out|Connection timed out|Connection failed|Temporary failure resolving|Could not resolve)"
                r"|E: Unable to fetch some archives[^\n]*|Could not connect to [^\n]*\(?[0-9.]+\)?[^\n]*connection timed out", re.I)),
    ("runner-lost", "the runner lost contact with GitHub (often an OOM kill of the runner pod)",
     # the runner's own error line only: a test that prints the words is not it
     re.compile(r"##\[error\][^\n]*(?:lost communication with the server|The runner has received a shutdown signal)")),
    ("registry-timeout", "the container registry timed out or refused for a moment",
     re.compile(r"(?:Error response from daemon|failed to (?:do request|resolve|copy|fetch))[^\n]*"
                r"(?:TLS handshake timeout|i/o timeout|context deadline exceeded|502 Bad Gateway|503 Service Unavailable|toomanyrequests)", re.I)),
    ("git-fetch", "fetching from GitHub failed for a moment",
     re.compile(r"(?:fatal: unable to access 'https://github\.com/[^\n]*': (?:Could not resolve host|Failed to connect|"
                r"The requested URL returned error: 5\d\d|Recv failure|gnutls_handshake))|(?:error: RPC failed; [^\n]*(?:curl 56|HTTP/2 stream))", re.I)),
    ("npm-network", "npm lost the registry for a moment",
     re.compile(r"npm (?:ERR!|error) (?:code|errno) (?:ECONNRESET|ETIMEDOUT|EAI_AGAIN|ENOTFOUND)")),
    # A segmentation fault can be transient (tests/run_suite.sh runs a suite once more itself; this is the
    # backstop for any other job that dies the same way).
    ("segfault", "the job's process crashed (exit 139, a segmentation fault)",
     re.compile(r"##\[error\]Process completed with exit code 139\.")),
)


@dataclass
class Finding:
    key: str
    check: str
    severity: str            # block | slow | info
    title: str               # one line; with TITLE_PREFIX, the ticket's title
    summary: str             # one line with the numbers
    evidence: list = field(default_factory=list)
    action: str = "none"     # rerun | pr | ticket | dispatch | open_pr | none
    repo: str = ""           # where the action goes
    facts: dict = field(default_factory=dict)  # what the fingerprint is made of
    ticket_body: str = ""
    rerun: dict = field(default_factory=dict)  # {"repo", "run_id"}
    # `dispatch`: a repository's workflow to start, {"repo", "workflow", "ref",
    # "inputs"}; `open_pr`: a pull request to open from a branch a workflow
    # pushed, {"repo", "head", "base", "sha", "title", "body"} (media
    # re-shoots, docs/media-keeper.md).
    dispatch: dict = field(default_factory=dict)
    pull: dict = field(default_factory=dict)
    # A decision-ready ticket (docs/ticket-style.md): its title exactly as
    # filed, with no "Shift doctor:" in front; '' for the doctor's usual
    # titles.
    ticket_title: str = ""
    # Whose desk the ticket lands on (agentlib/triage.py LANES), when the
    # business has triage: the file job asks triage with the ticket's kind
    # and files it with that lane's label and first section. '' for none.
    lane: str = ""
    kind: str = ""
    paths: list = field(default_factory=list)
    # `rearm`: the control repository's workflow to switch back on.
    rearm: dict = field(default_factory=dict)  # {"workflow_id", "path"}

    @property
    def fingerprint(self) -> str:
        raw = json.dumps({"action": self.action, "repo": self.repo, **self.facts}, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def as_dict(self) -> dict:
        out = asdict(self)
        out["fingerprint"] = self.fingerprint
        return out


# ------------------------------------------------------------------ helpers

def parse_time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.strptime(value.replace("Z", "+00:00")[:25], "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc)
    except ValueError:
        return None


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def minutes(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 60.0


def quantile(values: list, q: float) -> float:
    """Nearest-rank quantile; 0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(round(q * (len(ordered) - 1)))))
    return ordered[index]


def gib(value) -> str:
    return f"{value / GIB:.1f} GiB" if isinstance(value, (int, float)) else "unknown"


def pct(value) -> str:
    return f"{value * 100:.0f}%" if isinstance(value, (int, float)) else "unknown"


def lab_series(lab: dict | None, name: str) -> list | None:
    """The series of one named lab query, or None when the lab could not be
    read or the query failed."""
    if not isinstance(lab, dict):
        return None
    result = (lab.get("results") or {}).get(name)
    if not isinstance(result, dict) or result.get("status") != "ok" or not isinstance(result.get("series"), list):
        return None
    return [s for s in result["series"] if isinstance(s, dict) and isinstance(s.get("labels"), dict) and isinstance(s.get("value"), (int, float))]


def lab_map(lab: dict | None, name: str, label: str) -> dict | None:
    series = lab_series(lab, name)
    if series is None:
        return None
    return {str(s["labels"].get(label)): float(s["value"]) for s in series if s["labels"].get(label) is not None}


def pool_map(lab: dict | None, name: str, label: str = "pool") -> dict | None:
    """A business-lane query by (namespace, pool): never by namespace alone,
    which would merge a business's pools."""
    series = lab_series(lab, name)
    if series is None:
        return None
    return {(str(s["labels"].get("namespace")), str(s["labels"].get(label))): float(s["value"]) for s in series
            if s["labels"].get("namespace") is not None and s["labels"].get(label) is not None}


# ------------------------------------------------------------- lanes, queues

_TOP_KEY = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]*):\s*(?:#.*)?$")
_ANCHOR_HOST = re.compile(r"^\s*([A-Za-z0-9_-]+):\s*&([A-Za-z0-9_-]+)\s*$")


_BUSINESS_KEY = re.compile(r"^  (name|runnerScaleSetName|maxRunners|enabled):\s*\"?([A-Za-z0-9_-]+)\"?\s*(?:#.*)?$")


def parse_business_lanes(text: str, path: str) -> list[dict]:
    """The runner pools of one business of the lab repository
    (`helm/business/businesses/<name>.yaml`): `runners` always, `timer` and
    `shell` when `enabled: true`. Each with its label (`runnerScaleSetName`,
    which is also the `pool` of the lab's `lane_*` queries), its namespace
    (`business-<business.name>`), `maxRunners` (the chart's default when
    the file leaves it out; the timer's is fixed at one) and the line it is
    on. A line scanner for the file's top-level blocks and their two-space
    keys: the files hold lists of mappings and flow mappings further in,
    which no part of this needs."""
    blocks: dict[str, dict] = {}
    current = None
    for number, line in enumerate(text.splitlines(), start=1):
        top = _TOP_KEY.match(line)
        if top:
            current = blocks.setdefault(top.group(1), {})
            continue
        match = _BUSINESS_KEY.match(line) if current is not None else None
        if match and match.group(1) not in current:
            current[match.group(1)] = (match.group(2), number)
    name = (blocks.get("business") or {}).get("name", ("", 0))[0]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", name):
        return []
    lanes = []
    for pool in ("runners", "timer", "shell"):
        block = blocks.get(pool)
        if not block or "runnerScaleSetName" not in block or (pool != "runners" and block.get("enabled", ("",))[0] != "true"):
            continue
        label, label_line = block["runnerScaleSetName"]
        given = block.get("maxRunners")
        if pool == "timer":
            given = None
        maximum = int(given[0]) if given and given[0].isdigit() else BUSINESS_POOL_DEFAULTS[pool]
        lanes.append({"label": label, "namespace": f"business-{name}", "max_runners": maximum, "line": given[1] if given else label_line, "file": path,
                      "pool": label, "business": name, "kind": pool, "default_max": not given})
    return lanes


def parse_lanes(text: str, path: str = "helm/arc-runners/values.yaml") -> list[dict]:
    """The runner scale sets of the lab repository's arc-runners values: for each, its
    label (`runnerScaleSetName`), namespace (`namespaceOverride`, else
    `arc-runners`), `maxRunners` and the line it is on. A line scanner for
    that file's own shape: top-level keys, two-space keys under them."""
    lanes = []
    current = None
    for number, line in enumerate(text.splitlines(), start=1):
        top = _TOP_KEY.match(line)
        if top:
            if current and current.get("label"):
                lanes.append(current)
            current = {"key": top.group(1), "namespace": "arc-runners", "file": path}
            continue
        if current is None:
            continue
        match = re.match(r"^  (runnerScaleSetName|namespaceOverride|maxRunners|minRunners):\s*\"?([A-Za-z0-9_-]+)\"?\s*(?:#.*)?$", line)
        if not match:
            continue
        name, value = match.groups()
        if name == "runnerScaleSetName":
            current["label"] = value
        elif name == "namespaceOverride":
            current["namespace"] = value
        elif name == "maxRunners" and value.isdigit():
            current["max_runners"] = int(value)
            current["line"] = number
    if current and current.get("label"):
        lanes.append(current)
    return [{k: v for k, v in lane.items() if k != "key"} for lane in lanes if "max_runners" in lane]


def lane_stats(jobs: list, label: str, since: datetime | None = None) -> dict:
    """Waits (minutes, created to started) of the jobs that ran on a label,
    from GitHub's job records; jobs created before `since` are left out."""
    waits = []
    for job in jobs:
        if label not in (job.get("labels") or []) or not job.get("runner_name"):
            continue
        created, started = parse_time(job.get("created_at")), parse_time(job.get("started_at"))
        if not created or not started or started < created:
            continue
        if since and created < since:
            continue
        waits.append(minutes(created, started))
    return {"jobs": len(waits), "p50": round(quantile(waits, 0.5), 1), "p90": round(quantile(waits, 0.9), 1), "max": round(max(waits), 1) if waits else 0.0}


def _lane_node(lab, namespace: str) -> str | None:
    series = lab_series(lab, "runner_nodes_24h")
    if not series:
        return None
    nodes = sorted({str(s["labels"].get("node")) for s in series if s["labels"].get("namespace") == namespace and s["labels"].get("node")})
    return nodes[0] if len(nodes) == 1 else None


def _business_node(lab) -> str | None:
    """The node the business lanes run on: they share the CI runners' node
    (the lab's docs/business-lanes.md), so the one node every CI lane ran
    on in the window; None when there is not exactly one."""
    series = lab_series(lab, "runner_nodes_24h")
    if not series:
        return None
    nodes = {str(s["labels"].get("node")) for s in series if s["labels"].get("node")}
    return nodes.pop() if len(nodes) == 1 else None


def _lane_numbers(lab, lane: dict) -> tuple:
    """(node, peak working set, most running at once, minutes unschedulable)
    of a lane over the window. A CI lane by its namespace (`runner_*`); a
    business pool by (namespace, pool) (`lane_*`, pod level). The minutes
    are 0 when the query answered and named nothing, None when it did not
    answer."""
    namespace = lane["namespace"]
    if lane.get("pool"):
        key = (namespace, lane["pool"])
        pending_all = pool_map(lab, "lane_unschedulable_minutes_24h")
        return (_business_node(lab), (pool_map(lab, "lane_pod_peak_working_set_7d") or {}).get(key), (pool_map(lab, "lane_pods_running_peak_24h") or {}).get(key),
                pending_all.get(key, 0.0) if pending_all is not None else None)
    pending_all = lab_map(lab, "runner_unschedulable_minutes_24h", "namespace")
    return (_lane_node(lab, namespace), (lab_map(lab, "runner_pod_peak_working_set_7d", "namespace") or {}).get(namespace),
            (lab_map(lab, "runner_pods_running_peak_24h", "namespace") or {}).get(namespace), pending_all.get(namespace, 0.0) if pending_all is not None else None)


def check_lanes(github: dict, lab: dict | None) -> list[Finding]:
    """CI lanes (the lab's helm/arc-runners) and business pools (its
    helm/business: `pool` on the lane) that keep jobs waiting, with what the
    lab says about their node and their pods."""
    lab_repo = github.get("lab_repo") or ""
    now = parse_time(github.get("taken_at"))
    lanes = github.get("lanes") or []
    jobs = github.get("jobs") or []
    window = github.get("window_hours", 24)
    ratios = lab_map(lab, "node_memory_requested_ratio", "node") or {}
    out = []
    for lane in lanes:
        label, namespace, current = lane["label"], lane["namespace"], lane["max_runners"]
        business = bool(lane.get("pool"))
        changed = parse_time(lane.get("changed_at") or github.get("lanes_changed_at"))
        since = changed + timedelta(minutes=LANE_SETTLE_MINUTES) if changed else None
        full = lane_stats(jobs, label)
        stats = lane_stats(jobs, label, since)
        if stats["jobs"] < LANE_MIN_JOBS or (stats["p50"] < LANE_P50_MINUTES and stats["p90"] < LANE_P90_MINUTES):
            continue
        measured = f"{stats['jobs']} jobs waited median {stats['p50']} min, p90 {stats['p90']}, longest {stats['max']}"
        if since and now and since > now - timedelta(hours=window):
            measured += (f" (since `{lane['file'].rsplit('/', 1)[-1]}` last changed, {iso(changed)}; {full['jobs']} jobs over {window} h: "
                         f"median {full['p50']}, p90 {full['p90']})")
        else:
            measured += f" over {window} h"
        where = f"`{lane['file']}:{lane.get('line', '?')}`" + (" (the chart's default: the file names none)" if lane.get("default_max") else "")
        evidence = [f"`{label}` (namespace `{namespace}`{', the ' + lane['kind'] + ' pool of business ' + lane['business'] if business else ''}, "
                    f"maxRunners {current} at {where}): {measured}." + ("" if business else _ci_queue_line(lab, namespace, label))]
        facts = {"label": label, "max_runners": current}
        node, peak, running, pending = _lane_numbers(lab, lane)
        cpu_avg = (lab_map(lab, "node_cpu_busy_avg_24h", "nodename") or {}).get(node or "")
        cpu_p95 = (lab_map(lab, "node_cpu_busy_p95_24h", "nodename") or {}).get(node or "")
        mem_24h = (lab_map(lab, "node_mem_available_min_24h", "nodename") or {}).get(node or "")
        mem_7d = (lab_map(lab, "node_mem_available_min_7d", "nodename") or {}).get(node or "")
        ratio = ratios.get(node or "")
        title = f"`{label}` keeps jobs waiting"
        # The node's memory requests are full: more slots would only queue
        # pods. Whatever else is known, that is a person's decision.
        node_full = ratio is not None and ratio >= NODE_FULL_RATIO
        if node_full or (pending is not None and pending > PENDING_LIMIT_MINUTES):
            if pending is not None and pending > PENDING_LIMIT_MINUTES:
                evidence.append(f"A pod of the lane could not be scheduled for {int(pending)} minutes: the node's memory requests are full, so a higher maxRunners would only queue pods. "
                                "The lane needs memory (another node, or smaller pods), not slots.")
            if node_full:
                evidence.append(f"Node `{node}`: memory requests are at {pct(ratio)} of its allocatable (full at {pct(NODE_FULL_RATIO)}), so a pod that does not fit waits Pending: "
                                f"{node} needs memory, or the pods must shrink. A higher maxRunners would only queue pods.")
            out.append(Finding(f"lanes:{label}", "lanes", "slow", title, measured, evidence, "ticket", lab_repo, {**facts, "why": "pending"},
                               _lane_ticket(label, lane, evidence, "Decide where the memory comes from; a higher maxRunners alone will not help.")))
            continue
        if node is None or None in (cpu_avg, cpu_p95, mem_7d, peak):
            evidence.append("The lab's numbers for this lane's node could not be read, so there is no evidence about its hardware.")
            out.append(Finding(f"lanes:{label}", "lanes", "slow", title, measured, evidence, "ticket", lab_repo, facts,
                               _lane_ticket(label, lane, evidence, "Find out why, with the node's CPU and memory, before changing the lane.")))
            continue
        evidence.append(f"Node `{node}`, {window} h: CPU average {pct(cpu_avg)}, p95 {pct(cpu_p95)}; MemAvailable minimum {gib(mem_24h)} (24 h), "
                        f"{gib(mem_7d)} (7 days)" + (f"; memory requested {pct(ratio)} of allocatable" if ratio is not None else "") + ". "
                        f"Lane pods: peak working set {gib(peak)} (7 days{', the whole sandbox VM' if business else ''}), at most {int(running or 0)} running at once, "
                        f"{int(pending or 0)} minutes with a pod unschedulable (24 h).")
        idle = cpu_avg < IDLE_CPU_AVG and cpu_p95 < IDLE_CPU_P95
        add = 0
        while add < MAX_ADD_SLOTS and mem_7d - (add + 1) * peak >= MEM_FLOOR_GIB * GIB:
            add += 1
        if not idle:
            evidence.append(f"The node is busy (CPU over {pct(IDLE_CPU_AVG)} average or {pct(IDLE_CPU_P95)} p95): more slots would slow every job.")
            out.append(Finding(f"lanes:{label}", "lanes", "slow", title, measured, evidence, "ticket", lab_repo, {**facts, "why": "busy"},
                               _lane_ticket(label, lane, evidence, "The node is the limit: decide whether jobs move elsewhere.")))
            continue
        if add == 0:
            evidence.append(f"One more pod at its peak ({gib(peak)}) on the 7-day minimum would leave under {MEM_FLOOR_GIB:.0f} GiB: memory first.")
            out.append(Finding(f"lanes:{label}", "lanes", "slow", title, measured, evidence, "ticket", lab_repo, {**facts, "why": "memory"},
                               _lane_ticket(label, lane, evidence, "The node lacks the memory for another slot.")))
            continue
        target = current + add
        left = (mem_7d - add * peak) / GIB
        evidence.append(f"Growing rules: {add} more slot(s) at the 7-day peak leave {left:.1f} GiB of the 7-day minimum (floor {MEM_FLOOR_GIB:.0f} GiB); "
                        f"the node is idle. Proposed maxRunners {current} -> {target}.")
        if business:
            ask = (f"In `{lane['file']}`, raise `{label}`'s `maxRunners` ({lane['kind']}) from {current} to {target}, and the business's `quota` "
                   f"(`pods`, `limitsMemory`) by the same number of pods. Note the date and the evidence below in the file's comment and in "
                   "`docs/business-lanes.md` (\"How many at once\"). Change nothing else.")
        else:
            ask = (f"In `{lane['file']}`, raise `{label}`'s `maxRunners` from {current} to {target}, and the matching ResourceQuota for namespace "
                   f"`{namespace}` (`namespaces.{namespace}` in the same file, `templates/resourcequota.yaml`) by the same number of pods. Update the lane's "
                   "line in `docs/ci-runners.md` (\"Pools\" and the namespace's quota) with the date and the evidence below. Change nothing else.")
        out.append(Finding(f"lanes:{label}", "lanes", "slow", f"grow `{label}` from {current} to {target} runners (jobs wait, node idle)", measured,
                           evidence, "pr", lab_repo, {**facts, "target": target}, _lane_ticket(label, lane, evidence, ask)))
    return out + _queued_ci_pools(github, lab)


def _ci_queue_line(lab, namespace: str, pool: str) -> str:
    """The lab's CI queue for one pool, for a lane's evidence line: jobs
    waiting for a runner now and minutes in 24 h with one waiting. Nothing
    when the lab does not answer these (an older broker). Each query names
    only pools above 0, so a pool it leaves out had none."""
    now = pool_map(lab, "ci_jobs_waiting_now")
    day = pool_map(lab, "ci_jobs_waiting_minutes_24h")
    parts = []
    if now is not None:
        parts.append(f"{int(now.get((namespace, pool), 0))} job(s) waiting for a runner now")
    if day is not None:
        parts.append(f"{int(day.get((namespace, pool), 0))} minutes with a job waiting in 24 h")
    return f" CI queue (the lab): {', '.join(parts)}." if parts else ""


def _queued_ci_pools(github: dict, lab: dict | None) -> list[Finding]:
    """CI pools that had a job waiting for a runner at every minute of the
    last 15 (`ci_jobs_queued_15m`, the lab's `CIJobsQueued` alarm's
    condition, when the lab answers it). The alarm is the first line; this
    is the written second, with the pool's node and what to change: lower
    requests when the node's requests are full but its memory is free, the
    owner's hardware when the memory is truly short, otherwise more slots."""
    series = lab_series(lab, "ci_jobs_queued_15m")
    if not series:
        return []
    lab_repo = github.get("lab_repo") or ""
    ignored = _lab_ignored(github)
    lanes = {(lane["namespace"], lane["label"]): lane for lane in github.get("lanes") or [] if not lane.get("pool")}
    ratios = lab_map(lab, "node_memory_requested_ratio", "node") or {}
    available = lab_map(lab, "node_mem_available_min_24h", "nodename") or {}
    waiting_now = pool_map(lab, "ci_jobs_waiting_now") or {}
    day = pool_map(lab, "ci_jobs_waiting_minutes_24h")
    out = []
    for item in sorted(series, key=lambda s: (str(s["labels"].get("namespace")), str(s["labels"].get("pool")))):
        namespace, pool, fewest = str(item["labels"].get("namespace") or ""), str(item["labels"].get("pool") or ""), int(item["value"])
        if not namespace or not pool or fewest <= 0 or _skipped_app(namespace, ignored) or _skipped_app(pool, ignored):
            continue
        lane = lanes.get((namespace, pool))
        node = _lane_node(lab, namespace)
        ratio, mem = ratios.get(node or ""), available.get(node or "")
        now = int(waiting_now.get((namespace, pool), fewest))
        where = f", maxRunners {lane['max_runners']} at `{lane['file']}:{lane.get('line', '?')}`" if lane else ""
        evidence = [f"`{pool}` (namespace `{namespace}`{where}): a job waited for a runner at every minute of the last 15 (at least {fewest} at once); "
                    f"{now} waiting now" + (f", {int(day.get((namespace, pool), 0))} minutes with a job waiting in 24 h" if day is not None else "") + "."]
        if node is None:
            evidence.append("The pool's node could not be read (`runner_nodes_24h` names none, or more than one).")
        else:
            evidence.append(f"Node `{node}`: memory requested " + (pct(ratio) if ratio is not None else "unknown") + " of allocatable (full at "
                            f"{pct(NODE_FULL_RATIO)}); MemAvailable minimum {gib(mem) if mem is not None else 'unknown'} (24 h, floor {MEM_FLOOR_GIB:.0f} GiB).")
        if mem is not None and mem < MEM_FLOOR_GIB * GIB:
            why = "hardware"
            evidence.append(f"The node is truly short: its free memory fell under the {MEM_FLOOR_GIB:.0f} GiB floor, so no request change makes room. "
                            "This is hardware, the owner's decision: another node or more memory, or jobs moved elsewhere.")
            ask = "Decide with the owner where the hardware comes from (another node, more memory) or which jobs move elsewhere. A higher maxRunners would only queue pods."
        elif ratio is not None and ratio >= NODE_FULL_RATIO:
            why = "requests"
            evidence.append("Requests above use: the scheduler counts the node full, but its real memory never ran short in 24 h "
                            + (f"({gib(mem)} free at the least)" if mem is not None else "(real use could not be read)")
                            + ". Lower the pods' memory requests toward what they use, so more runners fit.")
            ask = (f"In `{lane['file'] if lane else 'helm/arc-runners/values.yaml'}`, bring the memory requests of the pods on `{node or 'the node'}` "
                   "down toward their measured peak (`docs/ci-runners.md`), keeping limits where they are. Change nothing else.")
        else:
            why = "slots"
            evidence.append("The node has room: the pool needs more slots, by the growing rules (`docs/ci-runners.md`, \"Growing\"). The `lanes` check "
                            "proposes the maxRunners change once the pool's measured waits pass its thresholds.")
            ask = (f"Raise `{pool}`'s `maxRunners`" + (f" in `{lane['file']}`" if lane else "") + " by the growing rules, with its namespace's quota, "
                   "and note the evidence below in `docs/ci-runners.md`.")
        out.append(Finding(f"lanes:{pool}:queued", "lanes", "slow", f"`{pool}`: CI jobs have waited for a runner for 15 minutes", evidence[0], evidence, "ticket",
                           lab_repo, {"label": pool, "namespace": namespace, "queued": True, "why": why},
                           "The shift doctor found CI jobs waiting for a runner for 15 minutes on end (the lab's `CIJobsQueued` alarm fires on the same).\n\n"
                           "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence) + f"\n\n## What to do\n\n{ask}\n\nRead `docs/ci-runners.md` first.\n\n"
                           "## Done when\n\nThe change is merged and Argo has applied it; the pool's jobs no longer wait 15 minutes for a runner, and the doctor stops reporting it."))
    return out

def _lane_ticket(label: str, lane: dict, evidence: list, ask: str) -> str:
    guide = "`docs/business-lanes.md` (\"Sizing\")" if lane.get("pool") else "`docs/ci-runners.md` (\"Growing\")"
    return ("The shift doctor measured a CI lane that keeps jobs waiting.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + f"\n\n## What to do\n\n{ask}\n\nRead {guide} first.\n\n"
            "## Done when\n\nThe change is merged and Argo has applied it; the doctor's next runs show the lane's waits under its thresholds "
            f"(median under {LANE_P50_MINUTES:.0f} min, p90 under {LANE_P90_MINUTES:.0f}).")


def check_stuck(github: dict, lab: dict | None) -> list[Finding]:
    lab_repo = github.get("lab_repo") or ""
    now = parse_time(github.get("taken_at"))
    if not now:
        return []
    lanes = {lane["label"]: lane for lane in github.get("lanes") or []}
    jobs = github.get("jobs") or []
    queued: dict[str, list] = {}
    for job in jobs:
        if job.get("status") not in ("queued", "waiting", "pending"):
            continue
        created = parse_time(job.get("created_at"))
        for label in job.get("labels") or []:
            if label in lanes and created:
                queued.setdefault(label, []).append((minutes(created, now), job))
    pending_now = lab_map(lab, "runner_pods_unschedulable_now", "namespace") or {}
    out = []
    for label, items in sorted(queued.items()):
        normal = lane_stats(jobs, label)["p90"]
        limit = max(STUCK_MIN_MINUTES, STUCK_TIMES_P90 * normal)
        stuck = sorted([item for item in items if item[0] > limit], key=lambda item: -item[0])
        if not stuck:
            continue
        lane = lanes[label]
        oldest_age, oldest = stuck[0]
        evidence = [f"{len(stuck)} job(s) on `{label}` queued longer than {limit:.0f} min (3 x the lane's p90 of {normal} min, at least {STUCK_MIN_MINUTES:.0f}); "
                    f"the oldest for {oldest_age:.0f} min."]
        evidence += [f"[{j.get('repo')}: {j.get('workflow') or ''} / {j.get('name')}]({j.get('url')}) queued {age:.0f} min" for age, j in stuck[:5]]
        if lane["max_runners"] == 0:
            evidence.append(f"`{label}` has maxRunners 0 (drained) at `{lane['file']}:{lane.get('line', '?')}`: nothing will ever pick these up.")
        pool_now = (pool_map(lab, "lane_pods_unschedulable_now") or {}).get((lane["namespace"], lane["pool"])) if lane.get("pool") else None
        if pool_now:
            evidence.append(f"{int(pool_now)} pod(s) of pool `{lane['pool']}` (namespace `{lane['namespace']}`) cannot be scheduled now (the node's memory requests are full).")
        elif pending_now.get(lane["namespace"]):
            evidence.append(f"{int(pending_now[lane['namespace']])} runner pod(s) of namespace `{lane['namespace']}` cannot be scheduled now (the node's memory requests are full).")
        out.append(Finding(f"stuck:{label}", "stuck", "block", f"jobs stuck in the `{label}` queue", evidence[0], evidence, "ticket", lab_repo,
                           {"label": label, "oldest": oldest.get("job_id"), "drained": lane["max_runners"] == 0},
                           "The shift doctor found jobs queued far longer than their lane's normal wait.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFind out why the lane picks nothing up (the listener in `arc-systems`, the runner pods' events, "
                             "the quota) and fix it the GitOps way.\n\n## Done when\n\nThe queue drains and the doctor stops reporting it."))
    return out


def check_failed_runners(github: dict, lab: dict | None) -> list[Finding]:
    """Business pools holding Failed runners (`lane_failed_runners`, when the
    lab answers it). ARC never retries an EphemeralRunner whose pod was
    refused at admission and counts it as a replica for good, so the pool
    stays short until a person rolls its runner set (a GitOps change)."""
    series = lab_series(lab, "lane_failed_runners")
    if not series:
        return []
    lab_repo = github.get("lab_repo") or ""
    files = {lane["pool"]: lane for lane in github.get("lanes") or [] if lane.get("pool")}
    out = []
    for item in sorted(series, key=lambda s: (str(s["labels"].get("namespace")), str(s["labels"].get("name")))):
        name, namespace, failed = str(item["labels"].get("name") or ""), str(item["labels"].get("namespace") or ""), int(item["value"])
        if not name or failed <= 0:
            continue
        lane = files.get(name)
        where = f"`{lane['file']}`" if lane else f"`{BUSINESS_DIR}/<business>.yaml`"
        evidence = [f"Pool `{name}` (namespace `{namespace}`) holds {failed} Failed runner(s): ARC counts each as a replica and never retries it, so the pool "
                    "runs short until its runner set is rolled."]
        out.append(Finding(f"failed-runners:{name}", "failed_runners", "block", f"`{name}` holds {failed} Failed runner(s)", evidence[0], evidence, "ticket", lab_repo,
                           {"pool": name, "failed": failed},
                           "The shift doctor found Failed runners a business pool holds for good.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\nIn {where}, bump the pool's runner-set rollout annotation, the GitOps way "
                             "(`docs/business-lanes.md`, \"A Failed runner\").\n\n## Done when\n\nArgo has rolled the runner set and the doctor stops reporting it."))
    return out


def check_listeners(github: dict, lab: dict | None) -> list[Finding]:
    """A runner pool whose listener is remade again and again
    (`lane_listener_remade_10m`, when the lab answers it): ARC's listener
    names a runner set that no longer exists (the set was replaced and the
    listener kept the old name), fails, and is made again every few
    seconds, so no runner of that pool starts and its jobs wait. Any pool:
    a business's lane, timer and shell pools and the lab's CI pools.

    And a pool whose listener exists but has had no ready pod for most of
    the last ten minutes (`lane_listener_unready_minutes_10m`): its pod is
    gone, Pending or failing (a node restart, no room), and no runner of the
    pool starts either. One finding per pool; a looping listener is reported
    as such (it is also not ready)."""
    series = lab_series(lab, "lane_listener_remade_10m") or []
    unready = {str(s["labels"].get("pool") or ""): int(s["value"]) for s in lab_series(lab, "lane_listener_unready_minutes_10m") or []}
    if not series and not unready:
        return []
    lab_repo = github.get("lab_repo") or ""
    out = []
    looping = set()
    for item in sorted(series, key=lambda s: str(s["labels"].get("pool"))):
        pool, remade = str(item["labels"].get("pool") or ""), int(item["value"])
        if not pool or remade < LISTENER_REMADE_LIMIT:
            continue
        looping.add(pool)
        evidence = [f"The runner listener of pool `{pool}` (in `arc-systems`) was made {remade} times in the last ten minutes (once when healthy): it fails "
                    "as soon as it starts, so no runner of this pool starts and every job that asks for it waits.",
                    "The usual cause: the listener still names a runner set that was replaced (its own log says `could not patch ephemeral runner set "
                    "… not found`)."]
        out.append(Finding(f"listener:{pool}", "listeners", "block", f"`{pool}`: its runner listener is stuck, no runner starts", evidence[0], evidence,
                           "ticket", lab_repo, {"pool": pool, "remade_10m": remade},
                           "The shift doctor found a runner pool whose listener fails and is made again every few seconds.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nCompare what the listener names with the runner set that exists:\n\n"
                             f"```\nkubectl -n arc-systems get autoscalinglisteners -o custom-columns=NAME:.metadata.name,SET:.spec.ephemeralRunnerSetName | grep {pool}\n"
                             "kubectl get ephemeralrunnersets -A | grep " + pool + "\n```\n\n"
                             "When the names differ, delete the listener object (not the runner set); ARC's controller makes it again against the runner set "
                             f"that exists:\n\n```\nkubectl -n arc-systems delete autoscalinglistener <the {pool} listener's name>\n```\n\n"
                             "When the names match, the pool was only rolled out again (a change in the lab's files): nothing to do once its pod stays "
                             "Running.\n\n## Done when\n\nThe listener's pod stays Running, a waiting job of the pool starts, and the doctor stops reporting it."))
    for pool, minutes in sorted(unready.items()):
        if not pool or pool in looping or minutes < LISTENER_UNREADY_MINUTES:
            continue
        evidence = [f"The runner listener of pool `{pool}` (in `arc-systems`) has had no ready pod for {minutes} of the last ten minutes: no runner of "
                    "this pool starts, and every job that asks for it waits.",
                    "Its listener object exists (a pool removed on purpose is never counted), so its pod is gone, Pending or failing: after a "
                    "node restart, with no room on the node, or failing as it starts."]
        out.append(Finding(f"listener:{pool}", "listeners", "block", f"`{pool}`: its runner listener is down, no runner starts", evidence[0], evidence,
                           "ticket", lab_repo, {"pool": pool, "unready_minutes_10m": minutes},
                           "The shift doctor found a runner pool whose listener has not been ready for most of ten minutes.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nLook at the listener's pod and what it names:\n\n"
                             f"```\nkubectl -n arc-systems get pods -o wide | grep {pool}\n"
                             f"kubectl -n arc-systems get autoscalinglisteners -o custom-columns=NAME:.metadata.name,SET:.spec.ephemeralRunnerSetName | grep {pool}\n"
                             "kubectl get ephemeralrunnersets -A | grep " + pool + "\n```\n\n"
                             "Pending: its node is full or down; that is the node's matter first. Otherwise delete the listener object (not the runner "
                             f"set); ARC's controller makes it again within seconds:\n\n```\nkubectl -n arc-systems delete autoscalinglistener <the {pool} listener's name>\n```\n\n"
                             "## Done when\n\nThe listener's pod is Running and ready, a waiting job of the pool starts, and the doctor stops reporting it."))
    return out


# ------------------------------------------------------------------- flakes

def flake_signature(log: str) -> tuple[str, str, str] | None:
    """(id, description, the matching line) of the first known flake in a
    log, or None."""
    for ident, what, pattern in FLAKE_SIGNATURES:
        match = pattern.search(log or "")
        if match:
            start = (log or "").rfind("\n", 0, match.start()) + 1
            end = (log or "").find("\n", match.end())
            line = (log or "")[start:end if end != -1 else None].strip()
            line = re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s*", "", line)
            return ident, what, line[:300]
    return None


def lab_runner(name: str, lanes: list) -> bool:
    """Did a runner of one of the lab's CI lanes (not a business pool) run
    the job? By its ARC pod name."""
    match = _ARC_RUNNER.match(name or "")
    return bool(match) and match.group(1) in {lane["label"] for lane in lanes or [] if not lane.get("pool")}


def stopped_words(job: dict) -> str:
    """The runner's own line that it was stopped (its log's error line, else an
    annotation), or '': whatever runner the job had."""
    found = _RUNNER_STOPPED_LINE.search(job.get("log_tail") or "")
    if found:
        return found.group(1).strip()[:300]
    return next((str(a)[:300] for a in job.get("annotations") or [] if any(m in str(a) for m in RUNNER_STOPPED)), "")


def runner_stopped(job: dict, lanes: list) -> str:
    """The line that says a lab runner was stopped under the job (the
    runner's own error line in its log, else an annotation), or '' (another
    runner, or the job failed on its own)."""
    if not lab_runner(job.get("runner_name") or "", lanes):
        return ""
    return stopped_words(job)


def check_flakes(github: dict, lab: dict | None = None) -> list[Finding]:
    """Failed runs whose every failed job ended on a known infrastructure
    flake (rerun once), and jobs whose lab runner was stopped under them
    (`runner_stopped`: re-run exactly those jobs, once, with a note on the
    pull request; never a job that failed for any other reason)."""
    out = []
    reruns = 0
    lanes = github.get("lanes") or []
    for run in github.get("failed_runs") or []:
        jobs = run.get("jobs") or []
        if not jobs:
            continue
        stopped = [(job, runner_stopped(job, lanes)) for job in jobs]
        stopped = [(job, line) for job, line in stopped if line]
        jobs = [job for job in jobs if all(job is not other for other, _ in stopped)]
        matched = [(job, flake_signature(job.get("log_tail") or "")) for job in jobs]
        hits = [(job, sig) for job, sig in matched if sig]
        repo, run_id, attempt = run.get("repo"), run.get("run_id"), int(run.get("attempt") or 1)
        if stopped:
            # Rerunning the run's failed jobs would rerun real failures too:
            # only when every failed job is a stopped one (or a known flake,
            # which the flake part below reruns with the run).
            flaky_rest = bool(jobs) and len(hits) == len(jobs)
            if not flaky_rest:
                finding, used = _stopped_finding(run, stopped, reruns)
                reruns += used
                out.append(finding)
        if not hits:
            continue
        where = f"[{repo}: {run.get('workflow')} on `{run.get('head_branch')}`]({run.get('url')})"
        evidence = [f"{where}, attempt {attempt}: {len(hits)} of {len(jobs)} failed job(s) ended on a known infrastructure flake."]
        for job, sig in hits[:4]:
            evidence.append(f"[{job.get('name')}]({job.get('url')}), step `{job.get('failed_step') or '?'}`: {sig[1]}: `{sig[2]}`")
        others = [job for job, sig in matched if not sig]
        for job in others[:3]:
            evidence.append(f"[{job.get('name')}]({job.get('url')}) failed on something else (step `{job.get('failed_step') or '?'}`).")
        facts = {"repo": repo, "run_id": run_id, "attempt": attempt, "signatures": sorted({sig[0] for _, sig in hits})}
        key = f"flakes:{repo}:{run_id}"
        if others:
            out.append(Finding(key, "flakes", "info", f"{repo}: {run.get('workflow')} failed, partly on a known flake", evidence[0], evidence, "none", repo, facts))
            continue
        if attempt >= 2:
            body = ("A run failed on a known infrastructure flake again after a rerun, so a rerun is not the fix.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFind the cause of this flake (a cache, a mirror, a memory limit, a version) and make the job robust "
                      "against it. Do not turn the job or the check off.\n\n## Done when\n\nThe workflow passes on its first attempt again.")
            out.append(Finding(key, "flakes", "block", f"{repo}: {run.get('workflow')} fails on a known flake even after a rerun", evidence[0], evidence,
                               "ticket", repo, facts, body))
            continue
        if run.get("superseded") or not run.get("same_repo", False):
            why = "a newer run of the same workflow and branch exists" if run.get("superseded") else "the run did not come from the repository itself"
            evidence.append(f"Not rerun: {why}.")
            out.append(Finding(key, "flakes", "info", f"{repo}: {run.get('workflow')} hit a known flake", evidence[0], evidence, "none", repo, facts))
            continue
        if reruns >= MAX_RERUNS:
            evidence.append(f"Not rerun: this run of the doctor already reruns {MAX_RERUNS}.")
            out.append(Finding(key, "flakes", "info", f"{repo}: {run.get('workflow')} hit a known flake", evidence[0], evidence, "none", repo, facts))
            continue
        reruns += 1
        evidence += [f"[{job.get('name')}]({job.get('url')}) is re-run with it: its lab runner was stopped (`{line}`)." for job, line in stopped]
        out.append(Finding(key, "flakes", "block", f"{repo}: {run.get('workflow')} hit a known flake; rerun once", evidence[0], evidence, "rerun", repo, facts,
                           rerun={"repo": repo, "run_id": run_id}))
    out += _preempted_summary(github, lab, out)
    return out


# An open pull request with no check at all this long after its last push
# may have missed GitHub's workflow trigger.
NO_CHECKS_MINUTES = 10
NO_CHECKS_MAX_HOURS = 48
MAX_RETRIGGERS = 3


def check_no_checks(github: dict, lab: dict | None = None) -> list[Finding]:
    """Open pull requests whose head commit has no workflow run, no check run
    and no status NO_CHECKS_MINUTES after it was pushed, in a repository whose
    pull requests do get checks: their checks are started again, once per
    commit (the pull request closed and reopened at once: GitHub's own
    `reopened` event starts its workflows),
    with one note on the pull request. Never while GitHub reports an outage
    (agentlib/ghstatus.py), never a pull request from a fork or one with
    auto-merge on (closing it would turn that off), and never twice for one
    commit: still nothing after that is a person's question."""
    out = []
    if github.get("outage"):
        missing = github.get("no_checks") or []
        if missing:
            out.append(Finding("no_checks:outage", "no_checks", "info", f"{len(missing)} pull request(s) have no checks; not started again while GitHub is down",
                               github["outage"], [f"{github['outage']}: the checks are started again after it ends."], "none", "", {"outage": True}))
        return out
    done = {(e.get("repo"), e.get("sha")) for e in github.get("retriggered") or [] if isinstance(e, dict)}
    used = 0
    for pull in github.get("no_checks") or []:
        repo, number, sha = pull.get("repo"), pull.get("number"), str(pull.get("head_sha") or "")
        minutes_ = pull.get("minutes")
        if not repo or not isinstance(number, int) or not re.fullmatch(r"[0-9a-f]{40}", sha) or not isinstance(minutes_, (int, float)):
            continue
        if minutes_ < NO_CHECKS_MINUTES or minutes_ > NO_CHECKS_MAX_HOURS * 60:
            continue
        where = f"[{repo}#{number}]({pull.get('url')})"
        evidence = [f"{where}: no workflow run, check or status on `{sha[:12]}` {int(minutes_)} minutes after it was pushed, in a repository whose "
                    "pull requests get checks: GitHub did not start them."]
        key, facts = f"no_checks:{repo}:{number}", {"repo": repo, "number": number, "sha": sha}
        title = f"{repo}#{number}: no checks ran on its last push"

        def report(why: str, severity: str = "info") -> Finding:
            return Finding(key, "no_checks", severity, title, evidence[0], evidence + [f"Not started again: {why}."], "none", repo, facts)
        if (repo, sha) in done:
            out.append(report("the doctor started them once for this commit already and still nothing ran; a person's question", "block"))
            continue
        if not pull.get("same_repo", False):
            out.append(report("it comes from a fork"))
            continue
        if pull.get("auto_merge"):
            out.append(report("auto-merge is on, and closing and reopening it would turn that off"))
            continue
        if used >= MAX_RETRIGGERS:
            out.append(report(f"this run of the doctor already starts {MAX_RETRIGGERS}"))
            continue
        used += 1
        how = "the pull request closed and reopened at once (GitHub's `reopened` event starts its workflows)"
        rerun = {"repo": repo, "pull": number, "sha": sha, "retrigger": True,
                 "comment": {"pull": number, "body": f"No checks ran on `{sha[:12]}` {int(minutes_)} minutes after it was pushed (GitHub missed the push), so they "
                                                     f"were started again: {how}. Once per commit. (shift doctor)"}}
        out.append(Finding(key, "no_checks", "slow", title + "; started again", evidence[0], evidence + [f"Started again: {how}."], "rerun", repo, facts,
                           rerun=rerun))
    return out


# A pull request with no check run, status or workflow run for its head this
# long after the push is stalled (the no-checks restart above comes first).
STALL_NO_CHECKS_MINUTES = 30


def _behind(pull: dict) -> str:
    behind = pull.get("behind_by")
    return f"behind `{pull.get('base') or 'its base'}` by {behind} commit(s)" if isinstance(behind, int) else "how far behind could not be read"


def check_stalled_pulls(github: dict, lab: dict | None = None) -> list[Finding]:
    """Open pull requests that stopped moving (2026-12-03: by-hand rebases of
    pull requests nobody noticed): one that conflicts with its base, or has had
    no check run, status or workflow run for its head for over
    STALL_NO_CHECKS_MINUTES. One finding each, naming it and why (behind by N,
    conflicting, no checks for M minutes).

    A ghost's (an agent branch of the same repository): its own rebase goes
    through the planner's fix path, a `conflict` round on the next tick
    (agentlib/planner.py; a conflicting pull request gets no checks from
    GitHub, so the tick takes the conflict before it waits on checks), and a
    missing run through `no_checks`' restart; one labelled stuck is the
    lead's (agentlib/unstick.py) and is reported. Anyone else's goes to the
    shift report. Counted in the doctor's summary (`stalled_count`)."""
    out = []
    seen = set()
    for pull in github.get("stalled_pulls") or []:
        repo, number = pull.get("repo"), pull.get("number")
        if not repo or not isinstance(number, int) or (repo, number) in seen:
            continue
        seen.add((repo, number))
        out.append(_stalled_finding(pull, f"conflicting with `{pull.get('base') or 'its base'}`, {_behind(pull)}", "conflict"))
    for pull in github.get("no_checks") or []:
        repo, number, minutes_ = pull.get("repo"), pull.get("number"), pull.get("minutes")
        if not repo or not isinstance(number, int) or (repo, number) in seen or not isinstance(minutes_, (int, float)):
            continue
        if minutes_ < STALL_NO_CHECKS_MINUTES:
            continue
        seen.add((repo, number))
        ghost = bool(pull.get("same_repo") and re.fullmatch(r"agent/issue-[1-9][0-9]{0,8}", str(pull.get("head_ref") or "")))
        out.append(_stalled_finding({**pull, "ghost": ghost}, f"no check run for its head for {int(minutes_)} min, {_behind(pull)}", "no_checks"))
    return out


def _stalled_finding(pull: dict, why: str, kind: str) -> Finding:
    repo, number = pull["repo"], pull["number"]
    where = f"[{repo}#{number}]({pull.get('url')})"
    sha = str(pull.get("head_sha") or "")
    evidence = [f"{where} \"{str(pull.get('title') or '')[:120]}\": {why} (head `{sha[:12]}`)."]
    if pull.get("ghost"):
        whose = "ghost"
        if pull.get("stuck"):
            evidence.append("A ghost's pull request labelled stuck: the lead's to move (agentlib/unstick.py); in the shift report until then.")
        elif kind == "conflict":
            evidence.append("A ghost's pull request: its own rebase is a `conflict` fix round, queued by the tick's fix path (agentlib/planner.py).")
        else:
            evidence.append("A ghost's pull request: its checks are started again once per commit (`no_checks`); then the tick's fix path takes it.")
    else:
        whose = "other"
        evidence.append(f"Opened by {pull.get('author') or 'someone'}, not a ghost: in the shift report for its author.")
    title = f"{repo}#{number} is stalled: {why}"
    return Finding(f"stalled:{repo}#{number}", "stalled_pulls", "slow", title, evidence[0], evidence, "none", repo,
                   {"repo": repo, "number": number, "sha": sha, "kind": kind, "whose": whose, "stuck": bool(pull.get("stuck"))})


def check_silent_waits(github: dict, lab: dict | None = None) -> list[Finding]:
    """Ghost runs and scheduled jobs whose engine printed nothing for 15
    minutes or more while its process still runs (the broker's `quiet_runs`,
    from each run's quiet watch, agentlib/quietwatch.py): on 2026-12-03 one
    sat behind a prompt nobody could see and one on a test that never ended.
    One finding each, with the step it was on; reported, in the control
    repository's report (the run's own time limit still ends it)."""
    block = (lab or {}).get("quiet_runs")
    if not isinstance(block, dict) or block.get("schema") != 1:
        return []
    out = []
    for item in block.get("items") or []:
        if not isinstance(item, dict) or not re.fullmatch(r"[0-9]{1,20}\.[0-9]{1,4}", str(item.get("run") or "")):
            continue
        minutes_ = item.get("quiet_minutes")
        if not isinstance(minutes_, int) or isinstance(minutes_, bool) or minutes_ < 1:
            continue
        run_id = str(item["run"]).split(".", 1)[0]
        step = re.sub(r"[`\x00-\x1f]", " ", str(item.get("step") or ""))[:160] or "no step seen yet"
        what = "a scheduled job" if item.get("kind") == "schedule" else "a ghost run"
        phase = re.sub(r"[^A-Za-z0-9 _-]", "", str(item.get("phase") or ""))[:40]
        control = str(github.get("control_repo") or "")
        org = str(github.get("org") or "")
        where = f"[run {run_id}](https://github.com/{org}/{control}/actions/runs/{run_id})" if org and control else f"run {run_id}"
        evidence = [f"{where} ({what}{', ' + phase if phase else ''}) has printed nothing for {minutes_} min while its engine still runs; "
                    f"last step: `{step}`.",
                    "A prompt nobody can see, or a command that never ends (a test without a timeout, a watcher): look at the step, then stop "
                    "the run or let its time limit end it."]
        out.append(Finding(f"silent:{item['run']}", "silent_waits", "slow", f"{what} has been silent for {minutes_} min on `{step[:80]}`",
                           evidence[0], evidence, "none", control, {"run": item["run"], "step": step}))
    return out


def stalled_count(findings: list) -> str:
    """The summary's line: how many pull requests are stalled, the ghosts'
    and everyone else's; '' with none."""
    stalled = [f for f in findings if f.check == "stalled_pulls"]
    if not stalled:
        return ""
    ghosts = sum(1 for f in stalled if f.facts.get("whose") == "ghost")
    return f"Stalled pull requests: {len(stalled)} ({ghosts} ghosts', {len(stalled) - ghosts} others')."


def _stopped_finding(run: dict, stopped: list, reruns: int) -> tuple[Finding, int]:
    """(the finding for a run's jobs whose lab runner was stopped, 1 when it
    asks for a rerun). Exactly one job, the first whose own attempt is its
    first (GitHub reruns one part of a run at a time; its dependents re-run
    with it, and the next pass takes the next). Never a job re-run before,
    a superseded run or one from a fork, nor beyond MAX_RERUNS a doctor run."""
    repo, run_id, attempt = run.get("repo"), run.get("run_id"), int(run.get("attempt") or 1)
    where = f"[{repo}: {run.get('workflow')} on `{run.get('head_branch')}`]({run.get('url')})"
    evidence = [f"{where}: {len(stopped)} job(s) failed because their lab runner was stopped (preempted for ghost work, evicted, or its node went "
                "down), not because of the code."]
    evidence += [f"[{job.get('name')}]({job.get('url')}) on `{job.get('runner_name')}`: `{line}`" for job, line in stopped[:4]]
    key = f"preempted:{repo}:{run_id}"
    facts = {"repo": repo, "run_id": run_id, "jobs": sorted(str(job.get("job_id")) for job, _ in stopped)}
    title = f"{repo}: {run.get('workflow')}: a lab runner was stopped for ghost work"
    fresh = [job for job, _ in stopped if int(job.get("attempt") or attempt) == 1]

    def report(why: str) -> tuple[Finding, int]:
        evidence.append(f"Not re-run: {why}.")
        return Finding(key, "preempted", "info", title, evidence[0], evidence, "none", repo, {**facts, "left_red": True}), 0
    if not fresh:
        return report("each was re-run once already; a job stopped again after its re-run is a person's question")
    if run.get("superseded") or not run.get("same_repo", False):
        return report("a newer run of the same workflow and branch exists" if run.get("superseded") else "the run did not come from the repository itself")
    if reruns >= MAX_RERUNS:
        return report(f"this run of the doctor already reruns {MAX_RERUNS}")
    first = fresh[0]
    if len(fresh) > 1:
        evidence.append(f"Re-run now: `{first.get('name')}`; the others when the run ends again (GitHub reruns one part of a run at a time).")
    rerun = {"repo": repo, "run_id": run_id, "job_id": first.get("job_id"), "preempted": True}
    pulls = [n for n in run.get("pulls") or [] if isinstance(n, int)]
    if pulls:
        rerun["comment"] = {"pull": pulls[0], "body": f"Re-ran `{first.get('name')}`: a lab runner was taken for ghost work, so the job stopped; "
                                                      "the code did not fail it. It is re-run once. (shift doctor)"}
    return Finding(key, "preempted", "slow", title + "; re-run once", evidence[0], evidence, "rerun", repo, facts, rerun=rerun), 1


def _preempted_summary(github: dict, lab: dict | None, findings: list) -> list[Finding]:
    """The lab's preempted CI runners in 24 h (`ci_runners_preempted_24h`,
    when the lab answers it), the doctor's re-runs for them in 24 h (the
    earlier runs' record, `preempted_reruns_24h`, and this run's), and any
    job a stopped runner left red that nothing will re-run: that one was
    missed (the repositories' own re-run workflow re-runs the rest within a
    minute, so the doctor's count is a backstop's)."""
    series = lab_series(lab, "ci_runners_preempted_24h")
    if series is None:
        return []
    preempted = int(sum(s["value"] for s in series))
    now = sum(1 for f in findings if f.check == "preempted" and f.action == "rerun")
    done = int(github.get("preempted_reruns_24h") or 0) + now
    missed = [f for f in findings if f.check == "preempted" and f.facts.get("left_red")]
    if preempted <= 0 and done <= 0 and not missed:
        return []
    evidence = [f"The lab preempted {preempted} CI runner pod(s) in 24 h for ghost work; the shift doctor re-ran {done} job(s) for a stopped runner "
                f"in 24 h ({now} in this run), besides the repositories' own re-runs."]
    if missed:
        evidence.append(f"{len(missed)} run(s) still red from a stopped runner that nothing will re-run: "
                        + ", ".join(f"`{f.facts.get('repo')}` run {f.facts.get('run_id')}" for f in missed[:5]) + ". A person re-runs or looks at them.")
    return [Finding("preempted:lab", "preempted", "slow" if missed else "info",
                    f"lab runners preempted for ghost work: {preempted} in 24 h" + (f", {len(missed)} run(s) left red" if missed else ""),
                    evidence[0], evidence, "none", github.get("lab_repo") or "", {"missed": sorted(f.key for f in missed)})]


# ----------------------------------------------------------- stranded merges

def check_stranded(github: dict, lab: dict | None = None) -> list[Finding]:
    out = []
    for pull in github.get("stacked_pulls") or []:
        repo, number = pull.get("repo"), pull.get("number")
        merged = parse_time(pull.get("merged_at"))
        base_pull = pull.get("base_pull") or {}
        landed_at = parse_time(base_pull.get("merged_at"))
        content = pull.get("content") or {}
        checked, found = int(content.get("checked") or 0), int(content.get("found") or 0)
        share = (found / checked) if checked else None
        default = pull.get("default_branch") or "main"
        if share is not None and share >= STRANDED_FOUND_SHARE:
            continue
        evidence = [f"[{repo}#{number}]({pull.get('url')}) \"{pull.get('title')}\" was merged into `{pull.get('base')}` at {pull.get('merged_at')} "
                    f"(merge commit `{(pull.get('merge_commit_sha') or '')[:12]}`)."]
        if landed_at and merged and landed_at < merged:
            evidence.append(f"`{pull.get('base')}` had already landed on `{default}` through [#{base_pull.get('number')}]({base_pull.get('url')}) at "
                            f"{base_pull.get('merged_at')}, {minutes(landed_at, merged):.0f} min earlier, so this merge went into a branch nothing reads.")
            kind = "after"
        elif not base_pull and not pull.get("base_open_pull"):
            evidence.append(f"`{pull.get('base')}` has no pull request into `{default}`, open or merged.")
            kind = "orphan"
        else:
            continue
        if checked:
            evidence.append(f"`{default}` has {found} of the {checked} lines it added (checked in {int(content.get('files') or 0)} file(s)).")
        files = content.get("missing_files") or []
        if files:
            evidence.append("Files whose added lines are missing on " + f"`{default}`: " + ", ".join(f"`{f}`" for f in files[:10]))
        body = (f"A pull request was merged into a stacked branch, but its change never reached `{default}`.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence)
                + f"\n\n## What to do\n\nRe-land #{number} on `{default}`: apply its change (merge commit `{pull.get('merge_commit_sha')}`, or its diff "
                  f"`git diff {pull.get('merge_commit_sha')}^1 {pull.get('merge_commit_sha')}`) onto the current `{default}`, resolve what moved "
                  f"since, and open a pull request into `{default}` that names #{number}. Keep its tests.\n\n"
                  f"## Done when\n\nThe change of #{number} is on `{default}` and its checks pass.")
        action = "pr" if kind == "after" else "ticket"
        out.append(Finding(f"stranded:{repo}#{number}", "stranded", "block", f"{repo}#{number} never reached {default} (merged into `{pull.get('base')}`)",
                           evidence[0], evidence, action, repo, {"repo": repo, "number": number, "kind": kind}, body))
    return out


# ----------------------------------------------------------------- rollouts

_REPO_LINE = re.compile(r"^(\s*)(?:-\s+)?repository:\s*\"?ghcr\.io/([A-Za-z0-9_.-]+)/([a-z0-9][a-z0-9._-]*)\"?\s*(?:#.*)?$")
_INLINE = re.compile(r"^\s*(?:-\s+)?image:\s*\"?ghcr\.io/([A-Za-z0-9_.-]+)/([a-z0-9][a-z0-9._-]*):sha-([0-9a-f]{7,40})(?:@(sha256:[0-9a-f]{64}))?\"?")


def parse_pins(text: str, path: str, org: str) -> list[dict]:
    """Images of the organisation pinned to a commit in one values file:
    `repository:` with `tag:` (and `digest:`) at the same indent within the
    next lines, the tag `sha-<commit>` or a `git describe` one
    (`0.1.6.r27.g0d5555b-web.r26`); or an inline
    `image: ghcr.io/<org>/<name>:sha-<commit>`. None for a chart switched
    off with a top-level `enabled: false`."""
    lines = text.splitlines()
    pins = []
    # A chart that is switched off (a top-level `enabled: false`) runs no
    # image: its pins lag behind no rollout.
    if re.search(r"(?m)^enabled:\s*false\s*(?:#.*)?$", text):
        return pins
    for index, line in enumerate(lines):
        inline = _INLINE.match(line)
        if inline and inline.group(1).lower() == org.lower():
            pins.append({"file": path, "line": index + 1, "image": inline.group(2), "sha": inline.group(3), "digest": inline.group(4) or ""})
            continue
        match = _REPO_LINE.match(line)
        if not match or match.group(2).lower() != org.lower():
            continue
        indent = match.group(1)
        tag = digest = ""
        tag_line = 0
        for offset in range(index + 1, min(len(lines), index + 80)):
            other = lines[offset]
            if other.strip() and not other.lstrip().startswith("#") and len(other) - len(other.lstrip()) < len(indent):
                break
            found = re.match(rf"^{re.escape(indent)}(tag|digest):\s*\"?([A-Za-z0-9:._-]+)\"?\s*(?:#.*)?$", other)
            if found and found.group(1) == "tag" and not tag:
                tag, tag_line = found.group(2), offset + 1
            elif found and found.group(1) == "digest" and not digest:
                digest = found.group(2)
            if re.match(rf"^{re.escape(indent)}repository:", other):
                break
        sha = re.fullmatch(r"sha-([0-9a-f]{7,40})", tag or "") or re.search(r"(?:^|[.-])r\d+\.g([0-9a-f]{7,40})(?:$|[.-])", tag or "")
        if sha:
            pins.append({"file": path, "line": tag_line, "image": match.group(3), "sha": sha.group(1), "digest": digest, "tag": tag})
    return pins


def extract_digest(log: str, org: str, image: str, sha: str = "") -> str:
    """The digest a publishing job pushed for this image, from its log: a
    buildx "pushing manifest for ghcr.io/<org>/<image>:<tag>@sha256:...", or a
    docker push to that repository's "sha-<commit>: digest: sha256:...". Never
    any other `@sha256:` (a base image's) in the same log. '' if none."""
    text = log or ""
    name = re.escape(f"ghcr.io/{org}/{image}")
    found = re.findall(rf"pushing manifest for {name}:[\w.-]+@(sha256:[0-9a-f]{{64}})", text, re.I)
    if found:
        return found[-1]
    start = re.search(rf"The push refers to repository \[{name}\]", text, re.I)
    if not start:
        return ""
    tag = rf"sha-{re.escape(sha)}" if sha else r"[\w.-]+"
    found = re.findall(rf"{tag}: digest: (sha256:[0-9a-f]{{64}})", text[start.end():])
    return found[-1] if found else ""


def parse_platforms(workflow: str, image: str) -> list | None:
    """The `platforms:` a publishing workflow builds an image for: the first
    such line after the image's name, else the first in the file. None when
    it names none."""
    text = workflow or ""
    at = text.find(f"/{image}")
    lines = re.findall(r"(?m)^\s*platforms:\s*[\"']?([A-Za-z0-9/,\s_-]+?)[\"']?\s*$", text[at:] if at != -1 else text) or \
        re.findall(r"(?m)^\s*platforms:\s*[\"']?([A-Za-z0-9/,\s_-]+?)[\"']?\s*$", text)
    if not lines:
        return None
    found = [p.strip() for p in lines[0].split(",") if re.fullmatch(r"linux/[a-z0-9]+(?:/v[0-9])?", p.strip())]
    return found or None


def check_pins(github: dict, lab: dict | None = None) -> list[Finding]:
    lab_repo = github.get("lab_repo") or ""
    now = parse_time(github.get("taken_at"))
    out = []
    for pin in github.get("pins") or []:
        latest = pin.get("latest") or {}
        if not latest.get("sha") or not now:
            continue
        if latest["sha"].startswith(pin["sha"]) or pin["sha"].startswith(latest["sha"]):
            continue
        done = parse_time(latest.get("completed_at"))
        # Since when a newer build has existed: the oldest green build after
        # the pinned commit, when the collection found it.
        since = parse_time(pin.get("newer_since")) or done
        if not done or not since or now - since < timedelta(hours=PIN_LAG_HOURS):
            continue
        behind = pin.get("commits_behind")
        if behind == 0:
            continue
        image = pin["image"]
        evidence = [f"`{image}` is pinned at `sha-{pin['sha'][:12]}` in `{lab_repo}` `{pin['file']}:{pin['line']}`.",
                    f"{pin.get('source_repo')} published a newer build on its default branch: [{latest.get('workflow')} run]({latest.get('url')}) for "
                    f"`{latest['sha'][:12]}`, finished {latest.get('completed_at')}"
                    + (f", {behind} commit(s) after the pinned one" if isinstance(behind, int) else "")
                    + f"; newer builds than the pin have existed for {(now - since).total_seconds() / 3600:.1f} h."]
        digest = latest.get("digest") or ""
        safety, needs_arch = pin_safety(pin, lab)
        evidence += safety
        if digest and needs_arch is None:
            # Platforms that cannot be checked against where the chart can
            # schedule: a person decides, never a blind pin.
            evidence.append("Where this image can run could not be checked against where the chart can schedule it, so the pin is a ticket.")
            body = ("An image of ours is built and green on its default branch but the lab still runs an older one, and the doctor could not "
                    "check that the new image runs on every node the chart may schedule it on.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + f"\n\n## What to do\n\nFind the image's platforms (its build's `platforms:`, or the registry's manifest) and the nodes the "
                      f"chart can schedule it on; pin `{digest}` in `{pin['file']}` with a node selector for its architecture if it needs one.\n")
            action = "ticket"
        elif digest:
            evidence.append(f"That run's log names the pushed digest `{digest}`.")
            tag = f"sha-{latest['sha']}" if not pin.get("tag") or pin["tag"].startswith("sha-") else None
            what = (f"set `{image}`'s tag to `{tag}` and its digest to `{digest}`, together (the digest is what runs)." if tag else
                    f"set `{image}`'s digest to `{digest}` and its tag to the one that run pushed for `{latest['sha'][:12]}` (its log names it), "
                    "together (the digest is what runs).")
            arch_step = (f" The image is built for `{needs_arch}` only and the cluster has nodes of other architectures, and nothing in the chart "
                         f"keeps this workload off them: in the same pull request, give the workload's pod spec `nodeSelector: kubernetes.io/arch: "
                         f"{needs_arch}` (in its template, or its values if the template reads a node selector from there). Without it the pod "
                         "can land on a node whose pull fails \"no match for platform in manifest\", and a Recreate rollout then leaves nothing "
                         "running." if needs_arch else "")
            body = ("An image of ours is built and green on its default branch but the lab still runs an older one.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + f"\n\n## What to do\n\nIn `{pin['file']}`, {what}{arch_step} Add a dated comment line above them naming the source run, the "
                      "way the file's other pins do, and say what the new image brings if its configuration needs a change too; if it needs one, "
                      "make it in the same pull request or stop and say so.\n\n## Done when\n\nArgo has synced the application and it is Healthy on "
                      "the new digest.")
            action = "pr"
        else:
            evidence.append("The run's log did not name a digest, so the pin needs a person to find it.")
            body = ("An image of ours is built on its default branch but the lab still runs an older one.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence) + "\n\n## What to do\n\nFind the newer build's digest and pin it.\n")
            action = "ticket"
        # The title and the facts name the pin, not the newest build: a source
        # that builds on every push must not re-report (or re-file) each time.
        out.append(Finding(f"pins:{image}", "pins", "slow", f"`{image}` runs an older build than its default branch's", evidence[1], evidence,
                           action, lab_repo, {"image": image, "pinned": pin["sha"], "digest_found": bool(digest), "needs_arch": needs_arch or ""}, body))
    return out


def node_archs(lab: dict | None) -> dict | None:
    """{node: amd64|arm64} of the Kubernetes nodes, or None unread."""
    series = lab_series(lab, "node_arch")
    if not series:
        return None
    out = {}
    for s in series:
        node, arch = s["labels"].get("nodename"), ARCHS.get(str(s["labels"].get("machine")))
        if node and arch:
            out[str(node)] = arch
    return out or None


def pin_safety(pin: dict, lab: dict | None) -> tuple[list, str | None]:
    """Can the new image run wherever the chart may schedule it? (evidence
    lines, and: "" for yes, an architecture the pin must also pin the
    workload to, or None for "cannot tell").

    The image's architectures come from its build (`platforms`, collected
    from the publishing workflow or its runner); where the chart may
    schedule it, from the chart's own node selectors near the pin (an
    architecture, or nodes by name) and, without any, every node."""
    platforms = pin.get("platforms")
    image = {p.split("/")[1] for p in platforms if p.count("/") >= 1} if isinstance(platforms, list) and platforms else None
    nodes = node_archs(lab)
    hints = pin.get("scheduling") or {}
    pinned_archs = set(hints.get("archs") or [])
    hosts = list(hints.get("hosts") or [])
    if image is None:
        return [f"The image's platforms are unknown (its build names none)."], None
    if nodes is None:
        cluster = None
    else:
        cluster = set(nodes.values())
    if pinned_archs:
        schedulable = pinned_archs
        where = "the chart pins " + ", ".join(sorted(pinned_archs))
    elif hosts and nodes is not None and all(h in nodes for h in hosts):
        schedulable = {nodes[h] for h in hosts}
        where = "the chart pins it to " + ", ".join(f"`{h}` ({nodes[h]})" for h in hosts)
    elif cluster is not None:
        schedulable = cluster
        where = "nothing in the chart pins it, so any node: " + ", ".join(f"{a}" for a in sorted(cluster))
    elif image >= set(ARCHS.values()):
        return [f"Platforms: the image is built for {', '.join(sorted(image))}, every architecture there is."], ""
    else:
        return [f"The image is built for {', '.join(sorted(image))}; the cluster's node architectures could not be read."], None
    line = f"Platforms: the image is built for {', '.join(sorted(image))}; {where}."
    if schedulable <= image:
        return [line], ""
    if len(image) == 1:
        return [line + " The pin must also keep the workload on its architecture."], next(iter(image))
    return [line + " The image does not cover every architecture the workload may land on."], None


def _block(lines: list, start: int) -> list:
    """The lines of the YAML block whose key is on line `start` (0-based)."""
    indent = len(lines[start]) - len(lines[start].lstrip())
    out = [lines[start]]
    for line in lines[start + 1:]:
        if line.strip() and not line.lstrip().startswith("#") and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return out


def _parents(lines: list, index: int) -> list:
    """The keys above line `index` (0-based), outermost first."""
    path, indent = [], len(lines[index]) - len(lines[index].lstrip())
    for line in reversed(lines[:index]):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        here = len(line) - len(line.lstrip())
        match = re.match(r"^\s*([A-Za-z0-9_-]+):", line)
        if match and here < indent:
            path.insert(0, match.group(1))
            indent = here
            if here == 0:
                break
    return path


def _values_at(lines: list, path: list) -> str:
    """The text of the values block at a key path ("" if there is none):
    each key a direct child of the one before (the first at the top)."""
    start, end, level = 0, len(lines), 0
    for depth, key in enumerate(path):
        if depth:
            children = [len(l) - len(l.lstrip()) for l in lines[start + 1:end] if l.strip() and not l.lstrip().startswith("#")]
            if not children:
                return ""
            level = children[0]
        found = next((i for i in range(start + (1 if depth else 0), end)
                      if len(lines[i]) - len(lines[i].lstrip()) == level and re.match(rf"^\s*{re.escape(key)}:", lines[i])), None)
        if found is None:
            return ""
        start, end = found, found + len(_block(lines, found))
    return "\n".join(lines[start:end])


def scheduling_hints(values_text: str, templates: dict, pin_line: int) -> dict:
    """The node selectors that apply to the workload running the image
    pinned on `pin_line` (1-based) of a chart's values file. Only the
    template documents that use that image count (by `.Values.<path>`, by a
    variable assigned from its block, or through a named template that
    does), and of the values, only the node selectors and affinities those
    documents read; YAML anchors resolved. {"archs": [...], "hosts": [...]}:
    a deterministic reading of the files, not a render, so an empty answer
    means "none found"."""
    lines = values_text.splitlines()
    if not 1 <= pin_line <= len(lines):
        return {"archs": [], "hosts": []}
    index = pin_line - 1
    image_path = _parents(lines, index) + (["image"] if re.match(r"^\s*(?:-\s+)?image:", lines[index]) else [])
    if not image_path:
        return {"archs": [], "hosts": []}
    dotted = ".".join(image_path)
    defines = {}
    for text in templates.values():
        # A named template's body runs to the next `define` (a nested `end`
        # cannot cut it short).
        parts = re.split(r'\{\{-?\s*define\s+"([^"]+)"\s*-?\}\}', text)
        for name, body in zip(parts[1::2], parts[2::2]):
            defines[name] = body

    def uses_image(doc: str, variables: dict) -> bool:
        if re.search(rf"\.Values\.{re.escape(dotted)}\b", doc):
            return True
        for var, top in variables.items():
            rest = image_path[len(top):]
            if image_path[:len(top)] == top and re.search(rf"\${re.escape(var)}\.{re.escape('.'.join(rest))}\b" if rest else rf"\${re.escape(var)}\b", doc):
                return True
        return any(re.search(rf'\.Values\.{re.escape(dotted)}\b', defines.get(name, "")) for name in re.findall(r'include\s+"([^"]+)"', doc))

    selected, refs = [], set()
    for text in templates.values():
        variables = {var: path.split(".") for var, path in re.findall(r"\$([A-Za-z0-9_]+)\s*:=\s*\.Values\.([A-Za-z0-9_.]+)", text)}
        for doc in re.split(r"(?m)^---\s*$", text):
            if not uses_image(doc, variables):
                continue
            selected.append(doc)
            for path in re.findall(r"\.Values\.([A-Za-z0-9_.]*(?:nodeSelector|affinity|Affinity|NodeSelector)[A-Za-z0-9_]*)", doc):
                refs.add(tuple(path.split(".")))
            for var, path in re.findall(r"\$([A-Za-z0-9_]+)\.([A-Za-z0-9_.]*(?:nodeSelector|affinity|Affinity|NodeSelector)[A-Za-z0-9_]*)", doc):
                if var in variables:
                    refs.add(tuple(variables[var] + path.split(".")))
    texts = selected + [_values_at(lines, list(ref)) for ref in sorted(refs)]
    anchors = {}
    for at, line in enumerate(lines):
        for name in re.findall(r"&([A-Za-z0-9_-]+)", line):
            anchors[name] = "\n".join(_block(lines, at))
    joined = "\n".join(texts)
    for name in set(re.findall(r"\*([A-Za-z0-9_-]+)", joined)):
        joined += "\n" + anchors.get(name, "")
    archs = set(re.findall(r"kubernetes\.io/arch[\"']?\s*:\s*[\"']?(amd64|arm64)\b", joined))
    for match in re.finditer(r"key:\s*[\"']?kubernetes\.io/arch[\"']?((?:\n[^\n]*){0,6})", joined):
        archs |= set(re.findall(r"\b(amd64|arm64)\b", match.group(1)))
    hosts = set(re.findall(r"kubernetes\.io/hostname[\"']?\s*:\s*[\"']?([a-z0-9][a-z0-9.-]*)", joined))
    return {"archs": sorted(archs), "hosts": sorted(hosts)}


def _workload(pod: str) -> str:
    """A pod's workload: a Deployment's pod drops its ReplicaSet hash and
    its own; anything else its last part."""
    match = re.match(r"^(.+)-[a-z0-9]{8,10}-[a-z0-9]{5}$", pod)
    if match:
        return match.group(1)
    match = re.match(r"^(.+)-[a-z0-9]{5}$", pod) or re.match(r"^(.+)-[0-9]+$", pod)
    return match.group(1) if match else pod


def check_outages(github: dict, lab: dict | None) -> list[Finding]:
    """A Deployment with nothing available, or pods stuck in ImagePullBackOff
    or CrashLoopBackOff, for more than OUTAGE_MINUTES of the last 15: an
    outage, whatever Argo says about the application (it can stay Synced
    while the pods never start)."""
    lab_repo = github.get("lab_repo") or ""
    patterns = _lab_ignored(github)
    deploys = lab_series(lab, "deploy_unavailable_minutes_15m")
    waiting = lab_series(lab, "pods_waiting_bad_minutes_15m")
    if deploys is None and waiting is None:
        return []
    found: dict = {}
    for s in deploys or []:
        ns, name = str(s["labels"].get("namespace") or ""), str(s["labels"].get("deployment") or "")
        if ns and name and s["value"] > OUTAGE_MINUTES:
            found.setdefault((ns, name), {"down": 0, "pods": {}})["down"] = int(s["value"])
    for s in waiting or []:
        ns, pod, reason = (str(s["labels"].get(k) or "") for k in ("namespace", "pod", "reason"))
        if ns and pod and s["value"] > OUTAGE_MINUTES:
            found.setdefault((ns, _workload(pod)), {"down": 0, "pods": {}})["pods"][pod] = (reason, int(s["value"]))
    out = []
    for (ns, name), what in sorted(found.items()):
        if _skipped_app(ns, patterns) or _skipped_app(name, patterns):
            continue
        evidence = []
        if what["down"]:
            evidence.append(f"Deployment `{ns}/{name}` had no replica available for {what['down']} of the last 15 minutes.")
        for pod, (reason, minutes) in sorted(what["pods"].items())[:5]:
            evidence.append(f"Pod `{ns}/{pod}` waited in {reason} for {minutes} of the last 15 minutes.")
        reasons = sorted({r for r, _ in what["pods"].values()})
        hint = ""
        if "ImagePullBackOff" in reasons or "ErrImagePull" in reasons:
            hint = (" An image that will not pull: a tag or digest that does not exist, a pull secret, or an image built for another "
                    "architecture than the node's (\"no match for platform in manifest\"; then the workload needs a node selector).")
        elif "CrashLoopBackOff" in reasons:
            hint = " A container that keeps exiting: its logs and its last termination reason say why."
        out.append(Finding(f"outage:{ns}/{name}", "outage", "block", f"`{ns}/{name}` is down", evidence[0], evidence, "ticket", lab_repo,
                           {"namespace": ns, "workload": name, "reasons": reasons, "down": bool(what["down"])},
                           "The shift doctor found a workload that is not running.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\nFind why (`kubectl describe` and the pod's events, read-only) and fix the cause in Git.{hint} "
                             "Do not delete or restart things by hand to make it look healthy.\n\n## Done when\n\nThe workload is available again."))
    return out


def _lab_ignored(github: dict) -> list:
    """The doctor schedule's `lab_ignore` (what runs in the lab but is not
    this business's, for example another company's), and the repositories
    the business keeps agents out of (`exclude_repos`, for example a paused
    product)."""
    return [*(github.get("lab_ignore") or []), *(github.get("exclude_patterns") or [])]


def _skipped_app(name: str, patterns: list) -> bool:
    return any(fnmatch.fnmatchcase(name.lower(), str(p).lower()) for p in patterns or [])


def check_argo(github: dict, lab: dict | None) -> list[Finding]:
    lab_repo = github.get("lab_repo") or ""
    patterns = _lab_ignored(github)
    current = lab_series(lab, "argocd_apps")
    samples = lab_series(lab, "argocd_app_status_samples_45m")
    if current is None or samples is None:
        return []
    totals: dict[str, list] = {}
    for s in samples:
        name = str(s["labels"].get("name") or "")
        if not name or _skipped_app(name, patterns):
            continue
        row = totals.setdefault(name, [0.0, 0.0, 0.0])
        row[0] += s["value"]
        if s["labels"].get("sync_status") != "Synced":
            row[1] += s["value"]
        if s["labels"].get("health_status") != "Healthy":
            row[2] += s["value"]
    out = []
    for s in current:
        name = str(s["labels"].get("name") or "")
        if not name or _skipped_app(name, patterns) or name not in totals:
            continue
        sync, health = s["labels"].get("sync_status"), s["labels"].get("health_status")
        total, bad_sync, bad_health = totals[name]
        problems = []
        if sync != "Synced" and total and bad_sync / total >= ARGO_BAD_SHARE:
            problems.append(sync or "unknown sync")
        if health != "Healthy" and total and bad_health / total >= ARGO_BAD_SHARE:
            problems.append(health or "unknown health")
        if not problems:
            continue
        evidence = [f"Argo CD application `{name}` is {' and '.join(problems)} now and has been for at least 45 minutes "
                    f"({int(max(bad_sync, bad_health))} of {int(total)} samples)."]
        out.append(Finding(f"argo:{name}", "argo", "block" if health in ("Degraded", "Missing") else "slow", f"Argo app `{name}` is {' and '.join(problems)}",
                           evidence[0], evidence, "ticket", lab_repo, {"app": name, "sync": sync, "health": health},
                           "The shift doctor found an Argo CD application that has not converged.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFind why it does not sync or is unhealthy (its events, the diff Argo shows) and fix the cause in "
                             "Git. Do not sync by hand.\n\n## Done when\n\nThe application is Synced and Healthy."))
    return out


def check_egress(github: dict, lab: dict | None) -> list[Finding]:
    """A lane's egress proxy refused (or, observing, would have refused) a
    real run's traffic in the last hour, for something not refused by design:
    maybe a host the run needs (Google Fonts for next/font was the first),
    maybe a client that goes around the proxy, maybe an attempt to get out.
    Always a ticket for a person: allowing a host widens what every run of
    the lane can reach, and a ghost must never be able to ask for that for
    itself (the lab's docs/egress-proxy.md)."""
    lab_repo = github.get("lab_repo") or ""
    ignored = github.get("lab_ignore") or []
    series = lab_series(lab, "egress_refusals_1h")
    if not series:
        return []
    grouped: dict = {}
    for s in series:
        labels = s["labels"]
        lane, host, reason = (str(labels.get(k) or "") for k in ("lane", "host", "reason"))
        if not lane or not host or _skipped_app(lane, ignored) or labels.get("who") == "check" or s["value"] <= 0:
            continue
        row = grouped.setdefault((lane, host, reason), {"count": 0.0, "decisions": set(), "who": set()})
        row["count"] += s["value"]
        row["decisions"].add(str(labels.get("decision") or ""))
        row["who"].add(str(labels.get("who") or ""))
    out = []
    for (lane, host, reason), row in sorted(grouped.items()):
        refused = "deny" in row["decisions"]
        count = int(round(row["count"]))
        who = ", ".join(sorted(w for w in row["who"] if w)) or "unknown"
        verb = "refused" if refused else "would have refused (observe mode)"
        evidence = [f"The `{lane}` lane's egress proxy {verb} `{host}` {count} time(s) in the last hour, reason `{reason}`, "
                    f"asked by: {who} (`run`: a run's own traffic with its grant; `anonymous`: the runner or a step outside the model)."]
        out.append(Finding(f"egress:{lane}:{host}:{reason}", "egress", "block" if refused else "slow",
                           f"egress proxy {'refused' if refused else 'would refuse'} `{host}` ({lane})", evidence[0], evidence, "ticket", lab_repo,
                           {"lane": lane, "host": host, "reason": reason, "refused": refused},
                           "The shift doctor found a real run's traffic that the lane's egress proxy refused.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nA person decides; a ghost never allows a host for itself. Read the proxy's log for that host "
                             "(the lab's docs/egress-proxy.md, \"Reading the log\") and the run's own log, and pick one:\n\n"
                             "- the run needs it: add it to `policy.hosts` in the lab's `helm/egress-proxy/values.yaml` with why, held to GET "
                             "and HEAD (`methods`) and to a folder (`paths`) where the host serves more than packages;\n"
                             "- a client went around the proxy (a name looked up, never reached through it): make the client use the proxy;\n"
                             "- it is by design: add it to `expected` there, with why;\n"
                             "- it should not happen at all: find out what the run was doing.\n\n"
                             "## Done when\n\nThe refusal is gone from the proxy's log, or is listed as expected."))
    return out


def check_failed_workloads(github: dict, lab: dict | None) -> list[Finding]:
    """Workloads that failed and nobody saw: Failed pods older than an hour
    (a Deployment's pod the kubelet refused to admit, say), and CronJobs whose
    latest run failed, one finding per namespace. A CronJob's failed run that
    a later run made good is history, not a finding. Namespaces the doctor
    schedule's `lab_ignore` names are never read; namespaces of a product the
    owner paused (business.yml `exclude_repos`) are reported only: no action,
    no ticket."""
    lab_repo = github.get("lab_repo") or ""
    patterns = github.get("exclude_patterns") or []
    ignored = github.get("lab_ignore") or []
    now = parse_time(github.get("taken_at"))
    pods = lab_series(lab, "failed_pods_1h")
    created = lab_series(lab, "cronjob_jobs_created")
    if pods is None and created is None:
        return []
    reasons = {(str(s["labels"].get("namespace")), str(s["labels"].get("pod"))): str(s["labels"].get("reason") or "")
               for s in lab_series(lab, "failed_pod_reasons") or []}
    failed_jobs = {(str(s["labels"].get("namespace")), str(s["labels"].get("job_name"))) for s in lab_series(lab, "jobs_failed") or []}
    last_success = {(str(s["labels"].get("namespace")), str(s["labels"].get("cronjob"))): s["value"]
                    for s in lab_series(lab, "cronjob_last_success") or []}
    job_cronjob: dict = {}
    newest: dict = {}
    for s in created or []:
        ns, cron, job = (str(s["labels"].get(k) or "") for k in ("namespace", "owner_name", "job_name"))
        if not (ns and cron and job):
            continue
        job_cronjob[(ns, job)] = cron
        if (ns, cron) not in newest or s["value"] > newest[(ns, cron)][1]:
            newest[(ns, cron)] = (job, s["value"])

    def ago(ts: float) -> str:
        if now is None or not ts:
            return "at an unknown time"
        hours = (now.timestamp() - ts) / 3600
        return f"{hours:.0f} hours ago" if hours < 48 else f"{hours / 24:.0f} days ago"

    by_ns: dict = {}
    for (ns, cron), (job, ts) in sorted(newest.items()):
        if (ns, job) not in failed_jobs:
            continue
        ok = last_success.get((ns, cron))
        since = f"its last success was {ago(ok)}" if ok else "it has no success on record"
        by_ns.setdefault(ns, {"cronjobs": [], "pods": []})["cronjobs"].append(
            (cron, f"CronJob `{ns}/{cron}`: its latest run, job `{job}` (started {ago(ts)}), failed; {since}."))
    for s in pods or []:
        ns, pod, kind, owner = (str(s["labels"].get(k) or "") for k in ("namespace", "pod", "owner_kind", "owner_name"))
        if not (ns and pod) or (kind == "Job" and (ns, owner) in job_cronjob):
            continue   # a CronJob's run: counted above, by its latest run
        age = s["value"] / 86400
        when = f"{age:.0f} days" if age >= 2 else f"{s['value'] / 3600:.0f} hours"
        why = reasons.get((ns, pod)) or "no reason recorded"
        by_ns.setdefault(ns, {"cronjobs": [], "pods": []})["pods"].append(
            (pod, f"Pod `{ns}/{pod}` ({kind or 'no owner'} `{owner}`) has been Failed for {when}: {why}."))
    out = []
    for ns, what in sorted(by_ns.items()):
        if _skipped_app(ns, ignored):
            continue
        paused = any(fnmatch.fnmatchcase(ns.lower(), str(p).lower()) or fnmatch.fnmatchcase(ns.lower(), str(p).lower() + "*")
                     for p in patterns if str(p) not in ("agents", ".github", ".github-private"))
        evidence = [line for _, line in sorted(what["cronjobs"])] + [line for _, line in sorted(what["pods"])][:10]
        if len(what["pods"]) > 10:
            evidence.append(f"... and {len(what['pods']) - 10} more Failed pods in `{ns}`.")
        counts = []
        if what["cronjobs"]:
            counts.append(f"{len(what['cronjobs'])} CronJob(s) whose latest run failed")
        if what["pods"]:
            counts.append(f"{len(what['pods'])} Failed pod(s)")
        title = f"`{ns}`: " + " and ".join(counts)
        if paused:
            evidence.append(f"`{ns}` belongs to a product the owner paused (business.yml `exclude_repos`): reported only, nothing is done about it.")
        hints = " A pod refused with UnexpectedAdmissionError (\"no healthy devices\") was never admitted by the kubelet, usually because its GPU "\
                "was not ready when it was scheduled; its Deployment made a new pod, and the Failed one is left behind."
        out.append(Finding(f"failed:{ns}", "failed_workloads", "slow", title, evidence[0], evidence, "none" if paused else "ticket",
                           "" if paused else lab_repo,
                           {"namespace": ns, "cronjobs": sorted(c for c, _ in what["cronjobs"]), "pods": len(what["pods"]), "paused": paused},
                           "" if paused else
                           "The shift doctor found workloads that failed and stayed failed.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFor a CronJob: read the failed job's logs (read-only) and fix the cause in Git; a backup that "
                             "fails is urgent. For a Failed pod: find why it failed (its status and events); if its workload has a healthy "
                             f"pod again, the Failed one is only left over.{hints} Do not delete things by hand to make the list look clean.\n\n"
                             "## Done when\n\nEvery CronJob here has a successful latest run, and no pod here stays Failed."))
    return out


def check_workflows(github: dict, lab: dict | None = None) -> list[Finding]:
    """A workflow file on a default branch that GitHub refuses to read: its
    pushes make runs named after the file that fail with no jobs, and the
    workflow itself never runs (the lab's lane check sat like that for an hour,
    2026-11-30: a duplicate env key). One finding per file, a ticket: the fix
    is in the file, and actionlint names it."""
    out = []
    for item in github.get("refused_workflows") or []:
        repo, path = item.get("repo"), item.get("path")
        if not repo or not path:
            continue
        evidence = [f"GitHub refused `{path}` on `{repo}`'s `{item.get('branch')}`: [its newest run]({item.get('url')}) "
                    f"({item.get('created_at')}, commit `{str(item.get('head_sha') or '')[:7]}`) failed with no jobs, "
                    f"{item.get('count')} such run(s) since {item.get('first_at')}, and no later push read the file."]
        out.append(Finding(f"workflows:{repo}:{path}", "workflows", "block", f"{repo}: GitHub refuses `{path}`", evidence[0], evidence, "ticket", repo,
                           {"repo": repo, "path": path, "since": item.get("first_at")},
                           "GitHub cannot read one of this repository's workflow files, so that workflow does not run at all.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nOpen the run: GitHub's annotation names the line. `actionlint " + path + "` finds it too "
                             "(a key twice in one `env:` block, even in another case; an unknown expression; a bad `on:`). Fix the file.\n\n"
                             "## Done when\n\nA push to the default branch makes no failed run named after the file."))
    return out


# A workflow that puts a default branch's work out (a package, an image, a
# deploy, a release), by its name or file: business-neutral words.
PUBLISHING = re.compile(r"(?i)\b(?:deploy|publish|packages?|image|images|release)\b|[-_/](?:deploy|publish|package|packages|image|release)[-_.]")
# How long a finished, unsuccessful publish may stand before it is a finding
# (a person re-running it by hand gets this long first).
UNPUBLISHED_MINUTES = 20
# From a merge to what it publishes being out: past this, the newest publish is a
# finding with its number (2026-11-30: brodec's desktop package took 46 minutes to
# build, and the owner waited for a merged fix).
PUBLISH_SLOW_MINUTES = 20


def publishing(name: str, path: str) -> bool:
    return bool(PUBLISHING.search(name or "") or PUBLISHING.search(path or ""))


def check_unpublished(github: dict, lab: dict | None = None) -> list[Finding]:
    """A merge to the default branch whose package, image, deploy or release
    did not go out: that workflow's newest finished run from a push failed
    (or was cancelled, or timed out) and nothing has run it since, so what
    people install or open is older than the branch (2026-11-30: brodec's
    desktop package for #444 was cut off with its lab runner, and the fix
    never reached the owner's machine). One per workflow; a ticket for a
    person, after UNPUBLISHED_MINUTES."""
    now = parse_time(github.get("taken_at"))
    out = []
    for item in github.get("unpublished") or []:
        repo, workflow = item.get("repo"), item.get("workflow") or item.get("path")
        ended = parse_time(item.get("updated_at"))
        if not repo or not workflow or (now and ended and minutes(ended, now) < UNPUBLISHED_MINUTES):
            continue
        sha, published = str(item.get("head_sha") or "")[:7], str(item.get("published_sha") or "")[:7]
        evidence = [f"[{repo}: {workflow}]({item.get('url')}) on `{item.get('branch')}` at `{sha}` ended `{item.get('conclusion')}` "
                    f"(attempt {item.get('attempt') or 1}, {item.get('updated_at')}), and nothing has run it since."
                    + (f" The last one that went out was `{published}`." if published else "")]
        out.append(Finding(f"unpublished:{repo}:{item.get('path') or workflow}", "unpublished", "block", f"{repo}: `{workflow}` did not publish `{sha}`",
                           evidence[0], evidence, "ticket", repo, {"repo": repo, "workflow": workflow, "sha": sha},
                           "A merge to the default branch did not go out: its package, image or deploy did not publish, so what people use "
                           "is older than the branch.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nOpen the run. A stopped runner (\"The runner has received a shutdown signal\") needs only a re-run "
                             "of the failed jobs; anything else is a fix in the code or the workflow, then a re-run.\n\n## Done when\n\n"
                             "The workflow's newest run on the default branch succeeded, and what it publishes carries this commit or a later one."))
    for item in github.get("published") or []:
        repo, workflow = item.get("repo"), item.get("workflow") or item.get("path")
        merged, done = parse_time(item.get("merged_at")), parse_time(item.get("done_at"))
        if not repo or not workflow or not merged or not done:
            continue
        took = minutes(merged, done)
        if took <= PUBLISH_SLOW_MINUTES:
            continue
        sha = str(item.get("head_sha") or "")[:7]
        evidence = [f"[{repo}: {workflow}]({item.get('url')}) put `{sha}` out {took:.0f} minutes after it merged ({item.get('merged_at')} to "
                    f"{item.get('done_at')}); over {PUBLISH_SLOW_MINUTES} is slow: people wait that long for a merged fix."]
        out.append(Finding(f"publish-time:{repo}:{item.get('path') or workflow}", "unpublished", "slow",
                           f"{repo}: `{workflow}` takes {int(took // 10 * 10)}+ minutes from merge to published", evidence[0], evidence, "none", repo,
                           {"repo": repo, "workflow": workflow, "minutes": int(took // 10 * 10)}))
    return out


# Runners someone pays for by the minute, by their label: a lane named in a repository
# variable when the lab cannot keep up (brodec, 2026-11-30: CI_RUNNER and five more on
# Blacksmith "for now"). The doctor says so every day while any job runs there, so "for
# now" does not quietly become for good.
PAID_RUNNER_PREFIXES = ("blacksmith-",)


def check_paid_runners(github: dict, lab: dict | None = None) -> list[Finding]:
    """Jobs that ran on paid runners in the window: which repositories, which labels,
    since when, and about how many minutes (each job's minutes rounded up, as they bill).
    One line a day while it lasts (the day is in its facts, so the digest says it daily)."""
    seen: dict = {}
    first = None
    for job in github.get("jobs") or []:
        label = next((l for l in job.get("labels") or [] if str(l).startswith(PAID_RUNNER_PREFIXES)), None)
        start, end = parse_time(job.get("started_at")), parse_time(job.get("completed_at"))
        if not label or not start or not end or end < start:
            continue
        repo = str(job.get("repo") or "")
        by = seen.setdefault((repo, label), [0, 0])
        by[0] += 1
        by[1] += -(-int((end - start).total_seconds()) // 60)
        first = min(first, start) if first else start
    if not seen:
        return []
    total = sum(m for _, m in seen.values())
    window = github.get("window_hours", 24)
    per_day = round(total * 24 / window) if window else total
    lanes = sorted({f"{repo} ({label})" for repo, label in seen})
    evidence = [f"Paid runners on for: {', '.join(lanes)}, since at least {iso(first)} (the window's first such job), "
                f"about {per_day} minutes a day ({total} in the last {window} h)."]
    evidence += [f"`{repo}` on `{label}`: {n} job(s), {m} minutes" for (repo, label), (n, m) in sorted(seen.items(), key=lambda kv: -kv[1][1])]
    counted = github.get("job_runs") or {}
    if counted.get("read") is not None and counted.get("runs") and counted["read"] < counted["runs"]:
        evidence.append(f"The doctor read the jobs of {counted['read']} of the window's {counted['runs']} runs, so these minutes are a floor.")
    evidence.append("Each lane is named by a repository variable (CI_RUNNER and the like); setting it back to the lab's label ends it.")
    day = (parse_time(github.get("taken_at")) or first).date().isoformat()
    return [Finding("paid-runners", "paid_runners", "info", f"paid runners on: about {per_day} minutes a day", evidence[0], evidence, "none",
                    github.get("control_repo") or "", {"lanes": lanes, "day": day})]


MEDIA_MAX_IDS = 12


def check_media(github: dict, lab: dict | None = None) -> list[Finding]:
    """Pictures, clips and diagrams whose sources changed after they were
    made (a repository's media.toml and media.lock.json, read at the default
    branch's tip by agentlib/media.py; docs/media-keeper.md). Opt-in: only a
    doctor that lists `checks: [media]` and `media-read` collects them.

    One finding per repository and job, for the assets a ghost may remake by
    itself: made by a job that runs in a ghost's shell (`shell = true`), not
    by hand. Its action is `pr`: the ghost runs the repository's own
    `tools/media/media.py run --only <ids>` and opens the pull request the
    normal way. A store listing's picture is remade the same way; the owner
    uploads it to the store after the merge. Everything else that is due is
    reported only; the weekly media keeper's digest asks a person for it.

    The fingerprint is the set of assets due, not the sources' digest: a
    ticket is filed once while the same pictures wait, however often their
    sources change meanwhile, and again only after they were made and went
    stale once more."""
    out = []
    for repo in github.get("media") or []:
        name = repo.get("repository")
        if not name:
            continue
        if repo.get("error"):
            line = f"`{name}`'s media could not be read: {repo['error']}."
            out.append(Finding(f"media:{name}:unread", "media", "info", f"{name}: media not readable", line, [line], "none", name, {"repo": name}))
        if not repo.get("assets"):
            continue
        due = [a for a in repo["assets"] if a.get("state") in ("stale", "missing")]
        groups: dict[str, list] = {}
        manual = []
        for asset in due:
            if asset.get("self_start") and asset.get("shell") and asset.get("job"):
                groups.setdefault(asset["job"], []).append(asset)
            else:
                manual.append(asset)
        reshoot = repo.get("reshoot") if isinstance(repo.get("reshoot"), dict) else None
        if reshoot is not None and groups:
            # The repository re-shoots in its own CI (agentlib/media.py
            # RESHOOT_WORKFLOW): no ghost, no model. One finding for every due
            # asset made in a shell, whatever its job.
            out += _media_reshoot(name, repo, reshoot, [a for assets in groups.values() for a in assets])
            groups = {}
        for job, assets in sorted(groups.items()):
            ids = sorted(a["id"] for a in assets)
            shown = ids[:MEDIA_MAX_IDS]
            links = sorted({a["changes"] for a in assets if a.get("changes")})[:3]
            evidence = [f"{len(ids)} asset(s) of job `{job}` in `{name}` are due at `{str(repo.get('head') or '')[:7]}`: "
                        + ", ".join(f"`{i}`" for i in shown) + (f" and {len(ids) - len(shown)} more" if len(ids) > len(shown) else "")
                        + (f" ([manifest]({repo['manifest_url']}))" if repo.get("manifest_url") else "") + "."]
            evidence += [f"What changed since one was made: [compare]({url})" for url in links]
            outs = sorted({o for a in assets for o in a.get("out") or []})[:20]
            store = [a["id"] for a in assets if a.get("store")]
            body = ("Pictures in this repository no longer match what they show: their sources changed after they were made "
                    "(media.toml, media.lock.json).\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nKind: docs. In a shell, from the repository's root:\n\n"
                    + f"```sh\npython3 tools/media/media.py run --only {','.join(ids)}\n```\n\n"
                    + "It runs the job headlessly, writes the pictures and updates media.lock.json. Look at every new picture before "
                    "committing: neutral sample data only, no real names, hosts or addresses. If the job fails in the shell, say why in "
                    "the pull request and change nothing else.\n\nPaths: " + ", ".join(f"`{o}`" for o in outs) + ", `media.lock.json`.\n\n"
                    + "## Done when\n\n`python3 tools/media/media.py status --only " + ",".join(ids) + "` says fresh for each."
                    + ("\n\nStore listing: " + ", ".join(f"`{i}`" for i in store) + " go to a store. After the merge, the owner uploads "
                       "them in the store's console (Play Console); the ghost uploads nothing." if store else ""))
            out.append(Finding(f"media:{name}:{job}", "media", "info", f"{name}: re-shoot {len(ids)} picture(s) of `{job}`", evidence[0], evidence,
                               "pr", name, {"repo": name, "job": job, "ids": ids}, body))
        if manual:
            ids = sorted(a["id"] for a in manual)
            shown = ids[:MEDIA_MAX_IDS]
            line = (f"{len(ids)} asset(s) in `{name}` are due and need a person (made by hand, or a job that does not run in a shell): "
                    + ", ".join(f"`{i}`" for i in shown) + (f" and {len(ids) - len(shown)} more" if len(ids) > len(shown) else "") + ".")
            out.append(Finding(f"media:{name}:by-hand", "media", "info", f"{name}: {len(ids)} picture(s) to remake by hand", line, [line], "none", name,
                               {"repo": name, "ids": ids}))
    return out


def _media_reshoot(name: str, repo: dict, reshoot: dict, assets: list) -> list[Finding]:
    """The re-shoot in the repository's own CI (docs/media-keeper.md,
    "Re-shoots in CI"), one of three:

    * its re-shoot pull request is open: nothing to do, said (`none`);
    * its re-shoot branch is ahead of the default branch with no pull request
      open: the doctor opens it with the App (`open_pr`), so the
      repository's checks and the reviewers run on it like on any change;
    * otherwise: the doctor dispatches the workflow with the due assets
      (`dispatch`). The fingerprint is the set of assets due, so it is
      dispatched once for them (again after a day if they are still due:
      `DISPATCH_AGAIN_HOURS`, the file job decides).

    A branch or pull request that could not be read is said and nothing is
    done (a dispatch over a re-shoot already made would push over it)."""
    ids = sorted(a["id"] for a in assets)
    shown = ", ".join(f"`{i}`" for i in ids[:MEDIA_MAX_IDS]) + (f" and {len(ids) - MEDIA_MAX_IDS} more" if len(ids) > MEDIA_MAX_IDS else "")
    head = str(repo.get("head") or "")[:7]
    workflow = str(reshoot.get("workflow") or "media-reshoot.yml")
    base = str(repo.get("default_branch") or "main")
    first = f"{len(ids)} picture(s) in `{name}` are due at `{head}` and are re-shot in its own CI (`{workflow}`): {shown}."
    if reshoot.get("error"):
        line = f"{first} {reshoot['error']}, so nothing is dispatched this run."
        return [Finding(f"media:{name}:reshoot", "media", "info", f"{name}: re-shoot {len(ids)} picture(s) in CI", line, [line], "none", name,
                        {"repo": name, "ids": ids, "unread": True})]
    if reshoot.get("pr"):
        line = f"{first} Its re-shoot pull request #{int(reshoot['pr'])} is open; the checks and the reviewers have it."
        return [Finding(f"media:{name}:reshoot", "media", "info", f"{name}: re-shoot pull request #{int(reshoot['pr'])} is open", line, [line],
                        "none", name, {"repo": name, "ids": ids, "pr": int(reshoot["pr"])})]
    branch = reshoot.get("branch") if isinstance(reshoot.get("branch"), dict) else None
    if branch and int(branch.get("ahead") or 0) > 0 and re.fullmatch(r"[0-9a-f]{40}", str(branch.get("sha") or "")):
        line = (f"{first} The workflow left the new pictures on `{RESHOOT_BRANCH}` at `{branch['sha'][:7]}` ({int(branch['ahead'])} commit(s) "
                f"ahead of `{base}`); the doctor opens its pull request.")
        body = ("The media re-shoot workflow made these pictures in this repository's CI, from the default branch, with `tools/media/media.py run` "
                f"(no ghost, no model), and updated media.lock.json.\n\nDue: {shown}.\n\nThe last commit: {branch.get('message') or '?'}\n\n"
                "Look at every picture: neutral sample data only, no real names, hosts or addresses. The checks, the design judge and the public "
                "guard review it like any change. Opened by the media doctor (docs/media-keeper.md in the control repository).")
        return [Finding(f"media:{name}:reshoot-pr", "media", "info", f"{name}: open the re-shoot pull request ({len(ids)} picture(s))", line, [line],
                        "open_pr", name, {"repo": name, "sha": branch["sha"]},
                        pull={"repo": name, "head": RESHOOT_BRANCH, "base": base, "sha": branch["sha"],
                              "title": f"Re-shoot {len(ids)} picture(s) the media doctor found out of date", "body": body})]
    line = f"{first} The doctor dispatches the workflow; it pushes the pictures to `{RESHOOT_BRANCH}` and the next run opens the pull request."
    return [Finding(f"media:{name}:reshoot", "media", "info", f"{name}: re-shoot {len(ids)} picture(s) in CI", line, [line], "dispatch", name,
                    {"repo": name, "ids": ids},
                    dispatch={"repo": name, "workflow": workflow, "ref": base, "inputs": {"only": ",".join(ids)}})]


def check_tags(github: dict, lab: dict | None = None) -> list[Finding]:
    out = []
    for run in github.get("tag_runs") or []:
        if run.get("conclusion") not in ("failure", "timed_out", "startup_failure") or run.get("later_success"):
            continue
        repo, tag = run.get("repo"), run.get("tag")
        evidence = [f"[{repo} {run.get('workflow')} for tag `{tag}`]({run.get('url')}) ended {run.get('conclusion')} (attempt {run.get('attempt') or 1}); "
                    "no later run for that tag passed."]
        if run.get("signature"):
            evidence.append(f"Its log ends on a known flake: {run['signature']}.")
        out.append(Finding(f"tags:{repo}:{tag}:{run.get('workflow')}", "tags", "block", f"{repo} release `{tag}`: {run.get('workflow')} failed",
                           evidence[0], evidence, "ticket", repo, {"repo": repo, "tag": tag, "run": run.get("run_id")},
                           "A release tag's workflow failed, so that release is not out.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFind why, fix it, and rerun the tag's workflow or cut the next release.\n\n"
                             "## Done when\n\nThe release's workflow has passed."))
    return out


_VERSION = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-rc\.?(\d+))?$")


def _version(tag: str):
    match = _VERSION.match(tag or "")
    if not match:
        return None
    major, minor, patch, rc = match.groups()
    return (int(major), int(minor), int(patch), int(rc) if rc else 10 ** 6)


def check_channel(github: dict, lab: dict | None = None) -> list[Finding]:
    now = parse_time(github.get("taken_at"))
    out = []
    for item in github.get("releases") or []:
        repo = item.get("repo")
        stable = [r for r in item.get("list") or [] if not r.get("prerelease") and _version(r.get("tag"))]
        rcs = [r for r in item.get("list") or [] if r.get("prerelease") and _version(r.get("tag"))]
        if not rcs or not now:
            continue
        newest_rc = max(rcs, key=lambda r: _version(r["tag"]))
        newest_stable = max(stable, key=lambda r: _version(r["tag"])) if stable else None
        if newest_stable and _version(newest_stable["tag"]) > _version(newest_rc["tag"]):
            continue
        if newest_stable and _version(newest_stable["tag"])[:3] == _version(newest_rc["tag"])[:3]:
            continue
        published = parse_time(newest_rc.get("published_at"))
        if not published or now - published < timedelta(days=RC_STALE_DAYS) or not newest_rc.get("green"):
            continue
        evidence = [f"{repo}'s newest release candidate `{newest_rc['tag']}` (published {newest_rc.get('published_at')}, every run for its tag green) is "
                    f"newer than its stable release `{newest_stable['tag'] if newest_stable else 'none'}`, for {(now - published).days} days."]
        out.append(Finding(f"channel:{repo}:{newest_rc['tag']}", "channel", "slow", f"{repo}: stable is behind the tested `{newest_rc['tag']}`", evidence[0],
                           evidence, "ticket", repo, {"repo": repo, "rc": newest_rc["tag"]},
                           "The stable channel is behind a release candidate that passed its checks.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nDecide whether to promote it (the repository's release process) or say why not.\n"))
    return out


def check_credentials(github: dict, lab: dict | None) -> list[Finding]:
    """A credential the broker holds that expires within
    CREDENTIAL_WARN_DAYS (or has expired), or that a service refused in the
    last CREDENTIAL_REFUSAL_HOURS: one finding each, action `ticket` only
    (rotating a credential is the owner's job). One that renews itself (the
    Linear app's access token) never warns for its expiry. The fingerprint is
    the credential, the problem and the date or reason, not the counts or
    times, so the same problem is reported once, not every hour."""
    block = (lab or {}).get("credentials")
    if not isinstance(block, dict) or block.get("schema") != 1 or not isinstance(block.get("items"), list):
        return []
    now = parse_time((lab or {}).get("taken_at")) or parse_time(github.get("taken_at"))
    if now is None:
        return []
    lab_repo = github.get("lab_repo") or ""
    out = []
    for item in block["items"][:200]:
        if not isinstance(item, dict) or not _CREDENTIAL_NAME.fullmatch(str(item.get("name") or "")):
            continue
        name = item["name"]
        service = str(item.get("service") or "")
        service = service if service in CREDENTIAL_HOW else "other"
        how = CREDENTIAL_HOW.get(service, "Replace it in the lab's secret store where the broker reads it.")
        expires = parse_time(item.get("expires_at"))
        if expires is not None and item.get("renews") != "auto" and expires - now <= timedelta(days=CREDENTIAL_WARN_DAYS):
            days = (expires - now).total_seconds() / 86400
            when = f"expired on {iso(expires)[:10]}" if days <= 0 else f"expires on {iso(expires)[:10]}, in {days:.1f} days"
            source = {"metadata": "the operator's date stored beside it", "oauth": "the token answer"}.get(str(item.get("expiry")), "the broker")
            evidence = [f"The broker's credential `{name}` ({service}) {when} (from {source})."]
            out.append(Finding(f"credentials:{name}:expiry", "credentials", "block" if days <= 0 else "slow", f"Credential `{name}` {when.split(',')[0]}",
                               evidence[0], evidence, "ticket", lab_repo, {"credential": name, "problem": "expiry", "expires_at": iso(expires)[:10]},
                               "The shift doctor found a credential the account broker holds that is about to stop working.\n\n## Evidence\n\n"
                               + "\n".join(f"- {line}" for line in evidence)
                               + f"\n\n## What to do\n\n{how} Never paste a token into an issue, a pull request or a chat.\n\n"
                                 "## Done when\n\nThe broker's start line and the next shift doctor run show a later expiry for it."))
        refused = parse_time(item.get("last_refused"))
        count = item.get("refusals_24h") if isinstance(item.get("refusals_24h"), int) and not isinstance(item.get("refusals_24h"), bool) else 0
        if refused is not None and timedelta(0) <= now - refused <= timedelta(hours=CREDENTIAL_REFUSAL_HOURS):
            reason = str(item.get("refused_reason") or "")
            reason = reason if _CREDENTIAL_WORD.fullmatch(reason) else "refused"
            last_ok = parse_time(item.get("last_ok"))
            failing = last_ok is None or last_ok < refused
            evidence = [f"The broker's credential `{name}` ({service}) was refused ({reason}) {max(count, 1)} time(s) in the last "
                        f"{CREDENTIAL_REFUSAL_HOURS} hours, last at {iso(refused)}."]
            evidence.append(f"It worked again since, at {iso(last_ok)}." if not failing else
                            ("It has not worked since." if last_ok else "The broker has not seen it work since it started."))
            if item.get("present") is False:
                evidence.append("The broker holds no such credential now (its file is missing).")
            out.append(Finding(f"credentials:{name}:refused", "credentials", "block" if failing else "slow", f"Credential `{name}` was refused ({reason})",
                               evidence[0], evidence, "ticket", lab_repo, {"credential": name, "problem": "refused", "reason": reason},
                               "The shift doctor found a credential the account broker holds that a service refused.\n\n## Evidence\n\n"
                               + "\n".join(f"- {line}" for line in evidence)
                               + f"\n\n## What to do\n\nFind why it was refused (expired, revoked, a scope or a role taken away, or a run that names an "
                                 f"account with no token). {how} Never paste a token into an issue, a pull request or a chat.\n\n"
                                 "## Done when\n\nA day passes with no refusal of it."))
    return out


_GCP_KID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_GCP_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")


def check_gcp(github: dict, lab: dict | None) -> list[Finding]:
    """The company's cloud identity (the broker's `gcp` block, docs/gcp.md):

    * the cluster's signing key changed (a k3s key rotation) and the
      company's workload identity provider was given other keys: every token
      exchange is refused until the provider has the new public keys. One
      ticket: for a company the lab set up (`managed: lab`), run the owner's
      setup command again (the block's `setup_command`); for one that keeps its own Terraform
      (`external`), send it the new public JWKS for its own pull request;
    * a certificate of the company's edge that ends within 21 days: one
      ticket per certificate and date.

    Names, key ids and dates only; a key id is public."""
    block = (lab or {}).get("gcp")
    if not isinstance(block, dict) or block.get("schema") != 1 or block.get("held") is True:
        return []
    business = str(block.get("business") or "")
    project = str(block.get("project") or "")
    if not _GCP_NAME.fullmatch(business) or not _GCP_NAME.fullmatch(project):
        return []
    lab_repo = github.get("lab_repo") or ""
    out = []
    kids = [k for k in block.get("provider_kids") or [] if isinstance(k, str) and _GCP_KID.fullmatch(k)]
    signing = block.get("signing_kid") if isinstance(block.get("signing_kid"), str) and _GCP_KID.fullmatch(block.get("signing_kid") or "") else ""
    if signing and signing not in kids:
        command = block.get("setup_command") if isinstance(block.get("setup_command"), str) else ""
        command = command if re.fullmatch(r"[a-z][a-z0-9-]{0,30} connect gcloud --company [a-z][a-z0-9-]{0,62} --project [a-z][a-z0-9-]{4,29}", command) else ""
        external = block.get("managed") == "external" or not command
        evidence = [f"The lab's service-account tokens are now signed with key `{signing}`; {business}'s workload identity provider in "
                    f"`{project}` was given {', '.join(f'`{k}`' for k in kids) or 'no recorded key ids'} (`gcp.{business}.jwks_kids`)."]
        how = ("The company keeps its own Terraform for the provider. Send it the lab's new public keys (they are public, not a secret): "
               "`kubectl get --raw /openid/v1/jwks`. It updates the provider's JWKS by a pull request in its own infrastructure repository; "
               f"then record the new key ids in the lab's `gcp.{business}.jwks_kids`." if external else
               f"Run the owner's one-time setup again, which uploads the lab's current public keys and records their ids: "
               f"`{command}`.")
        out.append(Finding(f"gcp:{business}:keys:{signing}", "gcp", "block", f"{business}'s cloud identity: the lab's signing key changed",
                           evidence[0], evidence, "ticket", lab_repo, {"business": business, "problem": "keys", "kid": signing},
                           "The shift doctor found that the key the lab signs its service-account tokens with is not one the company's "
                           "Google Cloud workload identity provider trusts, so the agents' cloud identity stops working.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence) + f"\n\n## What to do\n\n{how}\n\n"
                           "## Done when\n\nThe next shift doctor run shows the signing key among the provider's key ids."))
    for secret in (block.get("secrets_stale") or [])[:50]:
        if not isinstance(secret, dict) or not isinstance(secret.get("name"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", secret["name"]):
            continue
        age = secret.get("age_days") if isinstance(secret.get("age_days"), int) and not isinstance(secret.get("age_days"), bool) else None
        name = secret["name"]
        evidence = [f"{business}'s secret `{name}` in `{project}` has had no new version for {age} days and no rotation schedule "
                    f"(stale after {block.get('secret_stale_days') or 365} days). Metadata only: no agent reads a secret's value."]
        out.append(Finding(f"gcp:{business}:secret:{name}", "gcp", "slow", f"Rotate {business}'s secret `{name}`", evidence[0], evidence, "ticket",
                           lab_repo, {"business": business, "problem": "secret", "name": name},
                           "The shift doctor found a secret of the company's project that has not been rotated for a long time.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do (a founders' step)\n\nAdd a new version of the secret in Secret Manager, move its users to it, "
                             "then disable the old version; or give it a rotation schedule. Never paste a secret into an issue, a pull request or a chat.\n\n"
                             "## Done when\n\nThe secret has a version newer than the stale age, or a rotation schedule.",
                           ticket_title=f"Rotate {business}'s secret {name}", lane="owner"))
    for cert in (block.get("certificates_expiring") or [])[:20]:
        if not isinstance(cert, dict) or not isinstance(cert.get("name"), str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", cert["name"]):
            continue
        ends = parse_time(cert.get("expires_at"))
        if ends is None:
            continue
        name, day = cert["name"], iso(ends)[:10]
        days = cert.get("days_left") if isinstance(cert.get("days_left"), int) and not isinstance(cert.get("days_left"), bool) else None
        evidence = [f"{business}'s certificate `{name}` in `{project}` ends on {day}" + (f", in {days} days." if days is not None else ".")]
        out.append(Finding(f"gcp:{business}:cert:{name}:{day}", "gcp", "block" if days is not None and days <= 7 else "slow",
                           f"{business}: certificate `{name}` ends on {day}", evidence[0], evidence, "ticket", lab_repo,
                           {"business": business, "problem": "certificate", "name": name, "day": day},
                           "The shift doctor found a certificate of the company's edge that ends within 21 days.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nA managed certificate renews itself when its domains still point at the load balancer: "
                             "check its state and the DNS. A self-managed one is replaced through the company's infrastructure as code.\n\n"
                             "## Done when\n\nThe certificate's end is more than 21 days away."))
    return out


# Spend (the broker's `spend` block, docs/tools.md): warn at this share of a
# budget.
SPEND_WARN_SHARE = 0.8
_SPEND_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
_SPEND_PERIOD = re.compile(r"[0-9]{4}-(W[0-9]{2}|[0-9]{2}(-[0-9]{2})?)")


def check_spend(github: dict, lab: dict | None) -> list[Finding]:
    """A business's acts against its founders' budgets (docs/tools.md): a
    warning at 80% of a period's budget, and a report of acts refused for
    the budget in the last day, of acts held because their cost passed what
    was reserved, of calls whose cost was not known (counted at what was
    held), and of a switched-off or ledger-less broker. Reports only
    (action `none`): a budget is the founders' to change, never a check's.
    Each once per period and problem."""
    block = (lab or {}).get("spend")
    if not isinstance(block, dict) or block.get("schema") != 1 or not isinstance(block.get("items"), list):
        return []
    out = []
    for item in block["items"][:20]:
        if not isinstance(item, dict) or not _SPEND_NAME.fullmatch(str(item.get("connection") or "")) or not _SPEND_PERIOD.fullmatch(str(item.get("period_key") or "")):
            continue
        name, period, unit = item["connection"], item["period_key"], str(item.get("unit") or "")[:8]

        def number(key):
            value = item.get(key)
            return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

        spent, budget, share = number("spent"), number("budget"), number("share")
        line = f"`{name}`: {spent:g} of {budget:g} {unit} spent this {item.get('period') or 'period'} ({period})"
        found = []
        if budget and share >= SPEND_WARN_SHARE:
            found.append(("share", "slow", f"Spend on `{name}` is at {share * 100:.0f}% of its budget", [line + "."]))
        if number("refused_for_budget_24h"):
            found.append(("refused", "info", f"{number('refused_for_budget_24h'):g} act(s) on `{name}` refused for the budget today",
                          [line + f"; {number('refused_for_budget_24h'):g} act(s) refused for the budget or a hold in the last 24 hours."]))
        held = [h for h in item.get("held") or [] if isinstance(h, str) and _SPEND_NAME.fullmatch(h)][:5]
        if held:
            found.append(("held", "slow", f"Act(s) held on `{name}`: {', '.join(held)}",
                          [line + f"; held for the rest of the period because a reported cost passed what was reserved or estimated: {', '.join(held)}."]))
        if number("unknown"):
            found.append(("unknown", "slow", f"{number('unknown'):g} act(s) on `{name}` with no known cost",
                          [line + f"; {number('unknown'):g} call(s) sent with no answer to trust, counted at what was reserved: check the product's own bill."]))
        if item.get("ledger") is False:
            found.append(("ledger", "slow", "The broker has no spend ledger: no act is made", ["The broker could not open its spend ledger (its state directory)."]))
        for problem, severity, title, evidence in found:
            out.append(Finding(f"spend:{name}:{problem}", "spend", severity, title, evidence[0], evidence, "none", "",
                               {"connection": name, "problem": problem, "period": period}))
    return out


def check_mirrors(github: dict, lab: dict | None = None) -> list[Finding]:
    """A schedule whose prompt restates a section of another file
    (`mirrors`, docs/schedules.md): when that section has changed since the
    copy was made (its fingerprint differs from `mirrors_sha256`), or is gone,
    one ticket in this repository to bring the copy up to date. Nobody has to
    remember the copy exists."""
    out = []
    control = github.get("control_repo") or ""
    for item in github.get("mirrors") or []:
        schedule_id, source = item.get("schedule"), item.get("source")
        if not schedule_id or not source or not control or item.get("actual") == item.get("expected"):
            continue
        gone = not item.get("found")
        evidence = [f"`schedules/{schedule_id}.md` restates [{source}]({item.get('url')}) as it was when its fingerprint was taken "
                    f"(`{str(item.get('expected'))[:12]}`); " + ("that heading is no longer in the file." if gone
                                                                 else f"the section's fingerprint is now `{str(item.get('actual'))[:12]}`.")]
        out.append(Finding(f"mirrors:{schedule_id}", "mirrors", "slow", f"{schedule_id}: the copy of {source} in its brief is out of date", evidence[0],
                           evidence, "ticket", control, {"schedule": schedule_id, "actual": item.get("actual")},
                           f"The scheduled job `{schedule_id}` carries a copy of a section of another file in its brief (it reads the web, so it never "
                           "reads that file itself). The section changed, so the job works from an old copy.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\nRead the section, bring the list in `schedules/{schedule_id}.md` in step with it (names of models, "
                             "tools or whatever it restates; never host names or addresses), and set `mirrors_sha256` to the new fingerprint "
                             "(`schedules.section_sha256` of the section)" + (", or point `mirrors` at the heading it moved to" if gone else "") + ".\n\n"
                             "## Done when\n\nThe next shift doctor run finds the fingerprints equal."))
    return out


# ------------------------------------------------------ checks before merge

MAX_GAP_JOBS = 20
# Events that run a workflow on a pull request before it merges.
PR_EVENTS = ("pull_request", "pull_request_target", "merge_group")
_FILTERS = ("branches", "branches-ignore", "tags", "tags-ignore", "paths", "paths-ignore")
_ON_KEY = re.compile(r"""^(?:on|"on"|'on'|true)\s*:(.*)$""")
_JOBS_KEY = re.compile(r"^jobs\s*:\s*$")
# Words in a job's id or name that say it publishes or deploys: such a job
# is meant to run after a merge, and alone it is no gap, unless it also
# builds or tests (CHECK_WORDS: "Build, sign and publish" builds, and a
# build that breaks only after the merge is the gap: a product's packages,
# 2026-11-30). The words are matched whole, after splitting on anything but
# letters and digits.
PUBLISH_WORDS = frozenset((
    "deploy", "deploys", "deployment", "publish", "publishes", "release", "releases", "pages", "upload", "push", "pin", "pins", "mirror", "sync",
    "notify", "promote", "ghcr", "bump", "tag", "tags", "changelog", "label", "labels", "stale", "backup", "announce", "dispatch", "trigger",
    "rollout", "ship", "registry", "attest", "sbom", "cleanup", "prune",
))
CHECK_WORDS = frozenset((
    "build", "builds", "test", "tests", "check", "checks", "lint", "compile", "package", "packages", "verify", "typecheck", "ci", "e2e", "unit",
    "smoke", "validate", "clippy", "fmt",
))


def _plain(line: str) -> str:
    """A line without a comment that starts after a space (a `#` inside
    quotes is rare in the parts read here)."""
    return re.sub(r"(?:^|\s)#.*$", "", line).rstrip()


def _scalar(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _inline_list(text: str) -> list:
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(part) for part in text[1:-1].split(",") if _scalar(part)]
    return [_scalar(text)] if _scalar(text) and _scalar(text) not in ("null", "~") else []


def _top_block(lines: list, index: int) -> list:
    """(indent, text) of the lines under a top-level key, up to the next
    top-level key; blank and comment lines left out."""
    out = []
    for raw in lines[index + 1:]:
        if raw[:1] not in (" ", "\t", "") and not raw.startswith("#"):
            break
        text = _plain(raw)
        if text.strip():
            out.append((len(text) - len(text.lstrip(" ")), text.strip()))
    return out


def workflow_triggers(text: str) -> dict | None:
    """The events a workflow file runs on, each with the branch, tag and
    path filters it names: {"push": {"branches": ["main"]}, "pull_request":
    {}}. Reads the forms GitHub takes (`on: push`, `on: [push, pull_request]`,
    a block of events, each filter inline or as a list; YAML 1.1's `on` that
    some parsers read as true). None when it cannot be read (a flow mapping
    for the whole `on:`); {} when the file has no `on:`."""
    lines = (text or "").splitlines()
    for index, raw in enumerate(lines):
        if raw[:1] in (" ", "\t", "#", ""):
            continue
        found = _ON_KEY.match(_plain(raw))
        if not found:
            continue
        value = found.group(1).strip()
        if value.startswith("{"):
            return None
        if value:
            return {event: {} for event in _inline_list(value)}
        events: dict = {}
        block = _top_block(lines, index)
        if not block:
            return {}
        level = min(indent for indent, _ in block)
        event, filt, filt_indent = None, None, None
        for indent, content in block:
            if indent == level:
                filt, filt_indent = None, None
                if content.startswith("- "):
                    events[_scalar(content[2:])] = {}
                    event = None
                    continue
                key, _, rest = content.partition(":")
                event = _scalar(key)
                events[event] = {}
                rest = rest.strip()
                if rest.startswith("{"):
                    for name, values in re.findall(r"([a-z-]+)\s*:\s*(\[[^\]]*\]|[^,}]+)", rest):
                        if name in _FILTERS:
                            events[event][name] = _inline_list(values)
                continue
            if event is None:
                continue
            if content.startswith("- ") or content == "-":
                if filt and (filt_indent is None or indent >= filt_indent):
                    events[event][filt].append(_scalar(content[2:]))
                continue
            if ":" not in content:
                continue
            key, _, rest = content.partition(":")
            key = _scalar(key)
            if filt_indent is not None and indent > filt_indent:
                continue
            filt_indent = indent
            if key in _FILTERS:
                filt = key
                events[event][key] = _inline_list(rest) if rest.strip() else []
            else:
                filt = None
        return events
    return {}


def workflow_jobs(text: str) -> list:
    """[(job id, its `name` or '')] of a workflow file, in file order."""
    lines = (text or "").splitlines()
    for index, raw in enumerate(lines):
        if not _JOBS_KEY.match(_plain(raw)):
            continue
        block = _top_block(lines, index)
        if not block:
            return []
        level = min(indent for indent, _ in block)
        jobs: list = []
        child = None
        for indent, content in block:
            if indent == level and content.endswith(":"):
                jobs.append([_scalar(content[:-1]), ""])
                child = None
            elif jobs and indent > level:
                child = indent if child is None else child
                if indent == child and content.startswith("name:"):
                    jobs[-1][1] = _scalar(content[5:])
        return [(job, name) for job, name in jobs]
    return []


def _glob(pattern: str):
    """GitHub's filter pattern as a regular expression: `*` within one
    path part, `**` across them, `?` and `+` on the character before, `[...]`
    a class (docs: "Filter pattern cheat sheet")."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] in "?+":
            out, i = out + pattern[i], i + 1
        elif pattern[i] == "[" and "]" in pattern[i:]:
            end = pattern.index("]", i)
            out, i = out + pattern[i:end + 1], end + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


def _matches(patterns, name: str) -> bool:
    """The last pattern that matches decides; one starting with `!` excludes."""
    result = False
    for pattern in patterns or ():
        negative = pattern.startswith("!")
        try:
            hit = _glob(pattern[1:] if negative else pattern).match(name)
        except re.error:
            hit = None
        if hit:
            result = not negative
    return result


def _branch_allowed(filters: dict, branch: str) -> bool:
    if filters.get("branches"):
        return _matches(filters["branches"], branch)
    if filters.get("branches-ignore"):
        return not _matches(filters["branches-ignore"], branch)
    return True


def runs_on_push(triggers: dict, branch: str) -> bool:
    """Does a push to `branch` run it? A push filtered to tags only runs
    for tags, never for a branch."""
    if "push" not in (triggers or {}):
        return False
    filters = triggers["push"] or {}
    if not filters.get("branches") and not filters.get("branches-ignore") and (filters.get("tags") or filters.get("tags-ignore")):
        return False
    return _branch_allowed(filters, branch)


def runs_on_pull_requests(triggers: dict, branch: str) -> bool:
    """Does a pull request into `branch` (or its merge queue) run it?"""
    return any(event in (triggers or {}) and _branch_allowed(triggers[event] or {}, branch) for event in PR_EVENTS)


def publishes(job_id: str, name: str) -> bool:
    words = {w for w in re.split(r"[^a-z0-9]+", f"{job_id} {name}".lower()) if w}
    return bool(words & PUBLISH_WORDS) and not words & CHECK_WORDS


def ci_gaps(text: str, branch: str) -> dict | None:
    """What one workflow file tells the `ci_gap` check: None when it runs
    on pull requests too, or not on a push to `branch`; else {"jobs":
    [{"id", "name", "publishes"}], "paths": bool (the push is filtered by
    paths), "unread": bool}."""
    triggers = workflow_triggers(text)
    jobs = [{"id": job[:100], "name": name[:100], "publishes": publishes(job, name)} for job, name in workflow_jobs(text)][:MAX_GAP_JOBS]
    if triggers is None:
        return {"jobs": jobs, "paths": False, "unread": True}
    if not runs_on_push(triggers, branch) or runs_on_pull_requests(triggers, branch):
        return None
    push = triggers.get("push") or {}
    return {"jobs": jobs, "paths": bool(push.get("paths") or push.get("paths-ignore")), "unread": False}


def check_ci_gap(github: dict, lab: dict | None = None) -> list[Finding]:
    """A repository whose checks run when a change lands on its default
    branch but not on the pull request before it (2026-11-30: a
    break got through that gap). One decision-ready ticket per repository,
    in the coordinator's lane: run them on pull requests too, or say they
    are meant to run only after a merge. A workflow whose every job
    publishes or deploys (PUBLISH_WORDS) is listed but alone makes no
    finding. Its fingerprint is the set of workflow files, so the ticket is
    filed once, and again only when that set changes."""
    from . import ticketstyle

    out = []
    for item in github.get("workflow_files") or []:
        repo, branch = item.get("repo"), item.get("default_branch") or "main"
        gaps = [w for w in item.get("gaps") or [] if isinstance(w, dict) and w.get("path")]
        checks_ = [w for w in gaps if w.get("unread") or any(not j.get("publishes") for j in w.get("jobs") or []) or not w.get("jobs")]
        if not repo or not checks_:
            continue
        evidence = []
        for workflow in sorted(gaps, key=lambda w: w["path"]):
            jobs = ", ".join(f"`{j['id']}`" + (f" ({j['name']})" if j.get("name") and j["name"] != j["id"] else "") + (" [publishes]" if j.get("publishes") else "")
                             for j in workflow.get("jobs") or []) or "no jobs read"
            how = ("its `on:` could not be read; check it by hand" if workflow.get("unread")
                   else f"runs on a push to `{branch}`" + (" (filtered by paths)" if workflow.get("paths") else "") + ", not on pull requests")
            evidence.append(f"[`{workflow['path']}`](https://github.com/{github.get('org')}/{repo}/blob/{branch}/{workflow['path']}) {how}: jobs {jobs}")
        paths = sorted(w["path"] for w in checks_)
        title = f"Run the checks of {repo} on pull requests, not only after merge"
        if len(title) > ticketstyle.MAX_TITLE:
            title = f"Run {repo}'s checks before merge, not after"[: ticketstyle.MAX_TITLE]
        entry = {
            "title": title,
            "what": (f"Some of the automatic checks of {repo} run only after a change has landed on its main branch, "
                     "never on the pull request before it."),
            "why": (f"A change can pass review and merge while these checks would have failed, so the main branch breaks and everyone "
                    f"working on {repo} finds out later. That is how a break reached a main branch on 2026-11-30. "
                    f"{len(checks_)} workflow file(s) here have the gap."),
            "if_accepted": ("A ghost or the coordinator adds pull requests to when these checks run, so a failing change is stopped "
                            "before it merges. Workflows that only publish or deploy stay as they are."),
            "if_declined": ("Nothing changes. These checks keep running only after a merge, and a break is found after it lands. "
                            "This ticket is not filed again unless the list of workflows changes."),
            "risk": ("Small: a few lines per workflow file. More checks run on each pull request, so they take a little longer; "
                     "the change goes through the usual review."),
            "paths": paths,
            "evidence": [f"{repo}:{p}" for p in paths],
            "acceptance": (f"Each listed workflow in {repo} also runs on a pull request into {branch} (its on: block has "
                           "pull_request), or the coordinator writes on this ticket that it is meant to run only after a merge."),
            "kind": "ci-fix", "size": 4 * len(paths), "repo": repo,
            "not_in_scope": "Jobs that only publish or deploy (marked [publishes]) are meant to run after a merge.",
        }
        doc = ticketstyle.document(entry, "The hourly shift doctor, which reads every repository's workflow files.", f"doctor/ci_gap/{repo}")
        body = ticketstyle.markdown(doc, small=False)
        body = body.replace(f"### {ticketstyle.DETAILS_HEADING}\n\n", f"### {ticketstyle.DETAILS_HEADING}\n\n"
                            + "\n".join(f"- {line}" for line in evidence) + "\n", 1)
        out.append(Finding(f"ci_gap:{repo}", "ci_gap", "slow", f"{repo}: checks run after merge but not on pull requests",
                           f"{len(checks_)} workflow file(s) run on a push to `{branch}` and not on pull requests", evidence, "ticket", repo,
                           {"repo": repo, "workflows": paths}, body, ticket_title=title, lane="coordinator", kind="ci-fix", paths=paths))
    return out


# ------------------------------------------------------- silent schedules

# A digest that names a run that "succeeded" but produced nothing is matched
# to its run by time: created between the run's start and this long after
# its last update.
DIGEST_SLACK_MINUTES = 15
# GitHub starts a scheduled workflow late at busy times: a cron run is
# missing only when it is this much later than twice its interval.
CRON_SLACK_MINUTES = 30
# The kinds of schedule that file a digest at every run (a wrap-up files
# one only for a new call; a doctor only when something changed, and at
# least once a day: `write_up_due`).
EVERY_RUN_DIGEST = ("digest", "retro", "corrections")


def _ago(hours: float) -> str:
    return f"{hours / 24:.1f} days" if hours >= 48 else f"{hours:.1f} h"


def check_silent_schedules(github: dict, lab: dict | None = None) -> list[Finding]:
    """A scheduled job that has stopped without saying so (docs/shift-doctor.md,
    "Silent schedules"). The talk this answers showed a loop dead for 42
    hours: it ticked every hour, its gate script exited 0 on failure, and
    every run looked fine. Here, from the control repository's records:

      * an enabled schedule with no run, or no digest, for more than twice
        its longest interval (`interval_hours`; a doctor's digest: twice a
        day or its interval, whichever is longer);
      * its newest run concluded `success` but filed no digest, or filed a
        "(failed)" digest: the workflow went green while its job failed;
      * an hourly schedule that went quiet for more than two hours in the
        last day, and came back (reported once, nothing to do);
      * a scheduled workflow of the control repository that GitHub switched
        off for inactivity (action `rearm`: switched back on), that a person
        switched off (reported only), or whose cron has not fired for twice
        its interval.

    A schedule with no run and no digest at all in the window is judged
    only once it has been known for twice its interval (`first_seen`): a
    new schedule is not silent."""
    out = []
    health = github.get("schedule_health") or {}
    taken = parse_time(github.get("taken_at"))
    control = github.get("control_repo") or ""
    if not taken or not control or not isinstance(health, dict):
        return out
    window_from = parse_time(health.get("runs_from"))
    window_h = (taken - window_from).total_seconds() / 3600 if window_from else 0.0
    for item in health.get("schedules") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        sid, kind = str(item["id"]), str(item.get("kind") or "digest")
        interval = float(item.get("interval_hours") or 24)
        limit = max(2.0, 2 * interval)
        runs = sorted((r for r in item.get("runs") or [] if parse_time(r.get("created_at"))), key=lambda r: r["created_at"], reverse=True)
        digests = sorted((d for d in item.get("digests") or [] if parse_time(d.get("created_at"))), key=lambda d: d["created_at"], reverse=True)
        first_seen = parse_time(item.get("first_seen"))
        if not runs and not digests and (first_seen is None or (taken - first_seen).total_seconds() / 3600 < limit):
            continue
        problems, evidence = [], []
        last_run = parse_time(runs[0]["created_at"]) if runs else None
        if limit <= window_h:
            if last_run is None:
                problems.append("no_run")
                evidence.append(f"`{sid}` ({item.get('when')}) has no run of schedule.yml since {iso(window_from)}, "
                                f"more than twice its interval of {_ago(interval)}.")
            elif (taken - last_run).total_seconds() / 3600 > limit:
                problems.append("no_run")
                evidence.append(f"`{sid}` ({item.get('when')}) last ran [{_ago((taken - last_run).total_seconds() / 3600)} ago]({runs[0].get('url')}), "
                                f"more than twice its interval of {_ago(interval)}.")
        if kind != "wrapup" and "no_run" not in problems:
            dlimit = max(2.0, 2 * max(interval, 24.0)) if kind == "doctor" else limit
            if item.get("quiet_hours"):
                # A `skip_unchanged` job writes at least once every quiet_hours;
                # its runs in between say "checked, nothing new" instead.
                dlimit = max(dlimit, 2 * float(item["quiet_hours"]))
            last_digest = parse_time(digests[0]["created_at"]) if digests else None
            digest_from = parse_time(item.get("digests_from"))
            known_h = (taken - digest_from).total_seconds() / 3600 if digest_from else 0.0
            if dlimit <= known_h and (last_digest is None or (taken - last_digest).total_seconds() / 3600 > dlimit):
                problems.append("no_digest")
                evidence.append(f"`{sid}` filed no digest for more than {_ago(dlimit)}"
                                + (f" (the newest: [{digests[0].get('title')}]({digests[0].get('url')}), {digests[0].get('created_at')})." if digests else "."))
        done = [r for r in runs if r.get("status") == "completed"]
        if kind in EVERY_RUN_DIGEST and done and done[0].get("conclusion") == "success":
            run = done[0]
            start, end = parse_time(run.get("created_at")), parse_time(run.get("updated_at")) or parse_time(run.get("created_at"))
            matched = [d for d in digests if start <= parse_time(d["created_at"]) <= end + timedelta(minutes=DIGEST_SLACK_MINUTES)]
            if not matched and run.get("id") in (item.get("checked_runs") or []):
                pass  # it checked and found nothing new (docs/schedules.md, "Free when nothing moved")
            elif not matched:
                problems.append("success_without_digest")
                evidence.append(f"Its newest finished run [succeeded]({run.get('url')}) ({run.get('created_at')}) but filed no digest: "
                                "the workflow is green while the job did nothing.")
            elif any(str(d.get("title") or "").rstrip().endswith("(failed)") for d in matched):
                problems.append("success_but_failed")
                failed = next(d for d in matched if str(d.get("title") or "").rstrip().endswith("(failed)"))
                evidence.append(f"Its newest finished run [succeeded]({run.get('url')}) ({run.get('created_at')}) while its job failed: "
                                f"[{failed.get('title')}]({failed.get('url')}).")
        if problems:
            out.append(Finding(
                f"silent_schedules:{sid}", "silent_schedules", "slow", f"The scheduled job `{sid}` has stopped without saying so", evidence[0], evidence,
                "ticket", control, {"schedule": sid, "problems": sorted(problems), "last_run": (runs[0].get("id") if runs else None)},
                f"The scheduled job `{sid}` ({item.get('when')}) is enabled but has stopped doing its work, and nothing failed loudly.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence)
                + "\n\n## What to do\n\nRead the tick's plan for why it is not started (its `schedules` part says why for each job: no account free, "
                  "its window passed, tried too often today), or the newest run's model and file jobs for why it filed nothing. Fix the cause, "
                  "never by making the run report success.\n\n## Done when\n\nThe job runs on time again and each run files its digest; the "
                  "next shift doctor run clears this.",
                lane="coordinator", kind="ops"))
        if item.get("hourly"):
            times = sorted(t for t in (parse_time(r["created_at"]) for r in runs) if t and taken - t <= timedelta(hours=24))
            for before, after in zip(times, times[1:]):
                hours = (after - before).total_seconds() / 3600
                if hours > limit:
                    line = (f"`{sid}` ran at {iso(before)} and next at {iso(after)}: {hours:.1f} h with no run of an hourly job. "
                            "It runs again; nothing to do but know it happened.")
                    out.append(Finding(f"silent_schedules:{sid}:gap:{iso(before)}", "silent_schedules", "info", f"`{sid}` was silent for {hours:.1f} h",
                                       line, [line], "none", "", {"schedule": sid, "from": iso(before), "to": iso(after)}))
    for flow in health.get("workflows") or []:
        if not isinstance(flow, dict) or not flow.get("path"):
            continue
        path, state = str(flow["path"]), str(flow.get("state") or "")
        link = f"https://github.com/{github.get('org')}/{control}/actions/workflows/{path.rsplit('/', 1)[-1]}"
        if state == "disabled_inactivity":
            line = f"GitHub switched [`{path}`]({link}) off for inactivity: its cron no longer runs."
            out.append(Finding(f"silent_schedules:workflow:{path}", "silent_schedules", "block", f"`{path}` was switched off by GitHub",
                               line, [line], "rearm", control, {"path": path, "state": state}, rearm={"workflow_id": flow.get("id"), "path": path}))
        elif state == "disabled_manually":
            line = f"[`{path}`]({link}) is switched off by a person: its cron does not run. The doctor never switches back on what a person switched off."
            out.append(Finding(f"silent_schedules:workflow:{path}", "silent_schedules", "info", f"`{path}` is switched off", line, [line], "none", "",
                               {"path": path, "state": state}))
        elif state == "active" and flow.get("interval_minutes"):
            last = parse_time(flow.get("last_run_at"))
            allowed = max(2 * float(flow["interval_minutes"]), float(flow["interval_minutes"]) + CRON_SLACK_MINUTES)
            if last is not None and minutes(last, taken) > allowed:
                line = (f"[`{path}`]({link}) runs on a cron every {int(flow['interval_minutes'])} min or so, but its newest run "
                        f"[started {minutes(last, taken):.0f} min ago]({flow.get('last_run_url')}).")
                out.append(Finding(f"silent_schedules:workflow:{path}", "silent_schedules", "block", f"`{path}` has stopped running on its cron", line,
                                   [line], "ticket", control, {"path": path, "state": state, "last_run": flow.get("last_run_at")},
                                   "A scheduled workflow of this repository has stopped firing, though GitHub shows it switched on.\n\n## Evidence\n\n"
                                   f"- {line}\n\n## What to do\n\nLook at GitHub's status for scheduled-workflow delays first. If it is only this "
                                   "repository, switch the workflow off and on again in the Actions tab (that re-arms its cron), and check that the "
                                   "file on the default branch still parses.\n\n## Done when\n\nIts runs start on the cron again.",
                                   lane="coordinator", kind="ops"))
    return out


# ---------------------------------------------------------------- tick gaps

# A gap between two tick runs' starts longer than this is reported:
# the heartbeat starts one every few minutes.
TICK_GAP_MINUTES = 15
# How far back the starts are read.
TICK_GAP_HOURS = 24
# The workflow token's own login: a run it started was started by a run.
ACTIONS_BOT = "github-actions[bot]"
# Who started the ticks again after a gap (`restarted_by`), in words.
TICK_RESTARTERS = {
    "person": "a person",
    "keeper": "the tick keeper (the account broker's dispatch of heartbeat.yml)",
    "schedule": "GitHub's hourly schedule of heartbeat.yml",
    "chain": "a beat of the heartbeat",
    "tick_schedule": "tick.yml's own schedule",
    "event": "a review or work run that ended (scripts/wake_tick.py)",
    "unknown": "nobody the records name",
}


def _started_by(run: dict, chain: str) -> tuple:
    """(who, login) for one run: its event and its triggering actor.
    `chain` is what the workflow token's own runs are called."""
    login, kind = str(run.get("by") or ""), str(run.get("by_type") or "")
    if run.get("event") == "schedule":
        return ("schedule" if chain == "chain" else "tick_schedule"), ""
    if kind == "User":
        return "person", login
    if kind == "Bot" and login and login != ACTIONS_BOT:
        # An App's bot: the keeper's App is the only one that starts heartbeat.yml.
        return "keeper", login
    if login == ACTIONS_BOT:
        return chain, ""
    return "unknown", login


def check_tick_gaps(github: dict, lab: dict | None = None) -> list[Finding]:
    """Gaps of more than TICK_GAP_MINUTES between the control repository's
    tick runs' starts in the last TICK_GAP_HOURS (docs/shift-doctor.md,
    `tick_gaps`), each with its start, end and length, and who
    started the ticks again: the newest heartbeat run created in the gap
    (it started the tick that ended it), else the tick run itself. A gap
    still open at the collection's time is reported as open. Report only."""
    data = github.get("tick_runs")
    taken = parse_time(github.get("taken_at"))
    control = github.get("control_repo") or ""
    if not taken or not control or not isinstance(data, dict) or not isinstance(data.get("tick"), list):
        return []
    since = taken - timedelta(hours=TICK_GAP_HOURS)

    def starts(runs) -> list:
        found = [(parse_time(r.get("created_at")), r) for r in runs or [] if isinstance(r, dict)]
        return sorted(((t, r) for t, r in found if t and since <= t <= taken), key=lambda pair: pair[0])

    ticks, beats = starts(data.get("tick")), starts(data.get("heartbeat"))
    out = []
    spans = [(a, b) for a, b in zip(ticks, ticks[1:])]
    if ticks and minutes(ticks[-1][0], taken) > TICK_GAP_MINUTES:
        spans.append((ticks[-1], None))
    for (start, first), end in spans:
        length = minutes(start, end[0] if end else taken)
        if length <= TICK_GAP_MINUTES:
            continue
        if end is None:
            who, login, link = "", "", ""
            line = (f"No tick has started since {iso(start)} ([the last]({first.get('url')})): {length:.0f} min by {iso(taken)}, "
                    "and the gap is still open.")
        else:
            at, tick = end
            beat = next((r for t, r in reversed(beats) if start < t <= at), None)
            who, login = _started_by(beat, "chain") if beat else _started_by(tick, "event")
            link = (beat or tick).get("url") or ""
            whom = TICK_RESTARTERS[who] + (f" (`{login}`)" if login else "")
            line = (f"No tick started from {iso(start)} to {iso(at)} ({length:.0f} min); {whom} started them again"
                    + (f" ([the {'heartbeat' if beat else 'tick'} run]({link}))." if link else "."))
        # Nothing automatic brought it back: worth more than a note.
        severity = "slow" if who in ("", "person") else "info"
        out.append(Finding(f"tick_gaps:{iso(start)}", "tick_gaps", severity, f"No tick started for {length:.0f} min", line, [line], "none", "",
                           {"from": iso(start), "to": iso(end[0]) if end else None, "minutes": round(length), "restarted_by": who or None,
                            "actor": login or None}))
    return out


# ------------------------------------------------------------ the write-up

# Even when nothing changed, the model writes the opening (and a digest is
# filed) at least this often, so the owner sees the doctor is alive and
# what is still open.
WRITE_UP_HOURS = 24


def findings_digest(findings: list) -> str:
    """One fingerprint of a run's whole set of findings: each key with its
    own fingerprint. Equal digests mean identical findings."""
    pairs = sorted(f"{f.key}={f.fingerprint}" for f in findings)
    return hashlib.sha256(json.dumps(pairs).encode()).hexdigest()[:16]


def write_up_due(previous: dict, findings: list, now: datetime) -> tuple[bool, str]:
    """(write the opening and file a digest?, why), from the last run's
    state: yes when the findings differ from the last run's in any way (a
    new one, a changed one, one cleared), or when no write-up was made in
    WRITE_UP_HOURS; no when they are identical. Both the model's job and the
    file job ask this over the same inputs, so they agree. The rule is every
    scheduled job's (agentlib/quiet.py `due`); the findings are its inputs."""
    current = findings_digest(findings)
    before = (previous or {}).get("findings_digest")
    if before is None:
        old = (previous or {}).get("findings") or {}
        same = (set(old) == {f.key for f in findings}
                and all(isinstance(old.get(f.key), dict) and old[f.key].get("fingerprint") == f.fingerprint for f in findings))
        before = current if same else "-"
    go, why = quiet.due(before, current, parse_time((previous or {}).get("written_at")), now, WRITE_UP_HOURS)
    return go, {"the inputs changed": "the findings changed", "the same inputs as the last written run": "the same findings as the last run",
                "no earlier run to compare with": "the findings changed"}.get(why, f"no write-up in {WRITE_UP_HOURS} h")


# ------------------------------------------------------- lanes and arch

def check_arch(github: dict, lab: dict | None = None) -> list[Finding]:
    """Work and review runs of an `arch: amd64` repository whose own jobs
    asked for the lane that may land on arm64 (docs/how-it-works.md, "Lanes
    and architectures"). Read only while AGENT_LANE_AMD64 is set: without
    it every run asks for that lane, as it always did. A job that asked for
    the shell pool, the timer or the amd64 lane is not counted, and neither
    is a run started before the first run that used the amd64 lane (started
    before the variable was set). One finding per repository, a ticket for a
    person in the control repository: the engine sent a run where it may not
    build, or the repository is ready for `arch: any`."""
    arch = github.get("arch") or {}
    lane, amd64 = str(arch.get("lane") or ""), str(arch.get("amd64") or "")
    if not lane or not amd64:
        return []
    anys = {str(name).lower() for name in arch.get("any") or []}
    runs = [run for run in github.get("arch_runs") or [] if isinstance(run, dict)]
    switched = min((str(run.get("created_at") or "") for run in runs
                    if any(amd64 in (job.get("labels") or []) for job in run.get("jobs") or [])), default="")
    by_repo: dict[str, list] = {}
    for run in runs:
        repo = str(run.get("repo") or "")
        if not repo or repo.lower() in anys or (switched and str(run.get("created_at") or "") < switched):
            continue
        wide = [job for job in run.get("jobs") or [] if lane in (job.get("labels") or [])]
        if wide:
            by_repo.setdefault(repo, []).append((run, wide))
    out = []
    unread = str(arch.get("unread") or "")
    for repo in sorted(by_repo, key=str.lower):
        items = by_repo[repo]
        kinds = sorted({str(run.get("workflow") or "run").lower() for run, _ in items})
        said = (f"{len(items)} {' and '.join(kinds)} run(s) of `{repo}` asked for `{lane}`, the lane that may run on arm64, but `{repo}` is "
                + ("treated as `arch: amd64` (projects.yml did not load)" if unread else "`arch: amd64` in projects.yml")
                + f": they belong on `{amd64}` (amd64 machines only).")
        evidence = [said]
        evidence += [f"[{run.get('workflow') or 'run'} {run.get('run_id')}]({run.get('url')}): " + ", ".join(f"{job.get('name')}" for job in wide[:6])
                     + (f" on runner `{wide[0].get('runner_name')}`" if wide[0].get("runner_name") else "") for run, wide in items[:5]]
        out.append(Finding(f"arch:{repo.lower()}", "arch", "block", f"`{repo}` ran on the lane that may be arm64", said, evidence, "ticket",
                           str(github.get("control_repo") or ""), {"repo": repo.lower(), "lane": lane, "amd64": amd64},
                           "The shift doctor found work or review runs of a repository that needs amd64 machines on the lane that may land "
                           "on an arm64 machine. A run there can fail its setup, or pass a check it would fail on amd64.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\n- If `{repo}` does work on arm64 (a run there passed), set `arch: any` for it in projects.yml, "
                             "and this stops.\n- Otherwise the engine chose the wrong lane: read the plan of the tick that started the run "
                             "(its `runner`), and `agentlib/lanes.py`. Until it is fixed, the lab can keep its wide lane on amd64 machines only.\n\n"
                             "## Done when\n\nThe next shift doctor run finds no such run."))
    return out


def check_same_family(github: dict, lab: dict | None = None) -> list[Finding]:
    """A merged pull request whose writer and every passing reviewer are of
    the same model family (docs/how-it-works.md, "Which model writes"): the
    run ledger's family for the writer; for each passing verdict of its
    merged commit, Claude for the second review, the gate's model's family
    when its line names it. A gate verdict whose line names no model counts
    as the writer's family (fail closed: it cannot be shown to differ).
    A merge with no passing verdict for its commit is reported too. One
    finding per pull request, a ticket for a person in the control
    repository."""
    out = []
    known = (github.get("same_family") or {}).get("model_families") or {}
    for item in (github.get("same_family") or {}).get("merged") or []:
        writer = str(item.get("writer") or "claude")
        families = []
        for verdict_ in item.get("passing") or []:
            engine, model = str(verdict_.get("engine") or ""), str(verdict_.get("model") or "")
            if engine == "second" and not model:
                families.append("claude")
            elif engine in ("gate", "second") and model:
                # claude, gpt or lab; an unknown model counts as the writer's (fail closed).
                family = verdict_mod.model_family(model, known)
                families.append(writer if family == "unknown" else family)
                if engine == "second" and verdict_.get("gate_model"):
                    gate_family = verdict_mod.model_family(verdict_["gate_model"], known)
                    families.append(writer if gate_family == "unknown" else gate_family)
            else:
                families.append(writer)
        if families and any(family != writer for family in families):
            continue
        repo, pr = str(item.get("repo") or ""), item.get("pr")
        said = (f"{repo}#{pr} was merged with no passing review of its commit {str(item.get('sha'))[:12]}" if not families else
                f"{repo}#{pr} was written by {writer.upper() if writer == 'gpt' else writer.title()} and merged on reviews of the same family only")
        evidence = [said, f"[{repo}#{pr}]({item.get('url')}), merged {item.get('merged_at')}",
                    "passing reviews: " + (", ".join(f"{v.get('engine')}" + (f" ({v.get('model')})" if v.get("model") else "") for v in item.get("passing") or []) or "none")]
        out.append(Finding(f"same_family:{repo.lower()}#{pr}", "same_family", "block", f"{repo}#{pr} merged without a review by another model family", said,
                           evidence, "ticket", str(github.get("control_repo") or ""), {"repo": repo.lower(), "pr": pr},
                           "The shift doctor found a merged pull request whose writer and every reviewer that passed it are of the same model "
                           "family, or that no passing review of its merged commit backs. The rule is that a different family always reviews.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\n- Have the change reviewed by another family now (a person, or a review run with Claude's seat), and "
                             "revert it if that review asks for changes.\n- Find why the planner merged it: the Reviews ledger's lines for its commit, and the "
                             "work run's gate (agentlib/planner.py, the merge guard; review.py gate_models).\n\n## Done when\n\nThe change has a review by another "
                             "family, and the cause is fixed."))
    return out


def check_copilot(github: dict, lab: dict | None = None) -> list[Finding]:
    """The owner's Copilot plan (docs/copilot.md): the month's credits
    through the gateway against the plan's allowance, from the lab's
    `copilot_credits_month` (the gateway's own prices). A notice when the
    month passes half and four fifths of the allowance, and when it passes
    the owner's own line for the engine (`copilot.engine_monthly_credits`,
    when he set one). Each once a month. A ticket for a person in this
    repository: a budget, a switch and the plan are the owner's to change,
    never a check's. Nothing when the switch is off and nothing was used."""
    plan = github.get("copilot") or {}
    series = lab_series(lab, "copilot_credits_month")
    if series is None or not isinstance(plan, dict):
        return []
    month, allowance = str(plan.get("month") or ""), int(plan.get("plan_credits") or 0)
    if not re.fullmatch(r"20[0-9]{2}-[0-9]{2}", month) or allowance <= 0:
        return []
    prefixes = tuple(p for p in plan.get("engine_keys") or () if isinstance(p, str) and p)
    by_route: dict = {}
    used = engine = 0.0
    for item in series:
        route, key, value = str(item["labels"].get("requested_model") or ""), str(item["labels"].get("api_key_alias") or ""), max(0.0, float(item["value"]))
        if not route.startswith("copilot-"):
            continue
        used += value
        by_route[route] = by_route.get(route, 0.0) + value
        if key.startswith(prefixes):
            engine += value
    if not used:
        return []
    line = copilot_mod.credits_line(used, allowance, engine)
    routes = [f"`{route}`: about {value:,.0f} credits" for route, value in sorted(by_route.items(), key=lambda kv: -kv[1])[:8]]
    found = []
    passed = copilot_mod.thresholds_passed(used, allowance)
    if passed:
        top = passed[-1]
        found.append((f"share{int(top * 100)}", "block" if top >= 0.8 else "slow",
                      f"Copilot credits past {int(top * 100)}% of the month's allowance ({month})"))
    cap = int(plan.get("engine_monthly_credits") or 0)
    if cap and engine >= cap:
        found.append(("engine_line", "block", f"The engine's Copilot use passed the owner's line of {cap:,} credits ({month})"))
    out = []
    for problem, severity, title in found:
        evidence = [line, *routes]
        out.append(Finding(f"copilot:{month}:{problem}", "copilot", severity, title, line, evidence, "ticket", str(github.get("control_repo") or ""),
                           {"month": month, "problem": problem},
                           "The shift doctor counted the owner's Copilot plan's use through the lab's gateway this month.\n\n## Evidence\n\n"
                           + "\n".join(f"- {e}" for e in evidence)
                           + "\n\n## What to do\n\n- Nothing is stopped by this notice: the engine keeps using Copilot only as a fallback, and falls back "
                             "further when GitHub answers that the allowance is spent.\n- To stop every Copilot call at once: `copilot.on: false` in "
                             "business.yml. To set or move a line for the engine's own use: `copilot.engine_monthly_credits`. Both are the owner's.\n"
                             "- GitHub's own meter is the truth (the billing page); this count leaves out the owner's editor use.\n\n"
                             "## Done when\n\nThe owner has seen it; the next notice comes at the next threshold or next month."))
    return out


LEAD_LANE_HOURS = 1.0


def check_lead_lane(github: dict, lab: dict | None = None) -> list[Finding]:
    """An issue on the lead's lane (`for:lead`) unchanged for more than
    LEAD_LANE_HOURS (docs/shift-doctor.md, "The lead's lane"). The lead
    decides only the proposals in its triage feed (`for_lead`); on 1 Dec 2026
    five issues sat on its lane for up to five hours that it had no way to
    decide (three split parents, one parked, one stopped). A decided one
    loses the label, so one still there after an hour is reported, each
    once, for the coordinator to find why the lead cannot decide it."""
    out = []
    taken = parse_time(github.get("taken_at"))
    found = github.get("lead_lane") or {}
    if not taken or not isinstance(found, dict):
        return out
    for item in found.get("items") or []:
        if not isinstance(item, dict) or not item.get("repo") or not isinstance(item.get("number"), int):
            continue
        since = parse_time(item.get("updated_at"))
        if since is None or (taken - since).total_seconds() / 3600 <= LEAD_LANE_HOURS:
            continue
        repo, number = str(item["repo"]), item["number"]
        hours = int((taken - since).total_seconds() // 3600)
        said = f"{repo}#{number} has been on the lead's lane for {hours} h with no decision"
        evidence = [said, f"[{repo}#{number}]({item.get('url') or ''}) {str(item.get('title') or '')[:120]}",
                    "the lead decides only the proposals in its triage feed (for_lead); a split parent, a parked or a stopped ticket is not one"]
        out.append(Finding(f"lead_lane:{repo.lower()}#{number}", "lead_lane", "slow", f"{repo}#{number} waits on the lead, which cannot decide it", said,
                           evidence, "none", "", {"repo": repo.lower(), "number": number}))
    if found.get("unread"):
        out.append(Finding("lead_lane:unread", "lead_lane", "info", "The lead's lane could not be read", str(found["unread"])[:200]))
    return out


CARDS_NOBODY_HOURS = 1.0
CARDS_NAMED = 20


def check_cards_waiting_on_nobody(github: dict, lab: dict | None = None) -> list[Finding]:
    """Cards that have waited on nobody for more than CARDS_NOBODY_HOURS
    (docs/shift-doctor.md, "Cards waiting on nobody"): a card of
    the tick's status feed (its Status issue) whose wait is in a class no one
    has (agentlib/held.py `who` nobody), first seen so by the doctor more than
    an hour before. One finding that counts them and names each; report
    only. VECTOR is offered such a card once it has waited unchanged for
    `unstick.age_hours` (docs/lead.md); a card still here is one the tick has
    no class for, or VECTOR has not moved."""
    out = []
    taken = parse_time(github.get("taken_at"))
    found = github.get("cards_unowned")
    if not taken or not isinstance(found, dict) or not found:
        return out
    old = []
    for item in found.get("items") or []:
        if not isinstance(item, dict) or not item.get("repo") or not isinstance(item.get("issue"), int):
            continue
        since = parse_time(item.get("first_seen"))
        if since is not None and (taken - since).total_seconds() / 3600 > CARDS_NOBODY_HOURS:
            old.append((f"{item['repo']}#{item['issue']}", int((taken - since).total_seconds() // 3600), item))
    if old:
        old.sort(key=lambda o: (-o[1], o[0]))
        names = [card for card, _hours, _item in old]
        said = (f"{len(old)} card{'s' if len(old) != 1 else ''} waited on nobody for more than {int(CARDS_NOBODY_HOURS)} h: "
                + ", ".join(names[:CARDS_NAMED]) + (f" and {len(old) - CARDS_NAMED} more" if len(old) > CARDS_NAMED else ""))
        evidence = [said] + [f"[{card}]({item.get('url') or ''}) {str(item.get('title') or '')[:120]}: {item.get('class') or 'other'}, "
                             f"\"{str(item.get('words') or 'waiting')[:80]}\", nobody's for {hours} h" for card, hours, item in old[:CARDS_NAMED]]
        evidence.append("VECTOR is offered each once it has waited unchanged for unstick.age_hours (docs/lead.md, \"Moving stopped work on\"); "
                        "one still here is in a class the tick gives no owner (agentlib/held.py)")
        out.append(Finding("cards_waiting_on_nobody", "cards_waiting_on_nobody", "slow",
                           f"{len(old)} card{'s' if len(old) != 1 else ''} wait{'' if len(old) != 1 else 's'} on nobody", said, evidence, "none", "",
                           {"cards": sorted(names)}))
    if found.get("unread"):
        out.append(Finding("cards_waiting_on_nobody:unread", "cards_waiting_on_nobody", "info", "The cards waiting on nobody could not be read",
                           str(found["unread"])[:200]))
    return out


def check_sandbox(github: dict, lab: dict | None = None) -> list[Finding]:
    """Runs killed for memory, or that used 80% or more of their sandbox, in
    the last 7 days (the Runs ledger's `agent-sandbox` lines):
    one finding per repository per ISO week, a ticket in the control
    repository saying its `sandbox:` size in projects.yml may be too small."""
    by_repo: dict[str, list] = {}
    for line in github.get("sandbox") or []:
        if isinstance(line, dict) and isinstance(line.get("repo"), str) and line.get("size") in ("small", "standard", "large"):
            by_repo.setdefault(line["repo"], []).append(line)
    year, week, _ = datetime.fromisoformat(str(github.get("taken_at") or iso(datetime.now(timezone.utc))).replace("Z", "+00:00")).isocalendar()
    out = []
    for repo in sorted(by_repo, key=str.lower):
        lines = by_repo[repo]
        killed = [l for l in lines if l.get("killed")]
        size = lines[-1]["size"]
        said = (f"`{repo}` ran out of room in its `{size}` sandbox in the last 7 days: {len(killed)} run(s) killed for memory, "
                f"{len(lines) - len(killed)} at 80% or more of it.")
        evidence = [said] + [f"#{l.get('issue')}: run {l.get('run')}, peak {round(int(l.get('peak') or 0) / 1024, 1)} of {round(int(l.get('total') or 0) / 1024, 1)} GiB"
                             + (" (killed)" if l.get("killed") else "") for l in lines[:8]]
        out.append(Finding(f"sandbox:{repo.lower()}:{year}w{week:02d}", "sandbox", "slow", f"`{repo}`'s sandbox may be too small", said, evidence, "ticket",
                           str(github.get("control_repo") or ""), {"repo": repo.lower(), "week": f"{year}w{week:02d}"},
                           "The shift doctor found runs of a repository that ran out of room in their work sandbox "
                           "(docs/how-it-works.md, \"Sandbox sizes\").\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\n- If it recurs, raise `sandbox:` for `{repo}` in projects.yml (small → standard → large).\n"
                             "- A run killed for memory already retried once on the next size up by itself; this ticket is about the default.\n\n"
                             "## Done when\n\nA week passes with no such run, or the size is raised."))
    return out


# Starts a broker restart may void in a week before the doctor files it,
# and the fewest starts a share is worth judging on.
RESTART_VOIDED_SHARE = 0.03
RESTART_MIN_STARTS = 20
RESTART_CAUSE_WORDS = {"shutdown": "stopped (a new image or a lab update)", "crash": "crashed", "first": "first start on a new state directory",
                       "unknown": "cause unknown"}


def check_broker_restarts(github: dict, lab: dict | None = None) -> list[Finding]:
    """The account broker's restarts that voided starts, from the Runs
    ledger's restart refund lines of the last 7 days (`broker_restarts`:
    {"starts": n, "refunds": [{"restart", "cause", "day"}]}; scripts/work.py
    `broker_restart_during`): one finding per ISO week, a ticket in the control
    repository, when they voided more than RESTART_VOIDED_SHARE of the week's
    starts or any restart was a crash. Its evidence is the restarts per day,
    each with its cause and the starts it voided."""
    data = github.get("broker_restarts") or {}
    refunds = [r for r in data.get("refunds") or [] if isinstance(r, dict) and r.get("restart")]
    starts = data.get("starts") if isinstance(data.get("starts"), int) else 0
    if not refunds:
        return []
    restarts: dict = {}
    for r in refunds:
        entry = restarts.setdefault(r["restart"], {"day": str(r.get("day") or "")[:10], "voided": 0, "cause": "unknown"})
        entry["voided"] += 1
        if r.get("cause") in RESTART_CAUSE_WORDS and r["cause"] != "unknown":
            entry["cause"] = r["cause"]
    voided = len(refunds)
    crashes = [k for k, v in restarts.items() if v["cause"] == "crash"]
    share = voided / starts if starts else 1.0
    if not crashes and (starts < RESTART_MIN_STARTS or share <= RESTART_VOIDED_SHARE):
        return []
    days: dict = {}
    for when, entry in sorted(restarts.items()):
        day = days.setdefault(entry["day"], [])
        day.append(entry)
    evidence = [f"{voided} of {starts} start(s) in the last 7 days ({round(100 * share, 1)}%) were voided by {len(restarts)} broker restart(s); "
                f"the aim is under {round(100 * RESTART_VOIDED_SHARE)}%."]
    for day in sorted(days):
        entries = days[day]
        causes = ", ".join(f"{RESTART_CAUSE_WORDS[e['cause']]}: {e['voided']} start(s)" for e in entries)
        evidence.append(f"{day}: {len(entries)} restart(s) ({causes})")
    year, week, _ = datetime.fromisoformat(str(github.get("taken_at") or iso(datetime.now(timezone.utc))).replace("Z", "+00:00")).isocalendar()
    said = evidence[0] + (f" {len(crashes)} of them crashed." if crashes else "")
    return [Finding(f"broker_restarts:{year}w{week:02d}", "broker_restarts", "slow", "Broker restarts are voiding starts", said, evidence[:12], "ticket",
                    str(github.get("control_repo") or ""), {"week": f"{year}w{week:02d}"},
                    "The shift doctor counted the account broker's restarts that voided work runs (docs/shift-doctor.md, \"Broker restarts\"). "
                    "Each voided start is taken back and started again, but it was paid for once already.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\n- A crash: read the broker's log around that start (its `event=start` line says `previous_stop`), "
                      "and fix what killed it (memory, a liveness probe, an unhandled error).\n"
                      "- Stops for a new image or a lab update: roll the broker when few runs hold its grants, or batch its pins.\n\n"
                      "## Done when\n\nA week passes with restarts voiding under 3% of starts and no crash.")]


WATCH_WORDS = {"starts": "Ready work is not being started", "grooming": "Grooming is promoting nothing", "stuck": "Stuck work is growing"}


def check_watchdog(github: dict, lab: dict | None = None) -> list[Finding]:
    """The watchdog (agentlib/watchdog.py): over the ticks' own numbers (their
    Plan cost lines, newest first), each stalled condition is one engine
    ticket in the control repository on VECTOR's lane, with the counts, the
    tick's reasons and the top reason for VECTOR to act on; once per
    condition per day (its fingerprint is the condition and the day). The
    tick itself says it in the founders' channel."""
    from . import watchdog
    ticks = [t for t in github.get("watch_ticks") or [] if isinstance(t, dict)]
    taken = parse_time(github.get("taken_at"))
    day = (taken or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    out = []
    for firing in watchdog.evaluate(ticks):
        condition = firing["condition"]
        evidence = [firing["line"] + "."] + firing["evidence"][:8]
        body = (f"{WATCH_WORDS[condition]}: the tick's own numbers say so (its `Plan cost` lines, the watchdog: docs/shift-doctor.md).\n\n"
                "## What the ticks saw\n\n" + "\n".join(f"- {line}" for line in evidence) +
                f"\n\n## Top reason\n\n{firing['top']}\n\n## What to do\n\nVECTOR: act on the top reason now (free what holds the work: a slot, "
                "an account, a cap, a ticket's missing words, a stuck card's next step). If only an engine change can fix it, hand it to a builder "
                "with this ticket.\n\n## Done when\n\nThe next ticks start the ready work (or promote, or the stuck count falls), and the watchdog "
                "stops firing for this condition.")
        out.append(Finding(f"watchdog:{condition}", "watchdog", "block", WATCH_WORDS[condition], evidence[0], evidence, "ticket",
                           github.get("control_repo") or "", {"condition": condition, "day": day}, body,
                           ticket_title=f"{WATCH_WORDS[condition]} ({day})", lane="lead", kind="watchdog"))
    return out


def check_friction(github: dict, lab: dict | None = None) -> list[Finding]:
    """The friction pass (agentlib/friction.py): over the last
    FRICTION_HOURS of the Reviews and Unstick ledgers, the same finding on
    several tickets, or several tickets stopped the same way, is one
    decision-ready engine ticket on VECTOR's lane, once a day per pattern
    (its fingerprint is the pattern and the day): the tickets and counts as
    evidence, never a finding's own text."""
    from . import friction
    data = github.get("friction") if isinstance(github.get("friction"), dict) else {}
    taken = parse_time(github.get("taken_at")) or datetime.now(timezone.utc)
    reviews = [dict(r, at=parse_time(r.get("at"))) for r in data.get("reviews") or [] if isinstance(r, dict) and parse_time(r.get("at"))]
    stops = [dict(s, at=parse_time(s.get("at"))) for s in data.get("stops") or [] if isinstance(s, dict) and parse_time(s.get("at"))]
    day = taken.strftime("%Y-%m-%d")
    out = []
    clusters = ((github.get("lab_reads") or {}).get("clusters") or []) if isinstance(github.get("lab_reads"), dict) else []
    for pattern in friction.evaluate(reviews, stops, taken, clusters=clusters):
        listed = ", ".join(pattern["tickets"]) + (" and more" if pattern["how_many"] > len(pattern["tickets"]) else "")
        if pattern["kind"] == "finding":
            what = (f"The reviewer gave the same finding, \"{pattern['key']}\", {pattern['count']} times on {pattern['how_many']} tickets in the "
                    f"last {friction.FRICTION_HOURS} hours ({listed}).")
            fix = ("Find why the writers keep making it: add what they need to the work brief, a check that catches it before the reviewer, or "
                   "an engine fix; or, when the finding is wrong, a decision record that settles it.")
        else:
            what = f"{pattern['how_many']} tickets {friction.STOP_WORDS[pattern['key']]} in the last {friction.FRICTION_HOURS} hours ({listed})."
            fix = "Find the step they all stopped on and fix it in the engine, or file the fix as a builder's ticket."
        title = f"Friction: {pattern['words']} ({day})"[:120]
        body = (f"## Why\n\n{what} One fix answers them all; each ticket fixed by hand does not.\n\n## If accepted\n\n{fix}\n\n"
                f"## If declined\n\nThe same friction keeps costing runs and reviews, ticket by ticket.\n\n## Size\n\nSmall to medium.\n\n"
                f"## Done when\n\nThe friction pass stops finding this pattern for a week.\n\n---\nFriction pass ({pattern['kind']} {pattern['key']}, "
                f"{pattern['how_many']} tickets, {pattern['count']} times; docs/shift-doctor.md).")
        out.append(Finding(f"friction:{pattern['kind']}:{pattern['key'][:80]}", "friction", "slow", f"Friction: {pattern['words']}", what,
                           [f"- {t}" for t in pattern["tickets"]], "ticket", github.get("control_repo") or "",
                           {"kind": pattern["kind"], "key": pattern["key"], "day": day}, body, ticket_title=title, lane="lead", kind="friction"))
    return out


def check_decision_records(github: dict, lab: dict | None = None) -> list[Finding]:
    """The company's decision records (docs/decisions/README.md):
    what the linter finds (a cited file gone or a cited line past its end, a
    record whose paths match no file so no run loads it, and the shape rules
    CI holds), and the records in force whose cited code changed after they
    were written, which may no longer hold. One ticket for each set, on
    VECTOR's lane, filed again only when the set changes (its fingerprint is
    the set): the record ids and paths as evidence."""
    data = github.get("decision_records", "review_rules") if isinstance(github.get("decision_records", "review_rules"), dict) else {}
    problems = [p for p in data.get("problems") or [] if isinstance(p, str)]
    stale = [s for s in data.get("stale") or [] if isinstance(s, dict) and s.get("id") and s.get("path")]
    repo, out = github.get("control_repo") or "", []
    if problems:
        what = f"The decision records' linter finds {len(problems)} problem(s) in docs/decisions/ on the default branch."
        body = (f"## Why\n\n{what} A record that cites code that is gone, or applies to paths no file matches, is loaded by no run or "
                "misleads the run that loads it.\n\n## If accepted\n\nFix each record: point its `Cites:` or `Applies to:` at the code it is "
                "about now, or supersede it with a new record when the decision changed (never rewrite its meaning).\n\n## If declined\n\nThe "
                "records drift from the code, and runs load the wrong ones or none.\n\n## Size\n\nSmall.\n\n## Done when\n\n"
                "`decisions.lint` finds nothing (tests/test_decisions.py).\n\n---\nShift doctor, `decision_records` (docs/shift-doctor.md).")
        out.append(Finding("decision_records:lint", "decision_records", "slow", "Decision records: the linter finds problems", what,
                           [f"- {p}" for p in problems[:20]], "ticket", repo, {"problems": sorted(problems)}, body,
                           ticket_title=f"Decision records: {len(problems)} lint problem(s)", lane="lead", kind="decision_records"))
    pairs = ((github.get("lab_reads") or {}).get("contradictions") or []) if isinstance(github.get("lab_reads"), dict) else []
    if pairs:
        what = f"The lab's model reads {len(pairs)} pair(s) of decision records in force as contradicting each other."
        body = (f"## Why\n\n{what} Two records that cannot both hold leave every run that loads them to pick one, and each picks differently."
                "\n\n## If accepted\n\nFor each pair, whoever decides it says which holds; a new record supersedes the other (`Supersedes:`), "
                "never a rewrite of either. When the model misread a pair, say so on this ticket and close it.\n\n## If declined\n\nRuns keep "
                "loading both and following either.\n\n## Size\n\nSmall.\n\n## Done when\n\nNo pair here is in force together.\n\n---\n"
                "Shift doctor, `decision_records`, the lab model's read (docs/shift-doctor.md); the model's words are a hint, the records decide.")
        out.append(Finding("decision_records:contradictions", "decision_records", "slow", "Decision records that contradict each other", what,
                           [f"- {p['a']} and {p['b']}: {p['why']}" for p in pairs[:10]], "ticket", repo,
                           {"pairs": sorted(f"{p['a']}:{p['b']}" for p in pairs)}, body,
                           ticket_title=f"Decision records: {len(pairs)} pair(s) that contradict each other", lane="lead", kind="decision_records"))
    if stale:
        ids = sorted({s["id"] for s in stale})
        what = (f"{len(ids)} decision record(s) in force cite code that changed after the record was written ({', '.join(ids[:8])}"
                f"{' and more' if len(ids) > 8 else ''}).")
        body = (f"## Why\n\n{what} A record about code that moved on may no longer hold, and runs still load it as a decision.\n\n"
                "## If accepted\n\nRead each record against its cited code now. When it still holds, move its `Cites:` lines to where the code "
                "is; when it does not, supersede it with a new record from whoever decides it.\n\n## If declined\n\nRuns follow records "
                "that no longer match the code.\n\n## Size\n\nSmall.\n\n## Done when\n\nNo record in force cites code changed after it, "
                "or each was checked and re-cited.\n\n---\nShift doctor, `decision_records` (docs/shift-doctor.md).")
        out.append(Finding("decision_records:stale", "decision_records", "slow", "Decision records: cited code changed since", what,
                           [f"- {s['id']}: {s['path']} changed {s.get('changed')}, the record is of {s.get('record')}" for s in stale[:20]],
                           "ticket", repo, {"stale": sorted(f"{s['id']}:{s['path']}:{s.get('changed')}" for s in stale)}, body,
                           ticket_title=f"Decision records: {len(ids)} cite code changed since", lane="lead", kind="decision_records"))
    return out


def check_review_rules(github: dict, lab: dict | None = None) -> list[Finding]:
    """The learned review rules (agentlib/reviewrules.py): each
    proposal the record makes is one decision-ready ticket on VECTOR's lane,
    filed once per rule and proposal: promote a candidate that proved itself,
    retire an active rule that held changes for nothing, add a candidate for
    a finding the gate keeps giving. The change itself is a pull request to
    review-rules.yml, on the stricter path: a person merges it."""
    data = github.get("review_rules") if isinstance(github.get("review_rules"), dict) else {}
    repo, day, out = github.get("control_repo") or "", str(data.get("day") or ""), []
    for rule in [r for r in data.get("rules") or [] if isinstance(r, dict) and r.get("proposal") in ("promote", "disable") and r.get("id")]:
        record = f"given {rule.get('given', 0)}, caught {rule.get('catches', 0)}, held {rule.get('holds', 0)} in the last 14 days"
        if rule["proposal"] == "promote":
            title, change, state = f"Review rule: make \"{rule['heading']}\" active", "active", "candidate"
            why = (f"The candidate review rule `{rule['id']}` (\"{rule['heading']}\") proved itself: {record}. Writers fixed what it said, and the "
                   "next review approved without it.")
            declined = "It stays on trial: the reviewer raises it only when a change does what it describes, instead of checking every change for it."
        else:
            title, change, state = f"Review rule: retire \"{rule['heading']}\"", "disabled", "active"
            why = f"The active review rule `{rule['id']}` (\"{rule['heading']}\") held changes for nothing: {record}, and never caught anything."
            declined = "It keeps holding changes that a rule then approves anyway, costing a fix round each time."
        body = (f"## Why\n\n{why}\n\n## If accepted\n\nA pull request to `review-rules.yml`: rule `{rule['id']}` from `{state}` to `{change}`, "
                f"`since` today, and its record added to `evidence` (\"{record}\"). The file is on the stricter path, so a person merges it.\n\n"
                f"## If declined\n\n{declined}\n\n## Size\n\nSmall.\n\n## Done when\n\nThe rule's state in `review-rules.yml` on the default "
                f"branch is `{change}`.\n\n---\nShift doctor, `review_rules` (docs/how-it-works.md, \"Review rules learned from findings\").")
        out.append(Finding(f"review_rules:{rule['id']}", "review_rules", "slow", title, why, [f"- {rule['heading']}: {record}"], "ticket", repo,
                           {"rule": rule["id"], "proposal": rule["proposal"]}, body, ticket_title=title[:120], lane="lead", kind="review_rules"))
    for row in [r for r in data.get("new") or [] if isinstance(r, dict) and r.get("heading")][:2]:
        record = f"given {row.get('given', 0)}, caught {row.get('catches', 0)}, held {row.get('holds', 0)} in the last 14 days"
        title = f"Review rule: try \"{row['heading']}\" as a candidate"
        why = f"The gate keeps giving the finding \"{row['heading']}\" ({record}), and no learned rule or numbered check of the rubric covers it."
        body = (f"## Why\n\n{why} As a rule it keeps one record, and earns or loses its place.\n\n## If accepted\n\nA pull request adding a "
                f"`candidate` rule to `review-rules.yml` with this heading, the rule in one or two plain sentences from what the findings said, "
                f"`since` today and this record as its evidence. The file is on the stricter path, so a person merges it.\n\n## If declined\n\n"
                "The finding stays the reviewer's own call each time, with no record of whether it helps.\n\n## Size\n\nSmall.\n\n## Done when\n\n"
                "`review-rules.yml` on the default branch has a candidate with this heading.\n\n---\nShift doctor, `review_rules` (docs/how-it-works.md, "
                "\"Review rules learned from findings\").")
        out.append(Finding(f"review_rules:new:{row['heading'][:60]}", "review_rules", "info", title, why, [f"- {row['heading']}: {record}"], "ticket", repo,
                           {"heading": row["heading"], "proposal": "new"}, body, ticket_title=title[:120], lane="lead", kind="review_rules"))
    return out


def check_skill_use(github: dict, lab: dict | None = None) -> list[Finding]:
    """Skills that earn their place (agentlib/skilluse.py): once the Runs
    ledger's skills lines go back the whole window (skilluse.DAYS), the skill
    and knowledge files no writer read in it are proposed for deletion, one
    decision-ready ticket for the set on VECTOR's lane, filed again only when
    the set changes. Each deletion is a pull request a review judges; a skill
    a person keeps on purpose says why in its front matter."""
    from . import skilluse
    data = github.get("skill_use") if isinstance(github.get("skill_use"), dict) else {}
    unused = [u for u in data.get("unused") or [] if isinstance(u, dict) and u.get("repo") and u.get("path")]
    if not unused or int(data.get("history_days") or 0) < skilluse.DAYS:
        return []
    what = f"{len(unused)} skill or knowledge file(s) on the default branches were read by no writer in the last {skilluse.DAYS} days."
    body = (f"## Why\n\n{what} A skill nobody loads costs nothing until it is wrong, and then it misleads the one run that finds it; the "
            "ones that are read keep their place by being used.\n\n## If accepted\n\nFor each file: delete it in a pull request, or fold what is "
            "still true into a skill that is read. Keep one only with a line in its front matter saying why.\n\n## If declined\n\nThe unused "
            "skills stay, and the next check lists them again.\n\n## Size\n\nSmall.\n\n## Done when\n\nEach file listed is deleted, merged into "
            "a skill that is read, or says why it stays.\n\n---\nShift doctor, `skill_use` (docs/shift-doctor.md); a file read through a shell "
            "command is not seen.")
    return [Finding("skill_use:unused", "skill_use", "info", "Skills no writer read", what, [f"- {u['repo']}: {u['path']}" for u in unused[:20]],
                    "ticket", github.get("control_repo") or "", {"unused": sorted(f"{u['repo']}:{u['path']}" for u in unused)}, body,
                    ticket_title=f"Skills: {len(unused)} no writer read in {skilluse.DAYS} days", lane="lead", kind="skill_use")]

def check_house_rules(github: dict, lab: dict | None = None) -> list[Finding]:
    """The house rules, one at a time (agentlib/houserules.py; decision
    20261203-015424): one ticket on VECTOR's lane for the rules no review
    finding cited in houserules.DAYS (trim or merge them), and one for the
    rules cited houserules.OFTEN times or more (strengthen them, or turn them
    into a check). Each filed again only when its set changes."""
    from . import houserules
    data = github.get("house_rules") if isinstance(github.get("house_rules"), dict) else {}
    rows = [r for r in data.get("rows") or [] if isinstance(r, dict) and r.get("id")]
    if not rows or not data.get("verdicts"):
        return []
    repo, out = github.get("control_repo") or "", []

    def line(r: dict) -> str:
        rate = f"{r['first_pass']} of {r['runs']} first reviews passed" if r.get("runs") else "no first reviews"
        return f"- `{r['id']}` ({r['title']}): cited {r['cited']} times on {r['tickets']} tickets; {rate}"
    unused = [r for r in rows if not r.get("cited")]
    often = [r for r in rows if int(r.get("cited") or 0) >= houserules.OFTEN]
    if unused:
        what = f"{len(unused)} house rule(s) were cited by no review finding in the last {houserules.DAYS} days."
        body = (f"## Why\n\n{what} Every run reads every house rule; a rule no finding ever needs costs every run its words.\n\n## If accepted\n\n"
                "For each: trim it, merge it into a rule that is cited, or name in its comment line the finding headings it does prevent, so its "
                "record is kept. The change is a pull request to prompts/house-rules.md.\n\n## If declined\n\nThe rules stay as they are, and the "
                f"next count lists them again.\n\n## Size\n\nSmall.\n\n## Done when\n\nEach rule listed is trimmed, merged or cited.\n\n---\n"
                "Shift doctor, `house_rules` (decision 20261203-015424).")
        out.append(Finding("house_rules:unused", "house_rules", "info", "House rules no finding cited", what, [line(r) for r in unused],
                           "ticket", repo, {"unused": sorted(r["id"] for r in unused)}, body,
                           ticket_title=f"House rules: {len(unused)} cited by no finding in {houserules.DAYS} days", lane="lead", kind="house_rules"))
    if often:
        what = f"{len(often)} house rule(s) were cited {houserules.OFTEN} times or more by review findings in the last {houserules.DAYS} days."
        body = (f"## Why\n\n{what} Writers read the rule and still miss it: the words are not enough.\n\n## If accepted\n\nFor each: make the "
                "rule sharper (an example, a check the writer runs), or turn it into a check the run does by code before the review. Then its "
                "citations should fall.\n\n## If declined\n\nThe reviewer keeps catching the same thing, a fix round each time.\n\n## Size\n\n"
                f"Small to medium.\n\n## Done when\n\nEach rule listed is cited fewer than {houserules.OFTEN} times in {houserules.DAYS} days.\n\n---\n"
                "Shift doctor, `house_rules` (decision 20261203-015424).")
        out.append(Finding("house_rules:often", "house_rules", "slow", "House rules cited often", what, [line(r) for r in often],
                           "ticket", repo, {"often": sorted(r["id"] for r in often)}, body,
                           ticket_title=f"House rules: {len(often)} cited {houserules.OFTEN}+ times in {houserules.DAYS} days", lane="lead", kind="house_rules"))
    return out


def check_skill_blocks(github: dict, lab: dict | None = None) -> list[Finding]:
    """Ghost-written skills (agentlib/skillscan.py): the same
    suspicious block (a download piped into a shell, base64 run, SSH or
    token files read, data sent out, "ignore your instructions") in two or
    more skill or knowledge files on the default branches is the mark of a
    planted skill spreading through copies. One ticket per block, in the
    control repository, in the coordinator's lane: a security matter, never
    a ghost's to start alone. Its fingerprint is the block and the files it
    is in, so it is filed again only when it spreads further."""
    from . import skillscan
    files = [f for f in github.get("skill_files") or [] if isinstance(f, dict) and f.get("repo") and f.get("path")]
    out = []
    for found in skillscan.repeated(files)[:5]:
        where = sorted(found["files"])
        evidence = [f"{len(where)} files carry the same block that {found['what']}: \"{found['excerpt']}\""] + [f"`{w}`" for w in where[:12]]
        title = f"Check a suspicious block copied into {len(where)} skills"
        body = (f"The same block, one that {found['what']}, is in {len(where)} skill or knowledge files on the default branches (the shift "
                "doctor's `skill_blocks`, docs/shift-doctor.md). A planted skill spreads by being copied into new ones, so a block like this in "
                "several files is the first thing to look at.\n\n## Where\n\n" + "\n".join(f"- `{w}`" for w in where[:30]) +
                f"\n\n## The block (first {skillscan.EXCERPT} characters, marks removed)\n\n{found['excerpt']}\n\n## What to do\n\nRead each "
                "file. If the block is meant to be there (a skill that documents how to install something, say), note that here and close the "
                "ticket. If not, remove it from every file in one change, and find where the first copy came from (its `source-` lines and its "
                "history).\n\n## Done when\n\nNo skill or knowledge file carries the block, or this ticket says why it belongs.")
        out.append(Finding(f"skill_blocks:{found['hash']}", "skill_blocks", "block", title, evidence[0][:300], evidence, "ticket",
                           github.get("control_repo") or "", {"block": found["hash"], "files": where}, body, ticket_title=title,
                           lane="coordinator", kind="ops"))
    return out


LANE_NEED_FIX = {
    "github_downloads": "Let the ghost lane's egress reach GitHub's release downloads (github.com and objects.githubusercontent.com, GET only), "
                        "or give the shell image the files those builds download (a cached libwebrtc with LK_CUSTOM_WEBRTC set, say).",
    "network": "Add the addresses these runs needed to the ghost lane's egress list, if they are ones a ghost should reach, or route the work elsewhere.",
    "tool": "Add the missing program to the shell image, or say in projects.yml which repositories need it.",
    "gpu": "Give the ghost lane a GPU set, or route GPU work to a CI job that has one.",
    "device": "Route device work to a CI job with an emulator or a device.",
}


def check_lane_needs(github: dict, lab: dict | None = None) -> list[Finding]:
    """The agents' stops on their machine (agentlib/envfit.py):
    network refused, a missing tool, out of memory, read from the agents' own
    reasons in the last two days (scripts/doctor.py `agent_stops`). One
    finding per need the lab can fix, a ticket for the lab's repository with
    the stopped tickets as evidence; the planner holds those tickets off the
    shell until business.yml's `environment` says the lab fixed it. Out of
    memory is not here: the next start goes one sandbox size up by itself,
    and the `sandbox` check reports memory. The fingerprint is the need: one
    ticket while the stops go on, a new one only after they stopped and came
    back."""
    from . import envfit
    lab_repo = github.get("lab_repo") or ""
    groups: dict = {}
    for stop in github.get("agent_stops") or []:
        if stop.get("need") in LANE_NEED_FIX:
            groups.setdefault(stop["need"], []).append(stop)
    out = []
    for need, stops in sorted(groups.items()):
        tickets = sorted({f"{s['repo']}#{s['issue']}" for s in stops})
        evidence = [f"{len(tickets)} ticket(s) stopped in the last {48} h because the shell lacks {envfit.words(need)}: "
                    + ", ".join(tickets[:12]) + (f" and {len(tickets) - 12} more" if len(tickets) > 12 else "") + "."]
        for stop in sorted(stops, key=lambda s: s.get("at") or "", reverse=True)[:4]:
            evidence.append(f"{stop['repo']}#{stop['issue']} at {stop.get('at')}: \"{stop.get('why') or ''}\"")
        body = ("Ghost runs stop because their machine lacks something no model can work around. The planner now holds these tickets off "
                "the shell (wait `needs-lane`), so no more runs are spent on them, until the lab has it.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence)
                + f"\n\n## What to do\n\n{LANE_NEED_FIX[need]}\n\nThen, in the control repository's business.yml, take `{need}` out of "
                "`environment.lacks` (when it is listed) or set `environment.fixed_since` to the time of the change: the held tickets start "
                "again by themselves.\n\n## Done when\n\nA held ticket's next run gets past the step that stopped it.")
        out.append(Finding(f"lane_needs:{need}", "lane_needs", "slow", f"the ghost lane lacks {envfit.words(need)}: {len(tickets)} ticket(s) stopped on it",
                           evidence[0], evidence, "ticket" if lab_repo else "none", lab_repo, {"need": need}, body))
    return out


def check_github_cost(github: dict, lab: dict | None = None) -> list[Finding]:
    """What GitHub cost us this ISO week (agentlib/ghcost.py):
    four figures, each with its source, as one report-only finding whose
    key and fingerprint are the week, so its summary is rewritten every run
    in the doctor's issue and it is new once a week. Past NOTICE_HOURS in
    the week (the outage while work waited plus the polling delays), one
    ticket in this repository for the coordinator, once a week."""
    from . import ghcost
    cost = github.get("github_cost")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(cost, dict) or not cost or taken is None:
        return []
    fig = ghcost.figures(cost, taken)
    week, evidence = fig["week"], ghcost.evidence(fig)
    said = ghcost.line(fig)
    out = [Finding(f"github_cost:{week}", "github_cost", "info", "What GitHub cost us this week", said, evidence, "none", "", {"week": week})]
    if fig["over"]:
        day = fig["since"][:10]
        body = (f"GitHub cost us {fig['total_hours']:g} hours in the week of {day} (UTC), past the {ghcost.NOTICE_HOURS:g} hours that call for a "
                "look (docs/shift-doctor.md, \"What GitHub costs us\"). The owner decides whether to change CI hosting from these numbers.\n\n"
                "## The week\n\n" + "\n".join(f"- {line}" for line in evidence) +
                "\n\n## What to do\n\nCheck that the figures stand (each names its source), then put the week's line where the forge decision "
                "is weighed: the fleet plan Dossier and the retro carry it already. If one cause dominates (an outage, the pace, polling), say "
                "which engine change answers it (the event bus or the ledgers in the store) and hand that to a builder.\n\n"
                "## Done when\n\nThe week's figures are checked and the cause that dominated is named on this ticket.")
        out.append(Finding(f"github_cost:{week}:over", "github_cost", "slow", f"GitHub cost us {fig['total_hours']:g} h this week", said, evidence,
                           "ticket", str(github.get("control_repo") or ""), {"week": week, "over": True}, body,
                           ticket_title=f"GitHub cost us {fig['total_hours']:g} hours in the week of {day}", lane="coordinator", kind="ops"))
    return out


CHECKS = (("lanes", check_lanes), ("stuck", check_stuck), ("flakes", check_flakes), ("stranded", check_stranded), ("pins", check_pins),
          ("argo", check_argo), ("outages", check_outages), ("tags", check_tags), ("channel", check_channel), ("egress", check_egress),
          ("failed_workloads", check_failed_workloads), ("failed_runners", check_failed_runners), ("listeners", check_listeners), ("credentials", check_credentials), ("workflows", check_workflows), ("mirrors", check_mirrors),
          ("arch", check_arch), ("media", check_media), ("spend", check_spend), ("ci_gap", check_ci_gap), ("silent_schedules", check_silent_schedules),
          ("unpublished", check_unpublished), ("paid_runners", check_paid_runners), ("same_family", check_same_family), ("lead_lane", check_lead_lane),
          ("sandbox", check_sandbox), ("copilot", check_copilot), ("no_checks", check_no_checks), ("watchdog", check_watchdog),
          ("friction", check_friction), ("skill_blocks", check_skill_blocks), ("decision_records", check_decision_records), ("lane_needs", check_lane_needs), ("review_rules", check_review_rules), ("gcp", check_gcp), ("github_cost", check_github_cost), ("skill_use", check_skill_use), ("house_rules", check_house_rules),
          ("tick_gaps", check_tick_gaps), ("broker_restarts", check_broker_restarts),
          ("cards_waiting_on_nobody", check_cards_waiting_on_nobody), ("stalled_pulls", check_stalled_pulls),
          ("silent_waits", check_silent_waits))
# Adding a check: one function `check_<name>(github, lab)` above that
# returns Findings, one entry here and the same name in
# agentlib/schedules.py DOCTOR_CHECKS (tests/test_media.py holds the two
# equal), one row in docs/shift-doctor.md's table. What it reads from GitHub
# is one method of scripts/doctor.py `Collector` whose result goes under its
# own key in `collect_all`. A finding that files in the control repository
# names its check in CONTROL_REPO_CHECKS; one safe for a public repository
# (no lab facts), in PUBLIC_SAFE; one that should land on a desk sets `lane`.
# Run only by a doctor that lists them in `checks` (schedules.OPT_IN_CHECKS).
OPT_IN = ("media",)


def run_checks(github: dict, lab: dict | None) -> tuple[list[Finding], list[str]]:
    """Every check over the collected data. Returns (findings, problems):
    a check that breaks on odd data is a problem line, not a crash."""
    findings, problems = [], []
    # The schedule's `checks`, as the collection carries them; none listed:
    # every check but the opt-in ones.
    wanted = github.get("checks") or [name for name, _ in CHECKS if name not in OPT_IN]
    for name, check in CHECKS:
        if name not in wanted:
            continue
        try:
            findings += check(github, lab)
        except Exception as error:  # noqa: BLE001 - one bad record must not stop the other checks
            problems.append(f"check `{name}` failed: {type(error).__name__}: {str(error)[:160]}")
    seen = set()
    unique = []
    for finding in findings:
        if finding.key not in seen:
            seen.add(finding.key)
            unique.append(finding)
    order = {"block": 0, "slow": 1, "info": 2}
    unique.sort(key=lambda f: (order.get(f.severity, 3), f.check, f.key))
    return unique, problems


# --------------------------------------------------------------------- state

STATE_START = "<!-- shift-doctor-state"
STATE_END = "shift-doctor-state -->"


def read_state(body: str) -> dict:
    """The state block of the `Shift doctor` issue. Anything unreadable is an
    empty state: the worst a broken block does is report everything again."""
    text = body or ""
    start, end = text.find(STATE_START), text.find(STATE_END)
    if start == -1 or end == -1 or end < start:
        return {}
    try:
        data = json.loads(text[start + len(STATE_START):end])
    except ValueError:
        return {}
    return data if isinstance(data, dict) and data.get("schema") == 1 else {}


def plan_readings(github: dict, lab: dict | None, now: datetime, previous: dict | None = None) -> dict | None:
    """What the plans' widget needs that only the lab knows: the
    Copilot plan's credits this month through the gateway (the lab's
    `copilot_credits_month`, every `copilot-` route summed, the gateway's own
    estimate) against the plan's allowance. Kept in the doctor's state; the
    session step sends it to the store as the Copilot plan's reading. The
    last run's when the lab could not be read this time; None before any."""
    plan = github.get("copilot") if isinstance(github.get("copilot"), dict) else {}
    series = lab_series(lab, "copilot_credits_month")
    month, allowance = str(plan.get("month") or ""), plan.get("plan_credits")
    if series is None or not re.fullmatch(r"20[0-9]{2}-[0-9]{2}", month) or not isinstance(allowance, int) or allowance <= 0:
        kept = (previous or {}).get("plans")
        return kept if isinstance(kept, dict) else None
    used = sum(max(0.0, float(item["value"])) for item in series if str(item["labels"].get("requested_model") or "").startswith("copilot-"))
    return {"copilot": {"used": int(round(used)), "limit": allowance, "month": month, "as_of": iso(now)}}


MAX_RUNNER_SIZES = 200


def runner_sizes(github: dict, now: datetime, previous: dict | None = None) -> dict | None:
    """Each runner pool's size as the lab repository's files set it
    (`maxRunners`, or the chart's default; `lanes` of this run's
    collection), by label, for the session store's fleet row: the session
    step sends a set's size with the tick's runs on it (docs/sessions.md,
    "The fleet"). Kept in the doctor's state; the last run's when this one
    could not read the lab repository; None before any."""
    sizes = {}
    for lane in github.get("lanes") or []:
        label, size = lane.get("label") if isinstance(lane, dict) else None, lane.get("max_runners") if isinstance(lane, dict) else None
        if isinstance(label, str) and label and isinstance(size, int) and not isinstance(size, bool) and 0 <= size < 10 ** 6:
            sizes.setdefault(label, size)
    if not sizes:
        kept = (previous or {}).get("runner_sizes")
        return kept if isinstance(kept, dict) else None
    return {"as_of": iso(now), "sets": dict(sorted(sizes.items())[:MAX_RUNNER_SIZES])}


def update_state(previous: dict, findings: list[Finding], now: datetime, ticketed: dict | None = None) -> tuple[dict, dict]:
    """The next state, and what changed: {"new": [...], "changed": [...],
    "cleared": [keys]}."""
    old = (previous or {}).get("findings") or {}
    current = {}
    changes = {"new": [], "changed": [], "cleared": []}
    for finding in findings:
        before = old.get(finding.key) if isinstance(old.get(finding.key), dict) else None
        entry = {"first_seen": (before or {}).get("first_seen") or iso(now), "last_seen": iso(now), "fingerprint": finding.fingerprint,
                 "title": finding.title[:200], "action": finding.action, "repo": finding.repo}
        if before and before.get("ticket"):
            entry["ticket"] = before["ticket"]
        if ticketed and finding.key in ticketed:
            entry["ticket"] = ticketed[finding.key]
        current[finding.key] = entry
        if before is None:
            changes["new"].append(finding)
        elif before.get("fingerprint") != finding.fingerprint:
            changes["changed"].append(finding)
    changes["cleared"] = sorted(k for k in old if k not in current)
    kept = recent_preempted(previous, now)
    state = {"schema": 1, "updated_at": iso(now), "findings": current, "findings_digest": findings_digest(findings)}
    # Kept from run to run: when the last write-up was made (`write_up_due`),
    # and when each schedule was first seen (`check_silent_schedules`).
    for name in ("written_at", "schedules_seen", "cards_seen", "workflow_cache", "skill_cache", "github_cost"):
        if (previous or {}).get(name):
            state[name] = previous[name]
    if kept:
        state["preempted_reruns"] = kept
    again = recent_retriggered(previous, now)
    if again:
        state["retriggered"] = again
    return state, changes


def github_cost_state(previous: dict | None, github: dict) -> dict | None:
    """The doctor's state's `github_cost` after this run: {current, previous},
    this ISO week's figures (agentlib/ghcost.py) and the last week's as its
    last run left them, for the retro and a job's page to read
    (scripts/schedule.py). None when this run counted nothing."""
    from . import ghcost
    cost, taken = github.get("github_cost"), parse_time(github.get("taken_at"))
    if not isinstance(cost, dict) or not cost or taken is None:
        return None
    fig = ghcost.figures(cost, taken)
    kept = (previous or {}).get("github_cost") if isinstance((previous or {}).get("github_cost"), dict) else {}
    before = kept.get("current") if isinstance(kept.get("current"), dict) else None
    last = before if before and before.get("week") != fig["week"] else kept.get("previous")
    return {"current": fig, "previous": last if isinstance(last, dict) else None}


def recent_retriggered(state: dict | None, now: datetime) -> list:
    """The commits whose checks the doctor started again in the last
    NO_CHECKS_MAX_HOURS, from its saved state (`retriggered`: {at, repo, sha})."""
    out = []
    for entry in (state or {}).get("retriggered") or []:
        at = parse_time((entry or {}).get("at")) if isinstance(entry, dict) else None
        if at and timedelta(0) <= now - at <= timedelta(hours=NO_CHECKS_MAX_HOURS) and re.fullmatch(r"[0-9a-f]{40}", str(entry.get("sha") or "")):
            out.append({"at": entry["at"], "repo": str(entry.get("repo") or "")[:100], "sha": entry["sha"]})
    return out[-200:]


def recent_preempted(state: dict | None, now: datetime) -> list:
    """The doctor's re-runs of jobs whose lab runner was stopped, in the 24 h
    before `now`, from its saved state (`preempted_reruns`: {at, repo, job})."""
    out = []
    for entry in (state or {}).get("preempted_reruns") or []:
        at = parse_time((entry or {}).get("at")) if isinstance(entry, dict) else None
        if at and timedelta(0) <= now - at <= timedelta(hours=24):
            out.append({"at": entry["at"], "repo": str(entry.get("repo") or "")[:100], "job": str(entry.get("job") or "")[:40]})
    return out[-200:]


# ------------------------------------------------------------------ writing

_ACTION_WORDS = {"rerun": "rerun its failed jobs once", "rearm": "switch the workflow back on", "pr": "a ticket that starts a ghost on the pull request", "ticket": "a ticket for a person",
                 "dispatch": "start the repository's re-shoot workflow", "open_pr": "open the re-shoot pull request", "none": "report only"}


def _finding_md(finding: Finding, done: str = "") -> str:
    lines = [f"**{finding.title}** ({finding.check}, {finding.severity}; action: {_ACTION_WORDS.get(finding.action, finding.action)})"]
    lines += [f"  - {line}" for line in finding.evidence]
    if done:
        lines.append(f"  - {done}")
    return "- " + "\n".join(lines)


FLOW_STEP_WORDS = {"review": "review", "merge": "merge", "pin": "lab pin", "roll": "roll-out", "publish": "publish", "check": "Done-when check"}


def _flow_ticket(entry: dict) -> str:
    where = f"{entry.get('repo')}#{entry.get('issue')}" if entry.get("issue") else f"{entry.get('repo')} pull request #{entry.get('pr')}"
    return f"[{where}]({entry['url']})" if str(entry.get("url") or "").startswith("https://") else where


def flow_lines(flow: dict | None) -> list[str]:
    """"Worked on -> fully done" from the tick's status feed
    (docs/status-feed.md, `flow`), as Markdown lines for the report: each
    day's two numbers, then the stuck middle by step, each with its
    tickets. [] when the feed carries none."""
    if not isinstance(flow, dict) or not isinstance(flow.get("days"), list):
        return []
    lines = ["### Worked on → fully done", ""]
    for day in flow["days"]:
        if not isinstance(day, dict):
            continue
        done = day.get("fully_done")
        lines.append(f"- {day.get('day')}{' (so far)' if day.get('partial') else ''}: {day.get('worked_on') if day.get('worked_on') is not None else '?'} "
                     f"worked on, {done if done is not None else 'unknown how many'} fully done")
    week = flow.get("seven_days") or {}
    lines.append(f"- 7 days: {week.get('worked_on', '?')} worked on, "
                 f"{week.get('fully_done') if week.get('fully_done') is not None else 'unknown how many'} fully done")
    if not flow.get("shipping_known"):
        lines.append("- The plan said nothing of where merged changes stand (no Shipping), so nothing is called fully done.")
    counts, middle = flow.get("middle_counts") or {}, flow.get("middle") or {}
    stuck = [(step, int(counts.get(step) or 0), middle.get(step) or []) for step in FLOW_STEP_WORDS if int(counts.get(step) or 0)]
    lines += ["", "The middle, by step:" if stuck else "Nothing waits in the middle (review, merge, pin, roll-out, publish, check)."]
    for step, count, entries in stuck:
        shown = ", ".join(_flow_ticket(e) for e in entries if isinstance(e, dict))
        lines.append(f"- {FLOW_STEP_WORDS[step]}: {count}" + (f": {shown}" if shown else "") + (" (and more)" if count > len(entries) else ""))
    return lines


def flow_summary(flow: dict | None) -> str:
    """One sentence of it for the issue and the session report, or ''."""
    if not isinstance(flow, dict) or not isinstance(flow.get("days"), list) or not flow["days"]:
        return ""
    today = flow["days"][-1] if isinstance(flow["days"][-1], dict) else {}
    counts = flow.get("middle_counts") or {}
    middle = ", ".join(f"{FLOW_STEP_WORDS[s]} {int(counts.get(s) or 0)}" for s in FLOW_STEP_WORDS if int(counts.get(s) or 0))
    done = today.get("fully_done")
    return (f"Today {today.get('worked_on') if today.get('worked_on') is not None else '?'} worked on, "
            f"{done if done is not None else 'unknown how many'} fully done" + (f"; waiting in the middle: {middle}." if middle else "."))


def render_receipt(findings: list[Finding], mode: str, outcomes: dict, problems: list[str], changes: dict | None = None, flow: dict | None = None) -> str:
    """The run's receipt: every finding with its evidence and what was done
    about it (or, observing, what would be); then, from the tick's feed,
    worked on -> fully done (`flow_lines`)."""
    tail = flow_lines(flow)
    tail = ("\n" + "\n".join(tail) + "\n") if tail else ""
    return _receipt(findings, mode, outcomes, problems, changes) + tail


def _receipt(findings: list[Finding], mode: str, outcomes: dict, problems: list[str], changes: dict | None = None) -> str:
    head = f"## Shift doctor: {len(findings)} finding(s), mode `{mode}`\n"
    if stalled_count(findings):
        head += f"\n{stalled_count(findings)}\n"
    if changes is not None:
        head += f"\nNew {len(changes['new'])}, changed {len(changes['changed'])}, cleared {len(changes['cleared'])}.\n"
    if problems:
        head += "\n**Could not read:**\n" + "\n".join(f"- {p}" for p in problems) + "\n"
    if not findings:
        return head + "\nNothing slows or blocks delivery right now.\n"
    body = [_finding_md(f, outcomes.get(f.key, "")) for f in findings]
    if changes is not None and changes["cleared"]:
        body.append("Cleared since the last run: " + ", ".join(f"`{k}`" for k in changes["cleared"]))
    return head + "\n" + "\n".join(body) + "\n"


def render_issue(state: dict, findings: list[Finding], mode: str, run_url: str, problems: list[str], flow: dict | None = None) -> str:
    entries = state.get("findings") or {}
    lines = ["The shift doctor's open findings, rewritten every run (docs/shift-doctor.md). Mode: "
             f"`{mode}`." + (f" [Latest run]({run_url})" if run_url else ""), ""]
    if flow_summary(flow):
        lines += [f"Worked on → fully done: {flow_summary(flow)}", ""]
    if problems:
        lines += ["Could not read: " + "; ".join(problems), ""]
    if not findings:
        lines.append("Nothing slows or blocks delivery right now.")
    elif stalled_count(findings):
        lines += [stalled_count(findings), ""]
    for finding in findings:
        entry = entries.get(finding.key) or {}
        ticket = entry.get("ticket")
        lines.append(f"- **{finding.title}**: {finding.summary} (since {entry.get('first_seen', '?')}"
                     + (f"; ticket {ticket}" if ticket else "") + ")")
    return "\n".join(lines) + f"\n\n{STATE_START}\n{json.dumps(state, sort_keys=True)}\n{STATE_END}\n"


def render_report(changes: dict, findings: list[Finding], mode: str, flow: dict | None = None) -> tuple[str, list[dict]]:
    """The ghost report for the session store: at most 1000 characters, and
    up to 10 refs (links from the evidence)."""
    parts = [flow_summary(flow)] if flow_summary(flow) else []
    for word, items in (("New", changes["new"]), ("Changed", changes["changed"])):
        if items:
            parts.append(f"{word}: " + "; ".join(f"{f.title} [{f.action}{'' if mode == 'act' else ', would'}]" for f in items))
    if changes["cleared"]:
        parts.append(f"Cleared: {len(changes['cleared'])}.")
    parts.append(f"Open: {len(findings)}.")
    if stalled_count(findings):
        parts.append(stalled_count(findings))
    text = " ".join(parts)
    text = text if len(text) <= 1000 else text[:997] + "..."
    refs = []
    for finding in changes["new"] + changes["changed"]:
        for line in finding.evidence:
            for url in re.findall(r"\((https://github\.com/[^)\s]{1,190})\)", line):
                if len(refs) < 10 and {"kind": "url", "ref": url} not in refs:
                    refs.append({"kind": "url", "ref": url})
    return text, refs
