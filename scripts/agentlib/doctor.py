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
    cancel   cancel a run stranded in the queue (a job queued with no runner
             for hours); at its branch's head, re-run its cancelled jobs once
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

import base64
import contextlib
import fnmatch
import hashlib
import json
import re
import zlib
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from functools import partial

from . import quiet  # the rule every scheduled job shares: free when nothing moved
from . import verdict as verdict_mod
from . import copilot as copilot_mod
from . import planpace, refusedstarts
from . import closings
from . import geminiapi
from . import markers
from . import schedroute
from .media import RESHOOT_BRANCH
from .timestamps import parse_time

__all__ = ["check_runner_deaths", "RUNNER_DEATHS_A_DAY", "check_ghost_runs", "concurrency_group", "KNOWN_GHOST_RUNS", "GHOST_RUN_MINUTES", "check_idle_fleet", "IDLE_FLEET_MINUTES", "runner_health", "runner_path_health", "ghost_notes", "MAX_GHOST_NOTES", "check_lab_read", "parse_pin_workloads", "parse_lab_running_state", "PIN_SOURCES_FILE", "LAB_RUNNING_ISSUE", "Finding", "FLAKE_SIGNATURES", "LAB_QUERIES", "OPTIONAL_LAB_QUERIES", "parse_business_lanes", "check_failed_runners", "check_listeners", "listener_set_findings", "ARC_DUPLICATE_SET_ISSUE", "check_stopped_pods", "STOP_REASONS", "JOBS_ONLY_CHECKS", "BUSINESS_DIR", "run_checks", "check_lanes", "check_stuck", "check_flakes", "check_stranded", "check_pins",
           "check_argo", "check_outages", "check_core_services", "core_service", "CORE_SERVICES", "CORE_ALARMS", "check_tags", "check_channel", "check_egress", "check_failed_workloads", "check_workflows", "check_credentials", "check_gcp", "check_spend", "check_copilot", "check_gemini_budget", "copilot_sharers", "copilot_parts", "copilot_plan_mismatch", "copilot_lines", "check_media", "check_arch", "flake_signature", "extract_digest", "pin_safety", "scheduling_hints", "node_archs", "parse_platforms", "parse_lanes", "parse_pins", "lane_stats", "update_state", "plan_readings", "runner_sizes", "render_receipt", "correction_target", "correction_overlaps", "overlap_lines", "receipt_overlaps", "OVERLAP_HEADING",
           "render_issue", "render_report", "PUBLIC_SAFE", "check_paid_runners", "PAID_RUNNER_PREFIXES", "check_paid_runner_budget", "check_unpublished", "publishing", "PUBLISHING", "RUNNER_STOPPED", "ARC_RUNNER_SHAPE", "FINISHED_STEP", "RUNNER_VANISHED", "CANCELLED_BY", "runner_finished", "cancelled_while_running", "lab_stopped_pods", "lab_runner", "runner_stopped", "recent_preempted", "check_mirrors", "STATE_START", "STATE_END", "read_state", "TITLE_PREFIX",
           "check_ci_gap", "check_silent_schedules", "check_tick_gaps", "check_heartbeat_failing", "check_status_stale", "check_planner_stopped", "planner_status", "PLANNER_PARTS", "PLANNER_WATCH_MARK", "planner_watch_tickets", "workflow_triggers", "workflow_jobs", "ci_gaps", "after_merge_only", "runs_on_push", "runs_on_pull_requests",
           "findings_digest", "write_up_due", "CONTROL_REPO_CHECKS", "WRITE_UP_HOURS", "check_github_cost", "github_cost_state",
           "check_writers_silent", "WRITER_WORK_TOKENS", "WRITER_WORK_RUNS", "WRITER_SILENT_SHARE", "check_cards_waiting_on_nobody", "check_held_too_long", "check_tick_duration", "check_github_documents", "document_sizes", "check_work_flowing", "work_flowing", "check_shipping_stuck", "check_yield_day", "flow_lines", "flow_summary", "check_stalled_pulls", "check_silent_waits", "stalled_count", "check_stranded_runs", "check_passed_over", "check_unplaced_runners", "parse_required_checks", "PASSED_OVER_MINUTES", "REQUIRED_CHECKS_FILE", "check_mcp_cache", "check_act_unknown", "check_repo_cache", "check_desk_seat", "check_desk_calls",
           "check_owner_list", "OWNER_LIST_MAX", "check_unfiled_tickets", "UNFILED_MINUTES", "check_lead_backlog", "LEAD_BACKLOG_MINUTES", "check_lead_seen", "LEAD_SEEN_WARN", "check_plan_allowance", "PLAN_ALLOWANCE_CUTS", "STALL_NO_CHECKS_MINUTES"]

GIB = 1024 ** 3
TITLE_PREFIX = "Shift doctor: "
# Checks whose findings carry only the repository's own facts (its pull
# requests, runs, releases): the only ones that may file in a public one.
PUBLIC_SAFE = ("stranded", "flakes", "tags", "channel", "workflows", "media", "ci_gap", "unpublished", "left_on_branch", "red_default")
# Checks whose findings are about the control repository itself, and file
# their tickets there (it is never in scope for agents).
CONTROL_REPO_CHECKS = ("forge_branches", "runner_deaths", "ghost_runs", "idle_fleet", "lost_runs", "mcp_cache", "act_unknown", "repo_cache", "desk_seat", "forge", "forge_writes", "forge_refused", "forge_unknown", "forge_runners", "control_server", "lab_read", "cards_waiting_on_nobody", "mirrors", "arch", "silent_schedules", "paid_runners", "paid_runner_budget", "same_family", "sandbox", "copilot", "gemini_budget", "plan_pace", "watchdog", "plan_incremental", "plane_direct", "merge_queue_next", "friction", "skill_blocks",
                       "decision_records", "review_rules", "github_cost", "skill_use", "house_rules", "broker_restarts", "silent_waits",
                       "infra_holds", "signed_out", "ghosts_tool", "loop_guard", "nameless_ghosts", "carried_on", "held_too_long", "missing_blockers", "tracker_lanes", "idle_ghost", "failing_schedules", "cards_sweep", "work_flowing", "improving", "shipping_stuck", "yield_day", "desk_check", "desk_calls", "schedule_filing", "report_work",
                       "owner_list", "unfiled_tickets", "lead_backlog", "lead_seen", "plan_allowance", "forge_room", "ledger_copies", "plane_webhooks", "git_mirror", "status_stale")
CONTROL_REPO_CHECKS += ("owner_answers",)
CONTROL_REPO_CHECKS += ("cards_read",)
CONTROL_REPO_CHECKS += ("answers_unmoved",)
CONTROL_REPO_CHECKS += ("early_deaths",)
CONTROL_REPO_CHECKS += ("same_error",)
CONTROL_REPO_CHECKS += ("orders_unheard",)
CONTROL_REPO_CHECKS += ("clock_ahead",)
CONTROL_REPO_CHECKS += ("lists_cut",)
CONTROL_REPO_CHECKS += ("tick_duration",)   # on its own line, so additions at the list's end do not meet
CONTROL_REPO_CHECKS += ("updates_refused",)
# control#2870's check on its own line, so the checks added at the lists' ends do not meet it.
CONTROL_REPO_CHECKS += ("store_answer_size",)
CONTROL_REPO_CHECKS += ("github_documents",)
CONTROL_REPO_CHECKS += ("unproven_main",)
CONTROL_REPO_CHECKS += ("builder_lane",)
CONTROL_REPO_CHECKS += ("untold_tickets",)
CONTROL_REPO_CHECKS += ("ticket_lists",)
CONTROL_REPO_CHECKS += ("events_aside",)
CONTROL_REPO_CHECKS += ("search_index",)
CONTROL_REPO_CHECKS += ("session_starts",)
CONTROL_REPO_CHECKS += ("create_cap",)
CONTROL_REPO_CHECKS += ("plane_reads",)
CONTROL_REPO_CHECKS += ("forge_claims",)
CONTROL_REPO_CHECKS += ("homes",)
CONTROL_REPO_CHECKS += ("project_ids",)
CONTROL_REPO_CHECKS += ("run_chain",)
CONTROL_REPO_CHECKS += ("tick_switch",)
CONTROL_REPO_CHECKS += ("writers_silent",)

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
# A start with no work run this many minutes after it was lost (`lost_runs`).
LOST_AFTER_MINUTES = 30
# A ghost's run on the lab forge as a chain of runs that goes on for longer than this (`run_chain`).
CHAIN_LONG_HOURS = 24
# Stuck queues.
STUCK_MIN_MINUTES = 30.0
STUCK_TIMES_P90 = 3.0
# A lab CI pool's job (a lane without a business pool) is stuck past this,
# whatever the pool's own p90 (2026-12-12): ci-docker's p90 had grown to
# 12 minutes, so 3 x p90 let its jobs wait 36 and more before a ticket, while
# agents' "Image build and start" waited 49 minutes on average and one job 3
# hours. A business lane's shells keep the relative limit above.
STUCK_CI_MINUTES = 20.0
# Rollouts.
PIN_LAG_HOURS = 2.0
# A change to what an image copies (its Dockerfile's COPY lines) on the
# default branch, not in the pinned commit, for this long: the lab runs old
# code of ours (2026-12-04 to 07: the lead missed control#1473 for three days).
PIN_DRIFT_HOURS = 12.0
ARGO_BAD_SHARE = 0.95
RC_STALE_DAYS = 3.0
STRANDED_FOUND_SHARE = 0.9
MAX_RERUNS = 5
# Outages: more than this many minutes of the last 15. A service the lab pins from our
# own builds (the lab repository's pins/sources.yaml) that crash-loops for this many
# minutes or more is the lead's (2026-12-09: the store crash-looped 80 minutes on a pin).
OUTAGE_MINUTES = 10
CRASH_REASONS = ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError", "CreateContainerError", "InvalidImageName")
# The lab repository's pin list, and its running check's issue with the block it keeps
# (lab-infra scripts/pins/running.py `state_block`).
PIN_SOURCES_FILE = "pins/sources.yaml"
LAB_RUNNING_ISSUE = "Lab follows main: running vs pinned"
_RUNNING_STATE = re.compile(r"<!-- lab-running-state (\{.*?\}) -->", re.S)
ARCHS = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
# Credentials (the broker's `credentials` block): warn this many days before
# one expires, and on any refusal in the last day.
CREDENTIAL_WARN_DAYS = 7
CREDENTIAL_REFUSAL_HOURS = 24
_CREDENTIAL_NAME = re.compile(r"[a-z][a-z0-9_]{0,40}")
_REPO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")        # a repository's name, as GitHub allows it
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
    # Runner pods killed under a job in 24 h, by namespace and set (the lab's
    # busy-runner marker, `ci_runner_died_with_job_total`: exit 255 or 137
    # while its EphemeralRunner had a job; ARC logs only that it deleted it).
    "ci_runner_died_with_job_24h": ("namespace", "set"),
    "lane_failed_runners": ("namespace", "name"),
    # The forge's runners (the lab's helm/forgejo templates/runners.yaml,
    # pods forgejo-runner-<node>-<n>; control#2862), one query by namespace,
    # pod and `what` (the broker holds at most MAX_OBSERVE_QUERIES):
    #   pending_s      seconds the pod has been Pending (its age while Pending)
    #   dind_restarts  its dind sidecar's restarts so far
    #   dind_failing   1 while dind waits in CrashLoopBackOff or last ended in
    #                  Error, with `reason`
    # dind is an init container with restartPolicy Always, so these are
    # kube-state-metrics' kube_pod_init_container_* series. The forge itself
    # (check_forge) needs no query of its own: deploy_unavailable_minutes_15m
    # and cronjob_last_success already cover every namespace.
    # And the checks themselves (the forge's actions exporter, helm/forgejo
    # files/actions_exporter.py), by namespace and the job's `runs_on`:
    #   job_wait_s        the longest a waiting check has waited
    #   unmatched_wait_s  the same, for checks no online runner carries the
    #                     labels of
    # and exporter_up by namespace (0 while the forge's API does not answer it).
    #   failing_row       a check's failures since it last passed, by `repo`,
    #                     `check` and `ever_passed` (true or false)
    "forge_runners": ("namespace", "pod", "runs_on", "repo", "check", "ever_passed", "what", "reason"),
    # A working copy's branches that would run a workflow file its default
    # branch never had, each by `repo`, `branch` and `commit`, and how many
    # were not looked at (check_forge_branches; the same exporter).
    "forge_branches": ("namespace", "repo", "branch", "commit", "what"),
    # The lab's control server, by `what`: cpu_15m (the least share of its cores
    # busy at any moment of 15 minutes) and updates_over_5s_1h (datastore
    # updates slower than 5 s in the last hour).
    "control_server": ("what",),
    # The lab names the router's reverse proxy serves now, by `name` (the
    # host's first label), value 1 each (`check_router_names`).
    "router_served_names": ("name",),
    # What each machine of the cluster runs with now, value 1 each (`check_node_settings`): by `node`, `setting` (a kubelet
    # argument's name; `runtime`, a container runtime the machine has; `runtime-needed`, one a RuntimeClass that selects
    # the machine names) and `value`.
    "node_settings": ("node", "setting", "value"),
    # The lab merge queue's week (helm/merge-queue; agents docs/merge-queue.md),
    # by repository and `what`: shadow_now (1 watching, 0 driving),
    # shadow_max_7d (0: driven the whole week), samples_6d_ago (its series
    # existed six days ago), lost_7d and merged_7d (counter increases), and
    # unread_10m: the fewest labelled pull requests its list lacked at any
    # round of the last ten minutes (`check_merge_queue_unread`).
    "merge_queue_week": ("repo", "what"),
    # The lab's CI pools (helm/arc-runners; ARC's listener metrics, assigned
    # less running), by namespace and pool (the scale set's name): jobs
    # waiting for a runner now (only pools above 0), the pools that had one
    # waiting at every minute of the last 15 (the lab's `CIJobsQueued` alarm;
    # value = the fewest waiting then), and minutes in 24 h with one waiting.
    # CI runner pods without a node (the lab's helm/arc-runners
    # templates/unplaced.yaml), one query by `what`: pods_10m (unplaced at
    # every minute of the last ten, by pool), needs (what one asks for, by pool
    # and resource) and free (what a node has left to book, by node and
    # resource). CPU in cores, memory in bytes, spark-memory in MiB.
    "ci_runner_pods_unplaced": ("what", "namespace", "pool", "node", "resource"),
    # Nodes that are Ready (1), by node: a paid allowance ends when its node joins
    # (agentlib/paidbudget.py `until_node`, `paid_runner_budget`).
    "lab_node_ready": ("node",),
    "ci_jobs_waiting_now": ("namespace", "pool"),
    "ci_jobs_queued_15m": ("namespace", "pool"),
    "ci_jobs_waiting_minutes_24h": ("namespace", "pool"),
    # CI runner pods the scheduler preempted in 24 h (the business lanes take
    # a full node's room from them): one number, no labels.
    "ci_runners_preempted_24h": (),
    # The lab's CI runner pods stopped from outside while they ran, in 24 h
    #: the reason on each pod's DisruptionTarget condition
    # (PreemptionByScheduler, TerminationByKubelet, EvictionByEvictionAPI,
    # DeletionByTaintManager), by namespace and pod. A runner pod runs one
    # job: its name is that job's runner_name (`runner_stopped`).
    "ci_runner_pods_stopped_24h": ("namespace", "pod", "reason"),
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
    # A pool that is up and is offered nothing, by pool and `what`: shut_min_60m
    # (minutes of the last 60 at maxRunners 0, the capacity controller's) and
    # queued_s (how long a job has waited at GitHub while the pool's listener was
    # handed none for 20 minutes). 2026-12-17: the sandbox's pool, 9.5 hours.
    # The lab's RunnerPoolShut and LaneJobQueuedUnoffered alarms are the same tests.
    "lane_pool_unserved": ("pool", "what"),
    # A listener crash-looping on a runner set that does not exist
    # (ticket 5895, check_listeners): ARC 0.14.2 can make two
    # EphemeralRunnerSets in the same second when a scale set is first made,
    # keep one, and give the AutoscalingListener the other; its pod then fails
    # on "could not patch ephemeral runner set ... not found" for good
    # (2026-12-17, lab-infra-amd64-kata-trial: -5jj92 kept, -z7q9z named;
    # actions/actions-runner-controller#4489). By pool (the scale set),
    # listener (the AutoscalingListener in arc-systems), set (the runner set
    # it names), namespace (where that set should be) and `what`:
    #   set_missing    1 while the listener's spec.ephemeralRunnerSetName
    #                  names no EphemeralRunnerSet in that namespace
    #   restarts_10m   its pod's restarts and remakes in the last ten minutes
    #   error          1 while its pod is in Error or CrashLoopBackOff
    #   log_not_found  its log lines in the last ten minutes saying `could not
    #                  patch ephemeral runner set` or `... not found`
    # Only listeners with something to say; nothing while all are healthy.
    "listener_crashloop": ("pool", "listener", "set", "namespace", "what"),
    # The owner's Copilot plan through the gateway (docs/copilot.md): credits
    # used this calendar month (UTC), by gateway route and key. LiteLLM prices
    # each request with GitHub's published per-token rates; the lab's query
    # sums its spend counter hour by hour since the month began and turns
    # dollars into credits (100 a dollar). An estimate: not GitHub's meter.
    "copilot_credits_month": ("requested_model", "api_key_alias"),
    # The last seven days for the weekly cost comparison (agentlib/routingcost.py):
    # by model, key and kind: the Copilot plan's `credits`, and the ChatGPT
    # plan's tokens (`input`, the `cached` part of it, `output`).
    "plan_use_7d": ("model", "api_key_alias", "kind"),
    # The paid Gemini API through the gateway (docs/gemini.md): dollars spent
    # this calendar month (UTC) on its four routes, by route and key, at the
    # prices the gateway's routes carry (Google's paid tier).
    "gemini_usd_month": ("requested_model", "api_key_alias"),
    # Whether the lab's Prometheus stores anything: samples a
    # second it appended over the last ten minutes, and scrape targets up,
    # each `or vector(0)`, so a Prometheus that answers queries but stores
    # nothing says 0 rather than nothing. One number each, no labels.
    "prometheus_samples_appended_10m": (),
    "prometheus_targets_up": (),
    # Prometheus's nightly block copy to the NAS (ticket 1586 part 3): the
    # lab's PrometheusTsdbBackupStale alarm's own expression, `or vector(0)`:
    # above 0 when the CronJob has had no successful run in 36 hours (or
    # never succeeded in 36 hours) or its newest run failed, 0 when fine.
    "prometheus_tsdb_backup_stale": (),
    # A business's own lane, timer and shell pods stopped from outside while
    # they ran in the last 24 h: the reason on the pod's
    # DisruptionTarget condition (kube-state-metrics'
    # kube_pod_status_disruption_reason), by namespace, pool and pod. Each
    # broker instance asks only of its own business's namespace.
    "lane_pods_stopped_24h": ("namespace", "pool", "pod", "reason"),
    # The lab's alarms firing now (Alertmanager's rules through Prometheus,
    # `ALERTS{alertstate="firing"}`), by alertname, severity, namespace and
    # company: kept in the doctor's state with when it first saw
    # each, and sent by the session step once one fired past its time
    # (agentlib/alertevents.py). Only the names and labels, never a summary.
    "lab_alarms": ("alertname",),
    # The desk's end-to-end check (docs/desk-always-on.md, "The check before
    # every call"; the lab's helm/deskview `check` CronJob, every 20 minutes):
    # its Jobs that failed in the last 24 h, and seconds since its last
    # successful run, by namespace (deskview-<business>). A run with nothing
    # due still signs in and succeeds, so a fresh success means the check
    # itself works. Each broker instance asks only of its own business.
    "desk_check_failed_24h": ("namespace",),
    "desk_check_last_success_s": ("namespace",),
    # VECTOR's always-on desk (docs/desk-always-on.md; the lab's helm/business
    # `deskService`, the StatefulSet `desk`), one query by namespace and
    # `what`: unready_minutes_1h (minutes of the last hour with no ready
    # pod) and restarts_24h (its container's restarts in a day: deskd
    # itself stopping, not a part deskd restarted). Nothing while it is off.
    "desk_service": ("namespace", "what"),
    # The company's lab git mirror (the lab's helm/git-mirror; #2834): per
    # repository, seconds since a GitHub push its copy has not fetched (only
    # those above 0), and seconds since its sweep last listed the App's
    # repositories, by namespace (git-mirror-<business>).
    "git_mirror_behind_s": ("namespace", "repo"),
    "git_mirror_sweep_age_s": ("namespace",),
}
# A listener remade this many times in ten minutes is stuck, not restarting.
LISTENER_REMADE_LIMIT = 5
# A listener with no ready pod for this many of the last ten minutes is down.
LISTENER_UNREADY_MINUTES = 5
# A pool at maxRunners 0 for this many of the last 60 minutes (a hold may keep
# one there for 30), and a job no listener was offered for this long.
POOL_SHUT_MINUTES = 40
LANE_QUEUED_SECONDS = 1200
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
# The runner's own last step of every job it finishes, whatever the end (a
# failure, a person's cancel, a newer run's). It does not decide alone: a
# runner told to stop cancels its job and writes it too (lab-infra#713:
# a business's job 147122577719, preempted on a Kata runner at 2026-12-08
# 01:25 UTC with the default 30 s grace, has step 23 "Complete job" success,
# "Unit tests" cancelled, the one annotation "The operation was canceled."
# and an empty log).
FINISHED_STEP = "Complete job"
RUNNER_VANISHED = "it was cancelled while it ran, and nobody cancelled the run"
# GitHub's own word for a cancel by someone or for a reason: a person ("The
# run was canceled by @x."), a concurrency group ("Canceling since a higher
# priority waiting request for 'g' exists"), a matrix's fail-fast ("The job was
# canceled because \"x\" failed."). A stopped runner's job has only "The
# operation was canceled." (lab-infra .github/scripts/rerun_stopped.py, the same).
CANCELLED_BY = re.compile(r"cancel+ed by @|higher priority waiting request|was cancel+ed because", re.I)


def cancelled_while_running(steps: list) -> bool:
    """A step of the job ended cancelled (it was running), or the runner never
    wrote its last step (GitHub's steps of the job)."""
    steps = [step for step in steps or [] if isinstance(step, dict)]
    return any(step.get("conclusion") == "cancelled" for step in steps) or not runner_finished(steps)


def runner_finished(steps: list) -> bool:
    """Did the runner write the job's last step itself (GitHub's steps of
    the job)?"""
    return any(isinstance(step, dict) and step.get("name") == FINISHED_STEP and step.get("status") == "completed" for step in steps or [])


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
                r"(?:TLS handshake timeout|i/o timeout|context deadline exceeded|502 Bad Gateway|503 Service Unavailable|toomanyrequests|Data limit exceeded)", re.I)),
    ("git-fetch", "fetching from GitHub failed for a moment",
     re.compile(r"(?:fatal: unable to access 'https://github\.com/[^\n]*': (?:Could not resolve host|Failed to connect|"
                r"The requested URL returned error: 5\d\d|Recv failure|gnutls_handshake))|(?:error: RPC failed; [^\n]*(?:curl 56|HTTP/2 stream))", re.I)),
    ("npm-network", "npm lost the registry for a moment",
     re.compile(r"npm (?:ERR!|error) (?:code|errno) (?:ECONNRESET|ETIMEDOUT|EAI_AGAIN|ENOTFOUND)")),
    # ticket 1101: the unit tests crashed with a segmentation fault now and then, each time in another
    # test, and passed when run again (tests/run_suite.sh runs a suite once more itself; this is the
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
    action: str = "none"     # rerun | cancel | pr | ticket | dispatch | open_pr | fallback | none
    repo: str = ""           # where the action goes
    facts: dict = field(default_factory=dict)  # what the fingerprint is made of
    ticket_body: str = ""
    rerun: dict = field(default_factory=dict)  # {"repo", "run_id"}; `cancel`: and "cancel", "rerun_after"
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
    # Where its ticket is better filed than `repo`, when the finding knows (`passed_over`: the waiting checks' own
    # repository, 2026-12-25). The filing job takes it only for a repository it files in; `repo` stays in the
    # fingerprint, so the finding's one ticket stays one wherever it was filed. '' for `repo`.
    file_in: str = ""
    # When what it found last happened, if its next time is what shows a repair (`red_default`: the newest failed run). A ticket
    # that ended after that is not filed again: nothing has tried the repair yet (schedule.py `filed_again`).
    newer: str = ""
    # Whose desk the ticket lands on (agentlib/triage.py LANES), when the
    # business has triage: the file job asks triage with the ticket's kind
    # and files it with that lane's label and first section. '' for none.
    lane: str = ""
    kind: str = ""
    paths: list = field(default_factory=list)
    # `rearm`: the control repository's workflow to switch back on.
    rearm: dict = field(default_factory=dict)  # {"workflow_id", "path"}
    # `fallback`: a repository variable that names a paid runner, set back to
    # the lab's label (`paid_runner_budget`): {"repo", "variable", "value", "prefix"}.
    fallback: dict = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        raw = json.dumps({"action": self.action, "repo": self.repo, **self.facts}, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def as_dict(self) -> dict:
        out = asdict(self)
        out["fingerprint"] = self.fingerprint
        return out


# ------------------------------------------------------------------ helpers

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
        lane = lanes[label]
        normal = lane_stats(jobs, label)["p90"]
        ci_pool = not lane.get("pool")
        limit = STUCK_CI_MINUTES if ci_pool else max(STUCK_MIN_MINUTES, STUCK_TIMES_P90 * normal)
        stuck = sorted([item for item in items if item[0] > limit], key=lambda item: -item[0])
        if not stuck:
            continue
        oldest_age, oldest = stuck[0]
        why = (f"a CI pool's limit, whatever its p90 of {normal} min" if ci_pool
               else f"3 x the lane's p90 of {normal} min, at least {STUCK_MIN_MINUTES:.0f}")
        evidence = [f"{len(stuck)} job(s) on `{label}` queued longer than {limit:.0f} min ({why}); "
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


def runner_health(lab: dict | None, pool: str) -> dict:
    """Is a runner pool reachable now, read from the lab without starting a
    run or spending an attempt? From the two listener queries
    `check_listeners` reads: a pool whose listener exists, was not remade
    again and again, and was ready most of the last ten minutes is healthy.
    {"pool", "healthy": True, False or None (the lab could not be asked),
    "why": the words}."""
    remade = lab_series(lab, "lane_listener_remade_10m")
    unready_series = lab_series(lab, "lane_listener_unready_minutes_10m")
    if remade is None or unready_series is None or not pool:
        return {"pool": pool, "healthy": None, "why": "the lab could not be asked about its runner listeners" if pool else "no runner pool named"}
    made = {str(s["labels"].get("pool") or ""): int(s["value"]) for s in remade}
    unready = {str(s["labels"].get("pool") or ""): int(s["value"]) for s in unready_series}
    if pool not in made and pool not in unready:
        return {"pool": pool, "healthy": False, "why": f"no runner listener for `{pool}` in the lab: no runner of it can start"}
    if made.get(pool, 0) >= LISTENER_REMADE_LIMIT:
        return {"pool": pool, "healthy": False, "why": f"`{pool}`'s runner listener was made {made[pool]} times in ten minutes: it fails as it starts"}
    if pool in pools_unserved(lab):
        return {"pool": pool, "healthy": False, "why": f"`{pool}`'s runner listener is up and is offered no job: the pool is shut, or a job waits at GitHub that it never sees"}
    if unready.get(pool, 0) >= LISTENER_UNREADY_MINUTES:
        return {"pool": pool, "healthy": False, "why": f"`{pool}`'s runner listener had no ready pod for {unready[pool]} of the last ten minutes"}
    return {"pool": pool, "healthy": True, "why": f"`{pool}`'s runner listener is ready: a job that asks for it can start"}


def runner_path_health(lab: dict | None, path: str) -> dict | None:
    """`runner_health` for an infrastructure hold's path (agentlib/
    infrahold.py) when it is a runner's: `shell:<label>`, the shell set the
    failed starts asked for. None for any other path (a repository, every
    start) and for `shell:` (the business's one shell, by no label here)."""
    if not path.startswith("shell:") or not path[6:]:
        return None
    return runner_health(lab, path[6:])


def pools_unserved(lab: dict | None) -> dict:
    """{pool: (minutes of the last hour at maxRunners 0, seconds its oldest
    unoffered job has waited)}, of pools past either limit."""
    shut, queued = {}, {}
    for item in lab_series(lab, "lane_pool_unserved") or []:
        pool, what = str(item["labels"].get("pool") or ""), str(item["labels"].get("what") or "")
        if pool and what in ("shut_min_60m", "queued_s"):
            (shut if what == "shut_min_60m" else queued)[pool] = int(item["value"])
    return {pool: (shut.get(pool, 0), queued.get(pool, 0)) for pool in sorted({*shut, *queued})
            if shut.get(pool, 0) >= POOL_SHUT_MINUTES or queued.get(pool, 0) >= LANE_QUEUED_SECONDS}


def _unserved_finding(pool: str, shut: int, queued: int, lab_repo: str) -> Finding:
    evidence = []
    if queued:
        evidence.append(f"A job for `{pool}` has waited {queued // 60} minutes at GitHub, and the pool's listener was handed none in the last 20.")
    if shut >= POOL_SHUT_MINUTES:
        evidence.append(f"`{pool}` was at `maxRunners: 0` for {shut} of the last 60 minutes: no job that asks for it could start. Its listener is healthy.")
        title = f"`{pool}`: the pool is shut (maxRunners 0), no runner starts"
        what = ("The capacity controller (`helm/capacity-controller`) sets a pool's maximum, and opens one at 0 by itself once it has been offered a place "
                "for `openRounds` rounds in a row. Restarting the listener changes nothing. See what keeps it shut:\n\n"
                f"```\nkubectl -n capacity-controller logs deploy/capacity-controller | grep -E '{pool}|hold'\n"
                f"kubectl get autoscalingrunnersets -A | grep {pool}\n```\n\n"
                "Hold after hold on its machine: the machine is too small for what waits there, which is the finding to act on. No hold: the opening rule "
                "failed; fix it in `helm/capacity-controller/files/controller.py`, with the hours it was shut as the test.")
    else:
        evidence.append(f"`{pool}`'s maximum was above 0, so its listener has lost its session with GitHub.")
        title = f"`{pool}`: its listener is offered no job while one waits"
        what = ("Delete the listener object (not the runner set); ARC's controller makes it again within seconds, and the new one is offered what waits:\n\n"
                f"```\nkubectl -n arc-systems get autoscalinglisteners | grep {pool}\n"
                f"kubectl -n arc-systems delete autoscalinglistener <the {pool} listener's name>\n```")
    return Finding(f"listener:{pool}", "listeners", "block", title, evidence[0], evidence, "ticket", lab_repo,
                   {"pool": pool, "shut_min_60m": shut, "queued_s": queued},
                   "The shift doctor found a runner pool that is up and starts nothing.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                   + "\n\n## What to do\n\n" + what
                   + "\n\n## Done when\n\nA waiting job of the pool starts, and the doctor stops reporting it.")


# The upstream report of the race (ARC 0.14.0 to 0.14.2: two EphemeralRunnerSets
# made at once on a fresh scale set, the listener given the one deleted).
ARC_DUPLICATE_SET_ISSUE = "https://github.com/actions/actions-runner-controller/issues/4489"
# What a listener's log says when the set it names is gone (ARC's listener,
# its first patch of the EphemeralRunnerSet).
LISTENER_SET_LOG = "could not patch ephemeral runner set … not found"


def _set_fix(pool: str, namespace: str) -> tuple[str, str]:
    """(the lab file, what to change in it): a change to the runner template's
    annotations makes ARC build a new EphemeralRunnerSet and listener together,
    the infrastructure-as-code way (CR-45), never a hand delete."""
    if namespace.startswith("business-") and len(namespace) > len("business-"):
        return (f"helm/business/businesses/{namespace[len('business-'):]}.yaml",
                "bump the lane template's `<lab domain>/runner-set-rollout` annotation (a new value, for example today's date and `.1`)")
    return ("helm/arc-runners/values.yaml",
            f"add or bump the `<lab domain>/listener-reset` annotation under the `{pool}` scale set's `template.metadata.annotations`")


def listener_set_findings(lab: dict | None, lab_repo: str) -> list[Finding]:
    """Listeners crash-looping on a runner set that does not exist, from the
    lab's `listener_crashloop`. A listener is reported when its
    AutoscalingListener's spec names an EphemeralRunnerSet that is not there
    (`set_missing`), or when its pod is restarting (LISTENER_REMADE_LIMIT
    times in ten minutes) or in Error and its log says the set was not found
    (`log_not_found`). Restarts alone are the generic loop of check_listeners;
    the log line alone, with a healthy pod, is not a crash loop. One finding
    per pool, naming the set and the fix: a runner-template annotation change
    in the lab's files. Nothing when the lab does not answer the query."""
    listeners: dict = {}
    for item in lab_series(lab, "listener_crashloop") or []:
        labels = item["labels"]
        pool, listener = str(labels.get("pool") or ""), str(labels.get("listener") or "")
        what = str(labels.get("what") or "")
        if not pool or what not in ("set_missing", "restarts_10m", "error", "log_not_found"):
            continue
        entry = listeners.setdefault((pool, listener), {"set": "", "namespace": ""})
        for name in ("set", "namespace"):
            if labels.get(name) and not entry[name]:
                entry[name] = str(labels[name])
        entry[what] = max(entry.get(what, 0), int(item["value"]))
    pools: dict = {}
    for (pool, listener), entry in sorted(listeners.items()):
        missing = entry.get("set_missing", 0) >= 1
        failing = entry.get("restarts_10m", 0) >= LISTENER_REMADE_LIMIT or entry.get("error", 0) >= 1
        logged = entry.get("log_not_found", 0) >= 1
        if missing or (failing and logged):
            pools.setdefault(pool, []).append((listener, entry, missing, failing, logged))
    out = []
    for pool, broken in sorted(pools.items()):
        evidence = []
        sets = []
        for listener, entry, missing, failing, logged in broken:
            name = f"`{listener}`" if listener else f"of pool `{pool}`"
            named = entry["set"] or "a runner set"
            sets.append(entry["set"])
            if missing:
                evidence.append(f"The runner listener {name} (in `arc-systems`) names the runner set `{named}` in its spec "
                                f"(`spec.ephemeralRunnerSetName`), and no EphemeralRunnerSet of that name exists"
                                + (f" in `{entry['namespace']}`" if entry["namespace"] else "") + ".")
            if failing:
                how = []
                if entry.get("restarts_10m", 0) >= LISTENER_REMADE_LIMIT:
                    how.append(f"restarted or was made again {entry['restarts_10m']} times in the last ten minutes")
                if entry.get("error", 0) >= 1:
                    how.append("is in Error")
                evidence.append("Its pod " + " and ".join(how)
                                + (f", and its log said `{LISTENER_SET_LOG}` {entry['log_not_found']} times." if logged else "."))
        evidence.append("No runner of this pool starts, and every job that asks for it waits. The usual cause: when the scale set was first made, ARC "
                        "made two EphemeralRunnerSets in the same second, kept one and gave the listener the other "
                        f"(2026-12-17, lab-infra-amd64-kata-trial; upstream: {ARC_DUPLICATE_SET_ISSUE}).")
        namespace = next((entry["namespace"] for _l, entry, *_ in broken if entry["namespace"]), "")
        path, change = _set_fix(pool, namespace)
        shown = ", ".join(f"`{s}`" for s in sets if s) or "a runner set that does not exist"
        out.append(Finding(f"listener_set:{pool}", "listeners", "block", f"`{pool}`: its runner listener names a runner set that does not exist",
                           evidence[0], evidence, "ticket", lab_repo,
                           {"pool": pool, "sets": sorted(s for s in sets if s)},
                           "The shift doctor found a runner listener crash-looping on a runner set that does not exist: " + shown + ".\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\nIn the lab's repository, `{path}`: {change}. A change to the runner template's annotations makes "
                             "ARC build a new EphemeralRunnerSet and a new listener together, so the listener names a set that exists; it goes "
                             "through a pull request and Argo like any lab change, not a hand edit in the cluster. Check after the sync:\n\n"
                             f"```\nkubectl -n arc-systems get autoscalinglisteners -o custom-columns=NAME:.metadata.name,SET:.spec.ephemeralRunnerSetName | grep {pool}\n"
                             f"kubectl get ephemeralrunnersets -A | grep {pool}\n```\n\n"
                             f"The race is ARC's own: {ARC_DUPLICATE_SET_ISSUE}. Link that report rather than filing another.\n\n"
                             "## Done when\n\nThe listener names a runner set that exists, its pod stays Running, a waiting job of the pool starts, "
                             "and the doctor stops reporting it.",
                           paths=[path]))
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
    as such (it is also not ready).

    And a pool whose listener is healthy and is offered nothing
    (`lane_pool_unserved`): shut by the capacity controller, or a job waits
    at GitHub that its listener never sees."""
    series = lab_series(lab, "lane_listener_remade_10m") or []
    unready = {str(s["labels"].get("pool") or ""): int(s["value"]) for s in lab_series(lab, "lane_listener_unready_minutes_10m") or []}
    unserved = pools_unserved(lab)
    lab_repo = github.get("lab_repo") or ""
    # A listener on a runner set that does not exist is named as such, and
    # its pool gets no second, generic finding (one finding per pool).
    out = listener_set_findings(lab, lab_repo)
    if not series and not unready and not unserved:
        return out
    looping = {finding.facts["pool"] for finding in out}
    for item in sorted(series, key=lambda s: str(s["labels"].get("pool"))):
        pool, remade = str(item["labels"].get("pool") or ""), int(item["value"])
        if not pool or pool in looping or remade < LISTENER_REMADE_LIMIT:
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
    down = {finding.facts["pool"] for finding in out}
    out += [_unserved_finding(pool, shut, queued, lab_repo) for pool, (shut, queued) in unserved.items() if pool not in down]
    return out


# What each DisruptionTarget reason means (kube-state-metrics'
# kube_pod_status_disruption_reason, the lab's BusinessLanePodStopped alarm).
STOP_REASONS = {
    "TerminationByKubelet": "evicted by the kubelet (its node ran short of memory)",
    "PreemptionByScheduler": "preempted by the scheduler for a pod of higher priority",
    "EvictionByEvictionAPI": "evicted through the API (a node drain)",
    "DeletionByTaintManager": "deleted when its node went NotReady",
}
STOPPED_PODS_SHOWN = 5
# Checks that read only the lab's numbers and the job records: a doctor that
# names only these in `checks` collects the job records and nothing else of
# GitHub (scripts/doctor.py `collect_jobs_only`), and needs no `lab_repo`.
JOBS_ONLY_CHECKS = ("stopped_pods",)


def _stopped_job_line(job: dict | None) -> str:
    """The GitHub job a stopped pod ran (its runner name is the pod's name)
    and the branch it was working on, or what is known when no job record
    names the pod."""
    if not job:
        return "no job record of the last 24 h names this runner (it may have run no job yet, or its run is older or beyond the records read)"
    repo = job.get("repo") or "?"
    what = f"[{job.get('workflow') or 'run'} / {job.get('name') or 'job'}]({job.get('url')})" if job.get("url") else f"`{job.get('workflow')} / {job.get('name')}`"
    run = markers.parse_run_name(str(job.get("title") or "")) or {}
    if run.get("kind") == "work":
        # A work run pushes one branch in its target repository (markers.branch_for).
        return f"{what} in `{repo}`, work on `{run['repo']}`#{run['issue']}: branch `{markers.branch_for(run['issue'])}` in `{run['repo']}`"
    if run.get("kind") == "review":
        return f"{what} in `{repo}`, reviewing `{run['repo']}`#{run['pr']} (it pushes no branch)"
    branch = job.get("head_branch")
    return f"{what} in `{repo}`" + (f", branch `{branch}`" if branch else "")


def check_stopped_pods(github: dict, lab: dict | None) -> list[Finding]:
    """The business's own lane, timer and shell pods stopped from outside
    while they ran in the last 24 h (`lane_pods_stopped_24h`, when the lab
    answers it): evicted for memory pressure, preempted, drained,
    or lost with their node. For each, the GitHub job it ran (the job whose
    `runner_name` is the pod's name, from the job records this run collected)
    and the branch that job was working on: a work run stopped mid-push can
    leave a half-finished branch, and nothing else tells the business. A
    notice in the business's own issue, never a ticket, and nothing is re-run:
    CI jobs stopped under a runner are `check_flakes`' (the preempted path),
    and a work run's retry belongs to its ticket. One finding per namespace;
    a new pod stopped is a change and is reported again."""
    series = lab_series(lab, "lane_pods_stopped_24h")
    if not series:
        return []
    jobs = {}
    for job in github.get("jobs") or []:
        if isinstance(job, dict) and job.get("runner_name"):
            jobs.setdefault(str(job["runner_name"]), job)
    for run in [r for r in github.get("failed_runs") or [] if isinstance(r, dict)]:
        for job in run.get("jobs") or []:
            if isinstance(job, dict) and job.get("runner_name") and str(job["runner_name"]) not in jobs:
                jobs[str(job["runner_name"])] = {"repo": run.get("repo"), "workflow": run.get("workflow"), "name": job.get("name"), "url": job.get("url"),
                                                 "head_branch": run.get("head_branch")}
    by_namespace: dict[str, dict] = {}
    for item in series:
        labels = item["labels"]
        namespace, pod, reason = str(labels.get("namespace") or ""), str(labels.get("pod") or ""), str(labels.get("reason") or "")
        if not namespace or not pod or float(item["value"]) <= 0:
            continue
        pool = str(labels.get("pool") or "") or (ARC_RUNNER_SHAPE.match(pod).group(1) if ARC_RUNNER_SHAPE.match(pod) else "")
        by_namespace.setdefault(namespace, {})[pod] = (pool, reason)
    out = []
    for namespace, pods in sorted(by_namespace.items()):
        lines, found = [], 0
        for pod, (pool, reason) in sorted(pods.items()):
            job = jobs.get(pod)
            found += bool(job)
            lines.append(f"`{pod}`" + (f" (pool `{pool}`)" if pool else "") + f", {STOP_REASONS.get(reason, reason or 'stopped')}: {_stopped_job_line(job)}")
        count = len(lines)
        shown = "; ".join(lines[:STOPPED_PODS_SHOWN]) + (f"; and {count - STOPPED_PODS_SHOWN} more" if count > STOPPED_PODS_SHOWN else "")
        evidence = [f"{count} pod(s) of `{namespace}` were stopped from outside while they ran in the last 24 h; {found} of them ran a job this run's "
                    "records name.", *lines,
                    "A work run stopped that way can leave a half-pushed branch: look at the branch named before its ticket is worked again. "
                    "Nothing is re-run here: a CI job stopped under its runner is re-run by the flakes check, a work run by its ticket."]
        out.append(Finding(f"stopped-pods:{namespace}", "stopped_pods", "slow", f"{count} lab pod(s) of `{namespace}` stopped while they ran (24 h)",
                           f"{count} stopped: {shown}", evidence, "none", github.get("lab_repo") or "",
                           {"namespace": namespace, "pods": sorted(f"{pod} {reason}" for pod, (_pool, reason) in pods.items())}))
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


def lab_stopped_pods(lab: dict | None) -> dict | None:
    """The lab's CI runner pods stopped from outside in 24 h, {pod: reason}
    (`ci_runner_pods_stopped_24h`), or None when the lab could not be asked."""
    series = lab_series(lab, "ci_runner_pods_stopped_24h")
    if series is None:
        return None
    return {str(s["labels"].get("pod")): str(s["labels"].get("reason") or "stopped") for s in series if s["labels"].get("pod") and s["value"] >= 1}


def runner_stopped(job: dict, lanes: list, run: dict | None = None, stops: dict | None = None) -> str:
    """The line that says a lab runner was stopped under the job, or '' (another
    runner, or the job failed on its own). In this order (ticket 1724, the rule
    of the lab repository's rerun_stopped.py since lab-infra#713):
      1. the runner's own error line in its log, else an annotation;
      2. the lab's record (`stops`, from `lab_stopped_pods`), which decides:
         the job's runner pod was stopped from outside re-runs it whatever
         its steps say ("Complete job" too: a runner told to stop cancels its
         job and writes it), and a pod the lab does not name is believed;
      3. only when the lab could not be asked (`stops` None): the job ended
         cancelled while it ran (the collector's `cut`: a step cancelled, or
         no "Complete job"), none of the run's cancelled jobs carries
         GitHub's word for a cancel by someone (the collector's
         `cancelled_by_someone` is False: not None, which is annotations it
         could not read) and no newer run of the workflow and branch exists.
    3 needs the collector's `cut` and `cancelled_by_someone`; an item from an
    older collector without them has only 1 and 2."""
    if not lab_runner(job.get("runner_name") or "", lanes):
        return ""
    words = stopped_words(job)
    if words:
        return words
    if stops is not None:
        reason = stops.get(job.get("runner_name") or "")
        return f"the lab stopped its runner pod ({reason}) while it ran the job" if reason else ""
    run = run or {}
    if (job.get("conclusion") != "cancelled" or job.get("cut") is not True or run.get("cancelled_by_someone") is not False
            or run.get("superseded")):
        return ""
    return RUNNER_VANISHED


def check_flakes(github: dict, lab: dict | None = None) -> list[Finding]:
    """Failed runs whose every failed job ended on a known infrastructure
    flake (rerun once), and jobs whose lab runner was stopped under them
    (`runner_stopped`: re-run exactly those jobs, once, with a note on the
    pull request; never a job that failed for any other reason)."""
    out = []
    reruns = 0
    lanes = github.get("lanes") or []
    stops = lab_stopped_pods(lab)
    unpublished = {(item.get("repo"), item.get("run_id")) for item in github.get("unpublished") or [] if isinstance(item, dict)}
    red = {(item.get("repo"), item.get("run_id")) for of in ("red_default", "red_at_github") for item in github.get(of) or [] if isinstance(item, dict)}
    on_forge: dict = {}         # repository -> what flaked there, where no run can be started again
    for run in github.get("failed_runs") or []:
        jobs = run.get("jobs") or []
        if not jobs:
            continue
        stopped = [(job, runner_stopped(job, lanes, run, stops)) for job in jobs]
        stopped = [(job, line) for job, line in stopped if line and run.get("place") != "forge"]      # (none can be run again there)
        # a cancelled job whose runner was not stopped failed nothing: neither a flake nor a failure
        jobs = [job for job in jobs if all(job is not other for other, _ in stopped) and job.get("conclusion") != "cancelled"]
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
        if run.get("place") == "forge" and (repo, run_id) in unpublished:
            evidence.append("Not run again: the lab forge can't. The ticket for what it didn't publish covers it.")
            out.append(Finding(key, "flakes", "info", f"{repo}: {run.get('workflow')} hit a known flake", evidence[0], evidence, "none", repo, facts))
            continue
        if run.get("place") == "forge" and run.get("same_repo") and not run.get("superseded"):
            on_forge.setdefault(repo, []).append((facts["signatures"], evidence))
            continue
        if attempt >= 2 and (repo, run_id) in red:
            evidence.append("It failed on a rerun too. Its ticket is `red_default`'s: one red workflow, one ticket.")
            out.append(Finding(key, "flakes", "info", f"{repo}: {run.get('workflow')} fails on a known flake even after a rerun", evidence[0], evidence, "none", repo, facts))
            continue
        if attempt >= 2 and run.get("place") != "forge":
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
    out += [_flakes_there(repo, runs) for repo, runs in sorted(on_forge.items())]
    out += _preempted_summary(github, lab, out)
    return out


def _flakes_there(repo: str, runs: list) -> Finding:
    """Known flakes in a repository on the lab forge, which has no way to run a
    job again: one ticket a repository, the same one while its kinds of flake
    are the same."""
    signatures = sorted({name for names, _evidence in runs for name in names})
    evidence = [line for _names, lines in runs for line in lines][:20] + ["Not run again: the lab forge can't run a failed job again, by its API or for the doctor."]
    title = f"{repo}: {len(runs)} run(s) failed on a known flake, and the lab forge can't run them again"
    body = ("Every failed job of these runs ended on a known infrastructure flake. On GitHub the doctor would have run them again once. The lab forge has no way to "
            "do that (Forgejo 15), so each stays failed until its branch is pushed to or its workflow is started anew.\n\n## Evidence\n\n"
            + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\n1. Start the checks of each branch above anew: push to it, or start its workflow by hand where it can be.\n"
              "2. Find the cause of the flake (a cache, a mirror, a memory limit, a version) and make the job robust against it. Do not turn the job or the check off.\n\n"
              "## Done when\n\nEach branch above has a green run or is gone, and the flake has a fix.")
    return Finding(f"flakes:{repo}:forge", "flakes", "block", title, evidence[0], evidence, "ticket", repo, {"repo": repo, "forge": signatures}, body)


# ticket 1115: an open pull request with no check at all this long after its
# last push: GitHub missed the push (brodec#548, control#761 and #782 sat for
# hours during the Actions outage of 2026-12-02).
NO_CHECKS_MINUTES = 10
NO_CHECKS_MAX_HOURS = 48
MAX_RETRIGGERS = 3


# A commit on a default branch that nothing proved (2026-12-16 and 17: the lab
# merge queue's lane landed control#3608, then #3687, #3688 and #3689 together,
# with every check still queued; nobody was told).
UNPROVEN_MINUTES = 30
UNPROVEN_HOURS = 24


def check_unproven_main(github: dict, lab: dict | None = None) -> list[Finding]:
    """Commits on a repository's default branch with no green required checks
    UNPROVEN_MINUTES after they landed, one urgent finding a repository (the
    collector's `unproven_main`: what proves a commit is said there). It goes
    by itself once the commit's own checks end green."""
    out, by = [], {}
    for entry in github.get("unproven_main") or []:
        sha, repo, age = str(entry.get("sha") or ""), entry.get("repo"), entry.get("minutes")
        if repo and re.fullmatch(r"[0-9a-f]{40}", sha) and isinstance(age, (int, float)) and UNPROVEN_MINUTES <= age <= UNPROVEN_HOURS * 60:
            by.setdefault(repo, []).append(entry)
    org = github.get("org") or ""
    for repo, entries in sorted(by.items()):
        evidence = [f"[`{e['sha'][:12]}`](https://github.com/{org}/{repo}/commit/{e['sha']}) ({str(e.get('title') or '')[:90]}), on `{e.get('branch') or 'the default branch'}` "
                    f"for {int(e['minutes'])} min: {e.get('why') or 'no green required check'}" for e in entries[:20]]
        title = f"{len(entries)} commit(s) on {repo}'s default branch have no green required checks"
        body = ("## What this is\n\nThese commits are on the default branch, and nothing shows that their required checks passed: not on the commit, "
                "and not on the merge queue's own test of the same content.\n\n" + "\n".join(f"- {line}" for line in evidence) + "\n\n"
                "## Why it is urgent\n\nWhat is on the default branch is built, pinned and run. An untested commit there means a way to land without "
                "checks is open, and the next one may be worse.\n\n"
                "## What to do\n\n1. Find what landed it (the pull request's merger, or who pushed) and stop that way in.\n"
                "2. Follow each commit's checks to their end; fix or revert what fails.\n3. Keep an image built from it out of the pins until then.\n\n"
                "## Done when\n\nEvery commit above has its required checks green (this finding then goes by itself), and what let them in is closed.")
        out.append(Finding(f"unproven_main:{repo}", "unproven_main", "block", title, evidence[0], evidence, "ticket", github.get("control_repo") or "",
                           {"repo": repo, "commits": sorted(e["sha"] for e in entries)}, body, ticket_title=f"Urgent: {title}", lane="coordinator", kind="ops"))
    return out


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


# ticket 1821: a run that waits this long with a job queued and no runner is
# stranded. brodec's CI puts every push to main in one concurrency group that
# never cancels, so one lost job holds every later main run: on 2026-12-08 run
# 47979470964 (main f20c305f) had a job queued 11 h with no runner, and main's
# next CI waited behind it 1 h 40 m until a person cancelled it.
STRANDED_HOURS = 2
MAX_CANCELS = 5
# A run that has started nothing this long while a later run of its workflow on
# its branch waits for its place (a concurrency group runs one at a time). On
# 2026-12-17 the lab's pin bot moved to runners of its own; the run before that
# still asked for the old, crowded set and held the place for half an hour,
# with the next pins waiting behind it until a person cancelled it.
HELD_PLACE_MINUTES = 15


def _lane_moved_on(job: dict, others: list) -> int:
    """How many jobs asking for the stranded job's labels, queued at or after
    it, have started: a lane that moves on past a job has lost that job (a
    busy or drained lane starts nothing, and the `stuck` check reports it)."""
    labels, made = sorted(job.get("labels") or []), str(job.get("created_at") or "")
    return sum(1 for other in others if isinstance(other, dict) and other.get("job_id", other.get("id")) != job.get("job_id")
               and sorted(other.get("labels") or []) == labels and str(other.get("created_at") or "") >= made and other.get("started_at")
               and other.get("runner_name"))


def asks_for(text: str) -> dict:
    """What a workflow file says now that a run held in its place may not: the
    text its jobs ask for runners with, and whether a start of it takes
    inputs (any `inputs:` above its jobs)."""
    above = re.split(r"^jobs:", text, maxsplit=1, flags=re.M)[0]
    return {"runs_on": " ".join(re.findall(r"^\s+runs-on:\s*(.+)$", text, re.M)),
            "inputs": bool(re.search(r"^[^#\n]*\binputs\s*:", above, re.M))}


def _held_place(run: dict, others: list, now: datetime) -> tuple[str, str] | None:
    """("cancel" or "none", why) for a run that holds its workflow's one place
    without having started, else None: no job of it has had a runner, one has
    waited HELD_PLACE_MINUTES, and a later run on its branch is pending
    behind it. GitHub itself drops a waiting run for a later one, so a run
    that never started is no loss. Cancelled only when that helps: the
    workflow no longer names the runner set its job waits for, so the later
    run asks for another. Where it still does, the later run would enter the
    same queue. A dispatch that takes inputs is a deliberate one-off."""
    if any(job.get("runner_name") for job in run.get("jobs") or []):
        return None
    made = str(run.get("created_at") or "")
    if not any(isinstance(p, dict) and p.get("head_branch") == run.get("head_branch") and str(p.get("created_at") or "") > made for p in run.get("pending") or []):
        return None
    stuck = [j for j in run.get("stuck") or [] if isinstance(j, dict) and parse_time(j.get("created_at")) and j.get("labels")
             and minutes(parse_time(j["created_at"]), now) >= HELD_PLACE_MINUTES]
    if not stuck:
        return None
    file = run.get("file") or {}
    labels = sorted({str(label) for job in stuck for label in job["labels"]})
    if not file.get("runs_on"):
        return "none", "its workflow file could not be read, so whether it still asks for these runners is not known"
    if any(re.search(rf"(?<![\w-]){re.escape(label)}(?![\w-])", file["runs_on"]) for label in labels):
        if not max(_lane_moved_on(job, others) for job in stuck):
            return None         # a busy or stopped lane, with nothing passed over: `stuck` reports it
        return "none", f"the workflow still asks for `{', '.join(labels)}`, so the run behind it would wait in the same queue; give this workflow runners of its own"
    if run.get("event") == "workflow_dispatch" and file.get("inputs") is not False:
        return "none", "it was dispatched by hand with inputs of its own, which the run behind it does not repeat"
    return "cancel", f"the workflow no longer asks for `{', '.join(labels)}`, and nothing of this run has started"


def check_stranded_runs(github: dict, lab: dict | None = None) -> list[Finding]:
    """Runs with a job queued and no runner for STRANDED_HOURS or more
   . Its commit superseded on its branch (the branch's head is
    another commit now): the run is cancelled, so the runs behind it in its
    concurrency group can start. At its branch's head: cancelled and its
    cancelled jobs re-run, once (its first attempt, from the repository
    itself), and only when the lane has started later jobs with the same
    labels, so the job was lost rather than waiting its turn. A second
    attempt stranded again is a ticket for a person. A `workflow_dispatch`
    run is never superseded (a newer commit does not replace a deliberate
    one-off): off its branch's head it is reported, not cancelled. Only in
    the business's own repositories (the file job's rerun token reaches no
    other), at most MAX_CANCELS a run of the doctor. Sooner, after
    HELD_PLACE_MINUTES, for a run that holds its workflow's one place without
    having started (`_held_place`)."""
    now = parse_time(github.get("taken_at"))
    if not now:
        return []
    out, used = [], 0
    lab_jobs = github.get("jobs") or []
    for run in github.get("stranded_runs") or []:
        repo, run_id, sha = run.get("repo"), run.get("run_id"), str(run.get("head_sha") or "")
        if not isinstance(repo, str) or not isinstance(run_id, int) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            continue
        held = _held_place(run, list(run.get("jobs") or []) + lab_jobs, now)
        oldest = min((parse_time(j.get("created_at")) or now for j in run.get("stuck") or [] if isinstance(j, dict)), default=now)
        # Past STRANDED_HOURS the rules below decide, unless this one cancels.
        if held and (held[0] == "cancel" or minutes(oldest, now) < STRANDED_HOURS * 60):
            workflow, branch, job = str(run.get("workflow") or "a workflow"), str(run.get("head_branch") or ""), run["stuck"][0]
            behind = [p for p in run["pending"] if isinstance(p, dict)]
            cancels, why = held[0] == "cancel", held[1]
            if cancels and used >= MAX_CANCELS:
                cancels, why = False, f"this run of the doctor already cancels {MAX_CANCELS}"
            used += cancels
            evidence = [f"[{repo}: {workflow} on `{branch}`]({run.get('url')}) has held its workflow's one place for "
                        f"{int(minutes(parse_time(job['created_at']), now))} minutes without starting: [{job.get('name')}]({job.get('url')}) waits for "
                        f"`{', '.join(job.get('labels') or [])}`.",
                        f"{len(behind)} later run(s) wait behind it: " + ", ".join(f"[{p.get('created_at')}]({p.get('url')})" for p in behind[:4]) + ".",
                        (f"Cancelled, so the next one can start: {why}." if cancels else f"Not cancelled: {why}.")]
            out.append(Finding(f"stranded_runs:{repo}:{run_id}", "stranded_runs", "block" if cancels else "slow",
                               f"{repo}: a {workflow} run that never started holds up the ones behind it" + ("; cancelled" if cancels else ""),
                               evidence[0], evidence, "cancel" if cancels else "none", repo, {"repo": repo, "run_id": run_id, "held": True},
                               rerun={"repo": repo, "run_id": run_id, "cancel": True} if cancels else {}))
            continue
        stuck = [j for j in run.get("stuck") or [] if isinstance(j, dict) and parse_time(j.get("created_at"))
                 and minutes(parse_time(j["created_at"]), now) >= STRANDED_HOURS * 60]
        if not stuck:
            continue
        stuck.sort(key=lambda j: str(j.get("created_at")))
        hours = minutes(parse_time(stuck[0]["created_at"]), now) / 60
        branch, workflow, attempt = str(run.get("head_branch") or ""), str(run.get("workflow") or "a workflow"), int(run.get("attempt") or 1)
        tip = str(run.get("branch_sha") or "")
        where = f"[{repo}: {workflow} on `{branch}`]({run.get('url')})"
        evidence = [f"{where}, attempt {attempt}, commit `{sha[:12]}`: {len(stuck)} job(s) queued with no runner, the oldest for {hours:.1f} h."]
        evidence += [f"[{j.get('name')}]({j.get('url')}) on `{', '.join(j.get('labels') or []) or '?'}`, queued since {j.get('created_at')}" for j in stuck[:4]]
        pending = [p for p in run.get("pending") or [] if isinstance(p, dict)]
        if pending:
            evidence.append(f"{len(pending)} later run(s) of {workflow} wait behind it (pending): "
                            + ", ".join(f"[`{str(p.get('head_sha') or '')[:12]}` on `{p.get('head_branch')}`]({p.get('url')})" for p in pending[:4]) + ".")
        # A dispatched run is a deliberate one-off (a bench case, a release):
        # a newer commit on its branch does not replace it, so it is never
        # superseded (2026-12-11: six bench dispatches waiting over 2 h in the
        # busy shell lane were cancelled because main had moved).
        dispatched = run.get("event") == "workflow_dispatch"
        branch_moved = bool(re.fullmatch(r"[0-9a-f]{40}", tip)) and tip != sha
        superseded = branch_moved and not dispatched
        facts = {"repo": repo, "run_id": run_id, "attempt": attempt, "superseded": superseded}
        key = f"stranded_runs:{repo}:{run_id}"
        title = f"{repo}: a {workflow} run is stranded in the queue"

        def report(why: str, severity: str = "info") -> Finding:
            return Finding(key, "stranded_runs", severity, title, evidence[0], evidence + [f"Not cancelled: {why}."], "none", repo, facts)
        if not re.fullmatch(r"[0-9a-f]{40}", tip):
            out.append(report(f"the head of `{branch}` could not be read, so whether the commit is superseded is not known"))
            continue
        if superseded:
            if used >= MAX_CANCELS:
                out.append(report(f"this run of the doctor already cancels {MAX_CANCELS}", "slow"))
                continue
            used += 1
            evidence.append(f"Its commit is superseded: `{branch}` is at `{tip[:12]}` now. Cancelled, so the runs behind it in its concurrency group can start.")
            out.append(Finding(key, "stranded_runs", "block", title + "; its commit is superseded, so it is cancelled", evidence[0], evidence, "cancel", repo, facts,
                               rerun={"repo": repo, "run_id": run_id, "cancel": True}))
            continue
        if branch_moved:
            out.append(report(f"it was dispatched by hand, and a newer commit on `{branch}` does not replace a dispatched run, so it is not superseded"))
            continue
        moved = max(_lane_moved_on(job, list(run.get("jobs") or []) + lab_jobs) for job in stuck)
        if not moved:
            out.append(report("it is the head of its branch and its lane has started no later job with the same labels: the lane is busy or down "
                              "rather than this job lost (the `stuck` check reports a lab lane)"))
            continue
        evidence.append(f"It is the head of `{branch}`, and its lane has started {moved} later job(s) with the same labels since: the job was lost.")
        if attempt >= 2:
            body = ("A run at its branch's head was stranded in the queue again after it was re-run: a job queued with no runner while its lane "
                    "ran later jobs.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFind why the lane loses this job (the runner set's listener in `arc-systems`, the job's labels against the "
                      "pools' labels). Don't try to cancel the run: a work run can't, and the doctor does it once the branch has a newer commit.\n\n## Done when\n\nThe branch's head has a finished run.")
            out.append(Finding(key, "stranded_runs", "block", title + " again after a re-run", evidence[0], evidence, "ticket", repo, facts, body))
            continue
        if not run.get("same_repo", False):
            out.append(report("it did not come from the repository itself, so the doctor does not re-run it"))
            continue
        if used >= MAX_CANCELS:
            out.append(report(f"this run of the doctor already cancels {MAX_CANCELS}", "slow"))
            continue
        used += 1
        evidence.append("Cancelled and its cancelled jobs re-run, once, so the head of the branch is tested and the runs behind it can start.")
        out.append(Finding(key, "stranded_runs", "block", title + "; cancelled and re-run once", evidence[0], evidence, "cancel", repo, facts,
                           rerun={"repo": repo, "run_id": run_id, "cancel": True, "rerun_after": True}))
    return out


# What the lab's `free` and `needs` rows are called to a person, and how a number of it reads.
_BOOKED = {"cpu": ("CPU requests", lambda v: f"{v:.2f} cores"), "memory": ("memory requests", gib),
           "spark_memory": ("the node's spark-memory budget", lambda v: f"{int(v):,} MiB")}


def _booked_kind(resource) -> str:
    """A resource of those rows, by its own name; a lab's spark-memory is an
    extended resource under the lab's domain (`<domain>_spark_memory`)."""
    return "spark_memory" if str(resource or "").endswith("_spark_memory") else str(resource or "")


def check_unplaced_runners(github: dict, lab: dict | None) -> list[Finding]:
    """CI runner pods that no node has had room for at every minute of the last
    ten (the lab's `ci_runner_pods_unplaced`): one finding a runner set, naming
    what the pod is short of on the set's node. ARC makes a runner only for a
    job it has taken, so each is a job waiting. A busy set is `lanes`; here the
    set has the slot and the machine has no room left to *book*, which its real
    use does not show (2026-12-17: a gate runner waited for CPU requests while
    a third of the node was idle, and two arm64 ones for spark-memory while
    half of that node's memory was free)."""
    rows = lab_series(lab, "ci_runner_pods_unplaced")
    if not rows:
        return []
    ignored = _lab_ignored(github)
    unplaced, needs, free = {}, {}, {}
    for row in rows:
        labels, what = row["labels"], row["labels"].get("what")
        pool = (str(labels.get("namespace") or ""), str(labels.get("pool") or ""))
        if what == "pods_10m" and all(pool) and row["value"] >= 1:
            unplaced[pool] = int(row["value"])
        elif what == "needs":
            needs.setdefault(pool, {})[_booked_kind(labels.get("resource"))] = row["value"]
        elif what == "free":
            free.setdefault(str(labels.get("node") or ""), {})[_booked_kind(labels.get("resource"))] = row["value"]
    waiting = pool_map(lab, "ci_jobs_waiting_now") or {}
    out = []
    for (namespace, pool), count in sorted(unplaced.items()):
        if _skipped_app(namespace, ignored) or _skipped_app(pool, ignored):
            continue
        node, need = _lane_node(lab, namespace), needs.get((namespace, pool), {})
        left = free.get(node or "", {})
        short = [r for r in _BOOKED if r in need and r in left and need[r] > left[r]]
        names = " and ".join(_BOOKED[r][0] for r in short)
        jobs = int(waiting.get((namespace, pool), count))
        evidence = [f"`{pool}`: {count} runner pod(s) had no node at every minute of the last ten, with {jobs} job(s) waiting"
                    + (f"; short of {names} on `{node}`." if short else ".")]
        for resource in short:
            name, text = _BOOKED[resource]
            evidence.append(f"{name[0].upper()}{name[1:]}: a pod asks for {text(need[resource])} and `{node}` has {text(max(0.0, left[resource]))} left to book.")
        if node is None:
            evidence.append("The set's node could not be read (`runner_nodes_24h` names none, or more than one), so what it is short of is not known here.")
        elif not short:
            evidence.append(f"`{node}` has room for one by CPU, memory and spark-memory requests, so something else keeps it out: a taint, a selector, a "
                            "spread or another pod's hold. The pod's events say which.")
        body = ("Runner pods of a CI set cannot be placed: the set has taken the jobs, and no node has room to book for the pods.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence)
                + "\n\n## What to do\n\nA pod waits for what others have booked, not for what they use. List what each pod on the node books against its own use "
                  "(`docs/ci-runners.md`, \"December 17: who holds what, and what it uses\"), then, in this order:\n\n"
                  "1. A pod that books far over its measured peak: lower its request to that peak.\n"
                  "2. The set's own pod, if it books over its peak.\n"
                  "3. Neither: the machine is full. Lower the set's `maxRunners` to what fits, so GitHub gives the jobs to a set that can start them, "
                  "and say what hardware would add room.\n\nNever lower a booking under what its pods use: that margin is what keeps a node "
                  "reachable.\n\n"
                  f"## Done when\n\nNo pod of `{pool}` waits ten minutes for a node, and the doctor stops reporting it.")
        out.append(Finding(f"unplaced_runners:{pool}", "unplaced_runners", "block", f"`{pool}`: runner pods have no node" + (f", short of {names}" if short else ""),
                           evidence[0], evidence, "ticket", github.get("lab_repo") or "", {"pool": pool, "short": short}, body))
    return out


# A required check that waits this long for a runner while its runner set starts
# newer jobs has been passed over. On 2026-12-17 agents' two gate jobs, 7 and 62
# seconds long, waited up to 54 minutes on the lab's light pool while newer
# ten-minute checks of another repository got its slots, and nothing in agents
# could merge. No alarm of a busy pool says so: the pool was working all along.
PASSED_OVER_MINUTES = 15
# One that has started since still counts this long after its start: the doctor
# looks once an hour, and such a wait is often over by then.
PASSED_OVER_LOOK_MINUTES = 75
REQUIRED_CHECKS_FILE = "helm/merge-queue/values.yaml"


def parse_required_checks(text: str) -> list[dict]:
    """The merge queue's `required` map (the lab's REQUIRED_CHECKS_FILE): the
    checks a commit must have passed to land, [{"repo", "names"}]. Its one
    written form, `  repo: [a check, another]`."""
    out, inside = [], False
    for line in text.splitlines():
        if re.match(r"\S", line):
            inside = re.match(r"required:\s*(?:#.*)?$", line) is not None
            continue
        match = re.match(r"\s+([A-Za-z0-9._-]+):\s*\[([^\]]*)\]", line) if inside else None
        if match:
            names = [name.strip().strip("\"'") for name in match.group(2).split(",")]
            out.append({"repo": match.group(1), "names": [name for name in names if name]})
    return out


def check_passed_over(github: dict, lab: dict | None = None) -> list[Finding]:
    """Runner sets on which a required check waited PASSED_OVER_MINUTES or more
    while the set started jobs queued after it: one finding a set. GitHub hands
    a full set its queued jobs in no order of age, so the check is not lost
    (`stranded_runs`) and the set is not stopped (`stuck`): it keeps losing a
    draw. Re-running it enters the same draw, so the doctor never does; what
    helps is a lane of its own, or fewer or shorter jobs on that one. `block`
    while one still waits, `slow` once all of them have started."""
    now = parse_time(github.get("taken_at"))
    required = {str(r.get("repo")).lower(): set(r.get("names") or []) for r in github.get("required_checks") or [] if isinstance(r, dict)}
    if not now or not required:
        return []
    jobs = [job for job in github.get("jobs") or [] if isinstance(job, dict) and parse_time(job.get("created_at")) and job.get("labels")]
    started = {}        # labels -> [(made, started, job)] of the jobs a runner took
    for job in jobs:
        made, start = parse_time(job["created_at"]), parse_time(job.get("started_at"))
        # A re-run that kept an earlier attempt's result says it started before it was made.
        if job.get("runner_name") and start and start >= made:
            started.setdefault(tuple(sorted(job["labels"])), []).append((made, start, job))
    sets = {}
    for job in jobs:
        labels = tuple(sorted(job["labels"]))
        if job.get("name") not in required.get(str(job.get("repo")).lower(), ()) or any(re.match(r"(?:ubuntu|windows|macos)-", str(label)) for label in labels):
            continue
        made, start = parse_time(job["created_at"]), parse_time(job.get("started_at"))
        waiting = job.get("status") == "queued" and not job.get("runner_name")
        if not waiting and not (job.get("runner_name") and start and start >= made and minutes(start, now) <= PASSED_OVER_LOOK_MINUTES):
            continue
        end = now if waiting else start
        waited = minutes(made, end)
        newer = [other for at, began, other in started.get(labels, []) if at > made and began < end]
        if waited >= PASSED_OVER_MINUTES and newer:
            sets.setdefault(labels, []).append({"job": job, "waited": waited, "waiting": waiting, "newer": newer})
    out = []
    for labels, passed in sorted(sets.items()):
        pool = ", ".join(labels)
        passed.sort(key=lambda p: (not p["waiting"], -p["waited"]))
        still, longest = sum(p["waiting"] for p in passed), max(p["waited"] for p in passed)
        taken = Counter(f"{other.get('repo')}: {other.get('name')}" for other in {id(o): o for p in passed for o in p["newer"]}.values())
        evidence = [f"`{pool}`: {len(passed)} required check(s) waited {PASSED_OVER_MINUTES} minutes or more for a runner while the set started jobs queued after "
                    f"them; the longest {int(longest)} minutes, {still} waiting now."]
        evidence += [f"[{p['job'].get('repo')}: {p['job'].get('name')}]({p['job'].get('url')}) on `{p['job'].get('head_branch')}`, queued {p['job']['created_at']}, "
                     + (f"still waiting after {int(p['waited'])} minutes" if p["waiting"] else f"started after {int(p['waited'])} minutes")
                     + f"; {len(p['newer'])} newer job(s) started first." for p in passed[:5]]
        evidence.append("The newer jobs that got its runners: " + ", ".join(f"{name} ({count})" for name, count in taken.most_common(5)) + ".")
        body = ("A check that merges wait for stood in a runner set's queue while the set started newer jobs.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence)
                + "\n\n## What to do\n\nGitHub hands a full set its queued jobs in no order of age (`docs/ci-runners.md`, \"GitHub's queue has no order\"), so "
                  "cancelling and re-running the check does not move it up. Take it out of the crowd:\n\n"
                  "1. A check of seconds: give it the gate jobs' own lane (`lab-infra-amd64-gates`), in its own repository's workflow.\n"
                  "2. A longer one: find what fills the set (the jobs named above), let a newer push end the superseded ones (a concurrency group with `cancel-in-progress`), and move the long jobs that nothing waits "
                  "for to another set.\n3. Only then more slots, by the growing rules.\n\n"
                  f"## Done when\n\nNo required check on `{pool}` waits {PASSED_OVER_MINUTES} minutes while newer jobs start, and the doctor stops reporting it.")
        # Its fix is in the waiting checks' own repository's workflow ("What to do" above): filed there when all of them are
        # of one repository. Three of the 16 tickets handed over to another repository on 2026-12-25 were this finding,
        # filed in the lab's repository for checks of agents (lab-infra#2371, #2376, #2378).
        owners = {str(p["job"].get("repo") or "") for p in passed}
        owner = next(iter(owners)) if len(owners) == 1 else ""
        out.append(Finding(f"passed_over:{'+'.join(labels)}", "passed_over", "block" if still else "slow",
                           f"`{pool}`: a required check waits while newer jobs start", evidence[0], evidence, "ticket", github.get("lab_repo") or "",
                           {"labels": list(labels)}, body,
                           file_in=owner if owner and owner != (github.get("lab_repo") or "") and _REPO_NAME.fullmatch(owner) else ""))
    return out


# A pull request with no check run, status or workflow run for its head this
# long after the push is stalled (the no-checks restart above comes first).
STALL_NO_CHECKS_MINUTES = 30
# An open pull request with no update for this many days is idle
# (`check_stalled_pulls`): on 2026-11-30 a dozen pull requests
# across six repositories had sat for days with nobody deciding them.
IDLE_PULL_DAYS = 5


def _behind(pull: dict) -> str:
    behind = pull.get("behind_by")
    return f"behind `{pull.get('base') or 'its base'}` by {behind} commit(s)" if isinstance(behind, int) else "how far behind could not be read"


def check_stalled_pulls(github: dict, lab: dict | None = None) -> list[Finding]:
    """Open pull requests that stopped moving (2026-12-03: by-hand rebases of
    pull requests nobody noticed): one that conflicts with its base, or has had
    no check run, status or workflow run for its head for over
    STALL_NO_CHECKS_MINUTES, or has had no update at all for IDLE_PULL_DAYS
    (ticket 153: idle pull requests nobody decided). One finding each, naming
    it and why (behind by N, conflicting, no checks for M minutes, no update
    for D days).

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
    taken = parse_time(github.get("taken_at"))
    for pull in github.get("idle_pulls") or []:
        repo, number = pull.get("repo"), pull.get("number")
        since = parse_time(pull.get("updated_at"))
        if not repo or not isinstance(number, int) or (repo, number) in seen or taken is None or since is None:
            continue
        days = (taken - since).total_seconds() / 86400
        if days < IDLE_PULL_DAYS:
            continue
        seen.add((repo, number))
        ghost = bool(pull.get("same_repo") and re.fullmatch(r"agent/issue-[1-9][0-9]{0,8}", str(pull.get("head_ref") or "")))
        out.append(_stalled_finding({**pull, "ghost": ghost}, f"no update for {int(days)} days{' (a draft)' if pull.get('draft') else ''}", "idle"))
    return out


# One head is queued at most twice (agentlib/mergequeue.py `taken_out`): once, and once more when main failed the same tests or a check never ran.
QUEUED_MOST = 2


def check_queued_again(github: dict, lab: dict | None = None) -> list[Finding]:
    """The same commit put in the merge queue more than twice. On 2026-12-17
    one head was red eight times and queued again each time, and what was
    behind it was red with it for hours. The engine doesn't do that any more, so this names
    whatever still does."""
    again = sorted((p for p in github.get("queued_again") or [] if isinstance(p.get("times"), int) and p["times"] > QUEUED_MOST),
                   key=lambda p: (-p["times"], p["repo"], p["number"]))
    if not again:
        return []
    evidence = [f"[{p['repo']}#{p['number']}]({p.get('url')}) \"{p['title'][:120]}\": queued {p['times']} times at `{p['head_sha'][:12]}`"
                + (f"; last taken out because {' '.join(p['reason'].split())[:300]}" if p.get("reason") else "") + "." for p in again[:20]]
    evidence.append("Take it out of the queue with a comment that says why (that holds it), and look at who queues it: each time it is first in line and red, "
                    "everything behind it is tested again.")
    first = again[0]
    title = (f"{first['repo']}#{first['number']} was put in the merge queue {first['times']} times at the same commit" if len(again) == 1
             else f"{len(again)} pull requests were put in the merge queue more than twice at the same commit")
    return [Finding("queued_again", "queued_again", "slow", title, evidence[0], evidence, "none", "",
                    {"pulls": sorted(f"{p['repo']}#{p['number']}@{p['head_sha'][:12]}" for p in again)})]


def check_forge_unknown(github: dict, lab: dict | None = None) -> list[Finding]:
    """What the shift doctor could not read this run of a repository that
    moved to the lab forge (scripts/doctor.py `Collector.not_known`: a log
    that could not be read whole, what the forge doesn't say, and what the
    doctor has no reader for there yet): each is said as not known on the
    forge, never as fine."""
    unknown = github.get("forge_unknown")
    if not isinstance(unknown, dict) or not unknown:
        return []
    evidence = [f"Not known yet on the forge: {what}, for {', '.join(sorted(map(str, repos))[:10])}." for what, repos in sorted(unknown.items())
                if isinstance(repos, list) and repos]
    if not evidence:
        return []
    evidence.append("The checks that need these say nothing about those repositories, which is not the same as nothing wrong.")
    repos = sorted({str(r) for v in unknown.values() if isinstance(v, list) for r in v})
    return [Finding("forge_unknown", "forge_unknown", "info", f"Not known yet on the forge for {', '.join(repos[:3])}{' and more' if len(repos) > 3 else ''}: "
                    + ", ".join(sorted(map(str, unknown))[:3]) + (f" and {len(unknown) - 3} more" if len(unknown) > 3 else ""), evidence[0], evidence, "none", "", {"repos": repos})]


def check_forge_refused(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lab forge's routes refused a write or a log read outside a run's pass's scope since the
    broker started (its /healthz `forge_refused`, by why: `out_of_scope`, `not_engines` (a schedule
    on a ticket our store's record doesn't show the engine wrote), `log_out_of_scope`). A job of
    ours asked for something its pass doesn't reach: a narrowing refusing a path in use, said the
    first day. A `slow` ticket for the lead, one a day."""
    refused = {k: v for k, v in (github.get("forge_refused") or {}).items() if isinstance(v, int) and v > 0}
    if not refused:
        return []
    line = ", ".join(f"{k} {v}" for k, v in sorted(refused.items()))
    evidence = [f"The account broker refused, since its start: {line}.",
                "Each is a line `forge_issue` or `forge_log` with that reason in the broker's log, and a warning in the asking run's log. "
                "Find the job, then either it asked for something it should not, or its pass's scope is too narrow for a real path."]
    return [Finding("forge_refused", "forge_refused", "slow", f"The lab forge refused {sum(refused.values())} writes or reads outside a run's pass",
                    evidence[0], evidence, "none", "", {"reasons": sorted(refused)})]


def check_forge_writes(github: dict, lab: dict | None = None) -> list[Finding]:
    """A moved repository's ticket writes are off: the account broker could not
    read its state file back at its start (broker/forgewrites.py `DoneKeys`),
    so it writes nothing to the forge's tickets until every write it could
    have held has expired, or a restart reads a readable file (its /healthz
    `forge_writes`). A block: no moved repository's ticket can be labelled,
    closed or commented on meanwhile."""
    off = github.get("forge_writes")
    if not isinstance(off, dict) or off.get("off") is not True:
        return []
    until = str(off.get("until") or "")[:25]
    evidence = [f"The account broker writes nothing to a moved repository's tickets until {until or 'a day from its start'}: {str(off.get('why') or '')[:200]}.",
                "Read the state file it set aside (`state.json.unreadable-<time>` beside its state file), then restart the broker: a restart that "
                "reads a readable file ends it. Until then every ticket write answers `no_state`."]
    return [Finding("forge_writes", "forge_writes", "block", "A moved repository's ticket writes are off: the broker's state file could not be read",
                    evidence[0], evidence, "none", "", {"until": until[:10]})]


# An approved, green change only a person may merge waits this long at most before the doctor names it (`gated_waiting`).
GATED_WAIT_MINUTES = 60


def check_gated_waiting(github: dict, lab: dict | None = None) -> list[Finding]:
    """Changes that are green and approved and have waited over an hour for a
    person's merge (a guarded path): each is on the coordinator's lane as
    "Merge it: ..." since the tick it was ready (agentlib/stall.py), and
    merging is the one thing left. Five such changes sat unseen on
    2026-12-16. One in the merge queue is moving and is not named."""
    now, waiting = parse_time(github.get("taken_at")), []
    for pull in github.get("gated_waiting") or []:
        since = parse_time(pull.get("since"))
        if now and since and not pull.get("queued") and minutes(since, now) > GATED_WAIT_MINUTES:
            waiting.append((minutes(since, now) / 60, pull))
    if not waiting:
        return []
    waiting.sort(key=lambda w: (-w[0], w[1]["repo"], w[1]["number"]))
    evidence = [f"[{p['repo']}#{p['number']}]({p.get('url')}) \"{p['title'][:120]}\": ready for {hours:.1f} h at `{p['head_sha'][:12]}`." for hours, p in waiting[:20]]
    evidence.append("Each is green and approved, and touches a path only a person may merge: merge it through the merge queue, or close it with the reason.")
    hours, first = waiting[0]
    title = (f"{first['repo']}#{first['number']} has waited {hours:.1f} h for a person to merge it" if len(waiting) == 1
             else f"{len(waiting)} approved changes wait for a person to merge them, the longest for {hours:.1f} h")
    return [Finding("gated_waiting", "gated_waiting", "slow", title, evidence[0], evidence, "none", "",
                    {"pulls": sorted(f"{p['repo']}#{p['number']}" for _hours, p in waiting)})]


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
        elif kind == "idle":
            evidence.append("A ghost's pull request nobody moved: merge it, send it back for a fix round, or close it with a reason.")
        else:
            evidence.append("A ghost's pull request: its checks are started again once per commit (`no_checks`); then the tick's fix path takes it.")
    else:
        whose = "other"
        evidence.append(f"Opened by {pull.get('author') or 'someone'}, not a ghost: in the shift report for its author"
                        + (": merge it, rebase it or close it with a reason." if kind == "idle" else "."))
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

# Where an image of ours is kept: GitHub's registry, under the organisation, or the lab's own store, which the engine's builds on the lab
# forge go to (`<host>:<port>/engine/<name>`; STORE_PUBLISH_FILE).
_KEPT = r"(?:ghcr\.io/(?P<org>[A-Za-z0-9_.-]+)|(?P<store>[A-Za-z0-9.-]+:[0-9]+)/engine)/(?P<image>[a-z0-9][a-z0-9._-]*)"
_REPO_LINE = re.compile(rf"^(?P<indent>\s*)(?:-\s+)?repository:\s*\"?{_KEPT}\"?\s*(?:#.*)?$")
_INLINE = re.compile(rf"^\s*(?:-\s+)?image:\s*\"?{_KEPT}:sha-(?P<sha>[0-9a-f]{{7,40}})(?:@(?P<digest>sha256:[0-9a-f]{{64}}))?\"?")


def parse_pins(text: str, path: str, org: str) -> list[dict]:
    """Images of the organisation pinned to a commit in one values file:
    `repository:` with `tag:` (and `digest:`) at the same indent within the
    next lines, the tag `sha-<commit>` or a `git describe` one
    (`0.1.6.r27.g0d5555b-web.r26`); or an inline
    `image: ghcr.io/<org>/<name>:sha-<commit>`. One kept in the lab's own
    store says so (`store`: its address). None for a chart switched
    off with a top-level `enabled: false`."""
    lines = text.splitlines()
    pins = []
    # A chart that is switched off (a top-level `enabled: false`) runs no
    # image: its pins lag behind no rollout.
    if re.search(r"(?m)^enabled:\s*false\s*(?:#.*)?$", text):
        return pins
    for index, line in enumerate(lines):
        inline = _INLINE.match(line)
        if inline and (inline["store"] or inline["org"].lower() == org.lower()):
            pins.append({"file": path, "line": index + 1, "image": inline["image"], "sha": inline["sha"], "digest": inline["digest"] or "",
                         **({"store": inline["store"]} if inline["store"] else {})})
            continue
        match = _REPO_LINE.match(line)
        if not match or not (match["store"] or match["org"].lower() == org.lower()):
            continue
        indent = match["indent"]
        tag = digest = ""
        tag_line = 0
        # The block's own lines, its comments not counted: the lead's values
        # carry ~140 lines of dated pin comments between `repository:` and
        # `tag:`, and an 80-line window lost that pin (2026-12-04 to 07).
        settings = 0
        for offset in range(index + 1, len(lines)):
            other = lines[offset]
            if other.strip() and not other.lstrip().startswith("#") and len(other) - len(other.lstrip()) < len(indent):
                break
            if other.strip() and not other.lstrip().startswith("#"):
                settings += 1
                if settings > 80:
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
            pins.append({"file": path, "line": tag_line, "image": match["image"], "sha": sha.group(1), "digest": digest, "tag": tag,
                         **({"store": match["store"]} if match["store"] else {})})
    return pins


# The workflow that builds the engine's images on the lab forge, from main, into the lab's own store: one job an image, "Publish (<image>)",
# whose log names what it pushed in a notice titled STORE_NOTICE. STORE_BUILDER names what each image is built from.
STORE_PUBLISH_FILE = "lab-images-publish.yml"
STORE_BUILDER = ".forgejo/lab_publish.py"
STORE_NOTICE = "lab-pin"


def parse_pin_sources(text: str) -> tuple[dict, str]:
    """({image: the repository that builds it}, the lab's own store) of the lab repository's pins/sources.yaml: the sources whose image
    is in that store too (`lab: engine/<image>`), and its top-level `store:`. A line reader, as `parse_pin_workloads`."""
    out, repo, store = {}, "", ""
    for line in text.splitlines():
        if re.match(r"^\s*-\s+name:", line):
            repo = ""
        found = re.match(r"^(\s*)(repo|lab|store):\s*[\"']?([A-Za-z0-9][A-Za-z0-9._:/-]*)[\"']?\s*(?:#.*)?$", line)
        if not found:
            continue
        indent, key, value = found.groups()
        if key == "store" and not indent:
            store = value
        elif key == "repo" and indent:
            repo = value.rsplit("/", 1)[-1]
        elif key == "lab" and indent and repo and value.startswith("engine/"):
            out[value.removeprefix("engine/")] = repo
    return out, store


def store_digest(notes: list, image: str, sha: str) -> str:
    """The digest a build on the lab forge says it added to the lab's store for this image and this very commit; '' if none."""
    said = [re.fullmatch(rf"(?:[^\s/]+/)?engine/{re.escape(image)}:sha-{re.escape(sha)}@(sha256:[0-9a-f]{{64}})", str(note.get("message") or "").strip())
            for note in notes or [] if isinstance(note, dict) and note.get("title") == STORE_NOTICE]
    found = {match[1] for match in said if match}
    return found.pop() if len(found) == 1 else ""


def store_dockerfile_of(builder: str, image: str) -> tuple[str, str] | None:
    """(the Dockerfile, the build context) of an image in STORE_BUILDER's table, as `dockerfile_of` gives them; None when it isn't there."""
    found = re.search(rf'^\s*"{re.escape(image)}":\s*\("[^"]*",\s*"([A-Za-z0-9_./-]+)",\s*"([A-Za-z0-9_./-]+)"\)', builder or "", re.M)
    if not found:
        return None
    context = found[2]
    return found[1], "" if context in (".", "./") else context.rstrip("/") + "/"


def store_runner(workflow: str) -> list[str]:
    """The runner labels of STORE_PUBLISH_FILE's publishing job: where it builds is what it builds for. [] when they can't be told."""
    job = re.search(r"^    name: Publish[ \t]*$(.*?)(?=^  \S|\Z)", workflow or "", re.M | re.S)
    runs_on = re.search(r"^    runs-on:[ \t]*([A-Za-z0-9._-]+)[ \t]*(?:#.*)?$", job[1], re.M) if job else None
    return [runs_on[1]] if runs_on else []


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
    if not found and sha:
        # An image tagged otherwise than sha-<commit>: one that takes
        # its package's `git describe` (0.1.8.r56.g3da6d4b0-web.r64) and
        # `edge`, both pushed with the one digest (ticket 2183: its ticket said
        # the log named none). The pushes after the repository's own line.
        found = re.findall(r"[\w.-]+: digest: (sha256:[0-9a-f]{64})", text[start.end():])
    return found[-1] if found else ""


def dockerfile_of(workflow: str, image: str) -> tuple[str, str] | None:
    """(the Dockerfile, the build context) the publishing workflow builds an
    image from: the first `docker build` after the image's name (its `-f`,
    else <context>/Dockerfile, and its last word the context), or None."""
    text = re.sub(r"\\\n\s*", " ", workflow or "")
    at = text.find(f"/{image}")
    for command in re.findall(r"docker build[^\n]*", text[at:] if at != -1 else ""):
        words = [w for w in command.split() if w]
        named = next((words[i + 1] for i, w in enumerate(words[:-1]) if w in ("-f", "--file")), "")
        context = words[-1].strip("'\"")
        if not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", context):
            continue
        context = "" if context in (".", "./") else context.rstrip("/") + "/"
        return (named.lstrip("./") if named else f"{context}Dockerfile"), context
    return None


def copy_sources(dockerfile: str, path: str, context: str) -> list[str]:
    """The repository paths an image copies (its COPY and ADD lines, not
    those from another stage; a directory ends in '/'), its Dockerfile too."""
    out = [path]
    for line in (dockerfile or "").replace("\\\n", " ").splitlines():
        words = line.split()
        if not words or words[0].upper() not in ("COPY", "ADD") or any(w.startswith("--from") for w in words[1:]):
            continue
        args = [w for w in words[1:] if not w.startswith("--")]
        for src in args[:-1]:
            src = src.removeprefix("./")
            if re.fullmatch(r"[A-Za-z0-9_./*-]{1,200}", src):
                out.append(context + src if src not in (".", "") else context)
    return out


def touches(path: str, sources: list[str]) -> bool:
    """Does a changed file belong to what an image copies? A pattern's `*`
    stays in its folder, as COPY's does: `broker/*.py` takes no `broker/tests/`."""
    return any(path == src or (src.endswith("/") and path.startswith(src)) or src == ""
               or (fnmatch.fnmatch(path, src) and path.count("/") == src.count("/")) for src in sources)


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
        if not now:
            continue
        newer = bool(latest.get("sha")) and not (latest["sha"].startswith(pin["sha"]) or pin["sha"].startswith(latest["sha"]))
        # The newest build's digest is the pinned one: nothing newer runs
        # anywhere, whatever the tag's commit says. A `git describe` tag names
        # the package's last commit, not the one the build ran on.
        if latest.get("digest") and latest["digest"] == pin.get("digest"):
            newer = False
        drift = pin.get("drift") or {}
        oldest = parse_time(drift.get("oldest_at"))
        if drift.get("files") and oldest and now - oldest >= timedelta(hours=PIN_DRIFT_HOURS) and not newer:
            # What the image copies changed on the default branch, and no build of it came after: its
            # workflow did not run for those files (its `paths:` miss them) or did not go green.
            out.append(drift_finding(pin, drift, now - oldest, lab_repo))
            continue
        if not newer:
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
        moves = pin.get("moves_to") or ""       # built on the lab forge now, and still pinned where GitHub's builds went
        if moves:
            evidence.append(f"It is built on the lab forge now and kept in the lab's own store, so the pin's repository becomes `{moves}`.")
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
            if moves or pin.get("store"):
                evidence.append("A log is only what the job printed: ask the lab's own store for that tag's digest before pinning it.")
            tag = f"sha-{latest['sha']}" if not pin.get("tag") or pin["tag"].startswith("sha-") else None
            what = (f"set its repository to `{moves}`, " if moves else "") + (f"set `{image}`'s tag to `{tag}` and its digest to `{digest}`, together (the digest is what runs)." if tag else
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


def drift_finding(pin: dict, drift: dict, age: timedelta, lab_repo: str) -> Finding:
    """A pin whose image misses changes to what it copies, with no newer
    build to pin: a ticket to build it from the default branch and pin that."""
    image, files = pin["image"], drift["files"]
    hours = age.total_seconds() / 3600
    evidence = [f"`{image}` is pinned at `sha-{pin['sha'][:12]}` in `{lab_repo}` `{pin['file']}:{pin['line']}`.",
                f"{len(files)} file(s) it copies ({drift.get('dockerfile')}'s COPY lines) changed on {pin.get('source_repo')}'s default branch "
                f"after that commit, the first {hours:.1f} h ago, and no build of the image came after it: "
                + ", ".join(f"`{f}`" for f in files[:8]) + ("..." if len(files) > 8 else "") + "."]
    body = ("The lab runs an image of ours that misses changes to the files it is built from, and no newer build exists to pin "
            "(2026-12-04 to 07 the lead missed control#1473 this way, and every narrow move of VECTOR's was refused).\n\n## Evidence\n\n"
            + "\n".join(f"- {line}" for line in evidence)
            + f"\n\n## What to do\n\nRun the image's build workflow on the default branch (a `workflow_dispatch`, or a push that touches its "
              f"`paths:`), and if its `paths:` miss these files, add them in the same change. Then pin the new digest in `{pin['file']}` with "
              "a dated comment naming the run, as the file's other pins do; the shift doctor proposes that pin itself once the build is "
              "green.\n\n## Done when\n\nArgo has synced the application and it is Healthy on an image built at or after the newest of those "
              "changes.")
    return Finding(f"pins:{image}", "pins", "slow", f"`{image}` misses changes to what it is built from", evidence[1], evidence, "ticket",
                   lab_repo, {"image": image, "pinned": pin["sha"], "drift": True}, body)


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


def parse_pin_workloads(text: str) -> list:
    """The workloads of the lab repository's pins/sources.yaml, [{source, namespace,
    deployment}]: each source's `- name:` and its `{namespace: …, deployment: …}` lines.
    A line reader, no YAML library: the file's own shape (lab-infra scripts/pins/lab_pins.py)."""
    out, source = [], ""
    for line in text.splitlines():
        named = re.match(r"^\s*-\s+name:\s*([a-z0-9][a-z0-9-]{0,60})\s*(?:#.*)?$", line)
        if named:
            source = named.group(1)
            continue
        found = re.search(r"\{\s*namespace:\s*([a-z0-9][a-z0-9-]{0,62}),\s*deployment:\s*([a-z0-9][a-z0-9.-]{0,252})\s*,", line)
        if found and source:
            out.append({"source": source, "namespace": found.group(1), "deployment": found.group(2)})
    return out


def parse_lab_running_state(body: str) -> dict | None:
    """The running check's machine-readable block in its issue (schema 1), or None."""
    found = _RUNNING_STATE.search(body or "")
    if not found:
        return None
    try:
        data = json.loads(found.group(1))
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("schema") == 1 and isinstance(data.get("sources"), list) else None


def _pinned(github: dict) -> dict:
    """{(namespace, deployment): {source, failure}} for the services the lab pins, with
    the running check's word on one that broke the lab (its pod and last lines)."""
    running = github.get("lab_running") if isinstance(github.get("lab_running"), dict) else {}
    state = running.get("state") if isinstance(running.get("state"), dict) else {}
    failures = {}
    for src in state.get("sources") or []:
        if isinstance(src, dict) and isinstance(src.get("failure"), dict):
            failures[str(src.get("name") or "")] = src["failure"]
    out = {}
    for w in running.get("workloads") or []:
        if isinstance(w, dict) and w.get("namespace") and w.get("deployment"):
            fail = failures.get(str(w.get("source") or ""))
            key = f"{w['namespace']}/{w['deployment']}"
            out[(str(w["namespace"]), str(w["deployment"]))] = {"source": str(w.get("source") or ""),
                                                               "failure": fail if fail and fail.get("workload") == key else None}
    return out


def check_outages(github: dict, lab: dict | None) -> list[Finding]:
    """A Deployment with nothing available, or pods stuck in ImagePullBackOff
    or CrashLoopBackOff, for more than OUTAGE_MINUTES of the last 15: an
    outage, whatever Argo says about the application (it can stay Synced
    while the pods never start).

    A service the lab pins from our own builds (the lab repository's
    pins/sources.yaml) whose pod crash-loops, or waits on another bad reason,
    for OUTAGE_MINUTES or more of the last 15 is the lead's (lane `lead`), with
    the pod's last start line when the lab's running check has it, and the
    pin it runs. 2026-12-09: the store crash-looped 80 minutes on a pin and
    nothing noticed; the lab's own pin bot puts such a pin back by itself
    (lab-infra docs/OPERATIONS.md, "A pin that breaks the lab"), and this
    finding is the backstop and the record."""
    lab_repo = github.get("lab_repo") or ""
    pinned = _pinned(github)
    patterns = _lab_ignored(github)
    deploys = lab_series(lab, "deploy_unavailable_minutes_15m")
    waiting = lab_series(lab, "pods_waiting_bad_minutes_15m")
    found: dict = {}
    if deploys is None and waiting is None:
        # No lab numbers (they come through the broker, and 2026-12-12 it was the
        # broker that crash-looped): the lab's running check, which reads the lab
        # without the broker, still says which pinned service broke, with its line.
        for key, pin in pinned.items():
            if pin.get("failure"):
                found[key] = {"down": 0, "pods": {}}
        if not found:
            return []
    for s in deploys or []:
        ns, name = str(s["labels"].get("namespace") or ""), str(s["labels"].get("deployment") or "")
        if ns and name and s["value"] > OUTAGE_MINUTES:
            found.setdefault((ns, name), {"down": 0, "pods": {}})["down"] = int(s["value"])
    for s in waiting or []:
        ns, pod, reason = (str(s["labels"].get(k) or "") for k in ("namespace", "pod", "reason"))
        least = OUTAGE_MINUTES if (ns, _workload(pod)) in pinned and reason in CRASH_REASONS else OUTAGE_MINUTES + 1
        if ns and pod and s["value"] >= least:
            found.setdefault((ns, _workload(pod)), {"down": 0, "pods": {}})["pods"][pod] = (reason, int(s["value"]))
    out = []
    for (ns, name), what in sorted(found.items()):
        if _skipped_app(ns, patterns) or _skipped_app(name, patterns):
            continue
        pin = pinned.get((ns, name))
        if pin and (what["pods"] or pin.get("failure")):
            out.append(_pinned_outage(ns, name, what, pin, lab_repo))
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


def _pinned_outage(ns: str, name: str, what: dict, pin: dict, lab_repo: str) -> Finding:
    """A pinned service's pod crash-looping (or waiting on a bad reason): the lead's, with
    the pod's last start line from the lab's running check when it has one."""
    fail = pin.get("failure") or {}
    pods = sorted(what["pods"].items(), key=lambda kv: (-kv[1][1], kv[0])) or [(str(fail.get("pod") or "?"), (str(fail.get("reason") or "crash loop"), 0))]
    pod, (reason, minutes) = pods[0]
    lines = [str(l)[:400] for l in fail.get("lines") or [] if isinstance(l, str)]
    line = lines[-1] if lines else ""
    evidence = [f"Pinned service `{ns}/{name}` (image `{pin['source']}`): pod `{pod}` waited in {reason} for {minutes} of the last 15 minutes."
                if what["pods"] else f"Pinned service `{ns}/{name}` (image `{pin['source']}`): the lab's running check says pod `{pod}` {fail.get('how') or 'fails'}."]
    evidence += [f"Pod `{ns}/{p}` waited in {r} for {m} of the last 15 minutes." for p, (r, m) in pods[1:5]]
    if what["down"]:
        evidence.append(f"Deployment `{ns}/{name}` had no replica available for {what['down']} of the last 15 minutes.")
    if line:
        evidence.append(f"Its last start wrote (pod `{fail.get('pod')}`, {fail.get('restarts')} restarts): `{line[:300]}`")
    else:
        evidence.append(f"The lab's running check has no line for it: `kubectl -n {ns} logs {pod} --previous | tail` (read-only).")
    fence = "`" * 3
    body = ("The shift doctor found a service the lab pins from our own builds crash-looping.\n\n## Evidence\n\n"
            + "\n".join(f"- {line_}" for line_ in evidence[:-1] if not line_.startswith("Its last start wrote"))
            + (f"\n\n## Its last start wrote\n\n{fence}\n" + "\n".join(l.replace(fence, "'" * 3) for l in lines) + f"\n{fence}" if lines else
               f"\n- {evidence[-1]}")
            + "\n\n## What to do\n\nThe lab's pin bot puts a pin that breaks the lab back to the last one that ran, by itself, and files a "
              "ticket with the commit range (the lab repository's docs/OPERATIONS.md, \"A pin that breaks the lab\"). Check that its pull "
              f"request back is open or merged (`Lab follows main: {pin['source']} back to …`). If it is not, find why the bot did not act "
              "(its round's log, the running check's issue) and fix that. Then fix the cause in the image's own repository; never pin the lab "
              "by hand and never restart things to make it look healthy.\n\n## Done when\n\nThe service runs again, and the bot's rollback "
              "or a fixed build is what runs it.")
    return Finding(f"outage:{ns}/{name}", "outage", "block", f"Pinned service `{ns}/{name}` is crash-looping", evidence[0], evidence,
                   "ticket", lab_repo, {"namespace": ns, "workload": name, "reasons": sorted({r for r, _ in what["pods"].values()}),
                                        "down": bool(what["down"]), "pinned": pin["source"]},
                   body, ticket_title=f"{pin['source']}: `{ns}/{name}` is crash-looping in the lab", lane="lead", kind="ops")


# ------------------------------------------------------------ core services

# The lab's services every ghost depends on (2026-12-12: the session store sat at its
# 256Mi memory limit from at least 12-09, restarted 129 times in three days, then
# crash-looped for two hours and took VECTOR, the ghosts, the pages and the
# coordinator's tools down with it; nothing flagged it; lab-infra#930, control#2807).
# By namespace: the name a ticket and the founders read. The lab's alarms watch the
# same namespaces (lab-infra helm/kube-prometheus-stack, group `core-services`).
CORE_SERVICES = ((re.compile(r"session-store"), "the session store"), (re.compile(r"agent-broker"), "the account broker"),
                 (re.compile(r"agent-broker-([a-z0-9][a-z0-9-]*)"), "{}'s broker"), (re.compile(r"lead-([a-z0-9][a-z0-9-]*)"), "{}'s lead (VECTOR)"),
                 (re.compile(r"brodec-vector"), "the BRODEC bridge"), (re.compile(r"litellm"), "the LiteLLM gateway"))
# The lab's alarms this check reads through `lab_alarms` (no query of its own: the
# broker takes at most 40, and five more crash-looped it on 2026-12-12, lab-infra#935).
# Each rule lives in lab-infra helm/kube-prometheus-stack values, group `core-services`.
# A crash loop or a pod not Ready is not here: `outages`, the lab's running check
# (lab-infra#937) and `lab_read` (a broker that is down) report those.
CORE_ALARMS = {
    "CoreServiceRestarting": ("restarts", "restarted more than 3 times in an hour or 10 in a day (its pods together)"),
    "CoreServiceMemoryNearLimit": ("memory", "used at least 85% of its memory limit for 30 minutes: the next burst is an OOM kill"),
    "CoreServiceReadinessFailing": ("probe", "failed its readiness probe 10 or more times in an hour: each failure takes it out of service"),
    "CoreServiceConnectionsFull": ("connections", "had every database connection in use 10 or more times in 15 minutes: what asked meanwhile was refused"),
}


def core_service(namespace: str) -> str:
    """The name of the core service a namespace runs, or '' for any other."""
    for pattern, name in CORE_SERVICES:
        match = pattern.fullmatch(namespace)
        if match:
            return name.format(*match.groups())
    return ""


_CORE_FIX_RE = re.compile(r"Fix .{1,60} \(`([a-z0-9-]{1,63})`\): .+")


def core_service_fix(key, title) -> bool:
    """Is this tracker item this check's own ticket for a core service? Its key says so (`finding_fp` of the namespace
    its title names), so no other job's finding and nobody's words can claim it. Such a fix is never of little worth, whatever the readings say (agentlib/ticketfacts.py): ticket 4463, "Fix the session store: restarting",
    was read as `impact:little` and lay in Backlog while the store restarted all day (2026-12-21)."""
    found = _CORE_FIX_RE.fullmatch(str(title or "").strip())
    return (found is not None and bool(core_service(found.group(1)))
            and str(key or "").startswith(f"finding/{schedroute.finding_fp('shift-doctor', f'core_services:{found.group(1)}')}/"))


def check_core_services(github: dict, lab: dict | None) -> list[Finding]:
    """The services the ghosts depend on (CORE_SERVICES), one finding per namespace
    while one of the lab's CORE_ALARMS fires for it (`lab_alarms`): restarting,
    memory near its limit, or failing its readiness probe. These come before a
    crash loop; a namespace `outages` already reports is left to it.

    Memory near its limit is a `pr` in the lab repository (a ghost raises the limit
    in its chart); the rest a ticket on the lead's lane. Where it files needs no
    session store: a GitHub issue; while the store itself is down the broker tells
    the founders' channel directly (broker/notify.py `store_down_message`)."""
    lab_repo = str(github.get("lab_repo") or github.get("control_repo") or "")
    ignored = _lab_ignored(github)
    alarms = lab_series(lab, "lab_alarms")
    if not alarms:
        return []
    found: dict = {}
    for s in alarms:
        ns, alarm = str(s["labels"].get("namespace") or ""), str(s["labels"].get("alertname") or "")
        if alarm in CORE_ALARMS and ns and core_service(ns) and not _skipped_app(ns, ignored):
            found.setdefault(ns, set()).add(alarm)
    if not found:
        return []
    outages = {str(f.facts.get("namespace")) for f in check_outages(github, lab)}
    out = []
    for ns, fired in sorted(found.items()):
        if ns in outages:
            continue
        signals = sorted(CORE_ALARMS[a][0] for a in fired)
        evidence = [f"`{ns}` {CORE_ALARMS[a][1]} (the lab's alarm `{a}` is firing)." for a in sorted(fired)]
        service = core_service(ns)
        steps = []
        if "memory" in signals:
            steps.append(f"- **Memory near its limit**: find the container, read-only: `kubectl --context default -n {ns} top pods --containers`. "
                         "Raise its memory limit and request in its chart in this repository (`helm/<chart>/values.yaml`; at least half "
                         "again its working set), and say what grows. lab-infra#930 took the store from 256Mi to a 384Mi request and a 1Gi limit.")
        if "restarts" in signals:
            steps.append(f"- **Restarts**: read why it last stopped, read-only: `kubectl --context default -n {ns} get pods -o "
                         "jsonpath='{range .items[*]}{.metadata.name} {.status.containerStatuses[*].lastState.terminated.reason}{\"\\n\"}{end}'` "
                         f"and `kubectl --context default -n {ns} logs <pod> --previous | tail -50`. `OOMKilled` is the memory step; "
                         "a liveness probe that kills it under load wants a longer timeout or a start-up probe; a start-up error is a fix in its image.")
        if "probe" in signals:
            steps.append("- **Readiness**: a probe that checks a dependency (a database pool, the store) takes the pod out of service "
                         "whenever that dependency is slow; probe the process itself (control#2807 took the broker's health off its pool), "
                         "and give the probe the timeout its busiest minute needs.")
        if "connections" in signals:
            steps.append(f"- **Connections all in use**: read what was asked in those minutes, read-only: `kubectl --context default -n {ns} logs "
                         f"deploy/{ns} --since=30m | grep PoolFull`, and the proxy's log for the same minutes. Bound that kind of read in the store "
                         "(docs/sessions.md, \"Many asks at once\") before raising its pool.")
        body = (f"The shift doctor found {service} (`{ns}`) unhealthy. VECTOR, the ghosts and the pages depend on it: on 2026-12-12 "
                "the session store sat at its memory limit for three days, restarted 129 times, then crash-looped for two hours and took "
                "them all down, and nothing said so.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                + "\n\nThe alarms' rules: lab-infra `helm/kube-prometheus-stack/values.yaml`, group `core-services`."
                + "\n\n## What to do\n\n" + "\n".join(steps)
                + "\n\nFix it in Git (the chart in this repository, or the service's own repository); never restart or patch the lab by hand."
                + ("\n\nWhile the session store itself does not answer, the account broker tells the founders' channel directly "
                   "(agents broker/notify.py), since the store's own notices cannot go out." if ns == "session-store" else "")
                + "\n\n## Done when\n\nNone of " + ", ".join(f"`{a}`" for a in sorted(fired)) + f" fires for `{ns}` in two shift doctor runs "
                  "in a row, and this ticket closes itself.")
        title = f"{service[0].upper()}{service[1:]} is unhealthy: `{ns}`"
        out.append(Finding(f"core_services:{ns}", "core_services", "block" if "restarts" in signals else "slow", title, evidence[0], evidence,
                           "pr" if "memory" in signals else "ticket", lab_repo, {"namespace": ns, "signals": signals}, body,
                           ticket_title=f"Fix {service} (`{ns}`): " + ", ".join({"restarts": "restarting", "memory": "near its memory limit",
                                                                                "probe": "failing its readiness probe", "connections": "every connection in use"}[s]
                                                                               for s in signals),
                           lane="lead", kind="ops"))
    return out


def _lab_queries_dropped(github: dict, lab: dict) -> list[Finding]:
    """The lab asks its broker more queries than the broker takes: those past
    its limit are never asked (the broker answers `over_the_limit` for each),
    and what reads them sees nothing. Until 2026-12-16 the broker would not
    start at all with one too many; it runs now, so this says it."""
    dropped = sorted(name for name, r in lab["results"].items() if isinstance(r, dict) and r.get("reason") == "over_the_limit")
    if not dropped:
        return []
    evidence = [f"The broker leaves out {len(dropped)} of the lab's {len(lab['results'])} queries, over its limit: "
                + ", ".join(f"`{n}`" for n in dropped[:20]) + (", …" if len(dropped) > 20 else "") + "."]
    evidence.append("Whatever reads them sees nothing, and says nothing about it.")
    return [Finding("lab_read:over_the_limit", "lab_read", "block", "Lab measurements are left out: more queries than the broker asks", evidence[0], evidence,
                    "ticket", str(github.get("control_repo") or ""), {"dropped": len(dropped)},
                    "The shift doctor found lab queries the broker never asks.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nJoin queries of one kind into one, by a `what` label, in the lab's repository (helm/agent-broker `observe`), or "
                      "raise `MAX_OBSERVE_QUERIES` in broker/broker.py: they run one after another within 90 seconds, so measure a round first.\n\n"
                      "## Done when\n\nEvery lab query is asked again and the next shift doctor run files nothing.",
                    ticket_title="The broker leaves out lab measurements: too many queries", lane="lead", kind="ops")]


def check_lab_read(github: dict, lab: dict | None) -> list[Finding]:
    """A doctor that reads the lab got no lab numbers: every check that reads them
    (LAB_CHECKS) says nothing, and nothing says it is blind. From at least 2026-12-03 to
    12-09 the broker's answer (about 90 KB) was over the client's 32 KB read and thrown
    away; the shift doctor's lab checks were silent all week, through the store's
    80-minute crash loop. The lead's, at once."""
    if github.get("lab_read") is not True or not github.get("lab_repo"):
        return []
    if isinstance(lab, dict) and isinstance(lab.get("results"), dict) and lab["results"]:
        return _lab_queries_dropped(github, lab)
    why = str(github.get("lab_unread") or "the observe job handed over nothing (its log says why)")[:300]
    control = str(github.get("control_repo") or "")
    broker = [(key, pin["failure"]) for key, pin in sorted(_pinned(github).items()) if key[0].startswith("agent-broker") and pin.get("failure")]
    evidence = [f"This run has no lab numbers: {why}."]
    for (ns, name), fail in broker[:3]:
        lines = [str(l)[:300] for l in fail.get("lines") or [] if isinstance(l, str)]
        evidence.append(f"The lab's running check says the broker `{ns}/{name}` {fail.get('how') or 'fails'} (pod `{fail.get('pod')}`)"
                        + (f": `{lines[-1]}`" if lines else "") + ". The lab numbers come through it.")
    evidence += ["Every check that reads the lab (" + ", ".join(f"`{c}`" for c in LAB_CHECKS[:8]) + ", …) found nothing because it saw "
                "nothing: outages, Argo, crash loops and egress refusals are not watched while this lasts."]
    body = ("The shift doctor cannot see the lab.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\nRead the doctor run's `Observe the lab` step and the broker's audit line for `observe` (it says how "
              "many queries it answered). Fix the cause in this repository (scripts/doctor.py `_observe`, the broker's `/v1/observe`) or in "
              "the lab's repository (helm/agent-broker `observe`), not by turning the check off.\n\n## Done when\n\nA doctor run reads "
              "the lab's numbers again (its log says `Lab numbers: N of M queries answered`) and this ticket closes itself.")
    return [Finding("lab_read", "lab_read", "block", "The shift doctor cannot see the lab: every lab check is silent", evidence[0], evidence,
                    "ticket", control, {"blind": True}, body, ticket_title="The shift doctor cannot see the lab: its lab checks are silent",
                    lane="lead", kind="ops")]


def _lab_ignored(github: dict) -> list:
    """The doctor schedule's `lab_ignore` (what runs in the lab but is not
    this business's, for example another company's), and the repositories
    the business keeps agents out of (`exclude_repos`, for example a paused
    product)."""
    return [*(github.get("lab_ignore") or []), *(github.get("exclude_patterns") or [])]


def _skipped_app(name: str, patterns: list) -> bool:
    return any(fnmatch.fnmatchcase(name.lower(), str(p).lower()) for p in patterns or [])


# Queries that always have series in a lab whose Prometheus stores: every
# node has node_uname_info, and Argo CD always has apps. All of them empty
# while Prometheus answers means it stores nothing, before the lab answers
# `prometheus_samples_appended_10m`.
ALWAYS_SERIES_QUERIES = ("node_arch", "argocd_apps")


def check_prometheus_ingest(github: dict, lab: dict | None) -> list[Finding]:
    """The lab's Prometheus answers queries but stores nothing.
    2026-12-06: its NAS volume's NFS handle went stale at 08:37 UTC; every
    scrape after it failed `write to WAL ... stale file handle` while the pod
    stayed Running and healthy, so for hours every number the lab's alarms
    and this doctor read was empty, and every check that reads the lab saw
    nothing wrong. Read from `prometheus_samples_appended_10m` (0 samples a
    second) when the lab answers it, else from the queries that always have
    series all answering empty."""
    appended = lab_series(lab, "prometheus_samples_appended_10m")
    targets = lab_series(lab, "prometheus_targets_up")
    if appended is not None:
        rate = sum(float(s["value"]) for s in appended)
        if rate > 0:
            return []
        how = "it appended 0 samples a second over the last ten minutes (`prometheus_tsdb_head_samples_appended_total`)"
    else:
        answers = [lab_series(lab, name) for name in ALWAYS_SERIES_QUERIES]
        if any(series is None or series for series in answers):
            return []
        rate = 0.0
        how = ("it answered queries, but " + " and ".join(f"`{name}`" for name in ALWAYS_SERIES_QUERIES)
               + ", which always have series while it stores, came back empty")
    up = int(sum(float(s["value"]) for s in targets)) if targets else 0
    lab_repo = github.get("lab_repo") or ""
    evidence = [f"The lab's Prometheus stores nothing: {how}.",
                f"Scrape targets it reports up: {up}. Every lab alarm and every check of this doctor that reads the lab sees no data, so they "
                "say nothing is wrong while nothing is watched.",
                "The pod can stay Running and ready meanwhile: on 2026-12-06 its NAS volume's NFS handle went stale and every write failed "
                "`write to WAL ... stale file handle` in its log."]
    return [Finding("prometheus_ingest", "prometheus_ingest", "block", "The lab's Prometheus stores nothing: no alarm and no lab check can fire",
                    evidence[0], evidence, "ticket", lab_repo, {"samples_per_second_10m": rate, "targets_up": up},
                    "The shift doctor found the lab's Prometheus answering queries but storing no samples.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nRead its log for why writes fail:\n\n"
                      "```\nkubectl -n monitoring logs prometheus-kube-prometheus-stack-prometheus-0 -c prometheus --since=1h | grep -iE 'wal|stale|error' | tail\n```\n\n"
                      "`stale file handle` (or another write error on its volume): restart it through the lab's repository. Change the annotation "
                      "under `prometheus.prometheusSpec.podMetadata.annotations` in `helm/kube-prometheus-stack/values.yaml` (the operator rolls "
                      "the pod when it changes; a restart remounts the share) and let Argo CD apply it. The lasting fix is its storage off NFS: "
                      "a local volume for the TSDB.\n\n## Done when\n\nThe samples appended a second are above 0 again, targets read up, "
                      "and the doctor stops reporting it.")]


def check_prometheus_backup(github: dict, lab: dict | None) -> list[Finding]:
    """Prometheus's nightly copy of its finished blocks to the NAS
    (`monitoring/prometheus-tsdb-backup`, ticket 1586 part 3) has stopped
    working: no successful run in 36 hours, or its newest run failed. Since
    2026-12-07 its TSDB is on a worker node's own disk, and this copy, which
    the NAS snapshots daily, is what a lost disk is restored from. Read from
    `prometheus_tsdb_backup_stale`, the lab alarm's own expression (0 when
    fine). Not reported while the lab does not answer it."""
    stale = lab_series(lab, "prometheus_tsdb_backup_stale")
    if not stale or not any(float(s["value"]) > 0 for s in stale):
        return []
    lab_repo = github.get("lab_repo") or ""
    evidence = ["Prometheus's nightly block copy to the NAS (CronJob `monitoring/prometheus-tsdb-backup`) has had no successful run "
                "in 36 hours, or its newest run failed (the lab's `PrometheusTsdbBackupStale` alarm reads the same).",
                "Prometheus keeps its TSDB on a worker node's own disk; until the copy runs again, a lost disk loses more than a day of history."]
    return [Finding("prometheus_backup", "prometheus_backup", "slow", "Prometheus's nightly block copy to the NAS is stale or failing",
                    evidence[0], evidence, "ticket", lab_repo, {"cronjob": "monitoring/prometheus-tsdb-backup"},
                    "The shift doctor found Prometheus's nightly block copy to the NAS stale or failing.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nRead the newest run:\n\n"
                      "```\nkubectl -n monitoring get jobs -l batch.kubernetes.io/cronjob-name=prometheus-tsdb-backup\n"
                      "kubectl -n monitoring logs job/<the newest> | grep -v 'preserve ownership' | tail\n```\n\n"
                      "`refused, nothing changed`: a guard stopped it (the local TSDB unreadable, empty or shrunk): look at Prometheus first. "
                      "`Permission denied`: the share's directory. Fix it through the lab's repository (`helm/kube-prometheus-stack`, "
                      "docs/storage.md \"Prometheus on local disk\").\n\n## Done when\n\nA run of the CronJob succeeds and the doctor stops "
                      "reporting it.")]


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


# The name the shells reach their lane's egress proxy by (the lab's
# helm/business values.yaml: HTTPS_PROXY http://egress-proxy:3128, an
# ExternalName Service in the business namespace).
EGRESS_PROXY_NAME = "egress-proxy"


def egress_search_tail(host: str, reason: str) -> bool:
    """A DNS refusal that is the end of a shell's search-list walk for an
    in-cluster name, not traffic going out: a single-label name, or a name
    under the proxy's own (`_grpc_config.egress-proxy`). A stub resolver tries
    the bare name after the cluster's search domains; with no IPv6 in the
    cluster the AAAA for the proxy's own name comes back empty and the walk
    reaches it (2026-12-11: ~1,050 an hour on one lane, all AAAA for
    `egress-proxy`, which a digest called "all outbound traffic" blocked)."""
    name = (host or "").lower().rstrip(".")
    return reason == "dns" and bool(name) and ("." not in name or name == EGRESS_PROXY_NAME
                                                or name.endswith("." + EGRESS_PROXY_NAME))


# Names that never need an allow rule: a refusal of one is a caller that
# sent lab-local or reserved traffic through the proxy (a NO_PROXY that does
# not cover it, a test fixture's placeholder), so the fix is the caller's,
# never the lane's list (2026-12-16: loopback, the model gateway's and the
# log store's in-cluster names, a Service's address and a `.invalid` name
# each became a ticket of their own, and ghosts were asked to "allow" them).
_RESERVED_SUFFIXES = (".invalid", ".test", ".example", ".localhost")
_RESERVED_NAMES = ("example.com", "example.net", "example.org", "localhost")
_LAB_SUFFIXES = (".svc", ".cluster.local", ".local", ".internal", ".lan", ".home.arpa")
# Top-level labels a two-label public name is under. A two-label name under
# anything else (`loki-gateway.monitoring`) is a Service by its namespace.
# Every two-letter label is a country's, and public.
_PUBLIC_TLDS = frozenset("""
com net org io dev ai app co sh rs pm me gg so xyz info biz tv cloud page site tech gov edu mil int eu
tools network systems run build codes software foundation community zone link website online store blog news
space social chat email team works pro mobi name one fun live ninja rocks global digital studio design games
media group academy agency world wiki host hosting services solutions technology science center
""".split())
# Refusal reasons that are about how the caller asked, never which host: an
# address literal, a credential the proxy holds that the run did not bring,
# the lab forge's own rules.
_CALLER_REASONS = ("host-address",)
_CALLER_REASON_PREFIXES = ("held-", "forge-", "push-")


def egress_caller(host: str, reason: str = "") -> str:
    """Why a refusal is the caller's to fix and never the lane's list to
    widen, in words, or '' for a public host a run may need. Loopback,
    private and cluster addresses; `localhost`; in-cluster names (`.svc`,
    `.cluster.local`, a Service by `name.namespace`); the LAN's own names;
    reserved test names (RFC 2606 and 6761: `.invalid`, `.test`,
    `.example`, `.localhost`); and reasons about how it asked."""
    import ipaddress

    name = (host or "").lower().rstrip(".")
    if not name:
        return ""
    try:
        address = ipaddress.ip_address(name.strip("[]"))
    except ValueError:
        address = None
    if address is not None:
        if address.is_loopback:
            return "a loopback address: the caller's own machine, never through the proxy"
        if not address.is_global:
            return "a lab, cluster or private address: never through the proxy"
        return "an address literal: a client that names an address and not a host"
    if name in _RESERVED_NAMES or name.endswith(_RESERVED_SUFFIXES):
        return "a reserved name that never resolves (a test's placeholder)"
    if name.endswith(_LAB_SUFFIXES) or ".svc." in name:
        return "a lab or in-cluster name: the caller's NO_PROXY should cover it"
    labels = name.split(".")
    if len(labels) == 1:
        return "a bare name: a Service of the caller's own namespace, never through the proxy"
    if len(labels) == 2 and len(labels[1]) != 2 and labels[1] not in _PUBLIC_TLDS:
        return "an in-cluster Service by `name.namespace`: the caller's NO_PROXY should cover it"
    if reason in _CALLER_REASONS or str(reason or "").startswith(_CALLER_REASON_PREFIXES):
        return f"refused for how it was asked (`{reason}`), not for the host"
    return ""


def egress_day_key(lane: str, day: str) -> str:
    """The key of a lane's one egress finding of a day (UTC, as the other
    daily findings)."""
    return f"egress:{lane}:{day}"


def egress_day_of(key: str) -> str:
    """The day of an egress day key (`egress:<lane>:<YYYY-MM-DD>`), or ''."""
    found = re.fullmatch(r"egress:[^:]+:([0-9]{4}-[0-9]{2}-[0-9]{2})", str(key or ""))
    return found.group(1) if found else ""


MAX_EGRESS_LINES = 40


def check_egress(github: dict, lab: dict | None) -> list[Finding]:
    """A lane's egress proxy refused (or, observing, would have refused) a
    real run's traffic in the last hour, for something not refused by design.
    One finding per lane per day (UTC), whatever the hosts: a ticket of its
    own per host flooded the ghosts' queue on 2026-12-16 (32 tickets in three
    hours, one per name). It lists every host of the hour in two parts:

      * hosts a run may need: a person decides each (allow, expected, or find
        out what the run was doing); a ghost never allows a host for itself
        (the lab's docs/egress-proxy.md);
      * fix the caller: loopback, lab and cluster names and addresses,
        reserved test names, and refusals for how it was asked
        (`egress_caller`). Never an allow rule: the client that sent them
        through the proxy is what is wrong (its NO_PROXY, its proxy settings).

    The key is the lane's and the day's: a later hour with new hosts is new
    facts on the same ticket (a comment), never a second one, and the
    ticket does not close until its day is over and the check passes
    (`track_clearing`)."""
    lab_repo = github.get("lab_repo") or ""
    ignored = github.get("lab_ignore") or []
    series = lab_series(lab, "egress_refusals_1h")
    if not series:
        return []
    day = str(github.get("taken_at") or iso(datetime.now(timezone.utc)))[:10]
    grouped: dict = {}
    for s in series:
        labels = s["labels"]
        lane, host, reason = (str(labels.get(k) or "") for k in ("lane", "host", "reason"))
        if not lane or not host or _skipped_app(lane, ignored) or labels.get("who") == "check" or s["value"] <= 0:
            continue
        row = grouped.setdefault((lane, host.lower().rstrip("."), reason), {"count": 0.0, "decisions": set(), "who": set()})
        row["count"] += s["value"]
        row["decisions"].add(str(labels.get("decision") or ""))
        row["who"].add(str(labels.get("who") or ""))
    out = []
    tails: dict = {}
    lanes: dict = {}
    for (lane, host, reason), row in sorted(grouped.items()):
        if egress_search_tail(host, reason):
            tails.setdefault(lane, []).append((host, int(round(row["count"]))))
            continue
        entry = {"host": host, "reason": reason, "count": int(round(row["count"])), "refused": "deny" in row["decisions"],
                 "who": ", ".join(sorted(w for w in row["who"] if w)) or "unknown", "caller": egress_caller(host, reason)}
        lanes.setdefault(lane, []).append(entry)
    for lane, entries in sorted(lanes.items()):
        need = [e for e in entries if not e["caller"]]
        callers = [e for e in entries if e["caller"]]
        refused = any(e["refused"] for e in need)
        verb = "refused" if any(e["refused"] for e in entries) else "would have refused (observe mode)"

        def line(e):
            how = "refused" if e["refused"] else "would refuse"
            dns = (" (looked up by name: the client resolved it itself instead of asking the proxy; if the host is on the list "
                   "already, the client ignores its proxy settings)") if e["reason"] == "dns" else ""
            return f"`{e['host']}`: {how} {e['count']} time(s), reason `{e['reason']}`, asked by {e['who']}{dns}"

        summary = (f"The `{lane}` lane's egress proxy {verb} {sum(e['count'] for e in entries)} request(s) to {len(entries)} host(s) in the last "
                   f"hour: {len(need)} a run may need, {len(callers)} for the caller to fix.")
        evidence = [summary] + [line(e) for e in need][:MAX_EGRESS_LINES] + [f"{line(e)}: {e['caller']}" for e in callers][:MAX_EGRESS_LINES]
        body = ("The shift doctor's one egress finding of the day for this lane: every host the lane's egress proxy refused in a real run's "
                "traffic in the hour before the run. A later hour's new hosts come as new facts on this same ticket.\n\n## Evidence\n\n"
                f"- {summary}\n- `asked by`: `run` is a run's own traffic with its grant; `anonymous` the runner or a step outside the model.\n"
                "\n## Hosts a run may need\n\n"
                + ("\n".join(f"- {line(e)}" for e in need[:MAX_EGRESS_LINES]) if need else "- none this hour")
                + "\n\nA person decides each; a ghost never allows a host for itself. Read the proxy's log for it (the lab's "
                  "docs/egress-proxy.md, \"Reading the log\") and the run's own log, and pick one: the run needs it (add it to the "
                  "lane's list in the lab's helm/egress-proxy, held to GET and HEAD and to a folder where the host serves more than "
                  "packages); it is by design (add it to `expected` with why); or it should not happen (find out what the run was doing)."
                + "\n\n## Fix the caller\n\n"
                + ("\n".join(f"- {line(e)}: {e['caller']}" for e in callers[:MAX_EGRESS_LINES]) if callers else "- none this hour")
                + "\n\nNever an allow rule for these: the client that sent them through the proxy is what is wrong. Name it from the "
                  "proxy's log (`repository` and `run` on a run's own lines; `remote` on a lookup) and fix it where it is set: the shells' "
                  "NO_PROXY in the lab's helm/business, or the run's own proxy settings (the engine's agentlib/egress.py), or the test "
                  "that looks up a placeholder name."
                + "\n\n## Done when\n\nEach host above is allowed, listed as expected, or its caller fixed, and the day's later hours "
                  "bring nothing new.")
        out.append(Finding(egress_day_key(lane, day), "egress", "block" if refused else "slow",
                           f"egress proxy refusals ({lane}, {day})", summary, evidence, "ticket", lab_repo,
                           {"lane": lane, "day": day, "hosts": sorted(f"{e['host']}/{e['reason']}" for e in need),
                            "callers": sorted(f"{e['host']}/{e['reason']}" for e in callers)}, body))
    for lane, names in sorted(tails.items()):
        listed = ", ".join(f"`{host}` {count}" for host, count in names)
        evidence = [f"The `{lane}` lane's resolver refused {sum(c for _, c in names)} lookup(s) in the last hour that end a shell's "
                    f"search-list walk for an in-cluster name: {listed}.",
                    "Each is the bare-name try after the cluster's search domains (the proxy's own name, `egress-proxy`, asked for "
                    "AAAA in a cluster with no IPv6); nothing went out and the lane's traffic is not blocked by it. The lab's "
                    "egress proxy answers a single-label name itself (docs/egress-proxy.md)."]
        out.append(Finding(f"egress:{lane}:search-tail", "egress", "info", f"egress resolver: search-list tails of in-cluster names ({lane})",
                           evidence[0], evidence, "none", lab_repo, {"lane": lane, "names": sorted(host for host, _ in names)}))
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
        who = "The lab forge" if item.get("place") == "forge" else "GitHub"
        evidence = [f"{who} refused `{path}` on `{repo}`'s `{item.get('branch')}`: [its newest run]({item.get('url')}) "
                    f"({item.get('created_at')}, commit `{str(item.get('head_sha') or '')[:7]}`) failed with no jobs, "
                    + (f"{item.get('count')} such run(s) since {item.get('first_at')}, and no later push read the file." if item.get("first_at")
                       else "and no later push read the file.")]
        out.append(Finding(f"workflows:{repo}:{path}", "workflows", "block", f"{repo}: {who[0].lower() + who[1:] if who != 'GitHub' else who} refuses `{path}`", evidence[0], evidence, "ticket", repo,
                           {"repo": repo, "path": path, **({"since": item["first_at"]} if item.get("place") != "forge" else {})},
                           f"{who} cannot read one of this repository's workflow files, so that workflow does not run at all.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\n" + ("Open the run: GitHub's annotation names the line. " if who == "GitHub" else "Open the run on the forge: it says what it could not read. ") + "`actionlint " + path + "` finds it too "
                             "(a key twice in one `env:` block, even in another case; an unknown expression; a bad `on:`). Fix the file.\n\n"
                             "## Done when\n\nA push to the default branch makes no " + ("failed run named after the file." if who == "GitHub" else "run of this file that fails without a job.")))
    return out


# A workflow that puts a default branch's work out (a package, an image, a
# deploy, a release), by its name or file: business-neutral words.
PUBLISHING = re.compile(r"(?i)\b(?:deploy|publish|packages?|image|images|release|iso)\b|[-_/](?:deploy|publish|package|packages|image|release|iso)[-_.]")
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
    never reached the owner's machine). Or a scheduled publish failed and none
    has gone out since (one weekly publish, 2026-12-21). One per workflow; a
    ticket for a person, after UNPUBLISHED_MINUTES. One that `red_default` holds is only
    told here, under a key of its own (`publish-red`): that check files its ticket."""
    # (A scheduled run that failed like the pushes is told by whichever of the two lines is the older.)
    red = {(e.get("repo"), e.get("workflow"), timed) for e in github.get("red_default") or [] if isinstance(e, dict) for timed in {bool(e.get("timed")), True}}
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
                    + (f" The last one that went out was `{published}`." if published else "")
                    + (" The lab forge doesn't say whether this workflow was switched off since: if it was on purpose, close this." if repo in (github.get("moved") or []) else "")]
        timed = item.get("event") == "schedule"
        if (repo, item.get("path"), timed) in red:
            out.append(Finding(f"publish-red:{repo}:{item['path']}" + (":schedule" if timed else ""), "unpublished", "block", f"{repo}: `{workflow}` did not publish `{sha}`", evidence[0],
                               evidence + ["Its ticket is `red_default`'s: one red workflow, one ticket."], "none", repo, {"repo": repo, "workflow": workflow, "sha": sha}))
            continue
        out.append(Finding(f"unpublished:{repo}:{item.get('path') or workflow}" + (":schedule" if timed else ""), "unpublished", "block",
                           f"{repo}: `{workflow}`, on its schedule, published nothing" if timed else f"{repo}: `{workflow}` did not publish `{sha}`",
                           evidence[0], evidence, "ticket", repo, {"repo": repo, "workflow": workflow, "sha": sha},
                           ("A scheduled publish failed and none has gone out since: what people download is the one before, and the next release "
                            "may fail the same way.\n\n" if timed else
                            "A merge to the default branch did not go out: its package, image or deploy did not publish, so what people use "
                            "is older than the branch.\n\n")
                           + "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + ("\n\n## What to do\n\nOpen the run and fix what failed. The lab forge can't run a failed job again: start the workflow by hand where it "
                              "can be, or push.\n\n## Done when\n\n" if repo in (github.get("moved") or []) else
                              "\n\n## What to do\n\nOpen the run. A stopped runner (\"The runner has received a shutdown signal\") needs only a re-run "
                             "of the failed jobs; anything else is a fix in the code or the workflow, then a re-run.\n\n## Done when\n\n")
                           + "The workflow's newest run on the default branch succeeded, and what it publishes carries this commit or a later one."))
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
    for item in github.get("publish_waits") or []:
        repo, workflow, since = item.get("repo"), item.get("workflow") or item.get("path"), parse_time(item.get("since"))
        if not repo or not workflow or not since or not now:
            continue
        waited, published = minutes(since, now), str(item.get("published_sha") or "")[:7]
        jobs = ", ".join(f"`{job.get('name')}`" + (f" (for `{', '.join(job.get('labels') or [])}`)" if job.get("labels") else "") for job in item.get("waiting") or [])
        evidence = [f"[{repo}: {workflow}]({item.get('url')}) has not put out what merged to `{item.get('branch')}` since {item.get('since')}, {waited:.0f} minutes ago "
                    f"({item.get('pushes')} push(es), the newest `{str(item.get('head_sha') or '')[:7]}`)."
                    + (f" It waits for a runner: {jobs}." if jobs else " Its jobs run, or it waits for the run before it.")
                    + (f" The last one that went out was `{published}`." if published else "")]
        out.append(Finding(f"publish-waits:{repo}:{item.get('path') or workflow}", "unpublished", "slow",
                           f"{repo}: `{workflow}` has waited {int(waited // 10 * 10)}+ minutes to publish", evidence[0], evidence, "none", repo,
                           {"repo": repo, "workflow": workflow, "minutes": int(waited // 10 * 10)}))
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


def check_paid_runner_budget(github: dict, lab: dict | None = None) -> list[Finding]:
    """The month's spend on paid runners against each budget of
    agentlib/paidbudget.py (brodec's Blacksmith allowance, $250 a month from
    2026-12-15), from the ledger the collection keeps (`paid_ledger`): each
    paid job's minutes rounded up, at Blacksmith's price for its size. One
    report-only line a month that is new at each tenth of the budget; at 90%,
    a `fallback` (the repository variable set back to the lab's label, every
    run while it still names a paid runner) and one ticket in this
    repository for the month."""
    from . import paidbudget
    ledger = github.get("paid_ledger")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(ledger, dict) or taken is None:
        return []
    month = taken.strftime("%Y-%m")
    control = str(github.get("control_repo") or "")
    out = []
    ready = {str(s["labels"].get("node")) for s in lab_series(lab, "lab_node_ready") or [] if s["value"] >= 1}
    for budget in paidbudget.BUDGETS:
        repo, variable, budget_usd = budget["repo"], budget["variable"], float(budget["usd"])
        back = {"repo": repo, "variable": variable, "value": budget["lab_label"], "prefix": paidbudget.PAID_PREFIX,
                **({"default_paid": True} if budget.get("default_paid") else {})}
        node = budget.get("until_node")
        if repo in (github.get("moved") or []):
            # Paid runners are GitHub's alone: nothing of a repository that left can take one, whatever the variable says.
            used = paidbudget.spent(ledger, month, repo)
            if used["minutes"]:
                said = (f"`{repo}` lives on the lab forge now, where no job can take a paid runner: there is nothing to switch back. "
                        f"Before it moved it used ${used['usd']:.2f} of ${budget_usd:.0f} in {month}.")
                out.append(Finding(f"paid_budget:{repo}:{month}", "paid_runner_budget", "info", f"paid runners: `{repo}` has left GitHub, nothing to switch back",
                                   said, [said], "none", control, {"month": month, "moved": True}))
            continue
        if node and node in ready:
            # The allowance was until this node joined: the jobs go back for good.
            said = f"`{node}` has joined the lab, so `{repo}`'s paid runners are off: `{variable}` goes back to `{budget['lab_label']}`."
            out.append(Finding(f"paid_budget:{repo}:joined", "paid_runner_budget", "slow", f"`{repo}` back on the lab: `{node}` has joined",
                               said, [said], "fallback", repo, {"node": node}, fallback=back))
            out.append(Finding(f"paid_budget:{repo}:joined:ticket", "paid_runner_budget", "slow", f"{repo}: the paid runner allowance has ended (`{node}` joined)",
                               said, [said], "ticket", control, {"node": node},
                               f"{said}\n\n## What to do\n\nRemove the allowance from the code: `{repo}`'s workflow default to the paid runner, and this "
                               f"budget in agents `scripts/agentlib/paidbudget.py`. The doctor keeps `{variable}` on the lab until then.\n\n"
                               f"## Done when\n\nNo workflow of `{repo}` names a paid runner by default, and the budget is gone.", lane="coordinator", kind="ops"))
            continue
        used = paidbudget.spent(ledger, month, repo)
        if not used["minutes"]:
            continue
        share = used["usd"] / budget_usd if budget_usd else 1.0
        said = (f"`{repo}`: ${used['usd']:.2f} of ${budget_usd:.0f} on paid runners in {month} ({share * 100:.0f}%), "
                f"{used['minutes']} minutes in {used['jobs']} job(s)")
        evidence = [said + f", counted from GitHub's job timings since {ledger.get('since')} up to {ledger.get('through')}."]
        evidence += [f"`{label}`: {jobs} job(s), {minutes} minutes at ${paidbudget.usd_per_minute(label):.4f} a minute"
                     for label, (jobs, minutes) in sorted(used["labels"].items(), key=lambda kv: -kv[1][1])]
        if ledger.get("floor"):
            evidence.append(f"Some runs were not read on {ledger['floor']}, so this is a floor.")
        evidence.append(f"Blacksmith's 3,000 free minutes are left out, so the real bill is up to $12 less. At {paidbudget.FALLBACK_SHARE * 100:.0f}% "
                        f"the doctor sets `{variable}` back to `{budget['lab_label']}`; Blacksmith's own spend limit is the backstop.")
        out.append(Finding(f"paid_budget:{repo}:{month}", "paid_runner_budget", "info", f"paid runners: ${used['usd']:.0f} of ${budget_usd:.0f} this month",
                           said, evidence, "none", control, {"month": month, "tenth": min(10, int(share * 10))}))
        if share < paidbudget.FALLBACK_SHARE:
            continue
        out.append(Finding(f"paid_budget:{repo}:{month}:fallback", "paid_runner_budget", "slow",
                           f"`{repo}` back on the lab: paid runners at {share * 100:.0f}% of the month's budget", said, evidence, "fallback", repo,
                           {"month": month}, fallback=back))
        body = (f"The paid runners' month for `{repo}` reached {share * 100:.0f}% of its ${budget_usd:.0f} budget ({month}), so the shift doctor set "
                f"`{variable}` back to `{budget['lab_label']}`: its jobs run on the lab again for the rest of the month.\n\n## The month\n\n"
                + "\n".join(f"- {line}" for line in evidence) +
                f"\n\n## What to do\n\nNothing during {month}: the budget is the owner's, and the doctor keeps the variable on the lab while "
                f"the month is over {paidbudget.FALLBACK_SHARE * 100:.0f}% (it sets it back each run if someone points it at a paid runner again). "
                "Check the lab's queues for those jobs (the `stuck` and `lanes` checks) and that the lab took them. On the 1st, if the second lab CI "
                "machine has still not joined and the allowance stands, point the variable at the paid runner again (brodec docs/OPERATIONS.md, "
                f"\"CI runners\": `gh variable set {variable} -b <blacksmith label> -R <org>/{repo}`" + (", or delete it: unset means the paid runner" if budget.get("default_paid") else "") + "). Compare Blacksmith's own usage page with the "
                "figure above; a gap larger than the free minutes means the count missed runs.\n\n## Done when\n\nThe lab ran the jobs for the rest "
                f"of {month} without a stuck queue, and the variable's value on the 1st is decided and recorded here.")
        out.append(Finding(f"paid_budget:{repo}:{month}:ticket", "paid_runner_budget", "slow",
                           f"{repo}'s paid runners hit {paidbudget.FALLBACK_SHARE * 100:.0f}% of the month's budget", said, evidence, "ticket", control,
                           {"month": month}, body, ticket_title=f"{repo}'s paid runners reached {paidbudget.FALLBACK_SHARE * 100:.0f}% of ${budget_usd:.0f} in {month}: back on the lab",
                           lane="coordinator", kind="ops"))
    return out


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
            out += _media_reshoot(name, repo, reshoot, [a for assets in groups.values() for a in assets], name in (github.get("moved") or []))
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


def _media_reshoot(name: str, repo: dict, reshoot: dict, assets: list, moved: bool = False) -> list[Finding]:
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
    done (a dispatch over a re-shoot already made would push over it). For a
    repository that `moved` to the lab forge the doctor can do neither yet: a
    ticket asks for the step in its place."""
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
        if moved:
            return [_reshoot_by_hand(name, ids, f"{first} The workflow left the new pictures on `{RESHOOT_BRANCH}` at `{branch['sha'][:7]}`; the doctor can't open "
                                     "a pull request on the lab forge yet.", f"Open a pull request from `{RESHOOT_BRANCH}` into `{base}` and look at every picture.")]
        body = ("The media re-shoot workflow made these pictures in this repository's CI, from the default branch, with `tools/media/media.py run` "
                f"(no ghost, no model), and updated media.lock.json.\n\nDue: {shown}.\n\nThe last commit: {branch.get('message') or '?'}\n\n"
                "Look at every picture: neutral sample data only, no real names, hosts or addresses. The checks, the design judge and the public "
                "guard review it like any change. Opened by the media doctor (docs/media-keeper.md in the control repository).")
        return [Finding(f"media:{name}:reshoot-pr", "media", "info", f"{name}: open the re-shoot pull request ({len(ids)} picture(s))", line, [line],
                        "open_pr", name, {"repo": name, "sha": branch["sha"]},
                        pull={"repo": name, "head": RESHOOT_BRANCH, "base": base, "sha": branch["sha"],
                              "title": f"Re-shoot {len(ids)} picture(s) the media doctor found out of date", "body": body})]
    if moved:
        return [_reshoot_by_hand(name, ids, f"{first} The doctor can't start a workflow on the lab forge yet.",
                                 f"Start `{workflow}` on `{base}` with these ids, then open a pull request from the branch it pushes, `{RESHOOT_BRANCH}`.")]
    line = f"{first} The doctor dispatches the workflow; it pushes the pictures to `{RESHOOT_BRANCH}` and the next run opens the pull request."
    return [Finding(f"media:{name}:reshoot", "media", "info", f"{name}: re-shoot {len(ids)} picture(s) in CI", line, [line], "dispatch", name,
                    {"repo": name, "ids": ids},
                    dispatch={"repo": name, "workflow": workflow, "ref": base, "inputs": {"only": ",".join(ids)}})]


def _reshoot_by_hand(name: str, ids: list, said: str, step: str) -> Finding:
    """The ticket for a re-shoot's step the doctor can't take on the lab forge: one while the same pictures are due."""
    title = f"{name}: re-shoot {len(ids)} picture(s) that no longer match what they show"
    body = (f"{said}\n\n## What to do\n\n{step} Neutral sample data only: no real names, hosts or addresses in a picture.\n\n"
            "## Done when\n\nThe new pictures are merged and the media doctor no longer names them (docs/media-keeper.md in the control repository).")
    return Finding(f"media:{name}:reshoot-by-hand", "media", "info", title, said, [said], "ticket", name, {"repo": name, "ids": ids, "step": step}, body)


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


# Scheduled releases (each such repository's release docs, "The schedule"): a
# repository that keeps an open issue labelled RELEASE_STATUS_LABEL releases on weekdays by itself.
# RELEASE_STALLED_WEEKDAYS weekdays with no release while merges wait means the schedule is stuck.
RELEASE_STATUS_LABEL = "release-schedule"
RELEASE_STALLED_WEEKDAYS = 3
RELEASE_COMMIT = re.compile(r"^(?:release: v\d+\.\d+\.\d+(?:-rc\d+)?|ghost \d+\.\d+\.\d+)\b")
RELEASE_BRANCH = re.compile(r"^release[/-]v?\d+\.\d+\.\d+(?:-rc\d+)?$")
_RELEASE_SECTION = re.compile(r"<!-- (rc|release) -->\s*(.*?)\s*<!-- /\1 -->", re.S)


def release_status_text(body: str) -> str:
    """The schedule's latest decision on its status issue: the candidate's (or a release's)
    section, one line, its markdown links and bold dropped."""
    match = _RELEASE_SECTION.search(body or "")
    if not match:
        return ""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", match.group(2))
    return " ".join(text.replace("**", "").split())[:600]


def weekdays_between(start: datetime, end: datetime) -> int:
    """Weekdays (Monday to Friday, California's calendar) after `start`'s day, up to and with `end`'s."""
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo("America/Los_Angeles")
        first, last = start.astimezone(zone).date(), end.astimezone(zone).date()
    except Exception:  # no tz database: eight hours back
        first, last = (start - timedelta(hours=8)).date(), (end - timedelta(hours=8)).date()
    days, day = 0, first + timedelta(days=1)
    while day <= last:
        days += day.weekday() < 5
        day += timedelta(days=1)
    return days


def check_release_stalled(github: dict, lab: dict | None = None) -> list[Finding]:
    """A repository on the release schedule with no release for RELEASE_STALLED_WEEKDAYS weekdays
    while merges wait: what the schedule said, from its status issue, its release pull request
    if one waits, and the fix for that reason, as a ticket (2026-12-21: a product repository went 7 days with
    no release while about 20 changes waited at "Publish", every release cut by hand)."""
    now = parse_time(github.get("taken_at"))
    out = []
    for item in github.get("release_schedule") or []:
        repo, tag, published = item.get("repo"), item.get("tag"), parse_time(item.get("published_at"))
        waiting = item.get("waiting") or 0
        if not repo or not tag or not published or not now or waiting <= 0:
            continue
        days = weekdays_between(published, now)
        if days < RELEASE_STALLED_WEEKDAYS:
            continue
        status, last_run = str(item.get("status") or ""), parse_time(item.get("last_run_at"))
        state = item.get("workflow_state")
        pulls = item.get("release_pulls") or []
        evidence = [f"{repo}'s newest release is `{tag}`, published {item.get('published_at')}: {days} weekdays ago, and {waiting} "
                    f"change{'s' if waiting != 1 else ''} merged since wait for the next."]
        if status:
            evidence.append(f"The schedule's latest word, on [its status issue]({item.get('status_url')}): {status}")
        else:
            evidence.append(f"[The status issue]({item.get('status_url')}) has no decision on it.")
        # read from the workflow itself, not the issue: anyone's comment moves an issue's time
        # an unread run list says nothing: only an off workflow, or runs read and none lately, is a stopped schedule
        stale = (state is not None and state != "active") or (item.get("runs_read", True) and (not last_run or weekdays_between(last_run, now) >= 2))
        if state is not None and state != "active":
            evidence.append(f"Its release-schedule workflow is `{state}`.")
        elif stale:
            evidence.append(f"Its release-schedule workflow last ran {item.get('last_run_at') or 'never'}"
                            + (f" ([the run]({item.get('last_run_url')}))" if item.get("last_run_url") else "") + ": it isn't running on weekdays.")
        for pull in pulls:
            evidence.append(f"The release pull request [#{pull.get('number')} {pull.get('title')}]({pull.get('url')}) is open since "
                            f"{pull.get('created_at')}, {'in the merge queue' if pull.get('queued') else 'not in the merge queue'}.")
        lowered = status.lower()
        if stale:
            todo = ("Open the repository's Actions, release-schedule: GitHub turns a schedule off in a repository with no activity for 60 "
                    "days, and a workflow can be disabled by hand. Turn it on, run it by hand with dry run off, and read its summary.")
        elif pulls and not all(p.get("queued") for p in pulls):
            todo = "Queue the release pull request in the merge line (it is an ordinary pull request: its checks gate it), or close it if it is wrong."
        elif pulls:
            todo = "The release pull request is queued but hasn't landed: read why the merge queue holds it (its dequeued record, or its checks)."
        elif "release_token" in lowered:
            todo = "The repository's secret RELEASE_TOKEN is missing or refused: a founder sets it (a fine-grained token for the release, as the docs say)."
        elif "isn't green" in lowered or "is red" in lowered:
            todo = "Fix the red workflow the schedule names on the default branch; the next weekday's run then releases by itself."
        elif "holding" in lowered:
            todo = "It holds a candidate for Friday's stable run; if Friday didn't promote it, its status line on the issue says why: fix that."
        else:
            todo = "Read the schedule's latest run and fix what stops it; the next weekday's run then releases by itself."
        out.append(Finding(f"release_stalled:{repo}:{tag}", "release_stalled", "slow",
                           f"{repo}: no release for {days} weekdays while {waiting} merge{'s' if waiting != 1 else ''} wait", evidence[0], evidence,
                           # In the control repository, on the coordinator's lane: a ticket in the repository itself was
                           # never filed for a public one (it carries lab facts), and three of the release repositories are public.
                           "ticket", github.get("control_repo") or repo, {"repo": repo, "tag": tag},
                           f"Releases of {repo} are scheduled, but none has gone out for days while merged work waits, so people still run what was "
                           "released before it.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\n{todo}\n\n## Done when\n\nA release newer than `{tag}` is out with those merges, and the "
                             "status issue's latest word is from today.",
                           # On the coordinator's lane: on 21 Dec three repositories went 7 days unreleased, 22 cards at "publish".
                           lane="coordinator", kind="ops"))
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
# A whole-line comment in a workflow that says it runs only after a merge on
# purpose, and why; such a workflow is listed but alone makes no finding.
_AFTER_MERGE = re.compile(r"^\s*#\s*after-merge-only\s*:(.*)$")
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


def after_merge_only(text: str) -> str:
    """Why a workflow is meant to run only after a merge, from its own
    `# after-merge-only: <why>` comment line ('' when it has none, or no
    why): a check of what the lab runs after master moved has nothing to
    check on a pull request (the lab repository's lab-running and lab-verify)."""
    for raw in (text or "").splitlines():
        found = _AFTER_MERGE.match(raw)
        if found and found.group(1).strip():
            return found.group(1).strip()[:200]
    return ""


def ci_gaps(text: str, branch: str, before: tuple = ()) -> dict | None:
    """What one workflow file tells the `ci_gap` check: None when it runs
    on pull requests too, or not on a push to `branch`; else {"jobs":
    [{"id", "name", "publishes"}], "paths": bool (the push is filtered by
    paths), "unread": bool, "after_merge": its `# after-merge-only:` why,
    or ''}. `before`: branches a push to which tests a change before it lands
    (the lab forge's `candidate/pr-<n>`)."""
    triggers = workflow_triggers(text)
    jobs = [{"id": job[:100], "name": name[:100], "publishes": publishes(job, name)} for job, name in workflow_jobs(text)][:MAX_GAP_JOBS]
    if triggers is None:
        return {"jobs": jobs, "paths": False, "unread": True, "after_merge": ""}
    if not runs_on_push(triggers, branch) or runs_on_pull_requests(triggers, branch) or (before and all(runs_on_push(triggers, name) for name in before)):
        return None
    push = triggers.get("push") or {}
    return {"jobs": jobs, "paths": bool(push.get("paths") or push.get("paths-ignore")), "unread": False, "after_merge": after_merge_only(text)}


def check_shell_tools(github: dict, lab: dict | None = None) -> list[Finding]:
    """The tools the repositories' CI sets up or calls that the ghosts' shell
    lacks (agentlib/repotools.py; throughput analysis 2026-12-12: 96 attempts
    in a week stopped on a tool the shell did not have). Each repository's
    list is read from its own workflow files (`workflow_files[].tools`, read
    with the `ci_gap` check's files, one call a repository while they are
    unchanged); the shell's from the lab repository's
    images/agent-shell/tools.json (`shell_tools`). One ticket per missing
    tool in the lab's repository, its fingerprint the tool, so it is filed
    once and closes itself when the shell has it."""
    from . import repotools
    shell = github.get("shell_tools")
    lab_repo = str(github.get("lab_repo") or "")
    if not isinstance(shell, list):
        return []
    repos = [{"repo": item.get("repo"), "tools": item.get("tools") or {}} for item in github.get("workflow_files") or [] if isinstance(item, dict)]
    out = []
    for tool, where in sorted(repotools.gaps(repos, set(shell)).items()):
        names = sorted({repo for repo, _ in where})
        evidence = [f"{repo}: {place}" for repo, place in where[:12]] + ([f"and {len(where) - 12} more"] if len(where) > 12 else [])
        said = f"{len(names)} repository(ies) set up or call `{tool}` in their CI ({', '.join(names[:6])}), and the ghosts' shell does not have it."
        body = ("A ghost's run checks its work in the shell before it is published; a check that calls a tool the shell lacks fails there "
                "(the throughput analysis of 2026-12-12: 96 attempts in a week). These repositories' CI sets up or calls `" + tool + "`, "
                "and the shell's own list (`" + "images/agent-shell/tools.json" + "`) does not have it.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence)
                + "\n\n## What to do\n\nAdd `" + tool + "` to the ghosts' shell image (lab-infra `images/agent-shell`: the Dockerfile and "
                "`tools.json`; the image's build fails if the list names a tool it lacks). If a ghost's checks never need it (a deploy-only "
                "step), say so here and close this.\n\n## Done when\n\n`tools.json` lists `" + tool + "` for amd64 and the image is published.\n")
        out.append(Finding(f"shell_tools:{tool}", "shell_tools", "slow", f"the ghosts' shell lacks `{tool}`, which {', '.join(names[:3])} CI uses",
                           said, evidence, "ticket" if lab_repo else "none", lab_repo, {"tool": tool}, body,
                           ticket_title=f"The ghosts' shell lacks `{tool}`, which {', '.join(names[:3])} CI uses: add it to the shell image"))
    return out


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
        checks_ = [w for w in gaps if w.get("unread") or (not w.get("after_merge") and (any(not j.get("publishes") for j in w.get("jobs") or []) or not w.get("jobs")))]
        if not repo or not checks_:
            continue
        evidence = []
        for workflow in sorted(gaps, key=lambda w: w["path"]):
            jobs = ", ".join(f"`{j['id']}`" + (f" ({j['name']})" if j.get("name") and j["name"] != j["id"] else "") + (" [publishes]" if j.get("publishes") else "")
                             for j in workflow.get("jobs") or []) or "no jobs read"
            how = ("its `on:` could not be read; check it by hand" if workflow.get("unread")
                   else f"runs only after a merge on purpose ({workflow['after_merge']})" if workflow.get("after_merge")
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


# A scheduled job whose newest runs all failed (`failing_schedules`): how many in a row, and how many such jobs' causes one run reads.
FAILING_SCHEDULE_RUNS = 3
FAILING_SCHEDULE_READS = 6
# The job of schedule.yml that files: a run that failed there found something nobody was told, so the first one counts.
# `UNFILED_JOB` runs only after a filing job that could not post everything, and fails the run for it.
FILING_JOB, UNFILED_JOB = "File the digest and the tickets", "Not everything was filed"


# GitHub's words on a job it stopped at its `timeout-minutes`; the job and its run then end `cancelled`, not `failure`.
CUT_WORDS = "exceeded the maximum execution time"


def schedule_failed(run: dict) -> bool:
    """Whether this finished run of a scheduled job failed: GitHub's word, or stopped at a job's time limit (`cut`, scripts/doctor.py `note_cut`)."""
    return run.get("conclusion") in ("failure", "timed_out") or bool(run.get("cut"))


def schedule_judged(run: dict) -> bool:
    """Whether this run says how the job does: finished, and not one that was cancelled before it could (it never started, or a person ended it)."""
    return run.get("status") == "completed" and (run.get("conclusion") != "cancelled" or bool(run.get("cut")))


def check_failing_schedules(github: dict, lab: dict | None = None) -> list[Finding]:
    """A scheduled job whose newest FAILING_SCHEDULE_RUNS finished runs all
    failed (docs/shift-doctor.md, "Jobs that keep failing"): one ticket on
    the coordinator's lane per job and cause, with the failed job, step and
    error lines of its newest failed run (scripts/doctor.py
    `failing_causes`), so the fix starts from the cause. A failed run is run
    again once by the system; after that the Command Center says "Keeps
    failing: the shift doctor finds the cause and files the fix", and until
    2026-12-16 nothing did: `model-costs` (8 in a row, "Argument list too
    long") and `agent-summary` (11, the run's token limit) waited days. Its
    fingerprint is the job and its error, so a new cause files again.

    A run GitHub stopped at its job's time limit is a failed one: GitHub
    calls it cancelled (`schedule_failed`). On 2026-12-26 and 27 the
    `experiments` job, which had failed 12 times, was stopped five times in
    a row, and each of those ended the count.

    A run that ran and could not file (`cause["filing"]`) is a ticket after
    the first one: on 2026-12-23 the nightly security scan's requests were too
    long for one issue, and three nights would have passed before a word."""
    out = []
    health = github.get("schedule_health") or {}
    control = str(github.get("control_repo") or "")
    for item in health.get("schedules") or [] if isinstance(health, dict) else []:
        cause = item.get("cause") if isinstance(item, dict) else None
        if not isinstance(cause, dict) or not item.get("id"):
            continue
        sid = str(item["id"])
        done = [r for r in item.get("runs") or [] if schedule_judged(r)]
        streak = 0
        for run in done:
            if not schedule_failed(run):
                break
            streak += 1
        where = " / ".join(part for part in (cause.get("job"), cause.get("step")) if part) or "a step the run's jobs do not name"
        errors = [str(e) for e in cause.get("errors") or [] if str(e).strip()]
        filing = cause.get("filing") is True
        said = ((f"The scheduled job `{sid}` ran and could not file all it found" + (f", {streak} runs in a row" if streak > 1 else "") if filing
                 else f"The scheduled job `{sid}` failed its last {streak} runs, at {where}") + (f": {errors[0][:200]}" if errors else ""))
        evidence = [said, f"Its newest failed run: {cause.get('run') or 'not linked'}"] + [f"Error: {e}" for e in errors]
        signature = re.sub(r"[0-9]+", "N", (errors[0] if errors else where))[:120]
        out.append(Finding(f"failing_schedules:{sid}", "failing_schedules", "block",
                           f"The scheduled job `{sid}` could not file what it found" if filing else f"The scheduled job `{sid}` keeps failing", said, evidence,
                           "ticket", control, {"job": sid, "cause": signature},
                           f"{said}.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\nFix the cause in the engine (the job's workflow step, scripts/schedule.py, or the job's own "
                             f"file schedules/{sid}.md) by a pull request, or pause the job with the reason on its page. "
                           + ("Its log on the forge names what is missing. After the fix, start the job again by hand." if cause.get("chain") else
                              "Its log names what is missing, and its artifacts keep what it found for a day. After the fix, start the job again by hand."
                              if filing else "The system has run it again once already; running it again as it is fails the same way.")
                           + "\n\n## Done when\n\nThe job's next run succeeds, and the "
                             "next shift doctor run does not find it.",
                           ticket_title=f"Fix the scheduled job {sid}: it could not file what it found" if filing else f"Fix the scheduled job {sid}: it fails every run", lane="coordinator", kind="ops"))
    return out


# A job held on the lab forge for longer than this is said (docs/schedules.md, "Held on the lab forge").
HELD_DAYS = 10
# A security scan may be this late: a nightly one three days after the last, a weekly one three days after its week.
SCAN_LATE_HOURS = 72
# And one that has not come so long after its time was missed: it may start late, take hours and be tried once more.
SCAN_MISSED_HOURS = 18


def _run_link(words: str, run: dict) -> str:
    """A scheduled run in a sentence: linked, or on the lab forge by its chain's key (agentlib/chainreads.py)."""
    return f"[{words}]({run.get('url')})" if run.get("url") or not run.get("chain") else f"{words} (`{run['chain']}`)"


def _scan_age(item: dict, sid: str, held, taken: datetime, control: str) -> list[Finding]:
    """How long nobody has looked for a security job, by the last run whose scanners did (`scanned_at`). One that was missed (`scan_due`,
    a time it had to run and hasn't since) is a line each time until the next; one more than SCAN_LATE_HOURS late is a ticket. A job held on
    the forge goes on at GitHub while GitHub's tick starts it, and is held to the same. Nothing is known of a job that never scanned: held, it counts
    from then on; running, `no_digest` says it."""
    last = parse_time(item.get("scanned_at"))
    if last is None and held is None:
        return []
    interval = float(item.get("interval_hours") or 24)
    late = taken - (last or held) > timedelta(hours=SCAN_LATE_HOURS + (interval if interval > 24 else 0))
    due = parse_time(item.get("scan_due"))
    missed = due is not None and (last or held) < due
    if not late and not missed:
        return []
    when = f"No security scan since {last:%Y-%m-%d}" if last else "No security scan is known"
    line = (f"{when}: `{sid}` ({item.get('when')}) " + (f"last looked at {iso(last)}" if last else "left no word of one")
            + (f"; the one of {iso(due)} did not run, or its scanners did not look" if missed else "")
            + (". It is held on the lab's forge, so only a tick at GitHub starts it." if held else "."))
    # Its day stands for the finding, so one gap is one ticket however long it lasts.
    facts = {"schedule": sid, "scan": iso(last) if last else ""}
    if not late:
        return [Finding(f"silent_schedules:scan:{sid}", "silent_schedules", "info", when + f" (`{sid}`)", line, [line], "none", "", facts)]
    return [Finding(f"silent_schedules:scan:{sid}", "silent_schedules", "slow", when + f" (`{sid}`)", line, [line], "ticket", control, facts,
                    f"`{sid}` looks for holes in what we run, and nobody has looked for longer than it may take.\n\n## Evidence\n\n- {line}"
                    "\n\n## What to do\n\n" + ("While GitHub's tick decides, read the job's newest run of `schedule.yml` there. Once the forge's tick decides, nothing starts it until its name is in `forge_schedules` in business.yml: add it, or say why it waits."
                                                if held else "Read the newest run's scan job: its digest says why the scanners did not look.")
                    + "\n\n## Done when\n\nA run of the job says that its scanners looked; the next shift doctor run clears this.", lane="coordinator", kind="ops")]


def _scan_unread(item: dict, sid: str, control: str) -> list[Finding]:
    """What a security job's newest scan did not look at, as its digest's stub says (security.py `unread_marker`): a ticket for a tool that
    did not work and for a file too large, too slow or too heavy to read whole; one its tool can't parse is only named."""
    gap = item.get("unread") if isinstance(item.get("unread"), dict) else {}
    out = []
    # One ticket while there is any gap, whatever its files: the facts name none.
    for part, action, words in (("act", "ticket", "left out"), ("said", "none", "could not parse all of")):
        lines, count = [str(x) for x in gap.get(part) or []], int(gap.get(part + "s") or 0)
        if not count:
            continue
        more = [f"and {count - len(lines)} more, in its owners' digest"] if count > len(lines) else []
        title = f"The security scan {words} {count} file(s) or tool(s) (`{sid}`)" if part == "act" else f"The security scan {words} {count} file(s) (`{sid}`)"
        evidence = [*lines, *more]
        ticket = ("", {}) if part == "said" else (
            f"`{sid}` looks for holes in what we run, and a file it does not read whole can hold one that nobody is told of.\n\n## Evidence\n\n"
            + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\nA rule that ran out of time or memory: raise the scan's limits (scripts/security_scan.py), or split the file. "
              "A tool that did not work: the scan job's log says why.\n\n## Done when\n\nA run of the job leaves none of these out; the next shift "
              "doctor run clears this.", {"lane": "coordinator", "kind": "ops"})
        out.append(Finding(f"silent_schedules:unread:{sid}:{part}", "silent_schedules", "slow" if part == "act" else "info", title, title + ".", evidence,
                           action, control if part == "act" else "", {"schedule": sid, "unread": part}, ticket[0], **ticket[1]))
    return out


LEDGERS_LOST_HOURS, LEDGERS_LOST_RUNS = 24, 3


def _ledgers_lost(health: dict, taken: datetime, control: str) -> list[Finding]:
    """Scheduled runs of the last day that ended well without some of the store's ledgers, as their digests say (quiet.py
    `lost_marker`). One finding for them all: a ticket from LEDGERS_LOST_RUNS runs on, said below that. From 24 to 27 December
    2026 11 such runs were green, each with 13 to 25 ledgers missing, and only their logs said it."""
    rows = sorted(((d["created_at"], str(item["id"]), d) for item in health.get("schedules") or [] if isinstance(item, dict) and item.get("id")
                   for d in item.get("digests") or [] if d.get("lost") and (made := parse_time(d.get("created_at")))
                   and taken - made <= timedelta(hours=LEDGERS_LOST_HOURS)), key=lambda row: row[:2], reverse=True)
    if not rows:
        return []
    title = f"{len(rows)} scheduled run{'s' if len(rows) != 1 else ''} worked without some of the ledgers"
    evidence = [f"`{sid}` at {iso(parse_time(at))}: {len(d['lost'])} missing ({', '.join(d['lost'][:4])}{', ...' if len(d['lost']) > 4 else ''}); "
                f"[its digest]({d.get('url')})" for at, sid, d in rows[:15]]
    act = len(rows) >= LEDGERS_LOST_RUNS
    return [Finding("silent_schedules:ledgers", "silent_schedules", "slow" if act else "info", title, f"{title} in the last {LEDGERS_LOST_HOURS} hours.", evidence,
                    "ticket" if act else "none", control if act else "", {"ledgers": True},
                    "Each of these runs is green, and what it said or filed was decided without lines only the session store has.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nRead the \"Fetch the ledgers\" step of one of these runs (scripts/ledgers_fetch.py): its warnings name why each "
                      "ledger was not fetched. Several runs at the same minute: the store or its broker was slow or restarting then.\n\n## Done when\n\n"
                      f"Fewer than {LEDGERS_LOST_RUNS} scheduled runs of a day lack a ledger; the next shift doctor run clears this.",
                    **({"lane": "coordinator", "kind": "ops", "ticket_title": "Scheduled runs work without some of the ledgers"} if act else {}))]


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
    new schedule is not silent.

    One held on the lab forge (`held_since`; docs/schedules.md, "Held on the
    lab forge") isn't silent either; one finding names those held for more
    than HELD_DAYS days. One tried there from GitHub's tick (`on_trial`) has its
    runs in no list at GitHub: it is named every time, and not judged."""
    out = []
    held: list = []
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
        since = parse_time(item.get("held_since"))
        if kind == "security":
            # On trial its digests are on the forge, and not read here: a night is not called missed, but one too many is a ticket as ever.
            out += _scan_age({**item, "scan_due": None} if item.get("on_trial") else item, sid, since, taken, control) + _scan_unread(item, sid, control)
        if since is not None:
            if taken - since > timedelta(days=HELD_DAYS):
                held.append(f"`{sid}` ({item.get('when')}) has been held since {iso(since)}.")
            continue
        if item.get("on_trial"):
            line = f"`{sid}` ({item.get('when')}) starts on the lab's forge, by forge-trials.yml: its runs are there, and are not judged here."
            out.append(Finding(f"silent_schedules:trial:{sid}", "silent_schedules", "info", f"A job is tried on the lab's forge (`{sid}`)", line, [line], "none", "", {"schedule": sid}))
            continue
        interval = float(item.get("interval_hours") or 24)
        limit = max(2.0, 2 * interval)
        runs = sorted((r for r in item.get("runs") or [] if parse_time(r.get("created_at"))), key=lambda r: r["created_at"], reverse=True)
        digests = sorted((d for d in item.get("digests") or [] if parse_time(d.get("created_at"))), key=lambda d: d["created_at"], reverse=True)
        first_seen = parse_time(item.get("first_seen"))
        # On the forge its records may be from before it was held: its clock is what counts there.
        if (health.get("forge") or not runs and not digests) and (first_seen is None or (taken - first_seen).total_seconds() / 3600 < limit):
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
                evidence.append(f"`{sid}` ({item.get('when')}) last ran {_run_link(_ago((taken - last_run).total_seconds() / 3600) + ' ago', runs[0])}, "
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
            if health.get("forge"):
                known_h = min(known_h, (taken - first_seen).total_seconds() / 3600)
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
                evidence.append(f"Its newest finished run {_run_link('succeeded', run)} ({run.get('created_at')}) but filed no digest: "
                                "the workflow is green while the job did nothing.")
            elif any(str(d.get("title") or "").rstrip().endswith("(failed)") for d in matched):
                problems.append("success_but_failed")
                failed = next(d for d in matched if str(d.get("title") or "").rstrip().endswith("(failed)"))
                evidence.append(f"Its newest finished run {_run_link('succeeded', run)} ({run.get('created_at')}) while its job failed: "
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
    out += _ledgers_lost(health, taken, control)
    if held:
        # One ticket for all of them, the same one as the list changes: its facts name no job.
        line = f"{len(held)} scheduled job(s) held for more than {HELD_DAYS} days: they have no version for the lab's forge yet."
        out.append(Finding("silent_schedules:held", "silent_schedules", "slow", "Scheduled jobs are still held on the lab's forge", line, [line, *held],
                           "ticket", control, {"held": True},
                           "These jobs ran on GitHub and have not run since the tick moved to the lab's forge.\n\n## Evidence\n\n" + "\n".join(f"- {h}" for h in held)
                           + "\n\n## What to do\n\nGive each one its version for the forge and add its name to `forge_schedules` in business.yml, or switch it off "
                             "(`enabled: false`) if nobody needs it.\n\n## Done when\n\nNo enabled job has been held for this long; the next shift doctor run clears this.",
                           lane="coordinator", kind="ops"))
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

# A gap between two tick runs' starts longer than this is reported
#: the heartbeat starts one every few minutes.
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


# A tick's wall time (queued behind the tick before, then run), over its last
# TICK_SLOW_RUNS finished ticks: past TICK_SLOW_MINUTES at the median, or
# TICK_SLOW_GROWTH times the median of the window's first ones.
TICK_SLOW_RUNS = 6
TICK_SLOW_MINUTES = 20.0
TICK_SLOW_GROWTH = 1.4


def check_clock_ahead(github: dict, lab: dict | None = None) -> list[Finding]:
    """Tests that will fail from a fixed date in them (docs/clock-ahead.md):
    the weekly run of every suite with the clock ahead names them, a month
    early. On 2026-12-17 the mail store's tests expired at 04:00 UTC and main
    and every branch that ran them were red. One ticket on the coordinator's
    lane, fingerprinted by the set of tests."""
    found = github.get("clock_ahead")
    tests = [str(t)[:200] for t in (found or {}).get("tests") or [] if isinstance(t, str)] if isinstance(found, dict) else []
    if not tests:
        return []
    days, count = int(found.get("days") or 0), len(tests) + int(found.get("more") or 0)
    said = f"{count} test{'s' if count != 1 else ''} will fail within {days} days from a fixed date in {'them' if count != 1 else 'it'}"
    evidence = [said + f" ([the run]({found.get('url')}), {str(found.get('at') or '')[:10]})"] + [f"`{test}`" for test in tests[:30]]
    return [Finding("clock_ahead", "clock_ahead", "slow", said, said, evidence, "ticket", str(github.get("control_repo") or ""), {"tests": sorted(tests)},
                    f"These tests pass today and fail with the clock {days} days ahead. On the day a date expires, its test fails on main and on every "
                    "branch at once, and nothing that runs it can merge.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nBuild each test's dates from the current time, or from a clock the test sets itself. Never write a newer "
                      f"fixed date: it expires too. Check: `tests/clock_ahead/suites.sh {days} OUT` names none of these (docs/clock-ahead.md).",
                    lane="coordinator")]


# What scripts/tickets_tick.py's note is titled, how far apart the two rounds are that must both have been refused (a broker
# from before a new form is replaced well within that), and how many ticks are asked for each note.
REFUSED_NOTE, REFUSED_HOURS, REFUSED_LOOK = "updates-refused", 6, 4


def check_updates_refused(github: dict, lab: dict | None = None) -> list[Finding]:
    """Comments and moves the account broker refuses round after round
    (docs/shift-doctor.md, `updates_refused`): the first word of their key
    and the broker's reason were the same REFUSED_HOURS before. Such a one
    never arrives, and nobody it is for hears of it: on 2026-12-26 four a
    round, two kinds of them since the day they were built. One ticket for
    each set of kinds."""
    found = github.get("updates_refused")
    if not isinstance(found, dict):
        return []
    kind = lambda row: (str(row.get("key") or "").split("/")[0][:40], str(row.get("why") or "")[:120])
    earlier = {kind(row) for row in found["before"]["rows"]}
    rows = [row for row in found["now"]["rows"] if kind(row) in earlier]
    if not rows:
        return []
    kinds = sorted({kind(row) for row in rows})
    named = ", ".join(sorted({f"`{word}/`" for word, _why in kinds}))
    said = f"{len(rows)} update(s) for a tracker item are refused every round and never arrive ({named})"
    evidence = [f"The newest round that told the tracker ([{str(found['now']['at'])[:16]}]({found['now']['url']})) and one at least {REFUSED_HOURS} hours before it "
                f"([{str(found['before']['at'])[:16]}]({found['before']['url']})) were refused the same kinds."]
    evidence += [f"`{str(row.get('key'))[:160]}` for item {str(row.get('item'))[:60]}: {str(row.get('why'))[:120]}" for row in rows[:12]]
    return [Finding("updates_refused:" + ",".join(word for word, _why in kinds), "updates_refused", "slow", "Updates the tracker never gets", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), {"kinds": [list(each) for each in kinds]},
                    f"{said}.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFind what the broker's parser does not take of them (`parse_plane_updates` in broker/broker.py: the key's shape first) and write "
                      "them so that it does. Where a round is to say it in a form the lab's broker does not know yet, move the lab's pin."
                      "\n\n## Done when\n\nA round posts them, and the next shift doctor run files nothing.",
                    ticket_title="Get the refused tracker updates through", lane="coordinator", kind="ops")]


def check_tick_duration(github: dict, lab: dict | None = None) -> list[Finding]:
    """Ticks that take longer and longer (docs/shift-doctor.md,
    `tick_duration`): the median wall time (created to finished) of the last
    TICK_SLOW_RUNS successful ticks against TICK_SLOW_MINUTES and against the
    median of the first ones of the window. A tick that runs past the next
    one's start makes that one wait, so ticks drift from about 18 to 30
    minutes apart while every one says "success" (2026-12-16: from 04:15 UTC
    no tick kept its answers for the next, and each Plan asked about 100 more
    runs of GitHub). Says whether the newest tick kept its answers (its
    `plan-kept` artifact), the commonest cause. One ticket a day on the
    coordinator's lane while it holds."""
    data = github.get("tick_runs")
    taken = parse_time(github.get("taken_at"))
    control = str(github.get("control_repo") or "")
    if not taken or not control or not isinstance(data, dict) or not isinstance(data.get("tick"), list):
        return []
    done = []
    for run in data["tick"]:
        if not isinstance(run, dict):
            continue
        start, end = parse_time(run.get("created_at")), parse_time(run.get("updated_at"))
        if start and end and run.get("status") == "completed" and run.get("conclusion") == "success" and end > start:
            done.append((start, minutes(start, end), run))
    done.sort(key=lambda d: d[0])
    if len(done) < 2 * TICK_SLOW_RUNS:
        return []

    def median(values):
        ordered = sorted(values)
        return ordered[len(ordered) // 2]

    recent, early = median([d[1] for d in done[-TICK_SLOW_RUNS:]]), median([d[1] for d in done[:TICK_SLOW_RUNS]])
    if recent <= TICK_SLOW_MINUTES and recent <= early * TICK_SLOW_GROWTH:
        return []
    kept = data.get("kept_answers") if isinstance(data.get("kept_answers"), dict) else {}
    said = (f"Ticks take {recent:.0f} min now (the median of the last {TICK_SLOW_RUNS}), against {early:.0f} min at the start of the last "
            f"{TICK_GAP_HOURS:.0f} h")
    evidence = [said, "A tick that runs past the next one's start makes that one wait: the wall time is the wait and the run together."]
    if kept.get("kept") is False:
        evidence.append(f"The newest tick ([{kept.get('run')}]({kept.get('url') or ''})) kept no answers for the next (no `plan-kept` artifact): "
                        "the next Plan reads everything in full. Its Plan step's log says why (\"too many to keep\").")
    elif kept.get("kept") is True:
        evidence.append("The newest tick kept its answers for the next (`plan-kept`): look at its Plan step's phases and calls instead.")
    evidence.append("Each tick's Plan step prints \"Plan cost\" and \"Plan phases\": compare the slow ones with the early ones.")
    day = taken.strftime("%Y-%m-%d")
    return [Finding(f"tick_duration:{day}", "tick_duration", "slow", "Ticks are getting slower", said, evidence, "ticket", control, {"day": day},
                    f"{said}.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFind the step that grew (the Plan step's `Plan cost` and `Plan phases`, the run's step timings) and "
                      "fix its cause: answers the tick did not keep, a read that grew with the backlog, a slow model or store call. Never by "
                      "running ticks less often.\n\n## Done when\n\nThe median tick is back under "
                      f"{TICK_SLOW_MINUTES:.0f} minutes and the next shift doctor run files nothing.",
                    ticket_title="Find why ticks got slower", lane="coordinator", kind="ops")]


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


# ------------------------------------------------------- a failing heartbeat

# 2026-12-10: a beat's own dispatch of the next one met five 500s at 17:02Z;
# the tick keeper restarted the heartbeat every 15 minutes and each restart
# failed (the events App "may not start this workflow"), and no tick
# ran for five hours; on 12-08 and 12-09 the same refusal failed 65 beats.
# Nothing here said so: `tick_gaps` reports gaps only, and the doctor runs
# when a tick plans it. Either of these is a finding that files a ticket.
BEAT_FAILS_IN_A_ROW = 2
NO_TICK_MINUTES = 30
BEAT_FAILED = ("failure", "timed_out", "startup_failure")
BEAT_IGNORED = ("cancelled", "skipped", "neutral")
_EXIT_LINE = re.compile(r"\AProcess completed with exit code [0-9]+\.?\Z")


def beat_error_line(notes: list) -> str:
    """A failed job's error line from its annotations: the first failure that
    is not the runner's own "Process completed with exit code", one line."""
    found = [" ".join(str(n.get("message") or "").split()) for n in notes if isinstance(n, dict) and n.get("annotation_level") == "failure"]
    return next((m for m in found if m and not _EXIT_LINE.match(m)), found[0] if found else "")[:300]


def explains(error) -> bool:
    """An error line that says something: not empty, and not only the
    runner's own "Process completed with exit code" (control#6468)."""
    line = " ".join(str(error or "").split())
    return bool(line) and not _EXIT_LINE.match(line)


def check_heartbeat_failing(github: dict, lab: dict | None = None) -> list[Finding]:
    """The heartbeat chain failing (docs/shift-doctor.md, `heartbeat_failing`):
    BEAT_FAILS_IN_A_ROW or more of heartbeat.yml's newest finished runs failed
    in a row (cancelled ones, a restart behind a live chain, neither break nor
    make a streak), or no tick run completed in NO_TICK_MINUTES. One finding,
    `block`, that files a ticket with the failing step and its error line."""
    data = github.get("tick_runs")
    taken = parse_time(github.get("taken_at"))
    control = github.get("control_repo") or ""
    if not taken or not control or not isinstance(data, dict) or not isinstance(data.get("heartbeat"), list) or not isinstance(data.get("tick"), list):
        return []

    def finished(runs) -> list:
        done = [r for r in runs if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") not in BEAT_IGNORED
                and parse_time(r.get("created_at"))]
        return sorted(done, key=lambda r: parse_time(r["created_at"]), reverse=True)

    beats = finished(data["heartbeat"])
    streak = []
    for run in beats:
        if run.get("conclusion") not in BEAT_FAILED:
            break
        streak.append(run)
    ticks = [r for r in finished(data["tick"]) if r.get("conclusion") == "success"]
    last_tick = max((parse_time(r.get("updated_at")) or parse_time(r.get("created_at")) for r in ticks), default=None)
    quiet = minutes(last_tick, taken) if last_tick else None
    # A business with no ticks at all in the day read and no failed beat (a lab not started yet) is not this finding.
    stale = (quiet is not None and quiet > NO_TICK_MINUTES) or (last_tick is None and bool(streak))
    if len(streak) < BEAT_FAILS_IN_A_ROW and not stale:
        return []
    failed = data.get("heartbeat_failed") if isinstance(data.get("heartbeat_failed"), dict) else {}
    step = " / ".join(x for x in (str(failed.get("job") or ""), str(failed.get("step") or "")) if x)
    error = str(failed.get("error") or "")
    parts = []
    if len(streak) >= BEAT_FAILS_IN_A_ROW:
        parts.append(f"{len(streak)} heartbeat runs failed in a row since {iso(parse_time(streak[-1]['created_at']))}")
    if stale:
        parts.append(f"no tick completed for {quiet:.0f} min" if quiet is not None else "no tick completed in the last day")
    line = "; ".join(parts) + (f". Failing step: {step}" if step else "") + (f": {error}" if error else ".")
    if failed.get("not_known"):
        line += " Why is not known yet on the forge (its log could not be read there)."
    first = streak[-1] if streak else None
    newest = streak[0] if streak else None
    evidence = [line] + ([f"The newest failed beat: {newest.get('url')}"] if newest and newest.get("url") else [])
    body = ("The heartbeat chain is what starts the tick, so while it fails no ghost starts and nothing is dispatched.\n\n## Evidence\n\n"
            + "".join(f"- {e}\n" for e in evidence)
            + "\n## What to do\n\n"
            "- The tick keeper in the lab starts `heartbeat.yml` again by itself when no tick has started for 15 minutes "
            "(docs/events.md, \"The tick keeper\"). If its restarts fail too, the failing step above says why: fix that.\n"
            "- To restart the chain by hand once it is fixed: `gh workflow run heartbeat.yml`.\n\n"
            "## Done when\n\nA heartbeat run succeeds and a tick completes after it.")
    # Keyed by the streak's first failure (or the last tick), so one outage is one ticket and the next is another.
    anchor = str(first.get("id")) if first else (iso(last_tick) if last_tick else "none")
    held = [t for t in github.get("planner_watch_tickets") or [] if isinstance(t, dict) and isinstance(t.get("number"), int)]
    if held:
        # The planner watch filed this stop first (`planner_stopped`): one ticket per stop. It closes when the planner runs again.
        said = f"The planner watch holds this stop's ticket, [#{held[0]['number']}]({held[0].get('url')}): no second one is filed."
        return [Finding(f"heartbeat_failing:{anchor}", "heartbeat_failing", "block", "The heartbeat is failing: no ticks", line, evidence + [said], "none", "",
                        {"since": anchor, "step": step, "error": error[:160], "held_by": held[0]["number"]})]
    return [Finding(f"heartbeat_failing:{anchor}", "heartbeat_failing", "block", "The heartbeat is failing: no ticks", line, evidence, "ticket", control,
                    {"since": anchor, "step": step, "error": error[:160]}, body,
                    ticket_title=("The heartbeat fails, so the tick has stopped" + (f": {error[:80]}" if error else "")), lane="coordinator", kind="ops")]


# --------------------------------------------------- a Status feed gone stale

# 2026-12-14: from 15:16Z no tick updated the Status issue or mirrored its feed
# into the lab: "Update the Status issue" warned `KeyError: 'repo'` (a schedule's
# run beside a working card, agentlib/feed.py `finished_run`) or `RateLimited`,
# and the step is a warning by design, so every tick stayed green while the
# board and `flow` showed a feed hours old (13 cards "Workflow status
# unavailable"). Nothing said so: the doctor read the same stale feed.
STATUS_STALE_MINUTES = 45
STATUS_STALE_TICKS = 2
# The tick writes the issue at least every 55 minutes (feed.REFRESH) and takes
# up to a quarter of an hour.
STATUS_ISSUE_STALE_MINUTES = 120


def _good_ticks_after(github: dict, made: datetime | None) -> list:
    """The tick runs that finished successfully after `made` (every one of
    the day without it), newest first."""
    data = github.get("tick_runs")
    ticks = data.get("tick") if isinstance(data, dict) else None
    return sorted((r for r in ticks if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") == "success"
                   and (made is None or (parse_time(r.get("created_at")) or made) > made)),
                  key=lambda r: str(r.get("created_at")), reverse=True) if isinstance(ticks, list) else []


def check_status_stale(github: dict, lab: dict | None = None) -> list[Finding]:
    """The tick's status feed gone stale (docs/shift-doctor.md, `status_stale`):
    the newest feed a tick kept is older than STATUS_STALE_MINUTES, or no tick
    kept one, while STATUS_STALE_TICKS or more tick runs finished successfully
    after it, so the step that builds it fails (it warns, it never fails the
    tick). And the Status issue by itself: the feed is fresh and the issue,
    which a tick rewrites at least once an hour, still shows one older than
    STATUS_ISSUE_STALE_MINUTES, so GitHub does not take the issue. One ticket
    a stale spell, keyed by the feed's (or the issue's) time."""
    taken = parse_time(github.get("taken_at"))
    made = parse_time(github.get("status_generated_at"))
    control = str(github.get("control_repo") or "")
    if not taken or not control:
        return []
    if made is None and not github.get("status_unread"):
        return []                      # no tick yet, or nothing said: nothing to compare
    after = _good_ticks_after(github, made)
    age = minutes(made, taken) if made else None
    if age is not None and age <= STATUS_STALE_MINUTES:
        return _status_issue_stale(github, taken, made, control)
    if len(after) < STATUS_STALE_TICKS:
        return []                      # no ticks to blame: `tick_gaps` and `heartbeat_failing` say why
    newest = after[0]
    line = ((f"The newest status feed a tick kept was made at {iso(made)}, {age:.0f} min before {iso(taken)}; {len(after)} tick runs finished "
             "successfully since and none kept a newer one.") if made else
            (f"The tick's status feed could not be read at {iso(taken)}: {str(github.get('status_unread'))[:200]}. {len(after)} tick runs finished "
             "successfully in the last day."))
    evidence = [line, f"The newest of those ticks: {newest.get('url') or newest.get('id')}",
                "Its step \"Update the Status issue\" says why in a warning line (\"the Status issue was not updated: ...\"), or \"Keep what the "
                "session store needs\" and the upload after it do; \"Mirror the status feed into the lab\" then says \"this tick left no status "
                "feed to mirror\"."]
    body = ("The tick's status feed is what the Command Center, `flow` and this doctor read. While it is stale, every card shows "
            "where it stood at the feed's time, and the doctor's own flow checks read the same old feed, or none.\n\n## Evidence\n\n"
            + "".join(f"- {e}\n" for e in evidence)
            + "\n## What to do\n\nRead the warning in the newest tick's \"Update the Status issue\" step. An exception (a `KeyError`, a "
              "`TypeError`) is a bug in scripts/agentlib/feed.py: reproduce it with that tick's `cycle-plan` artifact and fix it with a "
              "test. `RateLimited` means the App's GitHub allowance ran out before the feed was built: that is `github_cost`'s.\n\n"
              "## Done when\n\nA tick keeps a feed again (its `sessions-input` artifact says \"with the feed\") and the next shift "
              "doctor run files nothing here.")
    since = iso(made) if made else f"unread-{iso(taken)[:10]}"
    return [Finding(f"status_stale:{since}", "status_stale", "block",
                    f"The Status feed is {age:.0f} min old while ticks run" if made else "No tick's status feed can be read", line, evidence,
                    "ticket", control, {"since": since}, body,
                    ticket_title="The tick no longer updates the Status feed, so the board shows old cards", lane="coordinator", kind="ops")]


def _status_issue_stale(github: dict, taken: datetime, made: datetime, control: str) -> list[Finding]:
    """The fresh feed's other half: the Status issue itself is not written."""
    shown = parse_time(github.get("status_issue_at"))
    if shown is None or minutes(shown, taken) <= STATUS_ISSUE_STALE_MINUTES:
        return []
    after = _good_ticks_after(github, shown)
    if len(after) < STATUS_STALE_TICKS:
        return []
    line = (f"The Status issue still shows the feed of {iso(shown)}, {minutes(shown, taken):.0f} min before {iso(taken)}, while the ticks go on "
            f"building feeds (the newest of {iso(made)}): GitHub does not take the issue's update.")
    evidence = [line, f"The newest tick's step \"Update the Status issue\" says what GitHub answered: {after[0].get('url') or after[0].get('id')}"]
    return [Finding(f"status_stale:issue:{iso(shown)}", "status_stale", "slow", "The Status issue is no longer updated", line, evidence, "ticket", control,
                    {"since": iso(shown)},
                    "Nothing but people reads the Status issue: the Command Center, VECTOR and this doctor read the tick's whole feed, which is "
                    "fresh.\n\n## Evidence\n\n" + "".join(f"- {e}\n" for e in evidence)
                    + "\n## What to do\n\nRead that step's warning. A 422 \"body is too long\" means agentlib/feedtext.py `render_summary` no longer "
                      "holds the body to feed.STATUS_BODY_LIMIT; a 403 or 5xx is GitHub's.\n\n"
                      "## Done when\n\nThe issue's \"as of\" moves again and the next shift doctor run files nothing here.",
                    ticket_title="GitHub no longer takes the tick's update of the Status issue", lane="lead", kind="ops")]


# ------------------------------------------ documents near what GitHub takes

# 2026-12-17: the Status issue's body was 70,079 characters, over the 60,000
# the tick holds it to and the 65,536 GitHub names, and this doctor's own issue
# 106,122; nothing had said either was growing. (GitHub took both: it has
# refused a new issue at 65,536, and let these two be edited past it. Nothing
# promises that, so every body is held against the number it names.)
DOC_BODY_CHARS = 65536
DOC_COMMENTS = 2500            # "Commenting is disabled on issues with more than 2500 comments"
DOC_WARN = 0.8
# A ledger goes on in a new issue of the same title at this many lines
# (agentlib/ledgerwrite.py WRITE_LIMIT); a few writers already holding the old
# one may pass it. Well past it, the move did not happen.
LEDGER_MOVES_AT = 2400
LEDGER_SLACK = 50
_LEDGER_MONTH = re.compile(r" 20[0-9]{2}-[0-9]{2}$")
DOC_DAYS = 8                   # the days of sizes kept, for the growth


def _doc_size(doc: dict) -> tuple[int, int, str]:
    """(size, limit, unit) of the measure of a document nearest its limit."""
    from .feed import FILE_FEED_BYTES, MIRROR_FEED_BYTES
    if isinstance(doc.get("feed_bytes"), int):
        return max([(doc["feed_bytes"], FILE_FEED_BYTES, "bytes"), (int(doc.get("mirror_bytes") or 0), MIRROR_FEED_BYTES, "bytes in the lab's copy")],
                   key=lambda s: s[0] / s[1])
    sizes = [(int(doc.get("body_chars") or 0), DOC_BODY_CHARS, "characters"), (int(doc.get("comments") or 0), DOC_COMMENTS, "comments")]
    return max(sizes, key=lambda s: s[0] / s[1])


def document_sizes(documents: list, before: dict | None, now: datetime) -> dict:
    """The doctor's memory for the growth: for each document over half its
    limit, its size once a day ({number: [[day, size, unit], ...]}, the last
    DOC_DAYS days), today's being this run's. The rest are forgotten."""
    out, day = {}, iso(now)[:10]
    for doc in documents or []:
        size, limit, unit = _doc_size(doc)
        if size < limit / 2 or (unit == "comments" and _LEDGER_MONTH.search(str(doc.get("title") or ""))):
            continue                   # (a ledger's growth is its lines over its age)
        kept = (before or {}).get(str(doc["number"]))
        kept = [e for e in kept if isinstance(e, list) and len(e) == 3 and e[0] != day and e[2] == unit] if isinstance(kept, list) else []
        out[str(doc["number"])] = (kept + [[day, size, unit]])[-DOC_DAYS:]
    return out


def check_github_documents(github: dict, lab: dict | None = None) -> list[Finding]:
    """A document the system keeps on GitHub is at 80% of what it may hold
    (docs/shift-doctor.md, `github_documents`): a state issue's body (65,536
    characters), its comments (2,500), the tick's status feed
    (feed.FILE_FEED_BYTES, or feed.MIRROR_FEED_BYTES for the lab's copy,
    past which its lists are cut; with its three largest parts). Each with its size
    and how much it grows a day. A ledger goes on in a new issue by itself
    at 2,400 lines, so a full one is a line of the report, and a ticket only
    when it went well past that. One ticket per document while it holds."""
    documents = [d for d in github.get("kept_documents") or [] if isinstance(d, dict) and isinstance(d.get("number"), int)]
    newest = {}                        # a full ledger issue with a newer one is history, however full
    for doc in documents:
        newest[str(doc.get("title"))] = max(doc["number"], newest.get(str(doc.get("title")), 0))
    taken, control = parse_time(github.get("taken_at")), str(github.get("control_repo") or "")
    if not taken or not control:
        return []
    out, ledgers = [], {}
    for doc in documents:
        size, limit, unit = _doc_size(doc)
        title = str(doc.get("title") or f"#{doc['number']}")
        rolls = unit == "comments" and bool(_LEDGER_MONTH.search(title))
        if rolls:
            ledgers.setdefault(title, []).append(doc)
        if size < DOC_WARN * limit or (rolls and (size <= LEDGER_MOVES_AT + LEDGER_SLACK or doc["number"] < newest[title])):
            continue
        kept = [e for e in (github.get("doc_sizes") or {}).get(str(doc["number"])) or [] if e[2] == unit]
        days = (parse_time(f"{kept[-1][0]}T00:00:00Z") - parse_time(f"{kept[0][0]}T00:00:00Z")).days if len(kept) > 1 else 0
        grows = f"{(kept[-1][1] - kept[0][1]) / days:+,.0f} {unit} a day over the last {days} day(s)" if days else "its growth a day is known from tomorrow on"
        where = f"{title}" + (f" (#{doc['number']})" if doc["number"] else "")
        line = f"{where} is at {size:,} of {limit:,} {unit} ({100 * size / limit:.0f}%); {grows}."
        parts = [f"`{name}` {n:,}" for name, n in doc.get("parts") or []]
        evidence = [line] + ([f"Its largest parts, in bytes: {', '.join(parts)}."] if parts else []) + ([str(doc["url"])] if doc.get("url") else [])
        out.append(Finding(f"github_documents:{doc['number']}", "github_documents", "block" if size >= limit else "slow",
                           f"{title} is near what it may hold" if size < limit else f"{title} is over what it may hold", line, evidence, "ticket", control,
                           {"document": title, "unit": unit},
                           "The shift doctor found a document we keep on GitHub that is close to its limit, or past it. A body GitHub refuses is "
                           "not written at all, and whoever reads it then reads an old one.\n\n## Evidence\n\n" + "".join(f"- {e}\n" for e in evidence)
                           + "\n## What to do\n\nMake it smaller for good, not shorter for now: a page for people becomes a summary with a link, as the "
                             "Status issue did (agentlib/feedtext.py `render_summary`); state something reads moves to the session store or to a run's "
                             "artifact. Never cut what a check reads without moving the check first.\n\n"
                             f"## Done when\n\n{title} is under {DOC_WARN:.0%} of {limit:,} {unit}, and this ticket closes itself.",
                           ticket_title=f"Make '{title}' smaller before GitHub refuses it", lane="lead", kind="ops"))
    out += _status_summary_cut(github.get("status_summary"), control)
    rows = []
    for title, shards in sorted(ledgers.items()):
        last = max(shards, key=lambda d: d["number"])
        full = int(last.get("comments") or 0)
        started = min((parse_time(d.get("created_at")) for d in shards if parse_time(d.get("created_at"))), default=None)
        if full < DOC_WARN * DOC_COMMENTS or started is None or taken - started > timedelta(days=62):
            continue
        lines = sum(int(d.get("comments") or 0) for d in shards)
        rows.append(f"{title} (#{last['number']}): {full:,} of {DOC_COMMENTS:,} comments ({100 * full / DOC_COMMENTS:.0f}%), about "
                    f"{lines / max(1.0, (taken - started).total_seconds() / 86400):,.0f} lines a day; it goes on in a new issue at {LEDGER_MOVES_AT:,}.")
    if rows:
        out.append(Finding("github_documents:ledgers", "github_documents", "info", "Ledgers about to go on in a new issue", rows[0], rows, "none", "",
                           {"ledgers": [r.split(" (#")[0] for r in rows]}))
    return out


def _status_summary_cut(fit, control: str) -> list[Finding]:
    """The Status issue's own limit (feed.STATUS_BODY_LIMIT), not GitHub's:
    its summary passed it even with one card a list, so its text was cut at
    a line's end and whole sections may be gone (control#4693: on 2026-12-17
    the issue showed one card a list and still did not fit, and nothing
    said so). Made from the tick's feed by the collector (`status_summary`)."""
    if not isinstance(fit, dict) or fit.get("cut") is not True or not isinstance(fit.get("chars"), int) or not isinstance(fit.get("limit"), int):
        return []
    dropped = [str(d)[:80] for d in fit.get("dropped") or [] if isinstance(d, str)][:10]
    lost = fit["lost"] if isinstance(fit.get("lost"), int) and not isinstance(fit.get("lost"), bool) and fit["lost"] > 0 else 0
    line = (f"The Status issue's summary was {fit['chars']:,} characters with one card a list, over its own limit of {fit['limit']:,} "
            f"({100 * fit['chars'] / fit['limit']:.0f}%), so its text was cut at a line's end"
            + (f": {lost:,} of its lines are not shown" if lost else "")
            + (f"; these sections are not shown at all: {', '.join(dropped)}." if dropped else "."))
    evidence = [line, "From the tick's newest status feed, as agentlib/feedtext.py `summary_fit` makes the body (feed.status_fit)."]
    return [Finding("github_documents:status_summary", "github_documents", "slow", "The Status issue passed its limit after its last cut", line, evidence,
                    "ticket", control, {"document": "Status", "unit": "summary cut"},
                    "The Status issue's summary (what needs the owner, what is worked on, the warnings) did not fit its own limit even with "
                    "one card a list, so the tick cut its text at a line's end. GitHub still takes it, but cards and whole sections at its end "
                    "are gone from what the owner reads, with nothing on the page saying so.\n\n## Evidence\n\n"
                    + "".join(f"- {e}\n" for e in evidence)
                    + "\n## What to do\n\nFind the row that grew (a headline, a ready-tickets line, a reason or a title past its cap) and cap "
                      "it in agentlib/feedtext.py; never raise feed.STATUS_BODY_LIMIT past a quarter of the 65,536 GitHub names.\n\n"
                      "## Done when\n\nThe tick's feed makes a summary that fits with one card a list or more, and this ticket closes itself.",
                    ticket_title="Make the Status issue fit again: it passed its limit after its last cut", lane="lead", kind="ops")]


# ------------------------------------------------------- a stopped planner

# 2026-12-01: the sandbox company's planner had not finished a cycle since
# 22:37 Pacific the night before, and its wake-up job had failed three times
# in a row; nothing said so (ticket 428, control#2301). A planner that has
# stopped looks exactly like a company with no work. The limit is each
# company's own: `limits.planner_stopped_cycles` missed cycles of
# `limits.tick_minutes` (business.yml; 3 of 10 minutes unless it says).
# Each part: (its workflow, its name in words, what it last did).
PLANNER_PARTS = {"tick": ("tick.yml", "the planner (the tick)", "finished a cycle"),
                 "heartbeat": ("heartbeat.yml", "the wake-up job (the heartbeat)", "succeeded")}
# What the parts are called in a finding's facts and in the stop's title.
_PART_WORD = {"tick": "planner", "heartbeat": "wakeup"}
# The planner watch's ticket (scripts/planner_watch.py): its own issue in the
# control repository, written by the workflow's token, with this mark in its
# body. One planner stop is one ticket, whichever files it first: the doctor's
# `heartbeat_failing` files none while one of these is open, and the watch
# files none while the doctor's state holds a `heartbeat_failing` ticket it
# can look at (not one on the lab's forge: scripts/planner_watch.py `at_github`).
PLANNER_WATCH_MARK = "<!-- planner-watch fp="


def planner_watch_tickets(issues) -> list:
    """The planner watch's open tickets among `issues` (GitHub's issue list):
    [{number, url}], oldest first."""
    found = [i for i in issues or [] if isinstance(i, dict) and "pull_request" not in i and (i.get("user") or {}).get("login") == ACTIONS_BOT
             and PLANNER_WATCH_MARK in str(i.get("body") or "") and i.get("state", "open") == "open" and isinstance(i.get("number"), int)]
    return [{"number": i["number"], "url": str(i.get("html_url") or "")[:300]} for i in sorted(found, key=lambda i: i["number"])]


def _last_ok(runs, history) -> tuple | None:
    """A part's last success by when it finished: the latest completion among
    the day's successful runs and, on a manual run (`doctor.py local`), the
    one its whole success history holds (`planner.history`), whichever is
    later. (completed, {url}) or None."""
    found = [((parse_time(r.get("updated_at")) or parse_time(r.get("created_at"))), {"url": r.get("url")})
             for r in runs if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") == "success"]
    older = (history or {}).get("last_ok") if isinstance(history, dict) else None
    if isinstance(older, dict) and parse_time(older.get("at")):
        found.append((parse_time(older["at"]), {"url": older.get("url")}))
    found = [pair for pair in found if pair[0]]
    return max(found, default=None, key=lambda pair: pair[0])


def _part_status(name: str, runs, flow: dict, limit: float, taken: datetime, window_from: datetime | None, history: dict | None = None) -> dict:
    """One part's state: `paused` (a person switched its workflow off), `off`
    (the wake-up job: every run of the day skipped, so none is set up here),
    `unread`, `running` or `stopped`, with when it last did its work, since
    when its clock counts, and its newest run. `history` is the part's whole
    success history as a manual run reads it ({read, last_ok: {at, url}});
    None when not read (every scheduled run)."""
    state = str((flow or {}).get("state") or "")
    history = history if isinstance(history, dict) else None
    out = {"part": name, "workflow": PLANNER_PARTS[name][0], "state": "", "last_ok": None, "since": None, "minutes": None, "newest": None,
           "pause_end": None, "workflow_state": state, "history_read": history is not None}
    listed = [r for r in runs if isinstance(r, dict) and parse_time(r.get("created_at"))] if isinstance(runs, list) else []
    # The same latest-completion comparison whether the part is paused or not.
    last_ok = _last_ok(listed, history)
    if last_ok:
        out.update({"last_ok": iso(last_ok[0]), "last_ok_url": last_ok[1].get("url")})
    if state == "disabled_manually":
        out["state"] = "paused"
        return out
    if not isinstance(runs, list):
        out["state"] = "unread"
        return out
    runs = listed
    if name == "heartbeat" and runs and all(r.get("status") == "completed" and r.get("conclusion") == "skipped" for r in runs):
        # Every beat skipped: no timer pool (`AGENT_TIMER`) runs it here, so
        # the planner's own schedule and events start the ticks; only the
        # planner is judged.
        out["state"] = "off"
        return out
    # A skipped run is the kill switch (or the switch of the tick's own
    # schedule, `AGENT_TICK_CRON`, for a scheduled tick, which is no pause):
    # the clock counts from the newest one, so a company switched on again
    # is not stopped for the hours it was off.
    skipped = [parse_time(r.get("created_at")) for r in runs if r.get("status") == "completed" and r.get("conclusion") == "skipped"
               and (name == "heartbeat" or r.get("event") != "schedule")]
    pause_end = max(skipped, default=None)
    since = max([t for t in (last_ok[0] if last_ok else None, pause_end) if t], default=None)
    newest = max(runs, key=lambda r: parse_time(r["created_at"]), default=None)
    out.update({"pause_end": iso(pause_end) if pause_end and (not last_ok or pause_end > last_ok[0]) else None,
                "newest": {k: newest.get(k) for k in ("created_at", "status", "conclusion", "url")} if newest else None})
    counted_from = since or window_from
    out["since"] = iso(since) if since else None
    out["minutes"] = round(minutes(counted_from, taken)) if counted_from else None
    out["state"] = "stopped" if counted_from is None or minutes(counted_from, taken) > limit else "running"
    return out


def _when_line(status: dict, taken: datetime, window_from: datetime | None) -> str:
    """When one part last did its work, in words."""
    _flow, words, did = PLANNER_PARTS[status["part"]]
    words = words[0].upper() + words[1:]
    last = parse_time(status.get("last_ok"))
    if status["state"] == "paused":
        return (f"{words} is paused: `{status['workflow']}` is switched off by a person"
                + (f"; it last {did} at {iso(last)} ({minutes(last, taken):.0f} min ago)." if last else
                   f"; it has never {did}, as far back as GitHub lists its runs." if status.get("history_read") else "."))
    if status["state"] == "off":
        return (f"{words} does not run here: every run of `{status['workflow']}` in the last day was skipped (no timer pool, `AGENT_TIMER`)"
                + (f"; it last {did} at {iso(last)} ({minutes(last, taken):.0f} min ago)." if last else "."))
    if status["state"] == "unread":
        # The day's runs could not be read (a problem line of the run says
        # why); a manual run's success history may still say when it last
        # did its work, so that is kept, never judged.
        return (f"{words}: its runs of the last day could not be read"
                + (f"; it last {did} at {iso(last)} ({minutes(last, taken):.0f} min ago)." if last else "."))
    said = (f"{words} last {did} at {iso(last)} ({minutes(last, taken):.0f} min ago)" if last else
            f"{words} has never {did}, as far back as GitHub lists its runs" if status.get("history_read") else
            f"{words} has not {did} since {iso(window_from)}, as far back as was read" if window_from else f"{words} has not {did} in the runs read")
    if status.get("pause_end"):
        said += f"; its newest run was skipped at {status['pause_end']} (switched off then), so its clock counts from there"
    return said + "."


def planner_status(github: dict) -> dict | None:
    """What `check_planner_stopped` decides, and the company's report line:
    {state: running | paused | stopped | unread, parts: {tick, heartbeat},
    stopped: [part], paused: [why], limit, cycles, cycle, line}. None
    without the runs' collection or the control repository."""
    taken = parse_time(github.get("taken_at"))
    control = github.get("control_repo") or ""
    runs = github.get("tick_runs")
    planner = github.get("planner")
    if not taken or not control or not isinstance(planner, dict) or not planner:
        return None
    runs = runs if isinstance(runs, dict) else {}
    cycle = int(planner.get("cycle_minutes") or 10)
    cycles = int(planner.get("limit_cycles") or 3)
    limit = float(cycle * cycles)
    window_from = parse_time(runs.get("from"))
    flows = planner.get("workflows") if isinstance(planner.get("workflows"), dict) else {}
    history = planner.get("history") if isinstance(planner.get("history"), dict) else {}
    parts = {name: _part_status(name, runs.get(name), flows.get(name) or {}, limit, taken, window_from, history.get(name)) for name in PLANNER_PARTS}
    paused = []
    if str(planner.get("enabled") or "") not in ("", "true"):
        paused.append("the kill switch is off (`AGENTS_ENABLED` is not `true`)")
    if parts["tick"]["state"] == "paused":
        paused.append("`tick.yml` is switched off by a person")
    # The wake-up job alone switched off by a person is paused, not stopped:
    # the planner's own schedule and events still start ticks, and the
    # planner is judged on them.
    stopped = [] if paused else [name for name, status in parts.items() if status["state"] == "stopped"]
    if paused:
        state = "paused"
    elif stopped:
        state = "stopped"
    elif all(status["state"] == "unread" for status in parts.values()):
        state = "unread"
    else:
        state = "running"
    rule = f"the limit is {cycles * cycle} min: {cycles} missed cycles of {cycle} min, set by `limits.planner_stopped_cycles` and `limits.tick_minutes`"
    line = " ".join(_when_line(parts[name], taken, window_from) for name in PLANNER_PARTS)
    if paused:
        line = "The company is paused, not broken: " + "; ".join(paused) + ". " + line
    return {"state": state, "parts": parts, "stopped": stopped, "paused": paused, "limit": limit, "cycles": cycles, "cycle": cycle,
            "line": f"{line} ({rule}.)", "taken": iso(taken)}


def _failure_line(failed) -> str:
    """A part's last error, from its newest failed run in the runs read. A
    manual run's search before the day (scripts/doctor.py `search_errors`,
    control#6468) adds an older run's error line: `earlier` on the day's
    newest failed run when it left none, or the run itself (marked
    `earlier`) when no run failed in the day."""
    if not isinstance(failed, dict) or not failed.get("id"):
        return "No run of it failed in the runs read (the last day's): its runs stopped starting, or never finish."
    if failed.get("earlier") is True:
        return ("No run of it failed in the last day. " + _earlier_line(failed))
    earlier = failed.get("earlier") if isinstance(failed.get("earlier"), dict) else None
    line = _newest_failure_line(failed)
    return f"{line} {_earlier_line(earlier)}" if earlier else line


def _earlier_line(failed: dict) -> str:
    """An older failed run's error line, found by a manual run's search."""
    where = " / ".join(x for x in (str(failed.get("job") or ""), str(failed.get("step") or "")) if x)
    error = " ".join(str(failed.get("error") or "").split())[:300]
    at = f" at {failed['at']}" if failed.get("at") else ""
    link = f" ([the run]({failed['url']}))" if failed.get("url") else ""
    return f"Its latest error line, from an earlier failed run{at}{link}" + (f" in {where}" if where else "") + f": {error}"


def _newest_failure_line(failed: dict) -> str:
    """The day's newest failed run, as the scheduled doctor reads it."""
    where = " / ".join(x for x in (str(failed.get("job") or ""), str(failed.get("step") or "")) if x)
    error = " ".join(str(failed.get("error") or "").split())[:300]
    at = f" at {failed['at']}" if failed.get("at") else ""
    link = f" ([the run]({failed['url']}))" if failed.get("url") else ""
    if failed.get("not_known"):
        return f"Its newest failed run{at}{link} failed; why is not known yet on the forge (its log could not be read there)."
    if failed.get("conclusion") == "startup_failure" and not where:
        return f"Its newest failed run{at}{link} never started (`startup_failure`): GitHub refused the workflow file or its start."
    return f"Its newest failed run{at}{link} failed" + (f" in {where}" if where else "") + (f": {error}" if error else ", with no error line.")


def check_planner_stopped(github: dict, lab: dict | None = None) -> list[Finding]:
    """A company's planner that has stopped (docs/shift-doctor.md,
    `planner_stopped`): when the planner (tick.yml) last finished
    a cycle and when its wake-up job (heartbeat.yml) last succeeded, against
    the company's own limit (`limits.planner_stopped_cycles` missed cycles of
    `limits.tick_minutes`). One finding always: `planner_stopped:status`
    (info: running, or paused when the kill switch is off or a person switched
    tick.yml off), or `planner_stopped:stopped` (block) naming which of the
    two stopped, since when, and each one's last error line. The stop clears
    itself when the planner runs again. Report only here: the planner watch
    (`.github/workflows/planner-watch.yml`, scripts/planner_watch.py) runs
    the same check on its own schedule, so it also runs when the planner
    does not, and files and closes the stop's one ticket."""
    status = planner_status(github)
    if status is None:
        return []
    if status["state"] == "unread":
        # Neither part's day could be read: nothing is judged. A manual run
        # that still read a last success from the history says it, as info.
        if not any(part.get("last_ok") for part in status["parts"].values()):
            return []
        return [Finding("planner_stopped:unread", "planner_stopped", "info", "The planner's runs of the last day could not be read",
                        status["line"], [status["line"]], "none", "", {"state": "unread"})]
    control = github.get("control_repo") or ""
    if status["state"] != "stopped":
        title = "The planner is paused" if status["state"] == "paused" else "The planner runs"
        return [Finding("planner_stopped:status", "planner_stopped", "info", title, status["line"], [status["line"]], "none", "",
                        {"state": status["state"], "paused": status["paused"]})]
    taken = parse_time(status["taken"])
    planner = github.get("planner") or {}
    failed = planner.get("failed") if isinstance(planner.get("failed"), dict) else {}
    names = [PLANNER_PARTS[name][1] for name in status["stopped"]]
    if len(names) == 2:
        title = "The planner and its wake-up job have stopped"
    elif status["stopped"] == ["tick"]:
        title = "The planner has stopped"
    else:
        title = "The planner's wake-up job has stopped"
    evidence, errors = [], []
    for name in status["stopped"]:
        part = status["parts"][name]
        flow, words, did = PLANNER_PARTS[name]
        newest = part.get("newest") or {}
        said = (f"{words[0].upper() + words[1:]} (`{flow}`) has not {did} for {part['minutes']} min, over the limit of {status['limit']:.0f} min"
                + (f": its last success was [at {part['last_ok']}]({part['last_ok_url']})" if part.get("last_ok") and part.get("last_ok_url") else
                   f": its last success was at {part['last_ok']}" if part.get("last_ok") else
                   ": it has never succeeded, as far back as GitHub lists its runs" if part.get("history_read") else ": no success in the runs read")
                + (f"; its newest run, [started {newest.get('created_at')}]({newest.get('url')}), is {newest.get('conclusion') or newest.get('status')}"
                   if newest.get("created_at") else "; no run of it in the last day")
                + (f". {_failure_line(failed.get(name))}"))
        evidence.append(said)
        errors.append(_failure_line(failed.get(name)))
    for name in PLANNER_PARTS:
        if name not in status["stopped"]:
            evidence.append(_when_line(status["parts"][name], taken, parse_time((github.get("tick_runs") or {}).get("from"))))
    longest = max(status["parts"][name]["minutes"] or 0 for name in status["stopped"])
    which = " and ".join(names)
    summary = (f"{which[0].upper() + which[1:]} stopped: {longest} min, over the limit of {status['limit']:.0f} min "
               f"({status['cycles']} missed cycles of {status['cycle']} min). " + " ".join(errors))
    body = (f"{which[0].upper() + which[1:]} stopped. While the planner does not finish its cycles no work starts, no review is "
            "dispatched and no scheduled job runs, and from outside the company looks like one with no work.\n\n## Evidence\n\n"
            + "".join(f"- {line}\n" for line in evidence)
            + f"\nThe limit is this company's own: `limits.planner_stopped_cycles` ({status['cycles']}) missed cycles of `limits.tick_minutes` "
            f"({status['cycle']} min) in business.yml.\n\n## What to do\n\n"
            "- The error line above says where it fails: fix that first. A failing tick's step is in the tick's run; a failing beat's in the heartbeat's.\n"
            "- With the cause fixed, start the chain again: `gh workflow run heartbeat.yml` (it starts the tick). The tick keeper in the lab "
            "restarts it by itself when it is switched on for this company (docs/events.md, \"The tick keeper\").\n"
            "- To pause the company on purpose instead, switch `tick.yml` off in the Actions tab or set `AGENTS_ENABLED` to anything but "
            "`true`: the watch then shows it as paused and closes this ticket.\n\n"
            "## Done when\n\nThe planner finishes a cycle (and the wake-up job succeeds) within the limit again. The planner watch then closes "
            "this ticket by itself.")
    since = {_PART_WORD[name]: status["parts"][name]["since"] for name in status["stopped"]}
    return [Finding("planner_stopped:stopped", "planner_stopped", "block", title, summary, evidence, "none", control,
                    {"stopped": sorted(_PART_WORD[name] for name in status["stopped"]), "since": since}, body,
                    ticket_title=f"{title}: nothing for {longest} min", lane="coordinator", kind="ops")]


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


# control#439 began writing `model=` on the gate's ledger line at this moment; a gate line from before it names no
# model because none was written then, and the gate was GPT.
GATE_MODEL_SINCE = "2026-12-01T07:49:00Z"


def check_same_family(github: dict, lab: dict | None = None) -> list[Finding]:
    """A merged pull request whose writer and every passing reviewer are of
    the same model family (docs/how-it-works.md, "Which model writes"): the
    run ledger's family for the writer; for each passing verdict of its
    merged commit, the gate's model's family when its line names it. A
    second review whose line names no model is Claude's, and review.py asks
    it only after a gate of another family than the writer approved, so it
    counts as two families: that gate (GPT) and Claude. A gate
    line written before control#439 (GATE_MODEL_SINCE) names no model
    because none was written then: it is never a block. A later gate
    verdict whose line names no model counts as the writer's family (fail
    closed: it cannot be shown to differ), and so does one whose time is
    not known. A merge with no passing verdict for its commit is reported
    too. One finding per pull request, a ticket for a person in the control
    repository."""
    out = []
    known = (github.get("same_family") or {}).get("model_families") or {}
    for item in (github.get("same_family") or {}).get("merged") or []:
        writer = str(item.get("writer") or "claude")
        families = []
        for verdict_ in item.get("passing") or []:
            engine, model = str(verdict_.get("engine") or ""), str(verdict_.get("model") or "")
            at = str(verdict_.get("at") or "")
            if engine == "second" and not model:
                families += ["claude", "gpt"]
            elif engine == "gate" and not model and at and at < GATE_MODEL_SINCE:
                families.append("gate before control#439")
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


def check_copilot(github: dict, lab: dict | None = None, *, all_thresholds: bool = False) -> list[Finding]:
    """The owner's Copilot plan (docs/copilot.md): the month's credits
    through the gateway against the plan's allowance, from the lab's
    `copilot_credits_month` (the gateway's own prices). A notice when the
    month passes half and four fifths of the allowance, and when it passes
    the owner's own line for the engine (`copilot.engine_monthly_credits`,
    when he set one). Each once a month. A ticket for a person in this
    repository: a budget, a switch and the plan are the owner's to change,
    never a check's. The scheduled check asks for every reached threshold
    so it can file any missed notices. Direct callers get the highest."""
    plan = github.get("copilot") or {}
    if not isinstance(plan, dict):
        return []
    mismatch = copilot_plan_mismatch(github)
    series = lab_series(lab, "copilot_credits_month")
    if series is None:
        return mismatch
    month, allowance = str(plan.get("month") or ""), int(plan.get("plan_credits") or 0)
    if not re.fullmatch(r"20[0-9]{2}-[0-9]{2}", month) or allowance <= 0:
        return mismatch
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
        return mismatch
    line = copilot_mod.credits_line(used, allowance, engine)
    routes = [f"`{route}`: about {value:,.0f} credits" for route, value in sorted(by_route.items(), key=lambda kv: -kv[1])[:8]]
    found = []
    passed = copilot_mod.thresholds_passed(used, allowance)
    for threshold in passed if all_thresholds else passed[-1:]:
        percent = int(threshold * 100)
        found.append((f"share{percent}", "block" if threshold >= 0.8 else "slow",
                      f"Copilot credits past {percent}% of the month's allowance ({month})"))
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
    return out + mismatch


def month_plans(github: dict, lab: dict | None) -> dict:
    """The plans counted by the calendar month, as the gateway counts them:
    {name: share used}. Copilot's share is of its credits less what is kept
    back for the owner's editor, which the gateway does not see
    (`copilot.owner_credits`); paid Gemini's is of its cap."""
    out = {}
    plan = github.get("copilot") if isinstance(github.get("copilot"), dict) else {}
    series, room = lab_series(lab, "copilot_credits_month"), int(plan.get("plan_credits") or 0) - int(plan.get("owner_credits") or 0)
    if series is not None and room > 0:
        out["copilot"] = sum(max(0.0, float(i["value"])) for i in series if str(i["labels"].get("requested_model") or "").startswith("copilot-")) / room
    plan = github.get("gemini") if isinstance(github.get("gemini"), dict) else {}
    series, cap = lab_series(lab, "gemini_usd_month"), float(plan.get("monthly_cap_usd") or 0)
    if series is not None and cap > 0 and plan.get("on"):
        out["gemini"] = sum(max(0.0, float(i["value"])) for i in series if geminiapi.is_paid(str(i["labels"].get("requested_model") or ""))) / cap
    return out


def plan_history(github: dict, lab: dict | None, now: datetime, previous: dict | None = None) -> dict | None:
    """The month plans' readings kept in the doctor's state, for the last
    day's pace (agentlib/planpace.py). The last run's when the lab could not
    be read this time."""
    kept = (previous or {}).get("plan_history")
    kept = kept if isinstance(kept, dict) else {}
    seen = month_plans(github, lab)
    out = {**kept, **{name: planpace.keep(kept.get(name), now, used) for name, used in seen.items()}}
    # Each Claude account's own reading from the status feed, whoever used it.
    for line in github.get("account_readings") or []:
        at, name = parse_time(line.get("at")), f"account-{line.get('account')}"
        if at is not None:
            out[name] = planpace.keep(kept.get(name), at, float(line["used"]), planpace.OUTSIDE_STEP)
    return out or None


PLAN_WORDS = {"copilot": "The Copilot plan's month", "gemini": "The paid Gemini cap's month", "chatgpt": "The ChatGPT plan's week"}
PLAN_STEPS = {
    "copilot": ["See which route uses it (the `copilot` line of this digest, or `copilot_credits_month` by route and key).",
                "Lower the budget a day of the gate of GPT's work (lab-infra helm/litellm-wrapper `copilot-gemini-4-neon-daily`), or move a seat to a plan with "
                "room (business.yml `review`; agents docs/copilot.md, \"What it may cost\")."],
    "gemini": ["See which route is asked (`gemini_usd_month` by route and key) and why the plans before it could not answer.",
               "Nothing is billed past the cap: the routes stop at their budgets and the next models answer."],
    "chatgpt": ["See what uses it most: GPT's writers, the review gate, the leads (the gateway's tokens by key).",
                "Send more new work to Claude's accounts for the rest of the week (business.yml `writers.weights`), so the review gate keeps its plan."],
    "claude": ["Send more new work to GPT for the rest of the week (business.yml `writers.weights`).",
               "Move scheduled jobs that name a Claude model to the gateway's (`schedule_local`)."],
    # Every Claude account is one pool all companies share (CR-93): a rise no run record of ours explains names no session, and
    # nothing here asks anyone to change a sign-in.
    "outside": ["Every company's ghosts share this account (CR-93), so the unexplained points name no session: they may be another company's runs "
                "or a person's own Claude Code on it. Compare the other companies' run records on this account for the same hours (their Accounts "
                "ledger) before saying whose they are.",
                "Change nobody's sign-in for this. Past its pace line the account gets no new work from this company, and the planner sends that "
                "work to accounts with room (docs/decisions/20261216-210831).",
                "If every Claude account is on course to have no room, the doctor's \"No Claude account has room\" card says so: then send more new "
                "work to GPT (business.yml `writers.weights`) or move scheduled jobs that name a Claude model to the gateway's (`schedule_local`).",
                "This card clears by itself once the account resets, or once its pace no longer fills it 12 hours or more before its reset."]}


def check_plan_pace(github: dict, lab: dict | None = None) -> list[Finding]:
    """A plan on course to run out before its reset (agentlib/planpace.py),
    with the date, while work can still be moved: the Copilot plan's month,
    the paid Gemini cap, the ChatGPT plan's week, and our Claude accounts'
    weeks together (one full account is normal; a time when none has room is
    not). One ticket for each plan and window, for whoever runs the routing:
    never a person's to answer."""
    now = parse_time(github.get("taken_at"))
    if now is None:
        return []
    repo, out = str(github.get("control_repo") or ""), []
    day = lambda at: at.strftime("%Y-%m-%d %H:%M UTC")  # noqa: E731

    def say(found: dict) -> str:
        recent = f", {found['recent']:.0%} a day over the last day or so" if found["recent"] is not None else ""
        average = f"{found['average']:.0%} a day on average" if found["average"] is not None else "too early for an average"
        return f"{found['used']:.0%} used at {day(found['at'])} ({average}{recent}); it resets {day(found['resets'])}"

    def finding(plan: str, title: str, said: str, evidence: list, resets: datetime, soon: bool) -> Finding:
        return Finding(f"plan_pace:{plan}:{resets.strftime('%Y-%m-%d')}", "plan_pace", "block" if soon else "slow", title, said, evidence, "ticket", repo,
                       {"plan": plan, "resets": iso(resets)},
                       f"{said}\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence) + "\n\n## What to do\n\n"
                       + "\n".join(f"- {step}" for step in PLAN_STEPS[plan])
                       + "\n\n## Done when\n\nThe shift doctor no longer expects this plan to run out before its reset, or it has reset.")

    single = {}
    start, resets = planpace.month(now)
    history = github.get("plan_history") if isinstance(github.get("plan_history"), dict) else {}
    for name, used in month_plans(github, lab).items():
        rows = [(planpace.parse(r[0]), r[1]) for r in history.get(name) or [] if isinstance(r, (list, tuple)) and len(r) == 2]
        single[name] = planpace.project([*((at, share) for at, share in rows if at is not None), (now, used)], start, resets)
    weeks: dict = {}
    for line in github.get("plan_weeks") or []:
        at, ends = parse_time(line.get("at")), parse_time(line.get("resets"))
        if at is not None and ends is not None and ends > now:
            weeks.setdefault(int(line["account"]), []).append((at, float(line["used"]), ends))
    # The feed's own reading of each Claude account, now and as kept: it comes every half hour whoever uses the account, while the
    # ledger has one only when a run of ours ends on it.
    for line in github.get("account_readings") or []:
        at, ends = parse_time(line.get("at")), parse_time(line.get("resets"))
        if at is None or ends is None or ends <= now:
            continue
        number = int(line["account"])
        kept = [(planpace.parse(r[0]), r[1]) for r in history.get(f"account-{number}") or [] if isinstance(r, (list, tuple)) and len(r) == 2]
        weeks.setdefault(number, []).extend([*((when, float(share), ends) for when, share in kept if when is not None and ends - planpace.WEEK <= when < at),
                                             (at, float(line["used"]), ends)])
    spent: dict = {}
    for line in github.get("account_spent") or []:
        at = parse_time(line.get("at"))
        if at is not None:
            spent.setdefault(int(line["account"]), []).append((at, float(line["dollars"])))
    accounts = {}
    for account, rows in weeks.items():
        ends = max(rows)[2]
        same = [(at, used) for at, used, resets_at in rows if abs(resets_at - ends) < timedelta(hours=2)]
        projection = planpace.project(same, ends - planpace.WEEK, ends)
        if account == 0:
            single["chatgpt"] = projection
        else:
            accounts[account] = projection
            rise = planpace.outside(same, spent.get(account) or [], ends - planpace.WEEK, ends, now)
            if planpace.from_outside(rise):
                left = rise["full_at"] - now
                soon = f"in about {max(left / timedelta(hours=1), 0):.0f} hour(s)" if left < timedelta(hours=48) else f"around {rise['full_at']:%d %B}"
                # Whole points, so the two parts add up to the rise as said.
                points, ours = round(rise["rise"] * 100), min(round(rise["rise"] * 100), round(rise["ours"] * 100))
                records = f"{rise['runs']} run record{'' if rise['runs'] == 1 else 's'}"
                dollars = f"about ${rise['dollars']:,.0f} at list price"
                said = (f"Claude account {account} read {rise['used']:.0%} of its week at {day(rise['at'])}, up {points} points in "
                        f"{rise['hours']:.1f} hours; this company's own runs explain about {ours} of them ({records} on it in that stretch, "
                        f"{dollars}) and {points - ours} are unexplained. At that pace it is full {soon} ({day(rise['full_at'])}), and it resets {day(ends)}.")
                evidence = [f"Projected full: {day(rise['full_at'])}", f"Resets: {day(ends)}",
                            f"Attributable to this company's run records: {ours} point{'' if ours == 1 else 's'} ({records}, {dollars})",
                            f"Unexplained: {points - ours} point{'' if points - ours == 1 else 's'}",
                            # The same line planpace.from_outside draws, so the card says when it stops being found.
                            f"Clears: when it resets ({day(ends)}), or once it is no longer on course to be full before "
                            f"{day(ends - planpace.OUTSIDE_MARGIN)}",
                            *(f"{day(at)}: {used:.0%}" for at, used in sorted(same)[-8:])]
                out.append(replace(
                    finding("outside", f"Claude account {account} is filling from outside this company's runs: {rise['used']:.0%}, full {soon}", said,
                            evidence, ends, left < timedelta(hours=12)),
                    key=f"plan_pace:account-{account}:{ends.strftime('%Y-%m-%d')}", facts={"plan": f"account-{account}", "resets": iso(ends)},
                    lane="coordinator", kind="ops", ticket_title=f"Claude account {account} is filling from outside this company's runs"))
    for name, found in single.items():
        if planpace.early(found):
            title = f"{PLAN_WORDS[name]} runs out around {found['runs_out'].strftime('%d %B')}, {(found['resets'] - found['runs_out']).days or 'under 1'} day(s) early"
            out.append(finding(name, title, f"{PLAN_WORDS[name]} is on course to run out around {day(found['runs_out'])}: {say(found)}.", [say(found)],
                               found["resets"], found["runs_out"] - now < timedelta(days=2)))
    count = int(github.get("claude_accounts") or 0)
    gap = planpace.none_left(accounts.values()) if accounts and len(accounts) >= count else None
    if gap is not None:
        lines = [f"Account {n}: {say(found)}; runs out around {day(found['runs_out'])}" for n, found in sorted(accounts.items())]
        out.append(finding("claude", f"No Claude account has room from around {gap[0].strftime('%d %B')}",
                           f"At the pace of the last day, none of our {len(accounts)} Claude accounts has room from around {day(gap[0])} until {day(gap[1])}.", lines, gap[1],
                           gap[0] - now < timedelta(days=2)))
    return out


def check_gemini_budget(github: dict, lab: dict | None = None) -> list[Finding]:
    """The paid Gemini API (docs/gemini.md): the month's dollars through the
    gateway against the owner's cap (`gemini.monthly_cap_usd`), from the
    lab's `gemini_usd_month` (the prices the gateway's routes carry). A
    notice at `gemini.warn_pct` of the cap, one at `gemini.fallback_pct`
    (where the gateway's routes stop and the callers' next models answer),
    and one at the cap itself; each once a month, every one reached. A
    ticket for a person in this repository: the switch and the cap are the
    owner's to change, never a check's. Spend with the switch off is a
    notice too: something reached the paid key while it should not."""
    plan = github.get("gemini") or {}
    if not isinstance(plan, dict):
        return []
    series = lab_series(lab, "gemini_usd_month")
    if series is None:
        return []
    month = str(plan.get("month") or "")
    try:
        cap, warn, fallback = float(plan.get("monthly_cap_usd") or 0), int(plan.get("warn_pct") or 75), int(plan.get("fallback_pct") or 90)
    except (TypeError, ValueError):
        return []
    if not re.fullmatch(r"20[0-9]{2}-[0-9]{2}", month):
        return []
    prefixes = tuple(p for p in plan.get("engine_keys") or () if isinstance(p, str) and p)
    by_route: dict = {}
    used = engine = 0.0
    for item in series:
        route, key, value = str(item["labels"].get("requested_model") or ""), str(item["labels"].get("api_key_alias") or ""), max(0.0, float(item["value"]))
        if not geminiapi.is_paid(route):
            continue
        used += value
        by_route[route] = by_route.get(route, 0.0) + value
        if key.startswith(prefixes):
            engine += value
    if used < 0.01:
        return []
    line = geminiapi.usd_line(used, cap, engine) if cap else f"About ${used:,.2f} spent on the paid Gemini API this month, and no cap is set."
    routes = [f"`{route}`: about ${value:,.2f}" for route, value in sorted(by_route.items(), key=lambda kv: -kv[1])]
    found = []
    if not plan.get("on"):
        found.append(("while_off", "block", f"The paid Gemini API was charged while its switch is off ({month})"))
    words = {warn / 100: ("warn", "slow", f"Paid Gemini spend past {warn}% of the ${cap:,.0f} monthly cap ({month})"),
             fallback / 100: ("fallback", "block", f"Paid Gemini spend past {fallback}% of the ${cap:,.0f} monthly cap: the gateway now falls back ({month})"),
             1.0: ("cap", "block", f"Paid Gemini spend reached the ${cap:,.0f} monthly cap ({month})")}
    for threshold in dict.fromkeys(geminiapi.thresholds_passed(used, cap, warn, fallback)):
        found.append(words[threshold])
    out = []
    for problem, severity, title in found:
        evidence = [line, *routes]
        out.append(Finding(f"gemini:{month}:{problem}", "gemini_budget", severity, title, line, evidence, "ticket", str(github.get("control_repo") or ""),
                           {"month": month, "problem": problem},
                           "The shift doctor counted the paid Gemini API's spend through the lab's gateway this month.\n\n## Evidence\n\n"
                           + "\n".join(f"- {e}" for e in evidence)
                           + f"\n\n## What happens\n\n- Past {fallback}% of the cap the gateway's paid Gemini routes are left out (their monthly "
                             "budgets), and every caller's next model answers: the plans' models, then the lab's.\n- Google's own project "
                             "spend cap is the backstop at the cap itself.\n\n## What to do\n\n- To stop every paid Gemini call at once: "
                             "`gemini.on: false` in business.yml and the lab's `geminiPaid.enabled: false`. To move the cap: "
                             "`gemini.monthly_cap_usd` here, and the lab's `geminiPaid.monthlyCapUsd` with its routes' budgets. Both are "
                             "the owner's.\n- Google's billing page is the truth; this count is the gateway's estimate.\n\n"
                             "## Done when\n\nThe owner has seen it; the next notice comes at the next threshold or next month."))
    return out


def copilot_sharers(plan: dict) -> dict:
    """The businesses on the one Copilot plan, as this business's settings
    say (business.yml `copilot.shared_with`, docs/copilot.md "One plan, two
    companies"): {name: plan_credits}, this business's own first. {} when
    it names none (then the plan is this business's alone)."""
    own, credits = str(plan.get("business") or "").lower(), plan.get("plan_credits")
    peers = plan.get("shared_with") if isinstance(plan.get("shared_with"), dict) else {}
    out = {own: credits} if own and isinstance(credits, int) else {}
    for name, value in sorted(peers.items()):
        if isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name) and name != own and isinstance(value, int) and not isinstance(value, bool):
            out[name] = value
    return out if len(out) > 1 else {}


def copilot_parts(plan: dict, series: list) -> dict:
    """Each business's part of the month's Copilot credits through the
    gateway, by its keys' alias (`<business>-`), and the rest (`other`: the
    builders' and any other key on the plan). Whole credits."""
    names = list(copilot_sharers(plan)) or [str(plan.get("business") or "").lower()]
    names = [n for n in names if n]
    parts = {name: 0.0 for name in names}
    other = 0.0
    for item in series:
        route, key, value = str(item["labels"].get("requested_model") or ""), str(item["labels"].get("api_key_alias") or ""), max(0.0, float(item["value"]))
        if not route.startswith("copilot-"):
            continue
        owner = next((name for name in names if key.startswith(f"{name}-")), None)
        if owner is None:
            other += value
        else:
            parts[owner] += value
    return {**{name: int(round(value)) for name, value in parts.items()}, "other": int(round(other))}


def copilot_plan_mismatch(github: dict) -> list[Finding]:
    """A notice when the businesses that share the Copilot plan do not agree
    on its size: this business's `copilot.plan_credits` against what
    `copilot.shared_with` says each other one has. The thresholds would be
    measured against the wrong allowance in one of them. Once a month (the
    month is in the key), a ticket for a person in this repository."""
    plan = github.get("copilot") if isinstance(github.get("copilot"), dict) else {}
    month = str(plan.get("month") or "")
    sharers = copilot_sharers(plan)
    if not sharers or not re.fullmatch(r"20[0-9]{2}-[0-9]{2}", month):
        return []
    own = str(plan.get("business") or "").lower()
    ours = sharers[own]
    differ = {name: value for name, value in sharers.items() if name != own and value != ours}
    if not differ:
        return []
    named = "; ".join(f"`{name}` says {value:,}" for name, value in differ.items())
    summary = f"This business's `copilot.plan_credits` is {ours:,}; {named} (business.yml `copilot.shared_with`)."
    evidence = [summary, "The half and four-fifths notices are measured against this business's own value."]
    return [Finding(f"copilot:{month}:plan_mismatch", "copilot", "slow", f"The companies on the Copilot plan disagree on its size ({month})", summary,
                    evidence, "ticket", str(github.get("control_repo") or ""),
                    {"month": month, "problem": "plan_mismatch", "ours": ours, "theirs": dict(sorted(differ.items()))},
                    "The shift doctor compared the Copilot plan's size in this business's settings with the sizes it records for the other "
                    "companies on the same plan.\n\n## Evidence\n\n" + "\n".join(f"- {e}" for e in evidence)
                    + "\n\n## What to do\n\n- Set the same `copilot.plan_credits` in every company's business.yml (GitHub's plans page says "
                      "the plan's allowance), and the same values under each one's `copilot.shared_with`. The values are the owner's.\n\n"
                      "## Done when\n\nEvery company's business.yml gives the plan the same size; the notice clears at the next run.")]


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


def check_missing_blockers(github: dict, lab: dict | None = None) -> list[Finding]:
    """Items that waited on a ticket that no longer exists in the tracker
    (the status feed's `missing_blockers`): the tick let each wait go
    (planner `tracker_missing`), since nothing would ever close a deleted
    ticket, and said so on the waiting item. One ticket on the coordinator's
    lane names the deleted blockers, so whoever deleted one checks that what
    waited on it does not still need it. Fingerprinted by the set."""
    found = sorted({r for r in github.get("missing_blockers") or [] if isinstance(r, str) and re.fullmatch(r"[A-Z][A-Z0-9]{0,11}-[0-9]{1,9}", r)})
    if not found:
        return []
    said = (f"{len(found)} waited-on ticket{'s' if len(found) != 1 else ''} no longer exist{'s' if len(found) == 1 else ''} in the tracker: "
            + ", ".join(found[:20]) + "; the items that waited on them were let go")
    control = str(github.get("control_repo") or "")
    return [Finding("missing_blockers", "missing_blockers", "slow", "Waits on deleted tickets were let go", said, [said], "ticket", control,
                    {"refs": found},
                    f"{said}.\n\n## What to do\n\nFor each, check that the item that waited on it (its comment says \"no longer exists\") does "
                    "not still need what the deleted ticket asked for; file it again if it does.\n\n## Done when\n\nEach waiting item is "
                    "checked, and the next shift doctor run names no new deleted blocker.",
                    ticket_title="Check the work that waited on deleted tickets", lane="coordinator", kind="ops")]
TRACKER_LANES_NAMED = 20


OWNER_ANSWER_HOURS = 2


def check_owner_answers(github: dict, lab: dict | None = None) -> list[Finding]:
    """A founder's answer nobody carried on (the status feed's
    `owner_answers`, planner `carry_answers`): an item with his answer on it
    and nothing written since, for OWNER_ANSWER_HOURS. Urgent, on the
    coordinator's lane: he made the decision, and the system dropped it. On
    2026-12-17 there were 17, all answered on 15 December, and no check could
    see them. One ticket names them all; a new one files again."""
    found = (github.get("schedule_filing") or {}).get("owner_answers")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, list) or not taken:
        return []
    late = []
    for item in found:
        at = parse_time(item.get("at")) if isinstance(item, dict) and isinstance(item.get("ref"), str) else None
        if at is not None and (hours := (taken - at).total_seconds() / 3600) > OWNER_ANSWER_HOURS:
            late.append((hours, item))
    if not late:
        return []
    late.sort(key=lambda l: (-l[0], l[1]["ref"]))
    said = (f"{len(late)} answer{'s' if len(late) != 1 else ''} of the owner's with nothing done since, the oldest {int(late[0][0])} h ago "
            f"(it should be {OWNER_ANSWER_HOURS} h at most)")
    evidence = [said] + [f"{item['ref']} {str(item.get('title') or '')[:80]}: answered {str(item.get('at') or '')[:16]}, {int(hours)} h ago, "
                         f"on `{item.get('lane') or 'no lane'}`" for hours, item in late[:20]]
    return [Finding("owner_answers", "owner_answers", "block", said, said, evidence, "ticket", str(github.get("control_repo") or ""),
                    {"items": sorted(item["ref"] for _hours, item in late)},
                    "The owner answered these and nothing happened after. They made the decision; the system has to carry it out or come back with a "
                    "reason.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nRead each answer on its item, with the question it answers. File what it allows as tickets, exactly as given "
                      "and no wider, and say on the item what was filed. Where the words leave a doubt, ask the owner one short question and say so on "
                      "the item. Then find why the answer stopped (planner `decide_questions`, `carry_answers`) and fix that.", lane="coordinator")]


EARLY_DEATH_READS = 40        # failed work runs whose prepare job is read, the newest first
EARLY_DEATHS = 3              # the same error before the model starts, this often in a day, is one alarm
_VARIES = re.compile(r"[0-9a-f]{7,64}|[A-Za-z0-9._-]+#[0-9]+|[A-Z]{2,12}-[0-9]+|[0-9]+")


def check_early_deaths(github: dict, lab: dict | None = None) -> list[Finding]:
    """Work runs that died in their prepare job with the same error
    EARLY_DEATHS times in a day, on any tickets: the engine's fault, never
    the tickets'. One finding per error, its numbers and names left out of
    the comparison. On 2026-12-18 22 runs on 10 tickets died one way in 13
    hours; each said only "see the run log" on its own ticket, and five of
    the tickets were dropped before anyone looked."""
    alike: dict = {}
    for death in github.get("early_deaths") or []:
        if isinstance(death, dict) and death.get("error"):
            alike.setdefault(" ".join(_VARIES.sub("N", str(death["error"])).split()), []).append(death)
    out = []
    for error, deaths in sorted(alike.items(), key=lambda found: (-len(found[1]), found[0])):
        if len(deaths) < EARLY_DEATHS:
            continue
        tickets = sorted({word for death in deaths for word in re.findall(r"[A-Za-z0-9._-]+#[0-9]+", str(death.get("title") or ""))})
        said = f"{len(deaths)} work runs on {len(tickets)} ticket{'s' if len(tickets) != 1 else ''} died the same way before their model started, in 24 hours"
        evidence = [f"the error: {deaths[0]['error'][:200]}", "tickets: " + (", ".join(tickets[:20]) or "not named")] \
            + [f"{str(d.get('at') or '')[:16]} {d.get('title')} ([run]({d.get('run')}))" for d in deaths[:10]]
        out.append(Finding(f"early_deaths:{hashlib.sha256(error.encode()).hexdigest()[:12]}", "early_deaths", "block", said, said, evidence, "ticket",
                           str(github.get("control_repo") or ""), {"error": error[:200]},
                           "Each run spent a start of its ticket and no model ran. After a few the ticket is stuck, and VECTOR drops it for a fault that is "
                           "the engine's.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFind what prints this error (scripts/work.py `prepare` and what it calls) and fix it with a test that replays "
                             "one of these tickets. Then look at each ticket named here: one dropped since may have been dropped for this.", lane="coordinator"))
    return out


SAME_ERROR_HOURS = 3
SAME_ERROR_READS = 40         # the engine's failed runs whose errors are read, the newest first
SAME_ERROR_RUNS = 5           # the same last error line, this often in SAME_ERROR_HOURS, is one alarm


def check_same_error(github: dict, lab: dict | None = None) -> list[Finding]:
    """SAME_ERROR_RUNS or more of the engine's own runs that failed within SAME_ERROR_HOURS on the same last error line, in
    any workflows and on any pull requests: the engine's fault. One ticket per error, its numbers and names left out of the
    comparison (as `early_deaths`, which looks at a work run's prepare job over a day). On 2026-12-23 every review failed on
    one line for 19 hours, 47 runs on 6 pull requests, and nobody was told."""
    alike: dict = {}
    for run in github.get("same_errors") or []:
        if isinstance(run, dict) and run.get("error"):
            alike.setdefault(" ".join(_VARIES.sub("N", str(run["error"])).split()), []).append(run)
    out = []
    for error, runs in sorted(alike.items(), key=lambda found: (-len(found[1]), found[0])):
        if len(runs) < SAME_ERROR_RUNS:
            continue
        workflows = sorted({str(r.get("workflow") or "") for r in runs} - {""})
        said = f"{len(runs)} runs of {', '.join(workflows) or 'the engine'} failed on the same line in {SAME_ERROR_HOURS} hours"
        evidence = [f"the error: {str(runs[0]['error'])[:200]}"] + [f"{str(r.get('at') or '')[:16]} {r.get('workflow')}: {r.get('title')} ([run]({r.get('run')}))" for r in runs[:10]]
        out.append(Finding(f"same_error:{hashlib.sha256(error.encode()).hexdigest()[:12]}", "same_error", "block", said, said, evidence, "ticket",
                           str(github.get("control_repo") or ""), {"error": error[:200]},
                           "Each of these runs spent a start and gave nothing, and the next ones will fail the same way.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFind what prints this line, and what changed just before the first of them. Fix it with a test. Then look at what "
                             "these runs were for: a pull request or a ticket stopped for this is no fault of its own, and goes on.\n\n## Done when\n\n"
                             f"Fewer than {SAME_ERROR_RUNS} runs fail on this line in {SAME_ERROR_HOURS} hours; the next shift doctor run clears this.", lane="coordinator"))
    return out


def check_lists_cut(github: dict, lab: dict | None = None) -> list[Finding]:
    """A list the tick cut with work left out (the status feed's `cuts`,
    agentlib/whole.py). One ticket names them all; it closes by itself when
    nothing is cut. Until 2026-12-24 such cuts were silent, and 53 of this
    doctor's own orders to close a ticket were lost to one (control#6081)."""
    found = [c for c in (github.get("schedule_filing") or {}).get("cuts") or [] if isinstance(c, dict) and isinstance(c.get("what"), str)
             and isinstance(c.get("kept"), int) and isinstance(c.get("of"), int)]
    if not found:
        return []
    said = f"{len(found)} list{'s' if len(found) != 1 else ''} the tick cut with work left out"
    evidence = [f"{c['what']}: {c['kept']} of {c['of']}" for c in found]
    return [Finding("lists_cut", "lists_cut", "slow", said, f"{said}: {'; '.join(evidence[:3])}", evidence, "ticket", str(github.get("control_repo") or ""),
                    {"lists": sorted(c["what"] for c in found)},
                    "The tick read or sent only the first part of a list, and nobody gets the rest.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFind each by its words (scripts/agentlib/whole.py `first` and `cut`) and make it whole: send the rest in further calls or blocks "
                      "(`whole.batches`), or carry on where the last tick stopped. A larger number alone only moves the day it is cut again.", lane="coordinator")]


def check_orders_unheard(github: dict, lab: dict | None = None) -> list[Finding]:
    """Orders to close its own tickets that this doctor wrote and the tick did not carry out (agentlib/closings.py): the
    orders of each run against those whose ticket the status feed no longer lists as open. It says so at once, as each is
    ordered again by itself; a ticket for the engine once an order written twice was not carried out either. On 2026-12-24,
    53 of 499 had been cut out of the record and counted as told."""
    job, now = str(github.get("doctor_job") or ""), parse_time(github.get("taken_at"))
    listed = closings.of_job(github, job)
    if not now or listed is None:
        return []
    memory, _again, undone = closings.follow(github.get("closings"), listed, set(), now, github.get("closings_before"))
    late = [order for order in undone if not order["busy"]]
    if not late:
        return []
    twice = [order for order in late if order["times"] > 1]
    said = f"{len(late)} order{'s' if len(late) != 1 else ''} to close a fixed ticket {'were' if len(late) != 1 else 'was'} not carried out"
    evidence = [said + (f", {len(twice)} of them ordered more than once" if twice else "; each is ordered again")]
    evidence += [f"the run of {at[:16].replace('T', ' ')} UTC ordered {wrote} closed, {did} were" for at, wrote, did in closings.counts(memory["runs"])[:8]]
    evidence += [f"{order['ref']} \"{order['title'][:80]}\": ordered {order['times']} time{'s' if order['times'] != 1 else ''}, last {order['at'][:16].replace('T', ' ')} UTC, still open"
                 for order in (twice or late)[:20]]
    return [Finding("orders_unheard", "orders_unheard", "block" if twice else "info", said, said, evidence, "ticket" if twice else "none", str(github.get("control_repo") or ""),
                    {"twice": bool(twice)},
                    "The doctor found these problems gone and ordered their tickets closed, twice, and they are still open: ghosts go on being sent to work that is over."
                    "\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFollow one order: the doctor's run record holds it as an `agent-tracker-update` block (scripts/agentlib/schedroute.py), the tick reads it "
                      "(`finding_updates` in scripts/agentlib/planner.py) and the broker writes it. Find where it ends, and fix that with a test that carries as many orders as the run wrote."
                      "\n\n## Done when\n\nThe doctor's next runs show no order written twice, and the tickets named here are closed.", lane="coordinator")]


ANSWER_MOVES_HOURS = 1        # a ghost's answered question starts its next attempt within this


def check_answers_unmoved(github: dict, lab: dict | None = None) -> list[Finding]:
    """A ghost's question that was answered, and its ticket has not moved for
    ANSWER_MOVES_HOURS (the status feed's `answers_unmoved`, planner): no
    attempt started, or each died before its model did, or the ticket was
    closed before the answer. Urgent, on the coordinator's lane: whoever
    answered believes it goes on. On 2026-12-17 one stood 17 hours
    (lab-infra#1447), and no check could see it. One ticket names them all."""
    found = (github.get("schedule_filing") or {}).get("answers_unmoved")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, list) or not taken:
        return []
    late = []
    for item in found:
        at = parse_time(item.get("at")) if isinstance(item, dict) and isinstance(item.get("card"), str) else None
        if at is not None and (hours := (taken - at).total_seconds() / 3600) > ANSWER_MOVES_HOURS:
            late.append((hours, item))
    if not late:
        return []
    late.sort(key=lambda l: (-l[0], l[1]["card"]))
    said = (f"{len(late)} answered question{'s' if len(late) != 1 else ''} whose ticket has not moved since, the oldest {int(late[0][0])} h ago "
            f"(it should be {ANSWER_MOVES_HOURS} h at most)")
    evidence = [said] + [f"{item['card']}: {item.get('question')} was answered {str(item.get('at') or '')[:16]}, {int(hours)} h ago; {item.get('why')}"
                         for hours, item in late[:20]]
    return [Finding("answers_unmoved", "answers_unmoved", "block", said, said, evidence, "ticket", str(github.get("control_repo") or ""),
                    {"cards": sorted(item["card"] for _hours, item in late)},
                    "A ghost stopped on a question and was promised that its answer starts the next attempt. It was answered, and nothing followed."
                    "\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFor each: open the ticket and its last run, and find what stopped it. Closed before the answer: reopen it when the "
                      "answer is still wanted, or say on it why not. Attempts that died before the model: read the run's prepare step. Then fix that cause, "
                      "so the next answer is not lost the same way (docs/how-it-works.md, \"A parked run\").", lane="coordinator")]


def _unknown_accounts(github: dict, found: dict) -> list[Finding]:
    """Bots' accounts that hold open tracker items and that the ghost register does not know (agentlib/idleghost.py `unknown_accounts`)."""
    unknown = found.get("unknown") if isinstance(found.get("unknown"), dict) else {}
    held, total = [(str(name)[:60], count) for name, count in unknown.get("accounts") or []], unknown.get("count")
    if not held or not isinstance(total, int) or total < 1:
        return []
    said = f"{total} tracker item{'s' if total != 1 else ''} belong{'' if total != 1 else 's'} to an account the ghost register doesn't know"
    evidence = [f"{name}: {count} open item{'s' if count != 1 else ''}." for name, count in held]
    return [Finding("idle_ghost/unknown", "idle_ghost", "slow", said, said, evidence, "ticket", str(github.get("control_repo") or ""),
                    {"unknown": True},
                    "Someone gave these items to a bot's account that business.yml `tickets.plane.ghosts` does not list: a ghost that left the cast, or a bot of "
                    "another tool. No ghost works on them.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nIs it a ghost that works? Then add its account to the register. If not, nothing is needed by hand: with `groom.free_idle` on, "
                      "the tick takes the account off and each item goes the way of one a ghost let go (docs/lead.md, \"A ghost that let go\"). Find what still "
                      "assigns items to it when the number grows.\n")]


def check_idle_ghost(github: dict, lab: dict | None = None) -> list[Finding]:
    """Tracker items that name a ghost nobody ran on them for more than a day:
    no run, no open copy, no open pull request (agentlib/idleghost.py, the
    tick's status feed's `idle_ghosts`). The lead passes over what a named
    ghost has, so such an item never starts: on 2026-12-22 there were 383 and
    nothing said so. Where the tick takes the ghost off (`groom.free_idle`)
    this should stay empty but for the hours after a first switch-on; one
    ticket, whatever the items, until none is left. And, as a finding of its
    own the same day, accounts that hold items and that the register does not
    know (`unknown`)."""
    found = (github.get("schedule_filing") or {}).get("idle_ghosts")
    if not isinstance(found, dict):
        return []
    out = _unknown_accounts(github, found)
    if not isinstance(found.get("long"), int) or found["long"] < 1:
        return out
    taken, count, frees = parse_time(github.get("taken_at")), found["long"], found.get("frees") is True
    said = (f"{count} tracker item{'s' if count != 1 else ''} still name{'' if count != 1 else 's'} a ghost that has not worked on "
            f"{'them' if count != 1 else 'it'} for more than a day")
    evidence = [said + f" ({int(found.get('count') or 0)} in all)."]
    for item in [i for i in found.get("items") or [] if isinstance(i, dict) and isinstance(i.get("ref"), str)][:20]:
        since = parse_time(item.get("since"))
        days = f"{(taken - since).total_seconds() / 86400:.0f} days" if taken and since else "an unknown time"
        evidence.append(f"{item['ref']}: {str(item.get('ghost') or 'not said which')[:60]}, nothing ran on it for {days}"
                        + (f"; its copy {str(item['copy'])[:80]} is closed" if item.get("copy") else "; it never had a GitHub copy") + ".")
    todo = ("The tick takes the ghost off by itself (`groom.free_idle` is on), so find why it could not: the Tell step's warnings for keys `idle/`, `idlelead/` and `replaced/`, the "
            "tracker's answer, or an item with no GitHub copy, whose assignment is a person's to confirm or take back." if frees else
            "`groom.free_idle` is off in policy.yml, so these are counted and nothing is written. Switch it on to have the tick take the ghost off.")
    return [*out, Finding("idle_ghost", "idle_ghost", "slow", said, said, evidence, "ticket", str(github.get("control_repo") or ""),
                    {"frees": frees},
                    "The lead grooms only what nobody has, and these name a ghost, so they are never started.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence) + f"\n\n## What to do\n\n{todo}\n")]


def check_tracker_lanes(github: dict, lab: dict | None = None) -> list[Finding]:
    """Tracker items that sat on one triage lane longer than the lane's
    timeout (agentlib/statetable.py LANES: `for:lead` a day, then the
    coordinator's; `for:coordinator` and `needs-owner` three days; `queued`
    a day), from the tick's status feed (`tracker_lanes`: each lane's count
    and its items unchanged the longest). `held_too_long` holds GitHub cards
    to their timeouts; until 2026-12-16 nothing held the tracker's own
    items, and 55 waited on the lead's lane for up to 21 days while the lead
    decided only ghosts' fresh proposals. One ticket on the coordinator's
    lane naming each overdue item, its lane's owner and what its timeout
    says happens next; its fingerprint is the set of items, so a new
    overdue item files again and the same ones do not."""
    from . import statetable
    found = (github.get("schedule_filing") or {}).get("tracker_lanes")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not isinstance(found.get("lanes"), dict) or not taken:
        return []
    over = []
    for lane, rows in sorted(found["lanes"].items()):
        row = statetable.LANES.get(lane)
        if row is None or not isinstance(rows, dict):
            continue
        for item in rows.get("oldest") or []:
            since = parse_time(item.get("since")) if isinstance(item, dict) else None
            if since is None or not isinstance(item.get("ref"), str):
                continue
            hours = (taken - since).total_seconds() / 3600
            if hours > row.hours:
                over.append((item["ref"], lane, hours, row, item, int(rows.get("count") or 0)))
        if lane == "for:lead":
            # From when the doctor first saw it on the lead's lane, whatever was changed on it since.
            named, titles = {o[0] for o in over if o[1] == lane}, {i.get("ref"): i.get("title") for i in rows.get("oldest") or [] if isinstance(i, dict)}
            for ref, seen in sorted(((github.get("schedule_filing") or {}).get("lead_lane_since") or {}).items()):
                since = parse_time(seen)
                hours = (taken - since).total_seconds() / 3600 if since else 0.0
                if hours > row.hours and ref not in named:
                    over.append((ref, lane, hours, row, {"title": titles.get(ref)}, int(rows.get("count") or 0)))
    if not over:
        return []
    over.sort(key=lambda o: (-o[2], o[0]))
    names = sorted({ref for ref, *_rest in over})
    lanes = sorted({lane for _ref, lane, *_rest in over})
    said = (f"{len(names)} tracker item{'s' if len(names) != 1 else ''} sat on a lane past its timeout ("
            + ", ".join(f"{lane}: {sum(1 for o in over if o[1] == lane)}" for lane in lanes) + ")")
    evidence = [said] + [f"{ref} {str(item.get('title') or '')[:90]}: on `{lane}` for {int(hours)} h (owner {row.owner}, timeout "
                         f"{int(row.hours)} h; it leaves when {row.exit}); next: {statetable.ON_TIMEOUT[row.on_timeout]}"
                         for ref, lane, hours, row, item, _count in over[:TRACKER_LANES_NAMED]]
    evidence.append("Each lane's count: " + ", ".join(f"{lane} {int((found['lanes'].get(lane) or {}).get('count') or 0)}" for lane in sorted(found["lanes"])))
    control = str(github.get("control_repo") or "")
    return [Finding("tracker_lanes", "tracker_lanes", "slow", said, said, evidence, "ticket", control, {"items": names},
                    "Every lane a tracker item can wait on has an owner and a timeout (agentlib/statetable.py LANES). These sat longer than "
                    "theirs, unchanged, so the lane's owner did not act and nothing moved them on.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFind why the lane's owner did not act (the lead: is its triage listing them, `for_lead` in the "
                      "status feed, and does it read them, lead/triaging.py?), fix that so the next one moves by itself, and move these on "
                      "(VECTOR's `decide_proposal`, `close_card`, or the lane's own owner). Never by lengthening a timeout to make this quiet."
                      "\n\n## Done when\n\nNone of these is on the same lane past its timeout at the next shift doctor run.",
                    ticket_title=f"Tracker items held past their lane's timeout ({len(names)})", lane="coordinator", kind="ops")]


CARDS_NOBODY_HOURS = 1.0
CARDS_NAMED = 20


def kept_plan_line(github: dict) -> str:
    """Where the answer to "why is this waiting?" is: each tick keeps its plan
    a day as its run's artifact `cycle-plan` (scripts/cycle_plan.py;
    docs/how-it-works.md, "Each cycle's plan, kept a day")."""
    org, control = str(github.get("org") or ""), str(github.get("control_repo") or "")
    where = f"[the tick's runs](https://github.com/{org}/{control}/actions/workflows/tick.yml)" if org and control else "the tick's runs"
    return (f"Why each waits: the plan of the tick that held it, kept a day as the artifact `cycle-plan` of {where} "
            "(`gh run download <run> -n cycle-plan`; its `plan.waiting_on` and `plan.schedules`).")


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
        evidence.append(kept_plan_line(github))
        out.append(Finding("cards_waiting_on_nobody", "cards_waiting_on_nobody", "slow",
                           f"{len(old)} card{'s' if len(old) != 1 else ''} wait{'' if len(old) != 1 else 's'} on nobody", said, evidence, "none", "",
                           {"cards": sorted(names)}))
    if found.get("unread"):
        out.append(Finding("cards_waiting_on_nobody:unread", "cards_waiting_on_nobody", "info", "The cards waiting on nobody could not be read",
                           str(found["unread"])[:200]))
    return out


def check_cards_sweep(github: dict, lab: dict | None = None) -> list[Finding]:
    """The session store cannot retire cards whose ticket left the feed
    (docs/sessions.md, "Gone from the feed"; docs/shift-doctor.md): the
    tick's status feed (its Status issue) left cards out that it names
    nowhere else, so its `keeper.carried` is not complete and no card is
    ever `gone`. 2026-12-14: with more than 30 proposals the feed always cut
    `proposed`, no carried event had been complete for days, and 88 of the
    96 cards on the lead's lane read "Lead · Sam is sorting this out" for
    tickets long closed. From `cards_sweep` (the feed's `omitted`, how many
    proposals it listed and how many tickets its `proposed_refs` names); a
    feed whose issue left `proposed_refs` out for length (`mirror_only`)
    says nothing. It says too when the cards are more than 80% of what one
    tick's list can hold (`room`, the collector's): past that no card
    goes either, and until 2026-12-23 nobody was told. And when the file had
    no room for every proposal (`omitted.proposed_more`). One ticket a day on
    the coordinator's lane while it holds."""
    found = github.get("cards_sweep")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not found or not taken:
        return []
    omitted = found.get("omitted") if isinstance(found.get("omitted"), dict) else {}

    def count(value) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    cut = {name: count(omitted.get(name)) for name in ("needs_person", "working", "waiting")}
    left, listed, refs = count(omitted.get("proposed")), count(found.get("proposed")), found.get("refs")
    unnamed = 0
    if left:
        if not isinstance(refs, int):
            if "proposed_refs" in (found.get("mirror_only") or []):
                return []                    # the issue left the refs out for length: the mirror has them
            unnamed = left
        else:
            unnamed = max(0, listed + left - refs)
    named, room, unsaid = count(found.get("named")), count(found.get("room")), count(omitted.get("proposed_more"))
    if not unnamed and not any(cut.values()) and not unsaid:
        if not room or named <= room * 0.8:
            return []
        said = (f"The status feed names {named} cards and one tick's list holds {room}. Past that no list is complete, and the session store "
                "retires no card whose ticket left the feed.")
        day = taken.strftime("%Y-%m-%d")
        return [Finding(f"cards_sweep:{day}", "cards_sweep", "slow", "The list of living cards is nearly full", said, [said],
                        "ticket", str(github.get("control_repo") or ""), {"day": day},
                        "The shift doctor counted the cards the tick's status feed names (docs/sessions.md, \"Gone from the feed\").\n\n"
                        f"## Evidence\n\n- {said}\n\n## What to do\n\nRaise MAX_CARRIED_PARTS in sessions/keeping.py first, and in "
                        "agentlib/sessions.py once the store with it is live.\n\n"
                        "## Done when\n\nThe next shift doctor run finds the cards under 80% of what the list holds, and files nothing.",
                        ticket_title="Make room for more living cards in the tick's list", lane="coordinator", kind="ops")]
    parts = ([f"{unnamed} proposals it neither lists nor names in proposed_refs"] if unnamed else []) + [
        f"{n} {name.replace('_', ' ')} cards" for name, n in cut.items() if n]
    if not unnamed and not any(cut.values()):
        said = (f"{unsaid} open proposals did not fit the status feed's file, so their cards in the session store stay as they stood before, "
                "some as stopped with the lead.")
        day = taken.strftime("%Y-%m-%d")
        return [Finding(f"cards_sweep:{day}", "cards_sweep", "slow", "Some open proposals did not fit the status feed", said, [said],
                        "ticket", str(github.get("control_repo") or ""), {"day": day},
                        "The shift doctor read what the tick's status feed left out (docs/status-feed.md, `proposed_more`).\n\n"
                        f"## Evidence\n\n- {said}\n\n## What to do\n\nMake the feed's other lists smaller, or give the session step this list "
                        "in a file of its own (scripts/status.py `keep`, agentlib/feed.py FILE_FEED_BYTES).\n\n"
                        "## Done when\n\nThe next shift doctor run finds no `omitted.proposed_more`, and files nothing.",
                        ticket_title="Give every open proposal's card its state each tick", lane="coordinator", kind="ops")]
    said = ("The status feed left out " + ", ".join(parts) + ", so its keeper.carried is not complete and the session store retires no card "
            "whose ticket left the feed: closed tickets stay on the Command Center as waiting on someone.")
    control = str(github.get("control_repo") or "")
    day = taken.strftime("%Y-%m-%d")
    evidence = [said, f"The feed of {found.get('generated_at') or 'the last tick'}: omitted " + ", ".join(f"{k} {v}" for k, v in sorted(omitted.items()) if v)
                + f"; {listed} proposals listed, proposed_refs " + (str(refs) if isinstance(refs, int) else "missing")]
    return [Finding(f"cards_sweep:{day}", "cards_sweep", "slow", "The session store cannot retire cards whose ticket left the feed", said, evidence,
                    "ticket", control, {"day": day},
                    "The shift doctor found that the tick's status feed leaves cards out that it names nowhere else "
                    "(docs/sessions.md, \"Gone from the feed\").\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nMake the feed name every card it cuts (agentlib/feed.py `proposed_refs` for proposals; a list cut "
                      "by `fit_file` past FILE_FEED_BYTES needs the same), so agentlib/sessions.py `carried_event` is complete again.\n\n"
                      "## Done when\n\nThe next shift doctor run finds the feed's omitted cards all named, and files nothing.",
                    ticket_title="Let the session store retire cards whose ticket left the feed", lane="coordinator", kind="ops")]


READ_TIMES = 6


def check_cards_read(github: dict, lab: dict | None = None) -> list[Finding]:
    """The card keeper reads the same card over and over and nothing comes
    of it (docs/lead.md, "Every reading is written down"). 15 to 22 December
    2026 one card was read 47 times with nothing changed, and nothing said
    so. A card the two models differ on is decided at its second reading,
    or rests a week: one with READ_TIMES readings in seven days and no
    outcome means that rule fails. One ticket a day while it holds."""
    found, taken = github.get("cards_read"), parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not taken:
        return []
    often = [entry for entry in found.get("undecided") or [] if isinstance(entry, dict) and isinstance(entry.get("times"), int) and entry["times"] >= READ_TIMES]
    if not often:
        return []
    day = taken.strftime("%Y-%m-%d")
    evidence = [f"{entry.get('card')}: read {entry['times']} times since {entry.get('since')}; the last: {entry.get('line')}" for entry in often[:10]]
    said = (f"{len(often)} card{'s' if len(often) != 1 else ''} read {READ_TIMES} times or more in seven days with no outcome: "
            + ", ".join(str(entry.get("card")) for entry in often[:10]) + ".")
    return [Finding(f"cards_read:{day}", "cards_read", "slow", "The card keeper reads the same cards over and over", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), {"day": day},
                    "The shift doctor found cards the lead reads again and again with no outcome (docs/lead.md, \"Every reading is written down\").\n\n"
                    "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nA card read twice with different answers is decided by the lead's best model, or rests a week "
                      "(agentlib/keepplan.py `keep_state`, lead/keeping.py `settle`). The Keeper ledger has every reading: find which of the two "
                      "did not happen for these cards, and mend it with a test.\n\n## Done when\n\nThe next shift doctor run files nothing.",
                    ticket_title="Give the cards read over and over an outcome", lane="coordinator", kind="ops")]


HELD_NAMED = 30


def check_held_too_long(github: dict, lab: dict | None = None) -> list[Finding]:
    """Tickets that have sat in one state longer than that state's timeout
    (agentlib/statetable.py; docs/how-it-works.md, "Every state has an owner
    and a timeout"; the audit of 2026-12-09, when tickets sat parked, split
    or on a question for six to seven days and nothing moved them). Every
    card of the tick's status feed (Needs you, Waiting, Working), classed as
    agentlib/held.py does, with when the doctor first saw it in that class
    (its state's `held_seen`, kept while the card stays in that class).
    One ticket on the coordinator's lane that names each overdue card with
    its state, owner, age and what its timeout says happens next; its
    fingerprint is the set of cards, so a new overdue card files again and
    the same ones do not."""
    from . import statetable
    taken = parse_time(github.get("taken_at"))
    found = github.get("held_cards")
    if not taken or not isinstance(found, dict) or not found:
        return []
    out, over = [], []
    for item in found.get("items") or []:
        if not isinstance(item, dict) or not item.get("repo") or not isinstance(item.get("issue"), int):
            continue
        since = parse_time(item.get("since"))
        row = statetable.of_class(item.get("class"))
        if since is None:
            continue
        hours = (taken - since).total_seconds() / 3600
        if hours > row.hours:
            over.append((f"{item['repo']}#{item['issue']}", hours, row, item))
    if over:
        over.sort(key=lambda o: (-o[1], o[0]))
        names = [card for card, *_rest in over]
        control = str(github.get("control_repo") or "")
        said = (f"{len(over)} ticket{'s' if len(over) != 1 else ''} sat in one state past its timeout: "
                + ", ".join(names[:HELD_NAMED]) + (f" and {len(over) - HELD_NAMED} more" if len(over) > HELD_NAMED else ""))
        evidence = [said] + [f"[{card}]({item.get('url') or ''}) {str(item.get('title') or '')[:100]}: `{item.get('class')}` for {int(hours)} h "
                             f"(owner {row.owner}, timeout {int(row.hours)} h); next: {statetable.ON_TIMEOUT[row.on_timeout]}"
                             for card, hours, row, item in over[:HELD_NAMED]]
        evidence.append(kept_plan_line(github))
        out.append(Finding("held_too_long", "held_too_long", "slow", f"{len(over)} ticket{'s' if len(over) != 1 else ''} held past {'their' if len(over) != 1 else 'its'} timeout",
                           said, evidence, "ticket", control, {"cards": sorted(names)},
                           "Every state a ticket can wait in has an owner and a timeout (agentlib/statetable.py). These sat longer than "
                           "theirs, so the owner did not act and nothing moved them on.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFor each, do what its row's timeout says (VECTOR decides it, it is closed with a comment, "
                             "it starts as it is, or the system's own gap is fixed), and fix the reason its owner did not act, so the next one "
                             "moves by itself. Never by lengthening a timeout to make this quiet.\n\n## Done when\n\nNone of these is in the "
                             "same state past its timeout at the next shift doctor run.",
                           lane="coordinator", kind="ops"))
    if found.get("unread"):
        out.append(Finding("held_too_long:unread", "held_too_long", "info", "The tickets' states could not be read", str(found["unread"])[:200]))
    return out


BUILDER_LANE_HOURS = 24.0
BUILDER_LANE_NAMED = 20


def check_builder_lane(github: dict, lab: dict | None = None) -> list[Finding]:
    """Cards on the builder lane for more than BUILDER_LANE_HOURS (docs/shift-doctor.md,
    "The builder lane"; docs/lead.md, "Starting builders"). The lead's building pass asks
    the session store for a builder within minutes of a card reaching the builder lane, and
    the builder host (its `builders host` command on a builder's computer) starts it; a card still there a day
    later means the pass, the host or its builder is not moving it. From the tick's status
    feed (`held_cards`: each card's class and since when the doctor has seen it so), the
    classes a builder has (agentlib/held.py `who_of` builder). The doctor reads no store,
    so a builder that has worked on a card for more than a day shows here too, which is
    itself worth a look. One ticket on the coordinator's lane, fingerprinted by the set of
    cards, so a new card files again and the same ones do not."""
    from . import held
    taken = parse_time(github.get("taken_at"))
    found = github.get("held_cards")
    if not taken or not isinstance(found, dict) or not found:
        return []
    over = []
    for item in found.get("items") or []:
        if not isinstance(item, dict) or not item.get("repo") or not isinstance(item.get("issue"), int) or held.who_of(str(item.get("class"))) != "builder":
            continue
        since = parse_time(item.get("since"))
        if since is None:
            continue
        hours = (taken - since).total_seconds() / 3600
        if hours > BUILDER_LANE_HOURS:
            over.append((f"{item['repo']}#{item['issue']}", hours, item))
    if not over:
        return []
    over.sort(key=lambda o: (-o[1], o[0]))
    names = [card for card, *_rest in over]
    control = str(github.get("control_repo") or "")
    said = (f"{len(over)} card{'s' if len(over) != 1 else ''} on the builder lane for more than {int(BUILDER_LANE_HOURS)} h: "
            + ", ".join(names[:BUILDER_LANE_NAMED]) + (f" and {len(over) - BUILDER_LANE_NAMED} more" if len(over) > BUILDER_LANE_NAMED else ""))
    evidence = [said] + [f"[{card}]({item.get('url') or ''}) {str(item.get('title') or '')[:100]}: `{item.get('class')}` for {int(hours)} h"
                         for card, hours, item in over[:BUILDER_LANE_NAMED]]
    evidence.append("The lead's building pass asks the store for a builder for each builder-lane card with none (lead/building.py, every 5 minutes); "
                    "`GET /v1/t/<company>/builders?card=<GS-n>` and the lead's log (`event: building`) say whether it did and what the store answered.")
    return [Finding("builder_lane", "builder_lane", "slow", f"{len(over)} card{'s' if len(over) != 1 else ''} on the builder lane for over a day",
                    said, evidence, "ticket", control, {"cards": sorted(names)},
                    "Cards on the builder lane get a builder by themselves: the lead's building pass asks the session store for one and the "
                    "builder host starts it (docs/lead.md, \"Starting builders\"). These have waited more than a day.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nFind which step did not move each card: the lead's pass (its log's `building` lines), the store's answer "
                      "(a reserved card is refused, and stays a founder's), the builder host (its `builders list` command, its journal) or the builder itself. "
                      "Fix that step so the next card moves by itself; never start a builder by hand for these alone.\n\n## Done when\n\nNo card is on "
                      "the builder lane for more than a day without a builder at the next shift doctor run.",
                    lane="coordinator", kind="ops")]


__all__ += ["check_builder_lane"]


REREAD_HOURS = 6


def check_untold_tickets(github: dict, lab: dict | None = None) -> list[Finding]:
    """Tickets on the lab forge that were labelled or changed while the broker
    was away (docs/shift-doctor.md; the planner's wait `not-told`). The forge
    tells of an event once and never again, so nobody knows how such a text
    read, and none is started. An outage can leave many: one ticket on the
    coordinator's lane for all of them, the same one while any is left. One
    VECTOR reads again (docs/lead.md) counts once he has had it for
    REREAD_HOURS."""
    found, now = github.get("held_cards"), parse_time(github.get("taken_at"))

    def his(item: dict) -> bool:
        since = parse_time(item.get("since"))
        return bool(item.get("vector")) and now is not None and since is not None and now - since < timedelta(hours=REREAD_HOURS)
    items = [item for item in (found.get("items") if isinstance(found, dict) else None) or []
             if isinstance(item, dict) and item.get("repo") and isinstance(item.get("issue"), int) and item.get("class") == "not-told" and not his(item)]
    if not items:
        return []
    items.sort(key=lambda item: (str(item["repo"]), item["issue"]))
    many = len(items) != 1
    said = (f"{len(items)} ticket{'s' if many else ''} on the lab forge {'were' if many else 'was'} labelled or changed while nobody was told how the text read: "
            + ", ".join(f"{item['repo']}#{item['issue']}" for item in items[:HELD_NAMED]) + (f" and {len(items) - HELD_NAMED} more" if len(items) > HELD_NAMED else ""))
    evidence = [said] + [f"[{item['repo']}#{item['issue']}]({item.get('url') or ''}) {str(item.get('title') or '')[:100]}" for item in items[:HELD_NAMED]]
    return [Finding("untold_tickets", "untold_tickets", "slow", f"{len(items)} ticket{'s wait' if many else ' waits'} to be read again after the broker was away",
                    said, evidence, "ticket", str(github.get("control_repo") or ""), {"what": "untold"},
                    "The lab forge tells the broker of each label and each edit once. While the broker was away it was told of none, so it isn't known "
                    "whether these tickets still say what was asked for when they were handed over. None of them is started.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + f"\n\n## What to do\n\nFor each: someone who may start it reads it as it is now, then takes the ready label off and puts it on again. The broker sees the new label, and the ticket goes on at the next tick. "
                      "If there are many, look for what kept the broker away first.\n\n## Done when\n\nNo ticket waits for this at the next shift doctor run.",
                    ticket_title="Read the tickets again that changed while the broker was away", lane="coordinator", kind="ops")]


__all__ += ["check_untold_tickets"]
__all__ += ["check_account_usage", "ACCOUNT_READING_HOURS"]










# "Work flowing" (the audit of 2026-12-09): the numbers the system holds
# itself to, from the tick's status feed. Below a floor or above a ceiling,
# one ticket on the coordinator's lane each.
FLOW_MERGED_PER_DAY_MIN = 5.0       # the ghosts' merges a day, over 7 days
FLOW_STARTS_PER_MERGE_MAX = 8.0     # starts spent for one merge, over 7 days
FLOW_PROPOSED_MAX = 150             # proposals waiting for a ready label (raised from 100 by the lead)
FLOW_NEEDS_PERSON_MAX = 10          # stuck and blocked tickets at once
FLOW_LIVE_MIN_WORKED = 20           # tickets worked on in 7 days before "none reached live" is a finding


def work_flowing(feed: dict | None) -> dict | None:
    """The health numbers from one status feed: started an hour and merged a
    day over 7 days, starts per merge, the ready set and what held it, and
    the backlog of each hop. None without a feed."""
    if not isinstance(feed, dict):
        return None
    counts = (feed.get("counts") or {}).get("seven_days") or {}
    merges = (feed.get("merge_counts") or {}).get("seven_days") or {}
    started = counts.get("started") if isinstance(counts.get("started"), int) else None
    merged = merges.get("ghost_merged") if isinstance(merges.get("ghost_merged"), int) else None
    ready = feed.get("ready_held") if isinstance(feed.get("ready_held"), dict) else {}
    omitted = feed.get("omitted") if isinstance(feed.get("omitted"), dict) else {}
    flow = feed.get("flow") if isinstance(feed.get("flow"), dict) else {}
    week = flow.get("seven_days") or {}

    def listed(name):
        value = feed.get(name)
        return (len(value) if isinstance(value, list) else 0) + (int(omitted.get(name) or 0) if isinstance(omitted.get(name), int) else 0)

    def proposals():
        """Proposals that wait for a ready label (agentlib/statetable.py `issue:proposal`). A split parent (`not_yet`)
        is not one of them: it waits on its parts (`ticket:split`), no one's triage gives it a ready label, and
        `held_too_long` holds it to its own timeout. Until 2026-12-27 each was counted here too (control#6953). The
        feed's own lane count covers every proposal, listed or not; an older feed without it gives the listed ones
        that are not split parents, and the ones it left out."""
        lane = next((entry for entry in feed.get("lanes") or [] if isinstance(entry, dict) and entry.get("id") == "proposed"), None)
        if lane is not None and isinstance(lane.get("count"), int) and not isinstance(lane.get("count"), bool):
            return lane["count"]
        value = feed.get("proposed")
        kept = [entry for entry in value if not (isinstance(entry, dict) and entry.get("not_yet"))] if isinstance(value, list) else []
        return len(kept) + (int(omitted.get("proposed") or 0) if isinstance(omitted.get("proposed"), int) else 0)

    return {
        "started_per_hour": round(started / (7 * 24), 2) if started is not None else None,
        "merged_per_day": round(merged / 7, 2) if merged is not None else None,
        "starts_per_merge": round(started / merged, 1) if started is not None and merged else None,
        "rejected_7d": counts.get("rejected"),
        "ready": ready.get("ready"), "started_this_tick": ready.get("started"), "held": dict(ready.get("held") or {}),
        "backlog": {"proposed": proposals(), "for_lead": listed("for_lead"), "waiting": listed("waiting"),
                    "needs_person": listed("needs_person"), "working": listed("working"),
                    **{f"middle_{step}": int(n or 0) for step, n in (flow.get("middle_counts") or {}).items() if isinstance(n, int)}},
        "worked_on_7d": week.get("worked_on"), "fully_done_7d": week.get("fully_done"),
    }


def check_work_flowing(github: dict, lab: dict | None = None) -> list[Finding]:
    """Is work flowing (the audit of 2026-12-09)? From the tick's status feed
    (`work_flowing`): the ghosts' merges a day against FLOW_MERGED_PER_DAY_MIN,
    the starts one merge cost against FLOW_STARTS_PER_MERGE_MAX, the
    proposals waiting for a ready label and the stuck and blocked tickets
    against their ceilings, and tickets worked on that never reached live.
    Each a ticket on the coordinator's lane, keyed by what it measures and
    fingerprinted by the ISO week, so it files at most once a week while it
    holds. The oldest held ticket's age is `held_too_long`'s; ready tickets
    that do not start at all are the tick's own alarm."""
    numbers = github.get("work_flow")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(numbers, dict) or not taken:
        return []
    control = str(github.get("control_repo") or "")
    week = taken.strftime("%G-W%V")
    line = (f"7 days: {numbers.get('started_per_hour')} started an hour, {numbers.get('merged_per_day')} ghost merges a day, "
            f"{numbers.get('starts_per_merge')} starts a merge, {numbers.get('rejected_7d')} rejected; backlog "
            + ", ".join(f"{k} {v}" for k, v in (numbers.get("backlog") or {}).items()))
    out = []

    def finding(what, title, said, todo):
        out.append(Finding(f"work_flowing:{what}", "work_flowing", "slow", title, said, [said, line], "ticket", control, {"what": what, "week": week},
                           f"{said}\n\n## The numbers\n\n- {line}\n\n## What to do\n\n{todo}\n\n## Done when\n\nThe next shift doctor run "
                           "finds the number back within its line (agentlib/doctor.py, the FLOW_ constants), with no line moved to make it so.",
                           lane="coordinator", kind="ops"))

    merged = numbers.get("merged_per_day")
    if isinstance(merged, (int, float)) and merged < FLOW_MERGED_PER_DAY_MIN:
        finding("merged", f"Ghost merges are {merged} a day, under {FLOW_MERGED_PER_DAY_MIN:g}",
                f"The ghosts merged {merged} a day over the last 7 days; the floor is {FLOW_MERGED_PER_DAY_MIN:g}.",
                "Find the hop where the work piles up (the backlog above, the Waits ledger) and fix why it does not move on, so the next "
                "ticket passes by itself.")
    spent = numbers.get("starts_per_merge")
    if isinstance(spent, (int, float)) and spent > FLOW_STARTS_PER_MERGE_MAX:
        finding("starts", f"One merge costs {spent} starts, over {FLOW_STARTS_PER_MERGE_MAX:g}",
                f"Over the last 7 days a merge cost {spent} starts; the ceiling is {FLOW_STARTS_PER_MERGE_MAX:g}.",
                "Count the Reviews ledger's requests for changes and the run records' endings by reason, and fix the largest that is the "
                "system's own (a missing tool on the runner, a gated path, a ticket that cannot be done as written).")
    backlog = numbers.get("backlog") or {}
    if int(backlog.get("proposed") or 0) > FLOW_PROPOSED_MAX:
        finding("proposed", f"{backlog['proposed']} proposals wait for a ready label",
                f"{backlog['proposed']} proposals wait for a ready label; the ceiling is {FLOW_PROPOSED_MAX}.",
                "Proposals have an owner and a timeout (agentlib/statetable.py `issue:proposal`): VECTOR's triage decides them, and an "
                "undecided one expires. Find why they are not being decided.")
    if int(backlog.get("needs_person") or 0) > FLOW_NEEDS_PERSON_MAX:
        finding("needs_person", f"{backlog['needs_person']} tickets are stuck or blocked",
                f"{backlog['needs_person']} tickets are stuck or blocked at once; the ceiling is {FLOW_NEEDS_PERSON_MAX}.",
                "Each is VECTOR's to move on (docs/lead.md, \"Moving stopped work on\"); find why it has not.")
    worked, done = numbers.get("worked_on_7d"), numbers.get("fully_done_7d")
    if isinstance(worked, int) and worked >= FLOW_LIVE_MIN_WORKED and done == 0:
        finding("live", f"None of {worked} tickets worked on reached live",
                f"Of {worked} tickets the ghosts worked on in 7 days, none is fully done: live where its release flow puts it, with its "
                "Done when holding there.",
                "Read the feed's stuck middle (review, merge, pin, roll-out, publish, check) and fix the step nothing leaves.")
    return out


def check_improving(github: dict, lab: dict | None = None) -> list[Finding]:
    """The weekly improvement check (agentlib/improvecheck.py; docs/shift-doctor.md,
    "How we're improving: the weekly check"): the bottleneck that cost the
    most hours in the last whole week, by the store's own numbers (the
    Dashboard's "How we're improving"), and any named before that is not yet
    at half its number. One decision-ready ticket each on the lead's lane,
    keyed by the bottleneck and the day it was named, so it files once and
    closes itself when the number holds under its target."""
    from . import improvecheck
    found = github.get("improving")
    if not isinstance(found, dict):
        return []
    control = str(github.get("control_repo") or "")
    out = []
    for entry in found.get("entries") or []:
        if not isinstance(entry, dict) or entry.get("key") not in improvecheck.WORDS:
            continue
        said = (f"{improvecheck.WORDS[entry['key']][0].capitalize()}: {entry.get('hours')} hours in the newest whole week, "
                f"{entry.get('before')} when it was named; target {entry.get('target')}.")
        out.append(Finding(f"improving:{entry['key']}", "improving", "slow", improvecheck.title(entry), said, [said], "ticket", control,
                           {"metric": entry["key"], "named": str(entry.get("filed_at") or "")[:10]}, improvecheck.body(entry, found.get("answer")),
                           ticket_title=improvecheck.title(entry), lane="lead", kind="ops"))
    return out


__all__ += ["check_improving"]


# A change waits at a step longer than this (`shipping_stuck`): approved and not merged, or merged
# and not at the lab pin, the roll-out, the publish or its Done-when check. None takes that long
# when the system works.
SHIPPING_STUCK_HOURS = 12
SHIPPING_STUCK_STEPS = ("merge", "pin", "roll", "publish", "check")
# The publish waits for its repository's release, on weekdays: a day, Saturday and Sunday (UTC) not counted.
SHIPPING_STUCK_PUBLISH_HOURS = 24
# What has held a merged change at each step for good, each fixed in code on 2026-12-16;
# where to look first when one comes back.
SHIPPING_STUCK_CAUSES = {
    "merge": ("a rule that leaves the merge to a person (`agent-gated-path`, the coordinator's gate), an approval that stopped counting "
              "because the default branch moved, or the merge queue: the `queued_again` and `stalled_pulls` checks"),
    "publish": ("the repository's release did not run or is red (2026-12-21: changes merged for days, waiting for a release nobody cut): "
                "its release workflow's newest run says why"),
    "pin": ("projects.yml `lab_charts` names paths the chart's image workflow does not build on (`push: paths:`), or its image "
            "carries none of the change: the pin never comes (control#3537; tests/test_shipping.py `EngineImages` holds the engine's "
            "three equal). Or the lab's pin bot stopped: the `pins` check"),
    "roll": ("a values file pinned by several pins/sources.yaml sources was read as pinned by none (helm/brodec-vector); a lab "
             "repository `lab/verify` left `pending` or `error` past the lab's 24-hour look (lab-infra#1196); or the workload does "
             "not run the pinned digest: the `pins`, `argo` and `failed_workloads` checks"),
    "check": ("a check red on the merge commit that later passed on the default branch (control#3515, a flaky job: "
              "`shipping.passed_later`), or a Done when that names a test the repository's CI does not run"),
}


# The lab's pin bot moves every image's pin in one pull request on this branch (docs/lab-pins.md):
# while it is open, nothing merged since reaches the lab. Half merge within 27 minutes (the week to
# 2026-12-22); past this it is stuck, or a long call holds it.
PIN_PULL_BRANCH = "lab-follows-main"
PIN_PULL_MINUTES = 60


def _pin_pull_stuck(github: dict, taken: datetime) -> list[Finding]:
    """The pin bot's pull request open for over PIN_PULL_MINUTES (`shipping_stuck:pin_pull`): one
    ticket a pull request on the lead's lane, with what became of its heads' checks. On 2026-12-22
    #1811 was open for over two hours, its checks cancelled 13 times by the bot's own pushes, and
    the hours above, and each image's `pins`, would have said so much later or not why."""
    pull = github.get("pin_pull") or {}
    since = parse_time(pull.get("created_at"))
    if since is None or minutes(since, taken) < PIN_PULL_MINUTES:
        return []
    lab, number, open_for = github.get("lab_repo") or "", pull.get("number"), minutes(since, taken)
    evidence = [f"[{lab}#{number}]({pull.get('url')}) \"{str(pull.get('title') or '')[:160]}\" has been open for {open_for:.0f} minutes"
                + ("." if pull.get("queued") is None else "; it is in the merge queue." if pull["queued"] else "; it is not in the merge queue.")]
    ends = pull.get("checks")
    if isinstance(ends, dict) and ends:
        evidence.append(f"`validate` ran for {sum(ends.values())} of its heads: " + ", ".join(f"{n} {word}" for word, n in sorted(ends.items(), key=lambda e: (-e[1], e[0]))) + ".")
    said = "The lab's pin pull request does not merge, so nothing merged since it opened reaches the lab."
    return [Finding("shipping_stuck:pin_pull", "shipping_stuck", "slow", f"The lab's pins have waited over {PIN_PULL_MINUTES} minutes in {lab}#{number}", said, evidence,
                    "ticket", str(github.get("control_repo") or ""), {"pull": number},
                    f"{said}\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## Where to look\n\n"
                      "- Many cancelled: something pushes to the pull request while its checks run (2026-12-22; the bot's last lines say why it moved on).\n"
                      "- Green and not queued: the broker's `lab_pins_merge` log lines say why (`held_live_call`: a call holds pins, and it goes on by itself after it).\n"
                      "- Red: the failed step, and the pin bot's own tickets in the lab repository.\n"
                      "- Running or queued all this time: no runner takes it (`lab-infra-amd64-landing`).\n"
                      "- In the merge queue: what is ahead of it, and why that does not merge.\n\n"
                      "## What to do\n\nFix what keeps it from merging, in the pin bot, the broker or the lab's code. Do not pin the lab by hand.\n\n"
                      f"## Done when\n\n{lab}#{number} is merged, and the cause cannot hold the next one.",
                    lane="lead")]


def _weekday_minutes(since: datetime, until: datetime) -> float:
    """Minutes from `since` to `until` with Saturdays and Sundays (UTC) left out."""
    total, at = 0.0, since.astimezone(timezone.utc)
    until = until.astimezone(timezone.utc)
    while at < until:
        end = min(until, at.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
        if at.weekday() < 5:
            total += (end - at).total_seconds() / 60
        at = end
    return total


def check_shipping_stuck(github: dict, lab: dict | None = None) -> list[Finding]:
    """Changes that are done but not live (the tick's status feed, `flow`
    `middle`, each with `since`): approved and not merged, or merged and
    waiting at the lab pin, the roll-out or the Done-when check, longer than
    SHIPPING_STUCK_HOURS; or at the publish longer than
    SHIPPING_STUCK_PUBLISH_HOURS of weekdays. 2026-12-16: 7 at the pin and 6
    at the roll-out were held for good by causes in the engine, and nothing
    said so; 2026-12-21: 18 waited at the merge and 20 at the publish, the two
    steps this check then left out. One ticket a step on the lead's lane,
    fingerprinted by the ISO week, so it files at most once a week while it
    holds; each names the changes, what each waits for and the causes seen
    before. A tick asks where a few merged changes stand, in turn, so after
    the merge step the list is those the newest tick asked about. And the pin
    bot's own pull request, much sooner (`_pin_pull_stuck`)."""
    flow = github.get("flow")
    taken = parse_time(github.get("taken_at"))
    if not taken:
        return []
    out = _pin_pull_stuck(github, taken)
    if not isinstance(flow, dict):
        return out
    middle = flow.get("middle") or {}
    control = str(github.get("control_repo") or "")
    week = taken.strftime("%G-W%V")
    for step in SHIPPING_STUCK_STEPS:
        publish, merge = step == "publish", step == "merge"
        limit = SHIPPING_STUCK_PUBLISH_HOURS if publish else SHIPPING_STUCK_HOURS
        old = []
        for entry in middle.get(step) or []:
            since = parse_time(entry.get("since")) if isinstance(entry, dict) else None
            if since is not None and (_weekday_minutes(since, taken) if publish else minutes(since, taken)) >= limit * 60:
                old.append((entry, minutes(since, taken) / 60))
        if not old:
            continue
        old.sort(key=lambda found: -found[1])
        words, state = FLOW_STEP_WORDS[step], "approved" if merge else "merged"
        evidence = [f"{_flow_ticket(e)} {state} {e.get('since')}, at the {words} for {hours:.0f} hours"
                    + (f": {str(e['why'])[:240]}" if e.get("why") else "") for e, hours in old]
        over = f"{limit} hours" + (" of weekdays" if publish else "")
        said = f"{len(old)} {state} change(s) have waited at the {words} for more than {over}" + (
            "." if merge else " (of those the newest tick asked about; it asks a few in turn, so there may be more).")
        look = ("Each line above ends with what the change waits for" if merge else
                "Each line above ends with what the change waits for, and so does the `shipping/` comment on its tracker item")
        out.append(Finding(f"shipping_stuck:{step}", "shipping_stuck", "slow", f"{state.capitalize()} changes wait at the {words} for over {over}",
                           said, evidence, "ticket", control, {"step": step, "week": week},
                           f"{said}\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## Causes seen before\n\n{SHIPPING_STUCK_CAUSES[step]}.\n\n## What to do\n\n{look}. "
                             "Fix why that never comes in the engine, the repository's release or the lab's code, "
                             "so the next change flows by itself; never move a change by hand.\n\n## Done when\n\n"
                             f"The next shift doctor run finds no {state} change at the {words} older than {over}.",
                           lane="lead"))        # no `ops` kind: triage puts that on the coordinator's lane (policy.yml)
    return out


YIELD_MIN_STARTS = 10             # starts in a day before a day's starts per merge is judged


def check_yield_day(github: dict, lab: dict | None = None) -> list[Finding]:
    """How many starts one merge cost over the last day and week, and why the
    rest were thrown away (agentlib/yieldwatch.py; the yield audit of
    2026-12-14, when 979 starts made about 44 merges and the weekly
    `work_flowing` line named no cause). Every run: one report-only line with
    the day's and the week's numbers, the rejections by cause (as the status
    feed counts them) and the runs' endings, the largest first. When the
    last 24 hours spent more than FLOW_STARTS_PER_MERGE_MAX starts a merge
    (or YIELD_MIN_STARTS or more starts and no merge): one ticket on the
    coordinator's lane, fingerprinted by the day, with the top causes."""
    from . import yieldwatch
    found = github.get("yield_day")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not isinstance(found.get("day"), dict) or not taken:
        return []
    day, week = found["day"], found.get("week") or {}
    if not any(int(w.get(k) or 0) for w in (day, week) for k in ("starts", "merges")):
        return []                                    # nothing started or merged all week: nothing to say

    def numbers(w, name):
        spent = w.get("starts_per_merge")
        returned = w.get("returned_merges")
        return (f"{name}: {w.get('starts', 0)} starts, {w.get('merges', 0)} merges, "
                + (f"{spent} starts a merge" if spent is not None else "no merge")
                + f", {w.get('rejected', 0)} rejected ({yieldwatch.top_line(w.get('rejected_by') or {})}); "
                + f"runs ended: {yieldwatch.top_line(w.get('endings') or {})}"
                + (f"; {returned} {'ticket' if returned == 1 else 'tickets'} merged after review-cap requeue"
                   if returned is not None else ""))

    lines = [numbers(day, "Last 24 h"), numbers(week, "Last 7 days")]
    out = [Finding("yield_day:numbers", "yield_day", "info", "Starts per merge and why work is thrown away", lines[0], lines)]
    starts, spent = int(day.get("starts") or 0), day.get("starts_per_merge")
    over = (spent is not None and spent > FLOW_STARTS_PER_MERGE_MAX) or (spent is None and starts >= YIELD_MIN_STARTS)
    if starts >= YIELD_MIN_STARTS and over:
        control = str(github.get("control_repo") or "")
        when = taken.strftime("%Y-%m-%d")
        cost = f"{spent} starts" if spent is not None else f"{starts} starts and no merge"
        said = f"In the last 24 hours one merge cost {cost}; the ceiling is {FLOW_STARTS_PER_MERGE_MAX:g}."
        causes = [f"Rejected, by cause: {yieldwatch.top_line(day.get('rejected_by') or {}, 6)}",
                  f"Runs ended (not pushed), by cause: {yieldwatch.top_line(day.get('endings') or {}, 6)}",
                  f"Sent back, every cause (the system's checks too): {yieldwatch.top_line(day.get('sent_back_by') or {}, 6)}"]
        out.append(Finding(
            "yield_day:over", "yield_day", "slow", f"One merge cost {cost} in a day, over {FLOW_STARTS_PER_MERGE_MAX:g}", said,
            [said] + lines + causes, "ticket", control, {"what": "yield", "day": when},
            f"{said}\n\n## The numbers\n\n" + "\n".join(f"- {line}" for line in lines + causes)
            + "\n\n## What to do\n\nTake the largest cause above that is the system's own (a check the writer could not see coming, a "
              "ticket that cannot pass as written, a tool missing on the runner, a reviewer that gives no verdict) and fix why it happens, "
              "so the next run does not spend a start on it. A reviewer's cause that dominates goes into the writer's brief or the "
              "self-check before hand-in.\n\n## Done when\n\nA day's starts per merge is back at or under "
              f"{FLOW_STARTS_PER_MERGE_MAX:g} (agentlib/doctor.py `check_yield_day`), with no line moved to make it so.",
            lane="coordinator", kind="ops"))
    return out


# A writer model or plan that did real work on each of the last WORKED_DAYS days (agentlib/writersilence.py):
# a day's tokens at least WRITER_WORK_TOKENS, or at least WRITER_WORK_RUNS runs that reached the model.
WRITER_WORK_TOKENS = 1_000_000
WRITER_WORK_RUNS = 3
# ... and almost none in the last 24 hours: under this share of the least of those days (tokens, or runs when no day reported tokens).
WRITER_SILENT_SHARE = 0.10


def check_writers_silent(github: dict, lab: dict | None = None) -> list[Finding]:
    """A writer model or plan (one table, agentlib/writersilence.py
    WRITERS: the lab's model, each Claude account, the ChatGPT plan; Gemini
    reviews and never writes) that did real work on each of the last
    WORKED_DAYS days and almost none in the last 24 hours, while work waited
    for it: starts were given to it, or cards of the status feed wait with it
    as their last start's writer. One ticket on the coordinator's lane a day
    and writer, naming the drop, how its runs ended and the tickets started
    on it again and again. Quiet for a writer idle because nothing waits for
    it. From 2026-12-20 the lab's model fell from 77-91M tokens a day to
    0-4M for three days, unseen: 28 of its 30 starts ended before the model
    on two tickets whose carried work changed a file they no longer opened.
    A report-only line every run with each writer's days."""
    from . import writersilence
    found = github.get("writers_silent")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not isinstance(found.get("writers"), list) or not taken:
        return []
    days = int(found.get("days") or writersilence.WORKED_DAYS)
    control = str(github.get("control_repo") or "")
    lines, out = [], []
    for writer in found["writers"]:
        if not isinstance(writer, dict) or not isinstance(writer.get("plan"), str):
            continue
        name = str(writer.get("words") or writer["plan"]) + (f" ({writer['model']})" if writer.get("model") else "")
        if not writer.get("writes"):
            lines.append(f"{name}: reviews only and never writes (docs/gemini.md); no starts to watch")
            continue
        windows = [w for w in writer.get("windows") or [] if isinstance(w, dict)]
        if len(windows) != days + 1:
            continue
        today, past = windows[0], windows[1:]

        def day_words(w):
            return f"{int(w.get('starts') or 0)} starts, {int(w.get('runs') or 0)} reached the model, {int(w.get('tokens') or 0) / 1e6:.1f}M tokens"
        lines.append(f"{name}: last 24 h {day_words(today)}; the {days} days before: "
                     + "; ".join(f"{int(w.get('tokens') or 0) / 1e6:.1f}M tokens, {int(w.get('runs') or 0)} runs" for w in past))
        worked = all(int(w.get("tokens") or 0) >= WRITER_WORK_TOKENS or int(w.get("runs") or 0) >= WRITER_WORK_RUNS for w in past)
        measure = "tokens" if all(int(w.get("tokens") or 0) > 0 for w in past) else "runs"
        least = min(int(w.get(measure) or 0) for w in past)
        silent = int(today.get(measure) or 0) < WRITER_SILENT_SHARE * least
        starts, waiting = int(today.get("starts") or 0), int(writer.get("waiting") or 0)
        # Resting at its plan's own limit until a known reset (the tick's `gpt_until`, the broker's hold): quiet, not news.
        rests = str((found.get("resting") or {}).get(writer["plan"]) or "") if isinstance(found.get("resting"), dict) else ""
        if rests and (parse_time(rests) or taken) > taken:
            lines[-1] += f" (resting at its plan's limit until {rests})"
            continue
        if not (worked and silent and (starts or waiting)):
            continue
        endings = writer.get("endings") if isinstance(writer.get("endings"), dict) else {}
        restarted = [r for r in writer.get("restarted") or [] if isinstance(r, list) and len(r) == 2]
        drop = (f"{int(today.get('tokens') or 0) / 1e6:.1f}M tokens in the last 24 hours, after "
                + ", ".join(f"{int(w.get('tokens') or 0) / 1e6:.1f}M" for w in reversed(past)) + f" a day on the {days} days before")
        if measure == "runs":
            drop = (f"{int(today.get('runs') or 0)} runs reached the model in the last 24 hours, after "
                    + ", ".join(str(int(w.get("runs") or 0)) for w in reversed(past)) + f" a day on the {days} days before")
        said = f"{name} went almost silent: {drop}, while work waited for it"
        evidence = [said,
                    f"Last 24 hours: {day_words(today)}; {waiting} card{'s' if waiting != 1 else ''} of the status feed wait with it as their writer.",
                    f"How its runs ended: {yieldwatch_top(endings)}.",
                    "Tickets started on it more than once: " + (", ".join(f"{t} {n} times" for t, n in restarted) or "none") + "."]
        day = taken.strftime("%Y-%m-%d")
        out.append(Finding(
            f"writers_silent:{writer['plan']}", "writers_silent", "slow", said, said, evidence, "ticket", control,
            {"plan": writer["plan"], "day": day},
            "A writer that worked every day did almost nothing in the last day, and work was there for it: its starts ended "
            "before the model, or tickets waited for it. Its free or paid capacity stood still.\n\n## Evidence\n\n"
            + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\nTake the largest ending above. Its carried work changed a file the ticket does not open: the "
              "named tickets are started again and again with no model (scripts/work.py `not_open`); put the change back or narrow the "
              "ticket. A sign-in, a usage limit or the gateway: check the plan's account or the gateway. Tickets waiting and no start: "
              "read the tick's plan for why it does not choose this writer.\n\n## Done when\n\nThe writer's last 24 hours are back "
              f"over {WRITER_SILENT_SHARE:.0%} of its usual day (agentlib/doctor.py `check_writers_silent`), or it is idle because no ticket waits for it.",
            ticket_title=f"Get {writer.get('words') or writer['plan']} working again: almost no work in a day while tickets waited",
            lane="coordinator", kind="ops"))
    busy = any(int(w.get(k) or 0) for writer in found["writers"] if isinstance(writer, dict)
               for w in writer.get("windows") or [] if isinstance(w, dict) for k in ("starts", "tokens"))
    if lines and busy:                                   # nothing started or spent on any writer: nothing to say
        out.insert(0, Finding("writers_silent:numbers", "writers_silent", "info", "What each writer model and plan did, by day", lines[0], lines))
    return out


def yieldwatch_top(counts: dict) -> str:
    """The endings, the largest first, in yieldwatch's words; 'no handoff note' with none."""
    from . import yieldwatch
    return yieldwatch.top_line(counts, 5) if counts else "no handoff note in the last 24 hours"


SCHEDULE_FILING_HOURS = 48
REPORT_UNUSED_MIN = 5            # findings ended in two weeks before a job's yield is judged
REPORT_UNUSED_SHARE = 0.8        # ... and the share of them that ended with no work


def check_schedule_filing(github: dict, lab: dict | None = None) -> list[Finding]:
    """A scheduled job filed a GitHub issue itself, in a business whose
    business.yml names a tracker (agentlib/schedroute.py; the owner,
    2026-12-09): its findings belong in the tracker, their GitHub copies are
    the tick's, and its run records are filed closed. One finding a day on
    the coordinator's lane, naming each such issue: an engine out of date
    on this business's pin, or a path that still files to GitHub."""
    found = github.get("schedule_filing") or {}
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not found.get("tracker") or not taken:
        return []
    out = []
    issues = [i for i in found.get("issues") or [] if isinstance(i, dict)]
    if issues:
        day = taken.strftime("%Y-%m-%d")
        named = [f"[{i['repo']}#{i['number']}]({i.get('url') or ''}) {str(i.get('title') or '')[:100]}"
                 + (" (a run record left open)" if i.get("record") else "") for i in issues[:20]]
        said = f"{len(issues)} GitHub issue(s) were filed by scheduled jobs in {SCHEDULE_FILING_HOURS} h, though {found['tracker']} is the tracker"
        control = str(github.get("control_repo") or "")
        out.append(Finding("schedule_filing:github", "schedule_filing", "slow", "Scheduled jobs filed GitHub issues instead of tracker tickets", said,
                           [said] + named, "ticket", control, {"day": day, "count": len(issues)},
                           f"{said}.\n\n## The issues\n\n" + "\n".join(f"- {line}" for line in named) +
                           "\n\n## What to do\n\nFind the path that filed each (its footer names the job) and route it through "
                           "agentlib/schedroute.py, or take the engine onto this business's pin. Then close each issue with a link to "
                           "its tracker ticket (the lead's pile pass does it for the control repository).\n\n## Done when\n\nThe next "
                           "shift doctor run finds no GitHub issue a scheduled job filed itself.", lane="coordinator", kind="ops"))
    if found.get("unread"):
        out.append(Finding("schedule_filing:unread", "schedule_filing", "info", "Schedule-filed issues could not be searched", str(found["unread"])[:200]))
    return out


def check_report_work(github: dict, lab: dict | None = None) -> list[Finding]:
    """Reports must lead to real work (the owner, 2026-12-09): from the
    tick's `report_work` (planner `report_work_numbers`), per job:

      * its findings waited more than a day with no started work: one
        finding a day on the lead's lane, naming them, for the lead to end
        each one of three ways (work a ghost starts; closed as already done,
        with the evidence; closed as not needed, with the reason), VECTOR
        when the lead is stuck;
      * at least REPORT_UNUSED_MIN of its findings ended in two weeks and
        REPORT_UNUSED_SHARE of them with no work: the job is the system's to
        fix, so one finding a week on the lead's lane: tune its prompt or
        thresholds by a pull request, or retire it with the reason on its page.

    Never the owner's: nothing here asks a founder or makes a Needs-you card."""
    found = (github.get("schedule_filing") or {}).get("report_work")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not taken:
        return []
    control, day, week = str(github.get("control_repo") or ""), taken.strftime("%Y-%m-%d"), taken.strftime("%G-W%V")
    out = []
    for job, numbers in sorted(found.items()):
        if not isinstance(numbers, dict):
            continue
        waiting = [w for w in numbers.get("waiting") or [] if isinstance(w, dict)]
        if waiting and not numbers.get("started"):
            lines = [f"{w.get('ref') or 'not in the tracker yet'}: {str(w.get('title') or '')[:100]} ({w.get('hours')} h)" for w in waiting]
            said = f"The job `{job}` found {len(waiting)} problem(s) more than a day ago and no work has started on any"
            out.append(Finding(f"report_work:{job}", "report_work", "slow", f"Findings of {job} wait a day with no work started", said,
                               [said] + lines, "ticket", control, {"job": job, "day": day},
                               f"{said}.\n\n## The findings\n\n" + "\n".join(f"- {line}" for line in lines) +
                               "\n\n## What to do\n\nThe lead ends each one of three ways, today: work (promote it so a ghost starts it, or "
                               "narrow it until one can); closed as already done, with the evidence (a pull request, a commit, or the check "
                               "now passing); or closed as not needed, with the reason. VECTOR takes it if the lead is stuck. Nothing here "
                               "goes to a founder.\n\n## Done when\n\nEach finding above has started work or is closed with its evidence "
                               "or reason, and the next shift doctor run finds none of this job's waiting.", lane="lead", kind="ops"))
        ended, unused = int(numbers.get("started") or 0) + int(numbers.get("ended_unused") or 0), int(numbers.get("ended_unused") or 0)
        if ended >= REPORT_UNUSED_MIN and unused / ended >= REPORT_UNUSED_SHARE:
            said = (f"The job `{job}`: {unused} of its {ended} findings ended in two weeks closed as already done or not needed, with no work")
            out.append(Finding(f"report_unused:{job}", "report_work", "slow", f"{job} keeps finding what needs no work", said, [said],
                               "ticket", control, {"job": job, "week": week},
                               f"{said}.\n\n## What to do\n\nThe job is the system's to fix: tune its prompt or its thresholds "
                               f"(schedules/{job}.md) by a pull request so it files only what needs work, or retire it with the reason "
                               "written on its rolling page. Nothing here goes to a founder.\n\n## Done when\n\nThe job's next two weeks "
                               "of findings mostly become started work, or the job is retired with its reason on its page.",
                               lane="lead", kind="ops"))
    return out


# The broker's queue of the lead's requests: past this many minutes for the
# oldest (two ticks), the lead is falling behind.
LEAD_BACKLOG_MINUTES = 30


def check_lead_backlog(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lead's requests back up at the broker: the oldest has waited more
    than LEAD_BACKLOG_MINUTES (the tick's `lead_backlog`, from the broker's
    `queue`). On 2026-12-15, 40 waited and the tick saw 10 a pass, so each
    waited about an hour and the queue grew. One finding a day on the
    coordinator's lane with the numbers."""
    found = (github.get("schedule_filing") or {}).get("lead_backlog")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not taken:
        return []
    pending, served, oldest = (int(found.get(k) or 0) for k in ("pending", "served", "oldest_age_seconds"))
    if oldest <= LEAD_BACKLOG_MINUTES * 60:
        return []
    control, day = str(github.get("control_repo") or ""), taken.strftime("%Y-%m-%d")
    said = f"{pending} request(s) of the lead wait at the broker, {served} served a tick; the oldest has waited {oldest // 60} min"
    return [Finding("lead_backlog", "lead_backlog", "slow", "The lead's requests back up at the broker", said, [said], "ticket", control, {"day": day},
                    f"{said}.\n\n## What to do\n\nFind what keeps requests waiting: the day's caps on the lead's items (they wait for room "
                    "by design: see `unfiled_tickets`), a tick that runs out of time before it decides them, or more than one answer of the broker "
                    "holds (broker.py MAX_LEAD_SERVED_BYTES). Never by asking a founder.\n\n## Done when\n\n"
                    "The next shift doctor run finds the oldest request waiting less than two ticks.",
                    lane="coordinator", kind="ops")]

# The broker's memory of the lead's request ids (broker.py MAX_LEAD_SEEN): at
# its most every new request is refused as full. Warned at this share.
LEAD_SEEN_WARN = 0.8


def check_lead_seen(github: dict, lab: dict | None = None) -> list[Finding]:
    """The broker remembers each of the lead's request ids for a week, at
    most `seen_most`, and refuses every new request once it holds that many.
    On 2026-12-19 it held 5,000 from 23:00 UTC, and every move VECTOR made on
    a stopped ticket was refused for hours while the cards on its lane did not
    fall. Warned at LEAD_SEEN_WARN of the most, one finding a day on the
    coordinator's lane, before it refuses anything."""
    found = (github.get("schedule_filing") or {}).get("lead_backlog")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not taken:
        return []
    seen, most = found.get("seen"), found.get("seen_most")
    if isinstance(seen, bool) or isinstance(most, bool) or not isinstance(seen, int) or not isinstance(most, int) or most <= 0:
        return []
    if seen < LEAD_SEEN_WARN * most:
        return []
    control, day = str(github.get("control_repo") or ""), taken.strftime("%Y-%m-%d")
    full = seen >= most
    said = (f"The broker remembers {seen:,} of the lead's request ids, {100 * seen // most}% of its most ({most:,})"
            + ("; it refuses every new request of the lead as full" if full else "; at its most it refuses every new request of the lead"))
    return [Finding("lead_seen", "lead_seen", "block" if full else "slow", "The broker's memory of the lead's requests is nearly full",
                    said, [said], "ticket", control, {"day": day},
                    f"{said}.\n\n## What to do\n\nRaise broker.py MAX_LEAD_SEEN (each id is 32 hex characters), or find why the lead sends "
                    "so many more requests than before (a loop re-sending the same move with new ids). Never shorten LEAD_SEEN_SECONDS below "
                    "LEAD_PENDING_SECONDS: a request sent twice is taken once only while its id is remembered.\n\n## Done when\n\n"
                    "The next shift doctor run finds the broker's memory under the warning share.",
                    lane="coordinator", kind="ops")]


# Ticks whose Plan found no GitHub allowance left (`outcome=no_allowance` on the Plan cost line):
# this many within one hour is a finding. From 2026-12-20 16:00 UTC the ticks planned once or twice
# an hour and found none 6 to 21 times, for more than a day before anyone looked.
PLAN_ALLOWANCE_CUTS = 2


def check_plan_allowance(github: dict, lab: dict | None = None) -> list[Finding]:
    """The tick's Plan out of the App's GitHub allowance PLAN_ALLOWANCE_CUTS times or more in the
    last hour (`plan_outcomes`, the Plan cost lines): nothing is started, answered or moved on
    those ticks. One finding an hour on the coordinator's lane, `block` when no Plan in that hour
    went through, with what to look at: each job's "GitHub calls" line and the GitHub spend ledger."""
    taken = parse_time(github.get("taken_at"))
    plans = [p for p in github.get("plan_outcomes") or [] if isinstance(p, dict)]
    if taken is None or not plans:
        return []
    hour = [p for p in plans if (at := parse_time(p.get("at"))) is not None and taken - timedelta(hours=1) <= at <= taken]
    cut = [p for p in hour if p.get("outcome") == "no_allowance"]
    if len(cut) < PLAN_ALLOWANCE_CUTS:
        return []
    # Only a Plan that went through (`ok`) counts as planned: failed, crashed or out of time planned nothing either.
    went = len([p for p in hour if p.get("outcome") == "ok"])
    control = str(github.get("control_repo") or "")
    said = (f"In the hour to {taken:%H:%M} UTC, {len(cut)} of {len(hour)} ticks found no GitHub allowance left and planned nothing"
            + ("; none planned" if not went else f"; {went} planned"))
    evidence = [said] + [f"{p.get('at')}: {p.get('outcome')}" for p in sorted(hour, key=lambda p: str(p.get("at")))[-12:]]
    return [Finding(f"plan_allowance:{taken:%Y-%m-%dT%H}", "plan_allowance", "block" if not went else "slow",
                    "The tick is out of GitHub's allowance", said, evidence, "ticket", control, {"hour": f"{taken:%Y-%m-%dT%H}"},
                    f"{said}. A tick that plans nothing starts no work, answers nothing and moves no card.\n\n## What to do\n\n"
                    "Find what spends the App's hour: the `GitHub spend` ledger sums each workflow's jobs, and each step prints a "
                    "\"GitHub calls\" line with its most-used reads. On 2026-12-21 it was work runs paging whole ledgers from GitHub "
                    "because the store's copies were too old (\"read from GitHub (stale_copy)\" in a run's log).\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence) + "\n\n## Done when\n\nAn hour of ticks with fewer than "
                    f"{PLAN_ALLOWANCE_CUTS} `no_allowance` Plans.",
                    lane="coordinator", kind="ops")]


# A copy of a ledger older than this is not on its way any more: the session store's run makes one every 20 to 30 minutes.
LEDGER_COPY_MINUTES = 60


def check_ledger_copies(github: dict, lab: dict | None = None) -> list[Finding]:
    """The session store's copy of a ledger that work runs read is over LEDGER_COPY_MINUTES old, or was never made
    (`ledger_copies`, by the doctor's own ledgers file): past 40 minutes a run stops before its model for most of them, and
    its ticket waits for the next copy (planner.py `copy_wait`). One finding until the copies are made again."""
    old = [c for c in github.get("ledger_copies") or [] if isinstance(c, dict) and (c.get("minutes") is None or c["minutes"] > LEDGER_COPY_MINUTES)]
    if not old:
        return []
    evidence = [f"{c.get('ledger')}: " + ("never copied whole" if c.get("minutes") is None else f"{c['minutes']} minutes old") for c in old]
    said = f"The lab's copies of {len(old)} ledger(s) that work runs read are more than an hour old: {'; '.join(evidence)}"
    return [Finding("ledger_copies", "ledger_copies", "block", "The lab's copies of the ledgers are not being renewed", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), {"what": "old"},
                    f"{said}.\n\nA work run that finds one too old stops before its model, and its ticket waits for the next copy: no start is lost, "
                    "but little new work begins.\n\n## What to do\n\nThe session store's run makes them (`sessions-tick.yml`: by its own schedule, by each "
                    "tick's end, and by the lab when GitHub leaves it out). Read its newest runs: did one start, and which ledger does its log say it "
                    "could not copy, and why? Never raise how old a copy may be: merges and approvals are decided on the same ledgers.\n\n"
                    "## Done when\n\nThe next shift doctor run finds every copy under an hour old.",
                    lane="coordinator", kind="ops")]


# This many ticks in a row that weren't told how many places the lab's room for models has.
FORGE_ROOM_TICKS = 2


def check_forge_room(github: dict, lab: dict | None = None) -> list[Finding]:
    """The newest FORGE_ROOM_TICKS ticks weren't told how many places the lab's room for models has (`plan_outcomes`, the
    Plan cost lines' `forge_room`), so they counted on one (planner.py `forge_place`) and most of the room may stand
    empty. Only ticks of a company with models there say it. One finding until a tick is told again."""
    told = sorted((p for p in github.get("plan_outcomes") or [] if isinstance(p, dict) and "forge_room" in p), key=lambda p: str(p.get("at")), reverse=True)
    unsaid = told[:next((n for n, p in enumerate(told) if p["forge_room"] != "unsaid"), len(told))]
    if len(unsaid) < FORGE_ROOM_TICKS:
        return []
    said = (f"{len(unsaid)} ticks in a row, the last at {unsaid[0].get('at')}, weren't told how many places the lab's room for models has. "
            "Each counted on one place, so runs on the lab's forge start slower than they could")
    return [Finding("forge_room", "forge_room", "slow", "The lab doesn't say how many places its room for models has", said,
                    [said] + [f"{p.get('at')}: not said" for p in unsaid[:12]], "ticket", str(github.get("control_repo") or ""), {"what": "unsaid"},
                    f"{said}.\n\n## What to do\n\nThe number is the lab's own setting of its runner registrar, read by the lab's Prometheus and answered "
                    "by the account broker (`POST /v1/shell-places`, the set `room-model`). See which of the three doesn't say it: the tick's log has "
                    "the line \"The shell sets' places in the lab\", and says when the whole answer is missing or too old.\n\n## Done when\n\n"
                    "The next tick's log names `room-model` among the places.",
                    lane="coordinator", kind="ops")]


# A tracker item the lead accepted for filing ("within a tick") and has not
# filed: past this many minutes (two ticks), a ticket on the coordinator's lane.
UNFILED_MINUTES = 30
UNFILED_NAMED = 20


def check_unfiled_tickets(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lead told someone it is filing a tracker item, and two ticks on it
    is not filed (the tick's `unfiled_tickets`, planner `unfiled_tickets`):
    one waiting for the day's cap more than UNFILED_MINUTES, one the tick
    refused in the last 24 hours (a `never` of `lead_ticket`), or any request
    of the lead's that expired undecided at the broker (its `expired`, served
    to the tick since 2026-12-15). On 2026-12-14
    every proposal past the 20th in 24 hours was answered `never` and lost
    after the lead had said "within a tick", and nothing noticed for a day.
    One finding a day on the coordinator's lane, naming each, with what to
    do: raise the cap or file them, and fix the rule that refused them."""
    found = (github.get("schedule_filing") or {}).get("unfiled_tickets")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not taken:
        return []
    late = []
    for item in found.get("waiting") or []:
        since = parse_time(item.get("since")) if isinstance(item, dict) else None
        if since is not None and (taken - since).total_seconds() / 60 > UNFILED_MINUTES:
            late.append(f"\"{str(item.get('title') or '')[:100]}\" (request {str(item.get('request_id') or '')[:8]}) waits "
                        f"{int((taken - since).total_seconds() // 60)} min: {item.get('why')}")
    refused = [f"request {str(item.get('request') or '')[:8]} refused at {item.get('at')}: {item.get('rule')}"
               for item in found.get("refused") or [] if isinstance(item, dict)]
    # A request that expired undecided at the broker (LEAD_PENDING_SECONDS): it vanished with no answer at all.
    expired = [f"\"{str(item.get('title') or '')[:100]}\" ({item.get('kind') or 'request'} {str(item.get('request_id') or '')[:8]}) expired "
               f"undecided at the broker at {item.get('at')}" for item in found.get("expired") or [] if isinstance(item, dict)]
    if not late and not refused and not expired:
        return []
    lines = (late + refused + expired)[:UNFILED_NAMED]
    control, day = str(github.get("control_repo") or ""), taken.strftime("%Y-%m-%d")
    said = (f"{len(late)} tracker item(s) the lead accepted wait more than two ticks, {len(refused)} were refused and {len(expired)} request(s) "
            "of the lead expired undecided in the last 24 hours")
    return [Finding("unfiled_tickets", "unfiled_tickets", "slow", "Tracker items the lead accepted are not filed", said, [said] + lines,
                    "ticket", control, {"day": day},
                    f"{said}.\n\n## The items\n\n" + "\n".join(f"- {line}" for line in lines) +
                    "\n\n## What to do\n\nFor an expired request: find why no tick decided it within a day (the broker serves ten a tick, in turn), and have "
                    "it sent again. For a cap (`tracker-items.proposals_per_day`, `tracker-items.per_day`): raise it in policy.yml if the "
                    "company files more than that on purpose, or find what is filing so many. For any other rule: fix it, and have each "
                    "refused item proposed again (the lead's channel keeps its words). Never by asking a founder.\n\n## Done when\n\n"
                    "Every item above is in the tracker, and the next shift doctor run finds none waiting past two ticks.",
                    lane="coordinator", kind="ops")]

# The owner's Needs you (the owner, 2026-11-30 and 2026-12-09: only money, a
# purchase, a secret or sign-in only his account gives, legal terms, arming or
# an outward send in his name reach him). Past OWNER_LIST_MAX cards, with any
# that are not his, one finding a day on the coordinator's lane.
OWNER_LIST_MAX = 15
OWNER_LIST_NAMED = 20


def check_owner_list(github: dict, lab: dict | None = None) -> list[Finding]:
    """The owner's Needs you grew past OWNER_LIST_MAX cards and some of them
    are not his (the tick's `owner_list`, agentlib/keepplan.py: a card with
    no reason only he can give, or a security rotate card whose finding he
    accepted already and that should have closed). On 2026-12-14 it held 94
    cards, 90 of them rotate cards he declined a week before, and no check
    counted them. One finding a day on the coordinator's lane, naming those
    that are not his: each ends as work, closed as done, or closed as not
    needed, by VECTOR or the coordinator, and the path that put it there is
    fixed. Never a question to a founder."""
    found = (github.get("schedule_filing") or {}).get("owner_list")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(found, dict) or not taken:
        return []
    count, wrong = int(found.get("count") or 0), int(found.get("not_owners_count") or 0)
    if count <= OWNER_LIST_MAX or wrong <= 0:
        return []
    named = [c for c in found.get("not_owners") or [] if isinstance(c, dict) and c.get("card")][:OWNER_LIST_NAMED]
    control, day = str(github.get("control_repo") or ""), taken.strftime("%Y-%m-%d")
    said = (f"The owner's Needs you holds {count} cards (more than {OWNER_LIST_MAX}), and {wrong} of them are not his: "
            + ", ".join(str(c["card"]) for c in named) + (f" and {wrong - len(named)} more" if wrong > len(named) else ""))
    lines = [f"{c['card']}: {str(c.get('title') or '')[:100]} ({str(c.get('why') or '')[:140]})" for c in named]
    return [Finding("owner_list", "owner_list", "slow", f"{wrong} of the owner's {count} Needs-you cards are not his", said, [said] + lines,
                    "ticket", control, {"day": day},
                    f"{said}.\n\n## The cards\n\n" + "\n".join(f"- {line}" for line in lines) +
                    "\n\n## What to do\n\nVECTOR or the coordinator ends each card above one of three ways, today: work (a ticket a "
                    "ghost starts), closed as done with the evidence, or closed as not needed with the reason (the MCP's `close_card`, "
                    "`decide_proposal`). Then fix the path that put them in his lane (the job or rule that labelled them "
                    "`needs-owner`), so the next one lands on the right desk. Never by asking him.\n\n## Done when\n\nThe next shift "
                    "doctor run finds the owner's list at or under the limit, or holding only cards that are his.",
                    lane="coordinator", kind="ops")]

# The lab forge's Jobs: the nightly dump and the 15-minute mirrors Job. Past
# these, the lab's ForgejoBackupStale and ForgejoMirrorsStale alarms say the same.
FORGE_JOB_LIMIT_S = {"forgejo-backup": 30 * 3600, "forgejo-mirrors": 2 * 3600}
FORGE_DEPLOYMENTS = ("forgejo", "forgejo-postgres")


def check_forge(github: dict, lab: dict | None = None) -> list[Finding]:
    """The company's lab forge (the lab's helm/forgejo, docs/forgejo.md; #2860)
    is down, its nightly dump is old, or its mirrors stopped following the git
    mirror. Nothing in the engine depends on it until forge phase 2, so it is a
    `slow` ticket for the lead, never a block. From the lab's general queries,
    in the forge's namespaces (forgejo-<business>): `deploy_unavailable_minutes_15m`
    (Forgejo or its Postgres with no available replica all of the last 15
    minutes) and `cronjob_last_success` (when the dump and the mirrors Job
    last succeeded, against the run's `taken_at`); nothing while the lab does
    not answer. One ticket per namespace and day."""
    by_namespace: dict[str, list[str]] = {}
    for item in lab_series(lab, "deploy_unavailable_minutes_15m") or []:
        namespace, deployment = str(item["labels"].get("namespace") or ""), str(item["labels"].get("deployment") or "")
        if namespace.startswith("forgejo-") and deployment in FORGE_DEPLOYMENTS and float(item["value"]) >= 15:
            by_namespace.setdefault(namespace, []).append(f"`{deployment}` has had no ready pod for the last 15 minutes.")
    try:
        now = markers.parse_time(str(github.get("taken_at") or "")).timestamp()
    except ValueError:
        now = None
    for item in lab_series(lab, "cronjob_last_success") or [] if now else []:
        namespace, cronjob = str(item["labels"].get("namespace") or ""), str(item["labels"].get("cronjob") or "")
        limit = FORGE_JOB_LIMIT_S.get(cronjob)
        age = now - float(item["value"])
        if namespace.startswith("forgejo-") and limit and age > limit:
            what = "nightly database dump" if cronjob == "forgejo-backup" else "mirrors Job"
            by_namespace.setdefault(namespace, []).append(f"The {what} (`{cronjob}`) last succeeded {round(age / 3600, 1)} h ago.")
    day = str(github.get("taken_at") or "")[:10]
    out = []
    for namespace, evidence in sorted(by_namespace.items()):
        evidence = evidence + [f"Read `kubectl --context default -n {namespace} get pods,jobs` and the newest pod's or Job's log: "
                               "`mirror_failed` or `mirror_stale` name a repository, a dump names Postgres's own error."]
        out.append(Finding(f"forge:{namespace}:{day}", "forge", "slow", "The lab forge needs a look",
                           evidence[0], evidence, "ticket", str(github.get("control_repo") or ""), {"namespace": namespace, "day": day},
                           "The shift doctor found the company's lab forge (the lab's docs/forgejo.md) down, without a fresh "
                           "database dump, or with mirrors that stopped following the lab's git mirror. Nothing in the engine "
                           "depends on it yet, so nothing stops, but the forge is where ghosts' work moves next.\n\n"
                           "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nRead the pod's or the Job's log. A mirror that cannot be made names its "
                             "repository (`mirror_failed`; the git mirror may lack it: its `/v1/status`). A stale mirror is "
                             "synced again by the next run; if it stays stale, Forgejo's own log says why. A failed dump names "
                             "Postgres's error. Fix it in the lab repository's helm/forgejo, never by hand in the pod.\n\n"
                             "## Done when\n\nForgejo and its Postgres are ready, both Jobs succeeded within their limits, and "
                             "the next shift doctor run files nothing.",
                           ticket_title="Get the lab forge healthy again", lane="lead"))
    return out


# The control server in trouble. Both from 2026-12-08 to 12-16: ten updates over
# 5 s in an hour came in 8 to 10 hours of each bad day and none of 12-09 or
# 12-10; the CPU's lowest share over 15 minutes reached 75% in five hours of the
# week, all on 12-14 and 12-16, and 85% never, not on the night it lost four controllers.
CONTROL_SLOW_UPDATES = 10
CONTROL_CPU = 0.75


def check_control_server(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lab's control server is too slow for its controllers. k3s keeps the
    cluster's state in SQLite, one writer at a time; every 5 minutes its
    compaction holds all the others, for seconds when CPU is short. Controllers
    give a lease renewal 5 s: on 2026-12-16 gpu-operator, its feature discovery,
    Argo's image updater and the NFS provisioner stopped within minutes, and
    nothing said so. From the lab's `control_server` query; one `block` ticket
    while it lasts, for the lead, in the lab repository."""
    read = lab_map(lab, "control_server", "what") or {}
    slow, busy = read.get("updates_over_5s_1h", 0.0), read.get("cpu_15m", 0.0)
    evidence = []
    if slow >= CONTROL_SLOW_UPDATES:
        evidence.append(f"{round(slow)} writes to the cluster's datastore took over 5 seconds in the last hour; a controller that cannot renew its lease in 5 seconds stops.")
    if busy >= CONTROL_CPU:
        evidence.append(f"The control server has been at least {round(busy * 100)}% busy for 15 minutes.")
    if not evidence:
        return []
    body = ("The shift doctor found the lab's control server (`a control-plane node`) too slow for the controllers that depend on it. "
            "Everything that starts, stops or renews a lease in the cluster goes through it.\n\n"
            "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\nIts datastore is SQLite, one writer at a time, and a compaction every 5 minutes holds the rest while CPU is "
              "short. Over 2026-12-13 to 12-16 slow writes nearly vanished under about 60% busy. So take CPU off it: the biggest pods on "
              "the node that need not be there (`docs/ARCHITECTURE.md`; in Prometheus, `container_cpu_usage_seconds_total{node=\"a control-plane node\"}`), "
              "then more cores (`proxmox_vms` in `ansible/inventory/group_vars/all/all.yml`, which needs a quiet hour). Read-only until then; "
              "change it in Git, never by hand.\n\n"
              "## Done when\n\nTwo shift doctor runs in a row find neither.")
    return [Finding("control_server", "control_server", "block", "The lab's control server is too slow for its controllers", evidence[0], evidence,
                    "ticket", str(github.get("lab_repo") or github.get("control_repo") or ""), {"slow_updates": round(slow), "busy": round(busy, 2)}, body,
                    ticket_title="Give the lab's control server CPU to spare", lane="lead", kind="ops")]


# The router's names (ticket 559, control#6066): the lab repository's file that
# lists them, and how long after a change to it the router may still be behind
# before that is drift: the lab applies a merged change by itself (lab-infra
# ticket 5821), within minutes; the doctor runs hourly.
ROUTER_NAMES_FILE = "ansible/inventory/group_vars/gateway.yml"
ROUTER_APPLY_MINUTES = 60
_ROUTER_LIST = re.compile(r"^nginx_services:\s*(\[\s*\])?\s*(?:#.*)?$")
_ROUTER_NAME = re.compile(r"""^\s*-\s*name:\s*["']?([A-Za-z0-9][A-Za-z0-9-]*)["']?\s*(?:#.*)?$""")
_TOP_LEVEL = re.compile(r"^[^\s#]")


def parse_router_names(text: str | None) -> list | None:
    """The lab names the lab repository gives the router's reverse proxy: each
    `- name:` of `nginx_services` in ROUTER_NAMES_FILE, lowercased and sorted.
    None when there is no text or no such list (then nothing is compared)."""
    if not isinstance(text, str):
        return None
    names, inside, found = set(), False, False
    for line in text.splitlines():
        if _ROUTER_LIST.match(line):
            inside = found = True
            continue
        if inside and _TOP_LEVEL.match(line):
            inside = False
        if inside:
            name = _ROUTER_NAME.match(line)
            if name:
                names.add(name.group(1).lower())
    return sorted(names) if found else None


def router_served(lab: dict | None) -> set | None:
    """The names the router serves now, from the lab's optional
    `router_served_names` query: one series per name (label `name`, the first
    label of the host, as `nginx_services` writes it), value 1 while the
    router's live configuration serves it. None when it was not answered, and
    when it answered no series at all: Prometheus answers a metric nobody
    publishes (yet) with an empty vector, so an empty answer cannot tell a
    router serving nothing from a metric not there yet."""
    series = lab_series(lab, "router_served_names")
    if not series:
        return None
    return {str(s["labels"]["name"]).strip().lower() for s in series if s["value"] > 0 and str(s["labels"].get("name") or "").strip()}


def check_router_names(github: dict, lab: dict | None = None) -> list[Finding]:
    """The router serves other lab names than the lab repository gives it
   : a name merged into ROUTER_NAMES_FILE that the router does not
    serve (its apply failed or never ran: on 2026-12-02 the live view of
    VECTOR's desk answered "not found", its name merged on 11-30 and the play
    not run since), or one it still serves that the file no longer has. The
    repository's names come from the collection (`router_names`, with when the
    file last changed: `router_names_changed_at`), the router's from the lab's
    `router_served_names`. Nothing while either is unread, or within
    ROUTER_APPLY_MINUTES of a change to the file. One ticket on the lead's lane
    in the lab repository, which closes itself once the two agree."""
    listed, served = github.get("router_names"), router_served(lab)
    if not isinstance(listed, list) or served is None:
        return []
    now, changed = parse_time(github.get("taken_at")), parse_time(github.get("router_names_changed_at"))
    if now and changed and minutes(changed, now) < ROUTER_APPLY_MINUTES:
        return []
    missing, extra = sorted(set(listed) - served), sorted(served - set(listed))
    if not missing and not extra:
        return []
    evidence = ([f"In the repository, not served by the router: {', '.join(missing)}."] if missing else []) + (
        [f"Served by the router, no longer in the repository: {', '.join(extra)}."] if extra else [])
    if changed:
        evidence.append(f"`{ROUTER_NAMES_FILE}` last changed at {iso(changed)}.")
    summary = (f"{len(missing)} lab name(s) in the repository the router does not serve" if missing else "") + (
        " and " if missing and extra else "") + (f"{len(extra)} it serves that the repository no longer has" if extra else "")
    body = ("The shift doctor compared the lab names the lab repository gives the router's reverse proxy (`nginx_services` in `"
            + ROUTER_NAMES_FILE + "`) with the names the router serves now (the lab's `router_served_names`), and they differ. "
            "A merged change to the router's names is applied by the lab itself; when they differ, that apply failed or did not run, "
            "and a name merged but not served answers \"not found\" (2026-12-02: the live view of VECTOR's desk).\n\n## Evidence\n\n"
            + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\nLook at the lab's last apply of the router's configuration: whether it ran for the newest change to `"
            + ROUTER_NAMES_FILE + "`, and why it failed or backed out. Apply it again from the default branch, never by hand on the router. "
            "If a name was removed on purpose and the router still serves it, the apply has not run since the removal.\n\n"
            "## Done when\n\nTwo shift doctor runs in a row find the repository's names and the router's the same.")
    return [Finding("router_names", "router_names", "slow", "The router serves other lab names than the lab repository gives it", summary, evidence,
                    "ticket", str(github.get("lab_repo") or github.get("control_repo") or ""), {"missing": missing, "extra": extra}, body,
                    ticket_title="Apply the lab repository's router names: the router serves others", lane="lead", kind="ops",
                    paths=[ROUTER_NAMES_FILE])]


# What the machines run with (control#7168): the lab repository's inventory, which gives each its kubelet arguments and
# names the differences that wait on purpose, and the file that says which machines have the sandbox runtime.
NODE_SETTINGS_FILE = "ansible/inventory/hosts.yml"
NODE_RUNTIME_FILE = "helm/arc-runners/values.yaml"
NODE_SETTINGS_MINUTES = 60
_YAML_KEY = re.compile(r"""^( *)["']?([A-Za-z0-9_][A-Za-z0-9_./-]*)["']?:(?:\s+(.*))?$""")
_YAML_ITEM = re.compile(r"^( *)-\s+(.*)$")
_NODE_WAITS = re.compile(r"^(\S+) (\S.*?) until (\d{4}-\d\d-\d\d)(?:: .*)?$")


def _yaml_scalar(text: str | None) -> str:
    text = (text or "").strip()
    if text[:1] in ("'", '"'):
        return text[1:].partition(text[0])[0]
    return re.split(r"(?:^|\s)#", text, maxsplit=1)[0].strip()


def yaml_paths(text: str | None) -> dict:
    """A plain block YAML file as {path of keys: its text, or its list of texts}: the runners have no YAML library.
    What this small reader does not know (anchors, several lines of text) it reads as text or leaves out."""
    out, stack = {}, []
    for line in (text or "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item, key = _YAML_ITEM.match(line), _YAML_KEY.match(line)
        if item:
            while stack and stack[-1][0] > len(item.group(1)):
                stack.pop()
            path = tuple(k for _, k in stack)
            if not isinstance(out.get(path), list):
                out[path] = []
            out[path].append(_yaml_scalar(item.group(2)))
        elif key:
            while stack and stack[-1][0] >= len(key.group(1)):
                stack.pop()
            stack.append((len(key.group(1)), key.group(2)))
            value = _yaml_scalar(key.group(3))
            out[tuple(k for _, k in stack)] = [] if value == "[]" else [_yaml_scalar(v) for v in value[1:-1].split(",")] if value[:1] == "[" and value[-1:] == "]" else value
    return out


def parse_node_settings(inventory: str | None, runtimes: str | None) -> tuple:
    """([{"node", "host" (its name in the inventory), "args": {kubelet argument: value}, "runtimes": [names]}], [the
    notes of `node_settings_waiting`]) of the lab repository, for every machine of the inventory but the cluster's control
    plane; (None, None) when either file does not say it.

    A machine takes `k3s_kubelet_memory_args` from its own entry, else from the nearest group that has it. Every one also
    has the lab's own resolv.conf (its value is not compared: another file says it)."""
    paths, parents, host_group = yaml_paths(inventory), {}, {}
    kata = yaml_paths(runtimes).get(("sandboxRuntime", "nodes"))
    for path in paths:
        if len(path) >= 3 and path[-2] == "children":
            parents.setdefault(path[-1], []).append(path[-3])
        elif len(path) >= 3 and path[-2] == "hosts":
            host_group.setdefault(path[-1], []).append(path[-3])
    own = {(path[-3], path[-1]): value for path, value in paths.items() if len(path) >= 3 and path[-2] == "vars"}
    theirs = {(path[-2], path[-1]): value for path, value in paths.items() if len(path) >= 3 and path[-3] == "hosts"}
    rows = []
    for host, groups in sorted(host_group.items()):
        above = list(groups)
        for group in above:         # (grows as it goes: the nearest first)
            above += [g for g in parents.get(group, []) if g not in above]
        if any(g.endswith("control_plane") for g in above):     # the k3s server: its role gives the kubelet nothing
            continue

        def said(name):
            return next((v for v in [theirs.get((host, name)), *(own.get((g, name)) for g in above)] if v is not None), None)
        node, args = host.replace("_", "-"), said("k3s_kubelet_memory_args")
        rows.append({"node": node, "host": host, "args": dict(a.partition("=")[::2] for a in args) if isinstance(args, list) else {},
                     "runtimes": (["kata-qemu"] if node in (kata or []) else []) + (["kata-qemu-reclaim"] if said("kata_reclaim_trial") == "true" else [])})
    if not any(r["args"] for r in rows) or not isinstance(kata, list):
        return None, None
    notes = own.get(("all", "node_settings_waiting"))
    return rows, notes if isinstance(notes, list) else []


def node_settings_live(lab: dict | None) -> dict | None:
    """{node: {setting: {values}}} of the lab's optional `node_settings` query. None when it was not answered, and when it
    answered no series: Prometheus says that of a metric nobody publishes."""
    out = {}
    for s in lab_series(lab, "node_settings") or []:
        node, setting = str(s["labels"].get("node") or ""), str(s["labels"].get("setting") or "")
        if node and setting and s["value"] > 0:
            out.setdefault(node, {}).setdefault(setting, set()).add(str(s["labels"].get("value") or ""))
    return out or None


def node_settings_compared(github: dict, lab: dict | None) -> tuple | None:
    """(the repository's rows, the lab's answer, now) when this run can compare the two. None while either side is unread, when
    nobody knows when the inventory last changed, and within NODE_SETTINGS_MINUTES of that. The check says nothing then,
    and its silence closes no ticket (`checks_that_ran`)."""
    rows, live = github.get("node_settings"), node_settings_live(lab)
    now, changed = parse_time(github.get("taken_at")), parse_time(github.get("node_settings_changed_at"))
    if not isinstance(rows, list) or live is None or now is None or changed is None or minutes(changed, now) < NODE_SETTINGS_MINUTES:
        return None
    return rows, live, now


def node_settings_unproven(github: dict, lab: dict | None) -> list:
    """The findings' keys of the inventory's machines the lab's answer leaves out, or says no container runtime of: the
    check passes over them, so their tickets stay (`beyond_cut`)."""
    live = node_settings_live(lab) or {}
    return [f"node_settings:{row['node']}" for row in github.get("node_settings") or [] if not live.get(row["node"], {}).get("runtime")]


def _pacific_day(moment: datetime) -> date:
    try:
        from zoneinfo import ZoneInfo
        return moment.astimezone(ZoneInfo("America/Los_Angeles")).date()
    except Exception:  # no tz database: eight hours back
        return (moment - timedelta(hours=8)).date()


def _node_differences(row: dict, live: dict) -> list:
    """[(setting, what the repository says, what the machine has, which play brings it)] of one machine."""
    def parts(value):
        return sorted(p.strip() for p in str(value).split(","))
    kubelet, sandbox = (f"playbooks/{play} -e {name}={row['host']}" for play, name in (
        ("maintenance/kubelet-settings.yml", "kubelet_hosts"), ("bootstrap/ci-node-sandbox.yml", "sandbox_hosts")))
    out, kinds = [], {"runtime", "runtime-needed"}
    for setting in sorted((set(row["args"]) | set(live)) - kinds - {"resolv-conf"}):
        want, have = row["args"].get(setting), sorted(live.get(setting) or ())
        if want is None or [parts(v) for v in have] != [parts(want)]:
            out.append((setting, want or "not set", " and ".join(have) or "not set", kubelet))
    if "resolv-conf" not in live:
        out.append(("resolv-conf", "the lab's own resolv.conf", "not set (the machine's own, whose search domains reach every pod)",
                    kubelet if row["args"] else f"playbooks/bootstrap/k3s.yml --limit {row['host']}"))
    has, needed = live.get("runtime") or set(), live.get("runtime-needed") or set()
    for name in sorted((set(row["runtimes"]) | needed) - has) if has else ():       # (none at all: the machine does not say)
        out.append((f"runtime {name}", "there" + (", and a RuntimeClass sends its pods to this machine" if name in needed else ""), "not there",
                    kubelet if name == "kata-qemu-reclaim" else sandbox))
    return out


def check_node_settings(github: dict, lab: dict | None = None) -> list[Finding]:
    """A machine of the cluster runs with other kubelet arguments, or without a container runtime, than the lab repository
    gives it (control#7168): merged, and never brought to the machine. On 2026-12-27 a look by hand found a machine without
    its pod-DNS guard and without an eviction on a full disk, both merged on 11-09. One ticket a machine, with the play that
    brings it; it closes itself once they agree. Quiet about a difference NODE_SETTINGS_FILE says waits
    (`node_settings_waiting`: "<node> <setting> until <day>: <why>"), through that day in the lab's time (Pacific);
    about a machine the cluster doesn't have; and while the two can't be compared (`node_settings_compared`)."""
    compared = node_settings_compared(github, lab)
    if compared is None:
        return []
    (rows, live, now), waits = compared, {}
    for note in github.get("node_settings_waiting") or []:
        read = _NODE_WAITS.match(str(note))
        if read:
            with contextlib.suppress(ValueError):       # (no such day: the note counts for nothing)
                waits[(read.group(1), read.group(2))] = date.fromisoformat(read.group(3))
    out = []
    for row in rows:
        found, past = [], []
        for difference in _node_differences(row, live[row["node"]]) if row["node"] in live else ():
            until = waits.get((row["node"], difference[0]))
            if until is None or _pacific_day(now) > until:
                found.append(difference)
                past += [difference[0]] if until else []
        if not found:
            continue
        node, plays = row["node"], list(dict.fromkeys(play for *_, play in found))
        evidence = [f"{node}, {setting}: the repository says `{want}`, the machine has `{have}`." for setting, want, have, _ in found]
        evidence += [f"{node}, {setting}: the day it was to wait for is past." for setting in past]
        body = (f"The shift doctor compared what `{node}` runs with now (the lab's `node_settings`) with what the lab repository gives it "
                f"(`{NODE_SETTINGS_FILE}`, `{NODE_RUNTIME_FILE}`), and they differ. Nothing brings such a change to a machine by itself: "
                "somebody runs its play.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                + "\n\n## What to do\n\nIn the lab repository's `ansible/`, from the default branch, first with `--check --diff`, then without, "
                  "in a quiet hour of that machine (it takes no new pods meanwhile, and k3s-agent restarts):\n\n"
                + "\n".join(f"- `ansible-playbook {play}`" for play in plays)
                + f"\n\nIf it is to wait, say so in `{NODE_SETTINGS_FILE}`, under `node_settings_waiting`, with the day and the reason:\n\n"
                + "\n".join(f'- `"{node} {setting} until YYYY-MM-DD: why"`' for setting, *_ in found)
                + "\n\nIf the machine is right, change the repository. This check sees kubelet arguments and container runtimes only, no other file on the machine."
                  f"\n\n## Done when\n\nTwo shift doctor runs in a row find `{node}` as the repository says.")
        out.append(Finding(f"node_settings:{node}", "node_settings", "slow", f"{node} does not run with the settings the lab repository gives it",
                           f"{len(found)} setting(s) of {node} differ from the repository: {', '.join(d[0] for d in found)}", evidence, "ticket",
                           str(github.get("lab_repo") or github.get("control_repo") or ""),
                           {"node": node, "settings": [d[0] for d in found], "plays": plays}, body,
                           ticket_title=f"Bring {node} to the lab repository's settings: {', '.join(d[0] for d in found)}", lane="lead", kind="ops",
                           paths=[NODE_SETTINGS_FILE]))
    return out


# A forge runner pod Pending this long is stuck, not waiting its turn; dind
# restarted more than this many times has not started Docker in its VM.
FORGE_RUNNER_PENDING_S = 20 * 60
FORGE_DIND_RESTARTS = 3
# A check on the forge waiting this long with no online runner that carries
# its labels will not run; one waiting this long with such a runner is stuck
# behind it (one job at a time per runner).
FORGE_UNMATCHED_S = 20 * 60
FORGE_JOB_WAIT_S = 60 * 60
# A check on the forge that failed this many times in a row, whoever's branch
# it ran on, is the lab's or main's to fix, not one change's. One that has
# never passed is, sooner: 2026-12-16, 0 of 140 in a day and nothing said so.
FORGE_FAILS_IN_A_ROW = 10
FORGE_NEVER_PASSED = 3


def check_forge_runners(github: dict, lab: dict | None = None) -> list[Finding]:
    """The forge's runners (the lab's helm/forgejo, docs/forgejo.md "Runners"
    and "Reading the checks"; control#2862) are not running the forge's
    checks:
    - a runner pod Pending for more than 20 minutes (no room on its node or in
      the node's spark-memory budget, or its node is not Kata-labelled);
    - Docker failing to start inside its Kata VM (the `dind` sidecar in
      CrashLoopBackOff or Error, or restarted more than 3 times);
    - a check (a job of a working copy's .forgejo/workflows) waiting more than
      20 minutes with no online runner carrying its labels (`runs_on`), or more
      than an hour with one;
    - a check that failed 10 times in a row, or 3 and has never passed.
    From the lab's `forge_runners` query (`what`: pending_s, dind_failing,
    dind_restarts by pod; job_wait_s, unmatched_wait_s by `runs_on` and
    failing_row by `repo`, `check` and `ever_passed`, from the forge's actions
    exporter); nothing while the lab does not answer. Ghosts'
    work on the forge waits for these, but nothing in the engine does yet, so
    it is a `slow` ticket for the lead. One per namespace and day."""
    found: dict[str, dict[str, list[str]]] = {}

    def add(namespace, where, line):
        if namespace.startswith("forgejo-"):
            found.setdefault(namespace, {}).setdefault(where, []).append(line)

    waits: dict[tuple[str, str], dict[str, float]] = {}
    for item in lab_series(lab, "forge_runners") or []:
        labels = item["labels"]
        what, value = labels.get("what"), float(item["value"])
        namespace, pod = str(labels.get("namespace") or ""), str(labels.get("pod") or "")
        if what in ("job_wait_s", "unmatched_wait_s") and labels.get("runs_on"):
            waits.setdefault((namespace, str(labels["runs_on"])), {})[what] = value
            continue
        if what == "failing_row" and labels.get("check"):
            never = labels.get("ever_passed") == "false"
            if value >= (FORGE_NEVER_PASSED if never else FORGE_FAILS_IN_A_ROW):
                add(namespace, f"Check \"{labels['check']}\" of {labels.get('repo') or 'a working copy'}",
                    f"failed {int(value)} times in a row" + (" and has never passed" if never else ""))
            continue
        if not pod.startswith("forgejo-runner-"):
            continue
        where = f"`{pod}`"
        if what == "pending_s" and value > FORGE_RUNNER_PENDING_S:
            add(namespace, where, f"Pending for {round(value / 60)} minutes")
        elif what == "dind_failing" and value >= 1:
            add(namespace, where, f"Docker (`dind`) {labels.get('reason') or 'failing'}")
        elif what == "dind_restarts" and value > FORGE_DIND_RESTARTS:
            add(namespace, where, f"Docker (`dind`) restarted {int(value)} times")
    for (namespace, runs_on), seen in sorted(waits.items()):
        where = f"Checks on `{runs_on}`"
        if seen.get("unmatched_wait_s", 0) > FORGE_UNMATCHED_S:
            add(namespace, where, f"waiting {round(seen['unmatched_wait_s'] / 60)} minutes with no online runner carrying those labels")
        elif seen.get("job_wait_s", 0) > FORGE_JOB_WAIT_S:
            add(namespace, where, f"waiting {round(seen['job_wait_s'] / 60)} minutes for a runner")
    day = str(github.get("taken_at") or "")[:10]
    out = []
    for namespace, places in sorted(found.items()):
        evidence = [f"{where}: {'; '.join(lines)}." for where, lines in sorted(places.items(), key=lambda kv: (not kv[0].startswith("`"), kv[0]))]
        evidence.append(f"Read `kubectl --context default -n {namespace} describe pod <pod>` (a Pending pod's events name what it "
                        f"waits for), `kubectl --context default -n {namespace} logs <pod> -c dind --previous` (why dockerd stopped) "
                        f"and the lab's `forgejo_actions_runner` series (each runner's status on the forge).")
        out.append(Finding(f"forge_runners:{namespace}:{day}", "forge_runners", "slow", "The lab forge's checks are not running or only fail",
                           evidence[0], evidence, "ticket", str(github.get("control_repo") or ""), {"namespace": namespace, "day": day},
                           "The shift doctor found a lab forge runner (the lab's helm/forgejo, docs/forgejo.md \"Runners\") stuck "
                           "Pending for more than 20 minutes or Docker failing to start inside its Kata VM, or a check on the forge "
                           "waiting for a runner (20 minutes with none online for its labels, an hour with one), or a check that only "
                           "fails (10 in a row, or 3 and never passed). Checks on the forge say nothing about a change until it is fixed.\n\n"
                           "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nPending: the pod's events say why. `Insufficient memory` or "
                             "the `spark-memory` resource means its node's spark-memory budget has no room: lower the runner's "
                             "size or move it in the business's file (`runners.nodes`), after reading the node's room "
                             "(helm/arc-runners values.yaml, \"Every node's room\"). A node selector that matches nothing means the "
                             "node lost its Kata label (ansible roles/kata_runtime). Docker failing: the `dind` log names it "
                             "(overlayfs on its tmpfs, iptables in the VM's kernel, memory past dind's limit). A check with no "
                             "runner for its labels: the set for that label is at 0, its pod is not Running, or its runner is "
                             "offline on the forge. A check waiting behind a runner: each runs one job at a time "
                             "(`capacity`). A check that only fails: read its output in the runner pod's log (the lab's docs/forgejo.md "
                             "\"Reading the checks\"); the same tests failing on every branch is the runner (disk, memory, network) or main. "
                             "Fix it in the lab repository's helm/forgejo, never by hand in the pod.\n\n"
                             "## Done when\n\nEvery forge runner pod is Running with `dind` ready, no check waits past those "
                             "limits, each check has passed since, and the next shift doctor run files nothing.",
                           ticket_title="Get the lab forge's runners running", lane="lead"))
    return out


FORGE_BRANCHES_KEPT = 300       # names kept from one run to the next; the lab's query gives no more
FORGE_ITEM_DAYS = 7             # a tracker item's branch: its state isn't read here, and work on one takes no longer


def forge_branches(lab: dict | None) -> dict | None:
    """{"<repository> <branch>": its commit} of the lab's `forge_branches` query: the branches of each working copy that would run
    a workflow file its default branch never had. None when the lab gave no answer. A name that is no branch's is not kept."""
    series = lab_series(lab, "forge_branches")
    if series is None:
        return None
    out = {}
    for item in series:
        about = item["labels"]
        repo, branch, commit = (str(about.get(name) or "") for name in ("repo", "branch", "commit"))
        if (about.get("what") == "own" and str(about.get("namespace") or "").startswith("forgejo-") and re.fullmatch(r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}", repo)
                and re.fullmatch(r"[^\s`<>\x00-\x1f]{1,200}", branch) and re.fullmatch(r"[0-9a-f]{40}", commit)):
            out[f"{repo} {branch}"] = commit
    return out


def forge_branches_seen(github: dict, lab: dict | None, now: datetime) -> dict:
    """The doctor's state's `forge_branches_seen` after this run, for the next one's collection to ask whose each branch is
    (scripts/doctor.py `Collector.forge_branches`): {name: {commit, since, whose}}. The lab's numbers come after the collection,
    so a new branch is asked about one run later. Without an answer of the lab's, what was kept."""
    kept = github.get("forge_branches_seen") if isinstance(github.get("forge_branches_seen"), dict) else {}
    named = forge_branches(lab)
    if named is None:
        return kept
    return {name: kept[name] if isinstance(kept.get(name), dict) and kept[name].get("commit") == commit else {"commit": commit, "since": iso(now), "whose": ""}
            for name, commit in sorted(named.items())[:FORGE_BRANCHES_KEPT]}


def check_forge_branches(github: dict, lab: dict | None = None) -> list[Finding]:
    """Branches of a working copy on the lab forge that would run a workflow
    file their default branch never had, and are nobody's: no open ticket, no
    open pull request, and none merged at that very commit. A push runs the
    pushed branch's own files before the engine checks anything. The lab's
    `forge_branches` query names them (the forge's actions exporter,
    helm/forgejo), and the run after asks whose each is. One finding for all
    of them: another branch is new facts for the same ticket. And one for the
    branches nobody could look at for three hours."""
    own, taken = forge_branches(lab) or {}, parse_time(github.get("taken_at"))
    seen = github.get("forge_branches_seen") if isinstance(github.get("forge_branches_seen"), dict) else {}
    nobodys = []
    for name, commit in sorted(own.items()):
        entry = seen.get(name) if isinstance(seen.get(name), dict) and seen[name].get("commit") == commit else {}
        whose, since = str(entry.get("whose") or ""), parse_time(entry.get("since"))
        if whose == "item":
            if taken is None or since is None or taken - since < timedelta(days=FORGE_ITEM_DAYS):
                continue
            whose = f"nobody: a tracker item's, {FORGE_ITEM_DAYS} days here with no pull request"
        if whose.startswith("nobody"):
            repo, _, branch = name.partition(" ")
            nobodys.append((name, f"{repo}: `{branch}` at {commit[:12]}, {whose.partition(': ')[2] or 'no pull request'}."))
    out, control = [], str(github.get("control_repo") or "")
    if nobodys:
        evidence = [line for _, line in nobodys]
        out.append(Finding("forge_branches", "forge_branches", "slow", "A branch on the lab forge has a workflow file of its own and is nobody's",
                           evidence[0], evidence, "ticket", control, {"branches": [f"{name} {own[name]}" for name, _ in nobodys]},
                           "A push to a working copy on the lab forge runs the workflow files of the pushed branch itself, before the engine has "
                           "checked anything. These branches hold a workflow file that their default branch never had, and have neither an open "
                           "pull request nor an open ticket, nor a pull request that was merged at that commit.\n\n"
                           "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFor each, read what its workflow files do that the default branch's don't, and which runs it had. If one "
                             "does something nobody asked for, tell the coordinator at once, with the branch, its run and the runner, and leave it as it is. "
                             "If it is left over from a change that was dropped, remove the branch. If somebody still works on it, they open its pull request.\n\n"
                             "## Done when\n\nNo such branch is left: the next shift doctor runs name none, and this ticket is closed.",
                           ticket_title="A branch on the lab forge has a workflow file of its own and is nobody's", lane="lead"))
    blind = []
    for item in lab_series(lab, "forge_branches") or []:
        about, value = item["labels"], float(item["value"])
        repo, what = str(about.get("repo") or ""), about.get("what")
        if not str(about.get("namespace") or "").startswith("forgejo-"):
            continue
        if what == "not_counted":
            blind.append(("every working copy", "the count failed for at least one of them for three hours (the exporter's log says why: `read_failed`, `branches`)"))
        elif what in ("unread", "unnamed") and value > 0 and repo:
            blind.append((repo, f"{int(value)} branch{'' if int(value) == 1 else 'es'} " + ("not looked at for three hours" if what == "unread" else "with files of their own that the lab doesn't name")))
    if blind:
        evidence = [f"{repo}: {words}." for repo, words in sorted(blind)]
        out.append(Finding("forge_branches:unread", "forge_branches", "slow", "Some branches on the lab forge are not looked at for workflow files of their own",
                           evidence[0], evidence, "ticket", control, {"places": sorted({repo for repo, _ in blind})},
                           "A push to a working copy on the lab forge runs the pushed branch's own workflow files. The forge's exporter looks for branches "
                           "with files their default branch never had, and could not look at all of them.\n\n"
                           "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nRead the log of the forge's actions exporter and its `forgejo_actions_branches` (the lab's docs/forgejo.md, "
                             "\"Reading the checks\"), and fix what stops it in the lab repository's helm/forgejo.\n\n"
                             "## Done when\n\n`forgejo_actions_branches` is 0 for `unread` and `unnamed` in each repository.",
                           ticket_title="Have the lab forge's exporter look at every branch again", lane="lead"))
    return out


DESK_SEAT_DAYS = 30


def check_desk_seat(github: dict, lab: dict | None = None) -> list[Finding]:
    """VECTOR's seat signed out (ticket 1847; docs/desk.md, "Signing the seat
    in"): the newest of the Runs ledger's `agent-desk-seat` lines says Meet
    asked the seat to sign in, or a sign-in desk closed before it was. Then
    VECTOR cannot join the next call, and nobody hears of it until it fails
    to: one ticket for the owner (the seat's password and codes are theirs)
    carrying the one command that fixes it (desk.yml's `sign_in_command`;
    without one, the Desk workflow with mode sign-in). The
    fingerprint is the run that saw it, so a seat signed in again and then
    signed out again files again; a newer `signed_in` line says nothing."""
    block = github.get("desk_seat") if isinstance(github.get("desk_seat"), dict) else {}
    lines = [l for l in block.get("lines") or [] if isinstance(l, dict)
             and l.get("state") in markers.DESK_SEAT_WORDS and isinstance(l.get("run"), int) and isinstance(l.get("at"), str)]
    if not lines:
        return []
    newest = max(lines, key=lambda l: (l["at"], l["run"]))
    if newest["state"] == "signed_in":
        return []
    command = block.get("command") if isinstance(block.get("command"), str) and re.fullmatch(r"[a-z][a-z0-9 -]{2,200}", block["command"]) else ""
    said = f"{markers.DESK_SEAT_WORDS[newest['state']]} (desk run {newest['run']}, {newest['at']})."
    org, control = github.get("org"), github.get("control_repo")
    steps = (f"[docs/desk.md, \"Signing the seat in\"](https://github.com/{org}/{control}/blob/main/docs/desk.md#signing-the-seat-in)"
             if isinstance(org, str) and isinstance(control, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", org)
             and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", control) else "docs/desk.md, \"Signing the seat in\"")
    evidence = [said] + [f"run {l['run']} ({'sign-in' if l['mode'] == 'sign_in' else 'call'}, {l['at']}): {markers.DESK_SEAT_WORDS[l['state']]}"
                         for l in sorted(lines, key=lambda l: l["at"], reverse=True)[:5]]
    return [Finding(f"desk_seat:{newest['run']}", "desk_seat", "block", "VECTOR's seat is signed out: it can't join the next call", said, evidence,
                    "ticket", str(github.get("control_repo") or ""), {"run": newest["run"], "state": newest["state"]},
                    "The shift doctor found that VECTOR's Google Workspace seat is not signed in on its desk, so VECTOR cannot join the next "
                    f"founders' call ({steps}).\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do (an owner's step)\n\n"
                    + (f"Run, on a computer signed in to the company's account:\n\n```\n{command}\n```\n\n" if command else
                       "Start the Desk workflow with mode `sign-in` (Actions, Desk, Run workflow), open the live view and take the wheel.\n\n")
                    + "It starts the desk with no call and opens its live view with the wheel. Sign the seat in on Google's page there, with "
                      "its password and 2-step code: they never go into this ticket, a chat or a repository. The command says when it is done.\n\n"
                    + f"The manual steps, one by one, are in {steps}.\n\n"
                    + "## Done when\n\nThe command says the seat is signed in (its run writes a `signed_in` line on the Runs ledger, and the "
                      "next shift doctor run files nothing).",
                    ticket_title=f"Sign VECTOR's seat in again: {command}" if command else "Sign VECTOR's seat in again", lane="owner")]


# The git mirror is woken on every GitHub event and sweeps every 15 minutes:
# a copy behind GitHub this long, or a sweep this old, is not catching up
# (the lab's GitMirrorBehind and GitMirrorNotSweeping alarms say the same).
GIT_MIRROR_BEHIND_S = 1800
GIT_MIRROR_SWEEP_S = 2700


def check_git_mirror(github: dict, lab: dict | None = None) -> list[Finding]:
    """The company's lab git mirror is behind GitHub (the lab's
    docs/git-mirror.md; #2834): clones then fall back to GitHub, so nothing
    breaks, but every run pays GitHub again. From `git_mirror_behind_s`
    (per repository, seconds since a push the copy lacks) past half an hour,
    and `git_mirror_sweep_age_s` (seconds since the sweep listed the
    repositories) past 45 minutes; nothing while the lab does not answer.
    One ticket per namespace and day."""
    by_namespace: dict[str, dict] = {}
    for item in lab_series(lab, "git_mirror_behind_s") or []:
        namespace, repo = str(item["labels"].get("namespace") or ""), str(item["labels"].get("repo") or "")
        if namespace and repo and float(item["value"]) > GIT_MIRROR_BEHIND_S:
            by_namespace.setdefault(namespace, {}).setdefault("behind", []).append((repo, round(float(item["value"]) / 60)))
    for item in lab_series(lab, "git_mirror_sweep_age_s") or []:
        namespace = str(item["labels"].get("namespace") or "")
        if namespace and float(item["value"]) > GIT_MIRROR_SWEEP_S:
            by_namespace.setdefault(namespace, {})["sweep_min"] = round(float(item["value"]) / 60)
    day = str(github.get("taken_at") or "")[:10]
    out = []
    for namespace, seen in sorted(by_namespace.items()):
        evidence = []
        behind = sorted(seen.get("behind") or [], key=lambda pair: -pair[1])
        if behind:
            evidence.append(f"{len(behind)} repositor{'y' if len(behind) == 1 else 'ies'} in `{namespace}` behind GitHub: "
                            + ", ".join(f"`{repo}` {minutes} min" for repo, minutes in behind[:8]) + ("…" if len(behind) > 8 else "") + ".")
        if seen.get("sweep_min"):
            evidence.append(f"The mirror's sweep in `{namespace}` has not listed the App's repositories for {seen['sweep_min']} min (it runs every 15).")
        evidence.append(f"Each fetch is one JSON line in its log (`kubectl --context default -n {namespace} logs deploy/git-mirror --tail=100`: "
                        "`fetch_failed` with git's first line, `sweep_failed`); `GET /v1/status` on port 8080 says each copy's state.")
        out.append(Finding(f"git_mirror:{namespace}:{day}", "git_mirror", "slow", "The lab's git mirror is behind GitHub",
                           evidence[0], evidence, "ticket", str(github.get("control_repo") or ""), {"namespace": namespace, "day": day},
                           "The shift doctor found that the company's lab git mirror (the lab's docs/git-mirror.md) is not keeping up with "
                           "GitHub. Work runs then clone from GitHub instead, so nothing stops, but every run pays GitHub again.\n\n"
                           "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nRead the mirror's log. `sweep_failed` on every sweep: the App's entries are missing in "
                             "Vault (`fleet/generated/<business>/github-app-*`, or `github-events-app-*` for a mirror on the events App) "
                             "or its token is refused (the App uninstalled, or the repository not in its installation). `fetch_failed` on one "
                             "repository: git's own line names it (a repository renamed, deleted or too large for the volume). Fix it in "
                             "the lab repository's helm/git-mirror, never by hand in the pod.\n\n"
                             "## Done when\n\nEvery copy's `behind_s` is 0 in `/v1/status` and the next shift doctor run files nothing.",
                           ticket_title="Catch the lab's git mirror up with GitHub", lane="lead"))
    return out


# A company's ticket list in the session store older than this is an alarm: a pass comes about every 12 minutes.
TICKET_LIST_STALE_MINUTES = 30
TICKET_LIST_NOT_WHOLE_MINUTES = 180


# What each first part of a new item's key is, in the cap's report.
CREATE_KINDS = {"lead": "the lead's and the founders' proposals", "ghost": "ghosts' tickets", "builder": "builders' tickets", "unstick": "the lead's follow-ups on stopped work",
                "finding": "the doctors' findings", "security": "the security scan's findings", "parts": "the parts of a split", "stall": "stalled work",
                "pile": "the pile", "system": "the system's own"}


CREATES_UNUSUAL = 600        # new tracker items in a day, where no cap holds them back


def check_create_cap(github: dict, lab: dict | None = None) -> list[Finding]:
    """The tracker's new-item cap refused items today (docs/shift-doctor.md,
    `create_cap`). The broker makes at most `limit` new items a day per
    company and refuses the rest with `daily_cap`; the tick sends them again
    later. 2026-12-17: refused all afternoon, a proposal waited four hours,
    and nothing said so. From the broker's `create_cap` (/v1/observe): what was
    created and refused in the last day, and by whose kind. One ticket a day on
    the coordinator's lane while it holds."""
    block = (lab or {}).get("create_cap")
    if not isinstance(block, dict) or block.get("schema") != 1:
        return []
    refused, limit, created = block.get("refused"), block.get("limit"), block.get("created")
    if limit is None and isinstance(created, int) and not isinstance(created, bool) and created >= CREATES_UNUSUAL:
        # No cap holds anything back (Plane): a loop that files without end would show here first.
        line = f"{created} new tracker items were made in the last day; {CREATES_UNUSUAL} or more is unusual. Nothing was held back."
        return [Finding(f"create_cap:{str(github.get('taken_at') or '')[:10]}", "create_cap", "slow", "An unusual number of new tracker items in a day", line, [line], "ticket",
                        str(github.get("control_repo") or ""), {"day": str(github.get("taken_at") or "")[:10]},
                        f"{line}\n\n## What to do\n\nLook at whose they are (the Tracker ledger's `source` and the first part of each key). One job or "
                        "one kind of follow-up that repeats is a fault at its source: fix it there. Many real asks on a busy day: close this.",
                        ticket_title="An unusual number of new tracker items in a day", lane="coordinator", kind="ops")]
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in (refused, limit, created)) or not refused:
        return []
    kinds = {str(k): v for k, v in (block.get("by_kind") or {}).items() if isinstance(v, int) and re.fullmatch(r"[a-z][a-z0-9_-]{0,23}", str(k))}
    whose = ", ".join(f"{v} {CREATE_KINDS.get(k, k)}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])[:8])
    day = str(github.get("taken_at") or "")[:10]
    line = (f"The tracker's new-item cap ({limit} a day) refused {refused} item(s) in the last day, after {created} were made"
            + (f": {whose}" if whose else "") + ". Each is sent again by a later tick.")
    evidence = [line, f"First refused at {block.get('first_refused_at') or '?'}, last at {block.get('last_refused_at') or '?'}.",
                "The tick sends what a person or the lead asked for first (scripts/tickets_tick.py SYSTEM_KEYS); each refusal is a "
                "`daily_cap` warning in the tick's \"File the tracker items\" step."]
    body = ("The shift doctor found the tracker's daily cap on new items holding items back. What waits is filed later, in order: a person's "
            "or the lead's first.\n\n## Evidence\n\n" + "\n".join(f"- {e}" for e in evidence)
            + "\n\n## What to do\n\nLook at whose items fill the day: the system's own filing too much (follow-ups, findings that repeat) is "
              "a fix at its source. Raise the cap (broker.py MAX_CREATES_PER_DAY, Linear's alone) only when what people and the lead ask for alone passes it.\n\n"
              "## Done when\n\nA day passes with no item refused for the cap, and this ticket closes itself.")
    return [Finding(f"create_cap:{day}", "create_cap", "slow", "The tracker's daily cap held new items back", line, evidence, "ticket",
                    str(github.get("control_repo") or ""), {"day": day}, body,
                    ticket_title="The tracker's daily cap on new items refused items today", lane="coordinator", kind="ops")]


# The ready items reads (broker.py `reads_observed`, /v1/observe `plane_reads`): a
# ticket when two reads in a row had no fresh list, or more than this share of
# a day's reads had none, of at least PLANE_READS_MIN reads.
PLANE_READS_SHARE = 0.10
PLANE_READS_MIN = 10
_PLANE_READ_WORDS = ("fresh", "cut", "stale", "failed")


def check_plane_reads(github: dict, lab: dict | None = None) -> list[Finding]:
    """The tick's read of the company's ready Plane items (docs/shift-doctor.md,
    `plane_reads`). A read that fails answers the last good list, each item
    read again first (`stale`), or nothing (`failed`): either way Plane did
    not answer in time, and the ghosts start less. 2026-12-22: three of the
    first five reads after a restart failed, and every hour's first read
    failed on the whole list. One ticket a day on the coordinator's lane while
    it holds."""
    block = (lab or {}).get("plane_reads")
    if not isinstance(block, dict) or block.get("schema") != 1 or not isinstance(block.get("day"), dict):
        return []
    day = {word: block["day"].get(word) for word in _PLANE_READ_WORDS}
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in day.values()):
        return []
    newest = [r for r in block.get("newest") or [] if isinstance(r, dict) and r.get("outcome") in _PLANE_READ_WORDS]
    total, missed = sum(day.values()), day["stale"] + day["failed"]
    most = block.get("most_in_a_row")
    most = most if isinstance(most, int) and not isinstance(most, bool) and most >= 0 else 0
    in_a_row = most >= 2 or len(newest) >= 2 and all(r["outcome"] in ("stale", "failed") for r in newest[:2])
    many = total >= PLANE_READS_MIN and missed / total > PLANE_READS_SHARE
    if not in_a_row and not many:
        return []
    date = str(github.get("taken_at") or "")[:10]
    share = f"{round(100 * missed / total)}%" if total else "0%"
    line = (f"{missed} of the last day's {total} reads of the ready Plane items got no fresh list ({share}): {day['stale']} answered the last "
            f"good list, {day['failed']} nothing" + (f"; {max(most, 2)} in a row at most" if in_a_row else "") + ".")
    def said(r):
        why = re.sub(r"[^a-z0-9_:. -]", "", str(r.get("why") or "").lower())[:60]
        seconds = r.get("seconds") if isinstance(r.get("seconds"), (int, float)) and not isinstance(r.get("seconds"), bool) else "?"
        return f"{str(r.get('at') or '?')[:19]} {r['outcome']}" + (f" ({why})" if why else "") + f", {seconds} s"
    evidence = [line, f"{day['cut']} more were fresh without a part Plane was too slow for (the backlog or the owner's cards).",
                "Newest reads: " + "; ".join(said(r) for r in newest[:6]) + ".",
                "From the broker's `plane_reads` (/v1/observe), counted since " + str(block.get("since") or "?") + "."]
    title = "The tick's reads of Plane's ready items fail"
    body = ("The shift doctor found the tick's reads of the company's ready Plane items failing. A read that fails answers the last good "
            "list, each item read again first, so nothing closed or taken since starts; but new ready items wait, and the backlog is not "
            "groomed.\n\n## Evidence\n\n" + "\n".join(f"- {e}" for e in evidence)
            + "\n\n## What to do\n\nFind where the read's 60 seconds go: Plane's own request log (`plane.api.request`, `duration_ms`) for the "
              "minute before each failed read, and the broker's `plane_items` lines (`seconds`, `reason`). A page of the whole list that "
              "takes seconds, Plane's API workers all busy, or one slow route are fixed there (lab-infra helm/plane); a read that asks too "
              "much is fixed in the broker (docs/plane.md, \"When Plane is slow\").\n\n## Done when\n\nA day passes with at most "
              f"{round(100 * PLANE_READS_SHARE)}% of the reads without a fresh list and never two in a row, and this ticket closes itself.")
    return [Finding(f"plane_reads:{date}", "plane_reads", "slow", title, line, evidence, "ticket", str(github.get("control_repo") or ""),
                    {"day": date}, body, ticket_title=title, lane="coordinator", kind="ops")]


def check_forge_claims(github: dict, lab: dict | None = None) -> list[Finding]:
    """A second claim for a run on the lab forge, one by a model pod that had
    claimed, or one by another run's job (docs/security.md, "A model's run on the forge"). The broker
    gives a run's credentials once, to one pod, so each of these was refused:
    it is a fault in how runs are started, or a model trying for another
    run's credentials. From the broker's `forge_claims` (/v1/observe)."""
    block = (lab or {}).get("forge_claims")
    if not isinstance(block, dict) or block.get("schema") != 1:
        return []
    words = {"run_claimed_before": "the run had been claimed already", "pod_claimed_before": "the pod had claimed a run already",
             "another_run": "the job that asked was another run's"}
    lines = []
    for item in block.get("seconds") or []:
        if (isinstance(item, dict) and item.get("why") in words and isinstance(item.get("at"), int) and re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,4}", str(item.get("run")))
                and re.fullmatch(r"[a-z][a-z0-9-]{0,30}", str(item.get("purpose"))) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", str(item.get("pod")))):
            at = datetime.fromtimestamp(item["at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            lines.append(f"{at}: pod `{item['pod']}` asked for run {item['run']} (`{item['purpose']}`); {words[item['why']]}.")
    if not lines:
        return []
    day = str(github.get("taken_at") or "")[:10]
    line = f"{len(lines)} second claim(s) for a ghost's run on the lab forge were refused in the last day."
    body = (f"{line} The broker gives a run's credentials once, to one pod.\n\n## Evidence\n\n" + "\n".join(f"- {e}" for e in lines[-12:])
            + "\n\n## What to do\n\n- The run had been claimed already: read that run's log on the forge. If its own pod was the one refused, another pod took "
              "its credentials first: stop the engine's starts there and find that pod in the broker's log (`event` `redeem`, the same `run_id`).\n"
              "- The pod had claimed already: a pod takes one job. Either a runner took a second one (its Job must exit after one), or the model in it "
              "tried its pod's token again: read that run's transcript.\n"
              "- Another run's job asked: a job tried for credentials that are not its own. Look in the room's runs for one the engine did not start, and "
              "for a branch it did not push.\n\n## Done when\n\nA day passes with no second claim, and this ticket closes itself.")
    return [Finding(f"forge_claims:{day}", "forge_claims", "block", "A second claim for a ghost's run on the lab forge", line, [line] + lines[-12:], "ticket",
                    str(github.get("control_repo") or ""), {"day": day}, body, ticket_title="A second claim for a ghost's run was refused", lane="coordinator",
                    kind="ops")]


def check_homes(github: dict, lab: dict | None = None) -> list[Finding]:
    """A repository moved to our own forge by halves: a run was given neither
    GitHub nor the forge, or some repository has moved and the broker does
    not know the homes now (docs/security.md, "A moved repository's runs").
    From the broker's `homes` (/v1/observe)."""
    block = (lab or {}).get("homes")
    if not isinstance(block, dict) or block.get("schema") != 1:
        return []
    words = {"home_not_known": "where it lives was not known", "home_changed": "it moved after the run started", "home_without_forge": "it has moved, and the broker has no forge for it"}
    lines = []
    for item in block.get("homeless") or []:
        if (isinstance(item, dict) and item.get("why") in words and isinstance(item.get("at"), int) and re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,5}", str(item.get("run")))
                and re.fullmatch(r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}", str(item.get("repository")))):
            at = datetime.fromtimestamp(item["at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            lines.append(f"{at}: run {item['run']} for `{item['repository']}`: {words[item['why']]}.")
    moved = [name for name in block.get("moved") or [] if isinstance(name, str) and re.fullmatch(r"[a-z0-9._-]{1,100}", name)]
    if moved and block.get("known") is False:
        lines.insert(0, f"On our own forge: {', '.join(f'`{name}`' for name in moved[:10])}. The tick's last word on the homes is unreadable or over six hours old, so every run waits.")
    if not lines:
        return []
    day = str(github.get("taken_at") or "")[:10]
    line = "A repository's move to our own forge is half done: runs can open neither GitHub nor the forge for it."
    body = (f"{line} No run falls back to GitHub, which holds an old copy.\n\n## Evidence\n\n" + "\n".join(f"- {e}" for e in lines[:12])
            + "\n\n## What to do\n\n- `where it lives was not known`: open the newest tick's step \"Tell the broker where each repository lives\". Then check "
              "`home:` in projects.yml: a moved repository's entry stays, under its name.\n- `the broker has no forge for it`: the lab's broker chart needs "
              "`events.forge` for this company before `home: forge`.\n- `it moved after the run started`: nothing, if that run ended and a new one started.\n\n"
              "## Done when\n\nA run for each repository named here reads it, and a day passes with no new line.")
    return [Finding(f"homes:{day}", "homes", "block", "A repository's move to our own forge is half done", line, [line] + lines[:12], "ticket",
                    str(github.get("control_repo") or ""), {"day": day}, body, ticket_title="A repository's move to our own forge is half done", lane="coordinator", kind="ops")]


def check_project_ids(github: dict, lab: dict | None = None) -> list[Finding]:
    """projects.yml has another number for a repository than GitHub, or none
    once some repository lives on our own forge (docs/projects.md,
    `github_id`). A round without GitHub takes the number from there."""
    known = [item for item in github.get("project_ids") or [] if isinstance(item, dict) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", str(item.get("repo")))
             and type(item.get("is")) is int and type(item.get("said")) is int]
    if not known:
        return []
    lines = [f"`{item['repo']}`: GitHub says {item['is']}, projects.yml " + (f"says {item['said']}." if item["said"] else "says nothing.") for item in known]
    line = "projects.yml doesn't have GitHub's number for " + ", ".join(f"`{item['repo']}`" for item in known[:6]) + (f" and {len(known) - 6} more" if len(known) > 6 else "") + "."
    body = (f"{line} The session store keeps a ticket's sessions by that number. In a planning round that GitHub doesn't answer, the number comes from projects.yml: "
            "a wrong one puts a ticket's work in another session, and with none it has no session.\n\n## Evidence\n\n" + "\n".join(f"- {e}" for e in lines[:20])
            + "\n\n## What to do\n\n- Set `github_id` of each to the number GitHub says, in projects.yml. One without an entry there gets one (docs/projects.md)."
              "\n- If a repository was deleted and made anew under its old name, its old sessions keep the old number: say so in the pull request."
              "\n\n## Done when\n\nEach `github_id` is GitHub's number, and this ticket closes itself.")
    return [Finding("project_ids", "project_ids", "slow", "projects.yml has a wrong repository number", line, lines[:20], "ticket", str(github.get("control_repo") or ""),
                    {"repos": sorted(item["repo"] for item in known)}, body, ticket_title="projects.yml has a wrong or missing GitHub number for a repository", lane="lead", kind="ops")]


def check_run_chain(github: dict, lab: dict | None = None) -> list[Finding]:
    """A ghost's run on the lab forge as a chain of runs (docs/security.md,
    "A run as a chain of runs") that failed for good in the last day, one
    that goes on for more than a day, or a home run's passes asked for a
    second time. The broker tries each step three times by itself and hands a
    failure to the chain's last step, so a failed chain is one where that
    failed too. And the work of a ghost that did not stay for its ticket's
    next round (`_work_lost`). From the broker's `run_chain` (/v1/observe),
    which is null when the session store did not say: then nothing is known
    of any of them, and that is said."""
    block = (lab or {}).get("run_chain")
    if isinstance(lab, dict) and "run_chain" in lab and block is None:
        return [Finding("run_chain:unread", "run_chain", "info", "The ghosts' runs on the lab forge could not be read",
                        "The session store did not tell the broker which runs go, which failed and whose work was kept: not known this time.")]
    if not isinstance(block, dict) or block.get("schema") != 1:
        return []
    known = lambda item: isinstance(item, dict) and re.fullmatch(r"st-[0-9a-f]{32}", str(item.get("start"))) is not None  # noqa: E731
    plain = lambda text, most: re.sub(r"[^A-Za-z0-9 _.,:;/#()+-]", " ", str(text or ""))[:most]  # noqa: E731
    failed = [f"`{item['start']}` ({plain(item.get('name'), 80)}, {plain(item.get('at'), 20)}): {plain(item.get('why'), 200) or 'no reason kept'}."
              for item in block.get("failed") or [] if known(item)]
    twice = [f"{datetime.fromtimestamp(item['at'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}: `{item['start']}`, step `{plain(item.get('step'), 31)}`: its passes were asked for again."
             for item in block.get("taken_twice") or [] if known(item) and type(item.get("at")) is int]
    oldest = block.get("oldest_seconds")
    slow = [f"The oldest open chain began {oldest // 3600} hours ago."] if type(oldest) is int and oldest > CHAIN_LONG_HOURS * 3600 else []
    lines = failed + slow + twice
    day = str(github.get("taken_at") or "")[:10]
    lost = _work_lost(block, day, str(github.get("control_repo") or ""), known, plain)
    if not lines:
        return lost
    said = [f"{len(failed)} failed for good"] * bool(failed) + ["one goes on for more than a day"] * bool(slow) + [f"{len(twice)} second ask(s) for a run's passes were refused"] * bool(twice)
    line = f"Ghosts' runs on the lab forge, in the last day: {', '.join(said)}."
    body = (f"{line}\n\n## Evidence\n\n" + "\n".join(f"- {e}" for e in lines[:20])
            + "\n\n## What to do\n\n- A failed chain: its last step (`finish`) ended three times without a result. Read that run's log on the forge; the chain's key is in every "
              "run's name. The ticket goes back to the planner, so repair what failed and nothing else.\n"
              "- One that goes on for more than a day: the broker's log (`event` `run_chain`) says every minute what it waits for. No runner, a forge that is away, or a step "
              "whose workflow file is missing are the usual ones.\n"
              "- Passes asked for again: the answer broke off (the same try goes on and ends without a result: nothing to do), or another step of that run's job asked. Read "
              "that run's log.\n\n## Done when\n\nA day passes with none of these, and this ticket closes itself.")
    return [Finding(f"run_chain:{day}", "run_chain", "block" if failed or slow else "slow", "A ghost's run on the lab forge failed or stands", line, [line] + lines[:12], "ticket",
                    str(github.get("control_repo") or ""), {"day": day}, body, ticket_title="A ghost's run on the lab forge failed for good, or stands", lane="coordinator", kind="ops")] + lost


_LOST_WHY = {"too_big": "what it left is over 64 MiB", "never_copied": "the storage did not take the copy within a day"}


def _work_lost(block: dict, day: str, control: str, known, plain) -> list[Finding]:
    """What a ghost made stays for its ticket's next round (docs/sessions.md); here that it did not, so that round starts from nothing.
    No room is the company's, one finding however many tickets; the rest one a day that names each ticket."""
    out = []
    full = block.get("no_room")
    if type(full) is int and full > 0:
        said = f"The place for ghosts' unfinished work is full: {full} run(s) in the last day kept nothing, and each further ticket starts its next round from nothing."
        out.append(Finding("run_chain:no_room", "run_chain", "slow", "There is no room for ghosts' unfinished work", said, [said], "ticket", control, {"no_room": True},
                           f"{said}\n\n## What to do\n\nSee whose work is kept (the broker's log, `result` `work_kept`): a closed ticket's goes by itself, and any after 14 days. "
                           "If those kept are all wanted, raise the limit (`KEEP_ALL` in sessions/chainrows.py).\n\n## Done when\n\nA day passes in which every run found room; the shift doctor then closes this.",
                           ticket_title="Make room for ghosts' unfinished work", lane="coordinator", kind="ops"))
    lines = [f"{plain(item.get('name'), 80) or 'a run without a name'} (`{item['start']}`, {plain(item.get('at'), 20)}): {_LOST_WHY[item['why']]}."
             for item in block.get("not_kept") or [] if known(item) and item.get("why") in _LOST_WHY]
    if lines:
        said = f"The work of {len(lines)} run(s) on the lab forge did not stay for the ticket's next round in the last day."
        out.append(Finding(f"run_chain:not_kept:{day}", "run_chain", "slow", "A ghost's unfinished work was not kept", said, [said] + lines[:12], "ticket", control, {"day": day},
                           f"{said} That round starts from nothing.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in lines)
                           + "\n\n## What to do\n\n- Too large: see in the run's files what fills it (a build's output, a download) and keep that out of what the ghost leaves.\n"
                             "- Not copied: the broker's log (`copy_failed`) says why the storage did not take it.\n\n## Done when\n\nA day passes with none, and this ticket closes itself.",
                           ticket_title="Keep a ghost's unfinished work for its ticket's next round", lane="coordinator", kind="ops"))
    return out


# A tick that was running when the switch turned is refused for as long as it still runs, and that is all right. As the broker's
# own (tickclock.py DEAD_SECONDS): longer than its pause after a change of sides (ticks.py HANDOVER_SECONDS) and one tick more.
TICK_SWITCH_SETTLE_MINUTES = 50
# Refused as it should be: the forge's three files run on one variable there (AGENT_FORGE_TICK), and the switch says which of them counts.
TICK_AS_IT_SHOULD = {("shadow", "forges_tick_is_off"), ("forge", "forges_shadow_is_off")}
TICK_SIDES = {"github": "GitHub's tick", "forge": "the forge's tick"}
TICK_WHY = {
    "githubs_tick_is_off": "GitHub's tick (or its session run) asked while the forge's counts. It still runs: stop its schedule and the heartbeat there",
    "forges_tick_is_off": "the forge's tick asked while GitHub's counts. Either the switch was not turned, or the forge's tick was started too early",
    "forges_shadow_is_off": "the forge's shadow tick asked while no shadow is wanted. Stop it on the forge",
    "forges_shadow_only_reads": "the forge's shadow tick asked for something that is no read. Its workflow does more than a shadow may",
    "forges_session_run_has_no_such_route": "the forge's session run asked for a route that is the tick's own",
    "started_by_a_job": "a job on the forge started a tick with its own token. Only the engine's account may: look in the forge's runs for which job",
    "started_again": "somebody started a tick again on the forge. Only a new run counts, and the engine starts one by itself",
    "wrong_ref": "a copy of the tick's workflow on another branch of the forge was started. A job that can push a branch can do that: look for which",
    "wrong_actor": "somebody other than the engine's account started a tick on the forge",
}


def check_tick_switch(github: dict, lab: dict | None = None) -> list[Finding]:
    """The switch between GitHub's tick and the forge's (docs/security.md,
    "Whose tick counts") is half done: its word could not be taken, the side
    that is off still asks, the side that is on does not come, or somebody
    started a tick who may not. From the broker's `tick_switch`
    (/v1/observe), which counts since the broker started."""
    block = (lab or {}).get("tick_switch")
    if not isinstance(block, dict) or block.get("schema") != 1 or block.get("switch") not in ("github", "shadow", "forge"):
        return []

    def at(value) -> datetime | None:
        try:
            return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return None

    now, since, switch = at(block.get("now")), at(block.get("since")), block["switch"]
    if now is None or since is None:
        return []
    settle = timedelta(minutes=TICK_SWITCH_SETTLE_MINUTES)
    lines = []
    said = re.sub(r"[^A-Za-z0-9 .,:'`_-]", " ", block["said"])[:300] if isinstance(block.get("said"), str) else ""
    if said:
        lines.append(f"The switch was not taken: {said}.")
    for item in block.get("refused") or []:
        first, last = (at(item.get("first_at")), at(item.get("last_at"))) if isinstance(item, dict) else (None, None)
        why, side = (item.get("why"), item.get("side")) if isinstance(item, dict) else (None, None)
        if first is None or last is None or side not in TICK_SIDES or not re.fullmatch(r"[a-z_]{1,60}", str(why)) or not isinstance(item.get("count"), int):
            continue
        if why == "the_other_sides_tick_may_still_act":
            continue        # the broker's own pause after a change of sides (broker/ticks.py HANDOVER)
        if (switch, why) in TICK_AS_IT_SHOULD:
            continue
        if why in ("githubs_tick_is_off", "forges_tick_is_off", "forges_shadow_is_off") and last - since < settle:
            continue        # it began before the switch (a new switch is a new start of the broker)
        run = str(item.get("run"))
        run = f", the last by run {run}" if re.fullmatch(r"[0-9]{1,18}\.[0-9]{1,4}", run) else ""
        lines.append(f"Refused: {TICK_SIDES[side]}, {item['count']} time(s), last at {item['last_at']}{run}: {TICK_WHY.get(why, f'`{why}`')}.")
    # GitHub's side has its own checks when its planner stops.
    entered = at(block["let_in"].get("forge")) if isinstance(block.get("let_in"), dict) else None
    if switch == "forge" and now - (entered or since) > settle:
        lines.append(f"Missing: the forge's tick counts, and none has come since {(entered or since).strftime('%Y-%m-%dT%H:%M:%SZ')}. "
                     "Nothing plans or starts work for this company.")
    if not lines:
        return []
    day = str(github.get("taken_at") or "")[:10]
    line = f"The switch between GitHub's tick and the forge's says `{switch}`, and one side does not match it."
    body = (f"{line}\n\n## Evidence\n\n" + "\n".join(f"- {e}" for e in lines)
            + "\n\n## What to do\n\n- The switch is `businesses.<name>.tick` in the lab's configuration of the account broker, and only a merged change "
              "there turns it: `github`, `shadow` or `forge`. Any other word counts as `github`.\n"
              "- Stop the side that is named as refused where it is started, or turn the switch to it. Never both.\n"
              "- What a refused tick did not report stays at the broker, and the next tick of the side that counts takes it up.\n\n"
              "## Done when\n\nOne side's tick comes and the other's no longer asks, and this ticket closes itself.")
    return [Finding(f"tick_switch:{day}", "tick_switch", "block", "The switch between the two ticks is half done", line, [line] + lines, "ticket",
                    str(github.get("control_repo") or ""), {"day": day}, body, ticket_title="The switch between GitHub's tick and the forge's is half done",
                    lane="coordinator", kind="ops")]


def check_ticket_lists(github: dict, lab: dict | None = None) -> list[Finding]:
    """The company's ticket list in the session store is old. VECTOR, BRODEC
    and every screen read tickets from there, not from the tracker. On
    2026-12-16 the store refused each pass's last event from 21:23 UTC on;
    the runs that sent them ended green, and for six hours nothing said the
    list was old. From the account broker's `ticket_lists` (/v1/observe: per
    project, when the store last took a whole pass, by its own receipt, and
    when and why it last refused one). One blocking ticket a day while a
    list is over TICKET_LIST_STALE_MINUTES old, or none came in that time
    since the broker started; nothing while the lab does not answer.

    A list can also be fresh and never whole: the store refuses one ticket
    each time, or the tracker's list was cut. Nothing is removed then, so
    tickets that are gone stay on every screen (`_lists_never_whole`)."""
    block = (lab or {}).get("ticket_lists")
    if not isinstance(block, dict) or block.get("schema") != 1:
        return []
    now, since = parse_time(block.get("now")), parse_time(block.get("since"))
    if now is None or since is None:
        return []
    old = []
    for item in block.get("lists") or []:
        if not isinstance(item, dict) or item.get("tracker") not in ("plane", "linear") or not re.fullmatch(r"[A-Z0-9]{1,12}", str(item.get("project") or "")):
            continue
        at = parse_time(item.get("synced_at"))
        minutes = int((now - (at or since)).total_seconds() // 60)
        if minutes > TICKET_LIST_STALE_MINUTES:
            why = str(item.get("reason") or "")
            old.append((item["project"], item["tracker"], minutes, item.get("synced_at") if at else None, why if re.fullmatch(r"[a-z0-9_:.]{1,60}", why) else ""))
    waited = int((now - since).total_seconds() // 60)
    if not old and block.get("expected") is True and not block.get("lists") and waited > TICKET_LIST_STALE_MINUTES:
        old.append(("", "", waited, None, ""))
    never_whole = _lists_never_whole(github, block, now)
    if not old:
        return never_whole
    old.sort(key=lambda o: -o[2])
    day = str(github.get("taken_at") or "")[:10]
    evidence = []
    for project, tracker, minutes, at, why in old[:8]:
        name = f"{project} ({tracker})" if project else "The company's ticket list"
        evidence.append(f"{name}: " + (f"last whole list {minutes} minutes ago ({at})" if at else f"no whole list in the {minutes} minutes since the broker started")
                        + (f"; the store refuses each new one: `{why}`" if why else "; no pass has reached the store since"))
    body = ("The session store's list of the company's tickets is old. VECTOR, BRODEC and every screen that shows tickets read that list, so they "
            "show old states and miss new tickets.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\n- A refusal named above: find it in the store's log (`event` `append`, `decision` `conflict` or `refused`, a key "
              "`tracker/.../synced/...`) and fix what it refuses.\n- No pass at all: read the newest runs of `sessions-tick.yml`. A warning \"the plane "
              "index was not sent this tick\" is the tracker or the broker (its log line `plane_index`); no run is the tick.\n\n"
              "## Done when\n\nEvery list in the broker's `ticket_lists` is under 30 minutes old, and this ticket closes itself.")
    return [Finding(f"ticket_lists:{day}", "ticket_lists", "block", "The company's ticket list is old on every screen", evidence[0], evidence, "ticket",
                    str(github.get("control_repo") or ""), {"day": day, "projects": sorted(o[0] for o in old)}, body,
                    ticket_title="Urgent: the ticket list every screen shows has stopped updating", lane="lead", kind="ops")] + never_whole


# Starts of the Runs ledger that no session shows, the first of them this long before the newest tick the store was told of (`session_starts`).
STARTS_UNSEEN, STARTS_UNSEEN_MINUTES = 3, 60
# Ledger lines of one hour that the tick told the store nothing of: more than a handful.
LINES_LEFT_OUT = 5
LEFT_OUT_WHY = {"no_key": "nothing to tell them apart by (`sessions.ledger_key` gave none)", "not_checked": "the run that wrote them did not check out (`Reader.ok`)",
                "no_session": "their repository's number is not known", "not_told": "no event came of them, for no reason the tick knows"}


def check_session_starts(github: dict, lab: dict | None = None) -> list[Finding]:
    """The ghosts' starts don't reach the session store, so no session shows its attempts and no run is known by its ghost.
    From 2026-12-24 15:51 PT every start was left out for a day, with each run green. Two signs, from the account broker's
    `session_starts` (/v1/observe; broker/tickkeeper.py `StartsSeen`) beside the Runs ledger's own starts:

    * STARTS_UNSEEN starts or more stand in the ledger after the newest one the store took (or since the broker began), and
      the store was told of a tick that planned STARTS_UNSEEN_MINUTES or more after the first of them;
    * the tick itself says that it left out more than LINES_LEFT_OUT of the last hour's ledger lines, and why.

    One ticket for both. Nothing while the lab does not answer, or while no tick reaches the store (`ticket_lists` says that)."""
    block = (lab or {}).get("session_starts")
    if not isinstance(block, dict) or block.get("schema") != 1:
        return []
    now, since, told_to, seen = (parse_time(block.get(key)) for key in ("now", "since", "told_to", "start_at"))
    if now is None or since is None:
        return []
    evidence = []
    written = [(at, one) for one in github.get("starts_written") or [] if isinstance(one, dict) and (at := parse_time(one.get("at"))) is not None]
    unseen = sorted((entry for entry in written if told_to is not None and (seen or since) < entry[0] <= told_to), key=lambda entry: entry[0])
    if len(unseen) >= STARTS_UNSEEN and told_to - unseen[0][0] >= timedelta(minutes=STARTS_UNSEEN_MINUTES):
        named = ", ".join(str(one.get("ticket")) for _at, one in unseen[-3:] if re.fullmatch(r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}", str(one.get("ticket") or "")))
        evidence.append(f"{len(unseen)} starts since {iso(unseen[0][0])} are in the Runs ledger and on no session, though the store was told of the tick of {iso(told_to)}"
                        + (f"; such as {named}" if named else ""))
        evidence.append(f"The newest start the store took: {iso(seen)}" if seen else f"No start reached the store since the account broker began ({iso(since)})")
    left = block.get("left_out") if isinstance(block.get("left_out"), dict) else {}
    said = parse_time(left.get("at"))
    if type(left.get("lines")) is int and left["lines"] > LINES_LEFT_OUT and said is not None and now - said <= timedelta(hours=2):
        why = left.get("why") if isinstance(left.get("why"), dict) else {}
        evidence.append(f"The tick told the store nothing of {left['lines']} ledger lines of one hour ({iso(said)}): "
                        + ("; ".join(f"{count}: {LEFT_OUT_WHY[code]}" for code, count in sorted(why.items()) if code in LEFT_OUT_WHY and type(count) is int)
                           or "it does not say why"))
    if not evidence:
        return []
    body = ("The ghosts' starts, or other facts of the ledgers, do not reach the session store. The cards then show no attempt, and a run whose ghost the store "
            "does not know can keep no edges and answer nobody.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\n1. Read the newest run of `sessions-tick.yml` that covered a planned tick: a warning there says how many ledger lines told the "
              "store nothing, why, and names three (`scripts/session_tick.py` `left_out`).\n2. Without that warning, look at what the store answered: the broker's log, "
              "event `sessions_events`, and the store's, `append` with `refused`.\n3. Once mended, the tick tells the last three days again by itself; for "
              "older ones see docs/sessions.md, `SESSIONS_BACKFILL`.\n\n"
              "## Done when\n\nThe broker's `session_starts` names a start of the last hour and says at most a handful were left out, and this ticket closes itself.")
    return [Finding("session_starts", "session_starts", "block", "The ghosts' starts do not reach the session store", evidence[0], evidence, "ticket",
                    str(github.get("control_repo") or ""), {"store": "session_starts"}, body,
                    ticket_title="Urgent: what the ghosts start is missing on every card", lane="lead", kind="ops")]


def check_events_aside(github: dict, lab: dict | None = None) -> list[Finding]:
    """The session store could not write an event of a tick's within its
    database's time limit, three times, and set it aside so that nothing
    waits for it (sessions/aside.py; 2026-12-24: one such event held every
    later tick back for hours). From the account broker's `events_aside`
    (/v1/observe). One blocking ticket while one waits: what the event says
    is on no screen until it is stored. Nothing while the lab or the store
    does not answer."""
    block = (lab or {}).get("events_aside")
    if not isinstance(block, dict) or block.get("schema") != 1:
        return []
    count, gone, persons = (block[key] if type(block.get(key)) is int else 0 for key in ("waiting", "refused", "persons"))
    if count + gone < 1:
        return []
    since = parse_time(block.get("since"))
    word = lambda value: str(value) if re.fullmatch(r"[a-z0-9_.:-]{1,80}", str(value or "")) else "not said"  # noqa: E731
    evidence = [f"{count} {'event waits' if count == 1 else 'events wait'}" + (f" and {gone} {'was' if gone == 1 else 'were'} refused after the wait since yesterday" if gone else "")
                + (f", the oldest since {block['since']}" if since else "")]
    if persons:
        evidence.append(f"{persons} of them {'holds' if persons == 1 else 'hold'} a person's words or a question to a person: these first")
    for item in block.get("items") or []:
        if isinstance(item, dict) and type(item.get("count")) is int and type(item.get("tries")) is int:
            evidence.append(f"{item['count']} of kind `{word(item.get('type'))}` from `{word(item.get('adapter'))}`: `{word(item.get('why'))}`, up to {item['tries']} tries")
    evidence = evidence[:10]
    body = ("The session store could not write these events of a tick's. It keeps them, tries each again every hour, and goes on with the rest, so no "
            "tick waits for them; what comes behind one in its own session waits with it. Until they are stored, what they say is missing on every screen.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\n- `too_slow`: one statement ran past the database's 15 seconds. The database's log names it (\"canceling statement due to "
              "statement timeout\", with the statement); the store's log has the event's key (`event` `append`, `decision` `too_slow`). Find why it is slow "
              "(`EXPLAIN` as the store's own role: a scan of the whole `event` table is the usual one) and fix the statement or its index.\n- `waits_its_turn`: "
              "behind a slow one of its session; it goes in by itself.\n- Another word: the store refuses the event, as it would have without the wait; the word "
              "is its reason. It isn't tried again; its text stays in the store's `event_aside`. Say in this ticket whether it still matters.\n\n"
              "## Done when\n\nThe store has them (the broker's `events_aside` says none waits, and none was refused since yesterday), and this ticket closes itself.")
    return [Finding("events_aside", "events_aside", "block", "The session store could not store some of what happened", evidence[0], evidence, "ticket",
                    str(github.get("control_repo") or ""), {"store": "events_aside"}, body,
                    ticket_title="Some of what happened is missing on every screen: the session store can't write it", lane="lead", kind="ops")]


# The session store makes the transcript search's index within six hours of the version that needs it.
SEARCH_INDEX_HOURS = 24


def check_search_index(github: dict, lab: dict | None = None) -> list[Finding]:
    """The transcript search still waits for its index a day after the version that needs it (sessions/transcripts.py
    `make_index`): until it is there every search answers `timed_out`. From the store's own words, through the account
    broker (`events_aside`, /v1/observe). Nothing while the lab or the store does not answer."""
    block, now = (lab or {}).get("events_aside"), parse_time(github.get("taken_at"))
    since = parse_time(block.get("search_index_missing_since")) if isinstance(block, dict) else None
    if since is None or now is None or (now - since).total_seconds() < SEARCH_INDEX_HOURS * 3600:
        return []
    said = f"The search of past runs' transcripts has waited for its index since {block['search_index_missing_since']}, so every search of them says `timed_out`"
    return [Finding("search_index", "search_index", "slow", "Past runs' transcripts cannot be searched", said, [said], "ticket",
                    str(github.get("control_repo") or ""), {"store": "search_index"},
                    f"{said}.\n\n## What to do\n\nThe running store makes the index itself, at a quiet moment and at the latest six hours after the start that "
                    "brought it (`sessions/transcripts.py` `make_index`). Its log has the event `transcript_search`: `index_failed` with the reason, or nothing "
                    "when it never came to it. The database's log has the statement (`CREATE INDEX CONCURRENTLY transcript_line_terms_idx`): a full disk and a "
                    "transaction left open for hours are the usual causes. Never make it inside a migration: the store answers nobody meanwhile.\n\n"
                    "## Done when\n\nThe store's `GET /v1/aside` says `search_index_missing_since: null`, and this ticket closes itself.",
                    ticket_title="Past runs' transcripts can't be searched: the store hasn't made the search's index", lane="lead", kind="ops")]


def _lists_never_whole(github: dict, block: dict, now) -> list[Finding]:
    """One ticket while a project's passes arrive but none was whole for
    TICKET_LIST_NOT_WHOLE_MINUTES, with the tickets the store refused and
    its reason. The same ticket until it is fixed, not one a day."""
    evidence, projects = [], []
    for item in block.get("lists") or []:
        if not isinstance(item, dict) or item.get("tracker") not in ("plane", "linear") or not re.fullmatch(r"[A-Z0-9]{1,12}", str(item.get("project") or "")):
            continue
        since = parse_time(item.get("not_whole_since"))
        fresh = parse_time(item.get("synced_at"))
        if since is None or (now - since).total_seconds() <= TICKET_LIST_NOT_WHOLE_MINUTES * 60 \
                or fresh is None or (now - fresh).total_seconds() > TICKET_LIST_STALE_MINUTES * 60:       # an old list is the other ticket's
            continue
        named = []
        for entry in item.get("refused_entries") or []:
            if isinstance(entry, dict) and re.fullmatch(r"[a-z0-9_:.]{1,60}", str(entry.get("reason") or "")):
                ref = str(entry.get("ref") or "")
                what = entry.get("what") if entry.get("what") in ("item", "cycle", "module") else "item"
                named.append(f"{ref if re.fullmatch(r'[A-Z0-9]{1,12}-[1-9][0-9]{0,8}', ref) else 'a ticket' if what == 'item' else 'a ' + what}: `{entry['reason']}`")
        count = item.get("entries_refused")
        more = count - len(named) if isinstance(count, int) and not isinstance(count, bool) else 0
        projects.append(item["project"])
        evidence.append(f"{item['project']} ({item['tracker']}): no whole list for {int((now - since).total_seconds() // 60)} minutes; "
                        + ("the store refuses " + ", ".join(named) + (f" and {more} more" if more > 0 else "") if named
                           else "the store named no refused ticket, so the tracker's own list was cut, or an answer was short"))
    if not evidence:
        return []
    body = ("The session store's list of the company's tickets is fresh but never whole. The store removes nothing until a pass is whole, so tickets "
            "that are deleted or long closed stay on every screen, and a refused ticket shows its old state or none.\n\n## Evidence\n\n"
            + "\n".join(f"- {line}" for line in evidence[:8])
            + "\n\n## What to do\n\n- A refused ticket named above: make the tick send what the store takes (`scripts/agentlib/trackerindex.py`), or the "
              "store take it (`sessions/tracker.py`); the reason says which field.\n- None named: read the broker's `plane_index` or `linear_index` "
              "log line. A list cut at its cap needs the broker to read all of it.\n\n"
              "## Done when\n\nThe broker's `ticket_lists` has no `not_whole_since` for these projects, and this ticket closes itself.")
    return [Finding("ticket_lists:never_whole", "ticket_lists", "slow", "Tickets that are gone stay on the screens", evidence[0], evidence[:8], "ticket",
                    str(github.get("control_repo") or ""), {"projects": sorted(projects)}, body,
                    ticket_title="Tickets that are gone stay on every screen: the ticket list is never whole", lane="lead", kind="ops")]


def _lists_unread(github: dict) -> list[Finding]:
    """A list the newest tick could not read whole: over its reader's limit,
    or cut short (scripts/tickets_tick.py `_list`). Nothing in it is known
    then: a parked ticket whose question was answered stays parked."""
    said = [" ".join(w.split())[:300] for w in github.get("lists_unread") or [] if isinstance(w, str)][:5]
    if not said:
        return []
    return [Finding("store_answer_size:unread", "store_answer_size", "block", "The tick could not read a list of the session store", said[0], said, "ticket",
                    str(github.get("control_repo") or ""), {"lists": len(said)},
                    "The newest tick could not read a list from the session store whole, so nothing in it counts: an answered question frees no "
                    "parked ticket, a choice on a card is not carried out.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in said)
                    + "\n\n## What to do\n\nThe tick's log has each list's rows and bytes when it can be read (\"Fetch the ready tracker items\"). Over the "
                      "limit: ask for less, by what the plan needs, before raising `MAX_LIST_BYTES` (scripts/tickets_tick.py). Cut short: the "
                      "account broker's log has the ask.\n\n## Done when\n\nA tick reads the list whole, and this ticket closes itself.",
                    ticket_title="The tick cannot read a list of the session store", lane="lead", kind="ops")]


def check_store_answer_size(github: dict, lab: dict | None = None) -> list[Finding]:
    """A read of the session store came near what the account broker relays,
    or past it (control#2870). The broker passes at most 1 MB of a store's
    answer (broker/broker.py MAX_SESSIONS_ANSWER_BYTES) and refuses a larger
    one as `answer_too_large`. On 2026-12-12 the tick's read of the runs grew
    past it, the tick read GitHub instead and the fleet stopped, and nothing
    had said the read was getting close. From the broker's `store_answers`
    (/v1/observe: per store route, the largest answer in the last day, how
    many passed its warn share, 60% of the limit, and how many were
    refused): one ticket on the lead's lane a day while any route is near or
    over; nothing while the lab does not answer. And from the tick's own
    feed, a list it could not read whole (`lists_unread`)."""
    unread = _lists_unread(github)
    block = (lab or {}).get("store_answers")
    if not isinstance(block, dict) or block.get("schema") != 1:
        return unread
    limit, warn = block.get("limit_bytes"), block.get("warn_bytes")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0 or not isinstance(warn, int) or isinstance(warn, bool):
        return unread
    hot = []
    for item in block.get("items") or []:
        if not isinstance(item, dict) or not isinstance(item.get("route"), str) or not re.fullmatch(r"/v1/[a-z0-9/{}_-]{1,110}", item["route"]):
            continue
        largest, near, over = item.get("largest_bytes"), item.get("near"), item.get("too_large")
        if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in (largest, near, over)):
            continue
        own = item.get("limit_bytes", limit)    # the plan answers' read has its own
        if not isinstance(own, int) or isinstance(own, bool) or own <= 0:
            continue
        if over or near or largest / own >= warn / limit:
            hot.append((item["route"], largest, near, over, own))
    if not hot:
        return unread
    hot.sort(key=lambda h: (-h[3], -h[1] / h[4], h[0]))
    refused = sum(h[3] for h in hot)
    day = str(github.get("taken_at") or "")[:10]
    evidence = [f"{len(hot)} store read(s) relayed by the account broker came within {100 - round(100 * warn / limit)}% of its "
                f"{limit // 1024} KB limit in the last day" + (f", and {refused} answer(s) were over it and refused" if refused else "") + "."]
    evidence += [f"`{route}`: largest {largest // 1024} KB ({round(100 * largest / own)}% of the limit)"
                 + (f", {over} refused as too large" if over else "") + (f", {near} near it" if near else "") for route, largest, near, over, own in hot[:8]]
    evidence.append("Each answer near or over the limit is one `store_answer_size` line in the broker's log "
                    "(`kubectl --context default -n agent-broker logs deploy/agent-broker | grep store_answer_size`), with its route and bytes.")
    body = ("The shift doctor found reads of the session store that are close to, or past, what the account broker relays at once. "
            "On 2026-12-12 one read grew past that limit, its reader fell back to GitHub, and the fleet stopped for hours (control#2870).\n\n"
            "## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\nPage the read before it grows past the limit: the store's read cuts each page at "
              "`STORE_PAGE_BYTES` (sessions/sessions.py `page_cut`) with `more`, and its caller follows `more` (or `rest` for a read by ids). "
              "A route listed here that does not page yet needs both: the store's cut, and a caller that reads on. A route that does page "
              "but still comes near has pages too large: lower its page's bytes. Never raise the broker's limit to make this go away.\n\n"
              "## Done when\n\nNo store read relayed by the broker is over 60% of its limit for a day, and this ticket closes itself.")
    return unread + [Finding(f"store_answer_size:{day}", "store_answer_size", "slow" if not refused else "block",
                    "A session store read is near what the broker relays", evidence[0], evidence, "ticket", str(github.get("control_repo") or ""),
                    {"day": day, "routes": sorted(h[0] for h in hot)}, body,
                    ticket_title="Page the session store reads that are near the broker's 1 MB limit", lane="lead", kind="ops")]


# The desk check runs every 20 minutes: no success in this long is three or
# more runs in a row that could not even sign in, or no run at all.
DESK_CHECK_STALE_S = 3600


def check_desk_check(github: dict, lab: dict | None = None) -> list[Finding]:
    """VECTOR's desk failed its end-to-end check (docs/desk-always-on.md,
    "The check before every call"): the lab's check Job, as a test identity,
    loads the live view, takes the wheel and sees the screen, pastes a line
    into the desk, hands back, reads the seat's sign-in and, before a call,
    the call's prep pages. Its own report already went to the company's lead
    in the company's channel; this is the doctor's copy, so a desk that
    fails the night before a call is someone's ticket hours before it.
    From `desk_check_failed_24h` (Jobs failed in 24 h) and
    `desk_check_last_success_s` (seconds since a run succeeded, stale past
    an hour); nothing while the lab does not answer them. One ticket per
    namespace and day."""
    by_namespace: dict[str, dict] = {}
    for item in lab_series(lab, "desk_check_failed_24h") or []:
        namespace = str(item["labels"].get("namespace") or "")
        if namespace and float(item["value"]) > 0:
            by_namespace.setdefault(namespace, {})["failed"] = int(item["value"])
    for item in lab_series(lab, "desk_check_last_success_s") or []:
        namespace = str(item["labels"].get("namespace") or "")
        if namespace and float(item["value"]) > DESK_CHECK_STALE_S:
            by_namespace.setdefault(namespace, {})["stale_h"] = round(float(item["value"]) / 3600, 1)
    day = str(github.get("taken_at") or "")[:10]
    out = []
    for namespace, seen in sorted(by_namespace.items()):
        evidence = []
        if seen.get("failed"):
            evidence.append(f"{seen['failed']} run(s) of the desk check in `{namespace}` failed in the last 24 h.")
        if seen.get("stale_h"):
            evidence.append(f"The desk check in `{namespace}` has not succeeded for {seen['stale_h']:g} h (it runs every 20 minutes).")
        evidence.append("Its own report, naming the failed step, went to the lead in the company's channel; the Job's log has each step "
                        f"(`kubectl --context default -n {namespace} get jobs -l app=desk-check`, then `logs job/<the newest failed>`).")
        out.append(Finding(f"desk_check:{namespace}:{day}", "desk_check", "block", "VECTOR's desk failed its check before a call",
                           evidence[0], evidence, "ticket", str(github.get("control_repo") or ""), {"namespace": namespace, "day": day},
                           "The shift doctor found that VECTOR's desk failed its end-to-end check (docs/desk-always-on.md, \"The check before "
                           "every call\"): the steps a founder takes on the live view, done by a test identity.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nRead the newest failed run's log: one JSON line a step (`view`, `wheel`, `paste`, `hand_back`, "
                             "`seat`, `prep`, or `sign_in` for the check's own account). A `seat` failure is the owner's step (the seat's sign-in, docs/desk.md, \"Signing the seat in\""
                             "); `prep` is the call's prep jobs; the rest is the desk or its view. To run it again at once, an operator "
                             f"runs `kubectl --context default -n {namespace} create job --from=cronjob/desk-check desk-check-now`.\n\n"
                             "## Done when\n\nA run of the check succeeds and the next shift doctor run files nothing.",
                           ticket_title="Fix VECTOR's desk before the call: its check failed", lane="lead"))
    return out


# VECTOR's always-on desk (docs/desk-always-on.md): how long in an hour it may
# have no ready pod (a rollout waits for a call, then takes about a minute),
# how often a day deskd itself may stop, and how long its word to the broker
# may be old (it says how it stands every minute).
DESK_SERVICE_UNREADY_MINUTES = 10
DESK_SERVICE_RESTARTS_A_DAY = 3
DESK_SERVICE_STATE_STALE_S = 900


def check_desk_service(github: dict, lab: dict | None = None) -> list[Finding]:
    """VECTOR's always-on desk is not up, not well, or not reachable by its
    broker (docs/desk-always-on.md; the owner's ask of 2026-12-09: "rock
    solid", in every call). From the lab's `desk_service` query (its pod not
    ready for DESK_SERVICE_UNREADY_MINUTES of the last hour, or deskd itself
    restarted DESK_SERVICE_RESTARTS_A_DAY times in a day) and the broker's
    `desk_service` block (no lease: the pod cannot prove itself, so it takes
    no call; its word older than DESK_SERVICE_STATE_STALE_S; a part deskd
    gave up restarting; the seat signed out). One ticket a namespace and
    day, on the lead's lane; nothing while the lab does not answer and the
    desk is not a service there."""
    by_namespace: dict[str, list] = {}
    for item in lab_series(lab, "desk_service") or []:
        namespace, what, value = str(item["labels"].get("namespace") or ""), str(item["labels"].get("what") or ""), float(item["value"])
        if not namespace:
            continue
        if what == "unready_minutes_1h" and value >= DESK_SERVICE_UNREADY_MINUTES:
            by_namespace.setdefault(namespace, []).append(f"The desk's pod in `{namespace}` was not ready for {int(value)} minutes of the last hour.")
        elif what == "restarts_24h" and value >= DESK_SERVICE_RESTARTS_A_DAY:
            by_namespace.setdefault(namespace, []).append(f"The desk's container in `{namespace}` restarted {int(value)} times in the last 24 h "
                                                          "(deskd itself stopped, not a part it restarts).")
    block = (lab or {}).get("desk_service")
    if isinstance(block, dict) and block.get("schema") == 1 and block.get("service") is True:
        namespace = str(block.get("namespace") or "") if re.fullmatch(r"[a-z0-9-]{1,63}", str(block.get("namespace") or "")) else "desk"
        said = block.get("state") if isinstance(block.get("state"), dict) else None
        found = by_namespace.setdefault(namespace, [])
        if block.get("lease") is not True:
            found.append("The always-on desk holds no lease at its broker: its pod is down or cannot prove itself (TokenReview), "
                         "so it takes no call.")
        elif said is None:
            found.append("The always-on desk has a lease but has not said how it stands since the broker started.")
        if said is not None:
            age = said.get("age_s") if isinstance(said.get("age_s"), int) else 0
            if age > DESK_SERVICE_STATE_STALE_S:
                found.append(f"The desk last said how it stands {age // 60} minutes ago (it says so every minute).")
            parts = [str(p)[:32] for p in said.get("degraded") or []][:10]
            if "brain" in parts:
                parts.remove("brain")
                found.append("VECTOR's brain cannot start: the model's container (`brain` in the desk's pod) does not answer or runs as the "
                             "wrong user. The desk takes no call until it does.")
            if parts:
                found.append("deskd gave up restarting: " + ", ".join(f"`{p}`" for p in parts) + " (5 failures in 10 minutes).")
            if said.get("seat") == "signed_out":
                found.append("VECTOR's seat is signed out on the always-on desk: it can't join a call until an owner runs the desk's "
                             "sign-in command (docs/desk.md, \"Signing the seat in\") and signs it in over the live view's wheel.")
        if not found:
            by_namespace.pop(namespace)
    day = str(github.get("taken_at") or "")[:10]
    out = []
    for namespace, evidence in sorted(by_namespace.items()):
        if not evidence:
            continue
        out.append(Finding(f"desk_service:{namespace}:{day}", "desk_service", "block", "VECTOR's always-on desk is not up or not well",
                           evidence[0], evidence, "ticket", str(github.get("control_repo") or ""), {"namespace": namespace, "day": day},
                           "The shift doctor found that VECTOR's always-on desk (docs/desk-always-on.md) is not up, not well, or not "
                           "reachable by its broker, so it may miss the founders' next call.\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nRead the desk's own word first: `kubectl --context default -n <namespace> logs desk-0 "
                             "--tail=200` (deskd logs each restart of a part and each lease). No lease: the broker's log has a `desk_service` "
                             "line with the reason (`not_the_desk`, `wrong_audience`, `unavailable`: the API server). A part given up: "
                             "the line names it and why. Fix it in the lab's repository (helm/business `deskService`) or in this "
                             "repository's desk/; never by hand in the pod. A rollout waits for a live call by design.\n\n"
                             "## Done when\n\nThe desk's pod is ready, it holds its lease, it says `ready` with nothing degraded, and the "
                             "next shift doctor run files nothing.",
                           ticket_title="Get VECTOR's always-on desk up and well before the next call", lane="lead"))
    return out



# Registered here, beside the check, not at the lists' ends where every new check meets the others
# (CHECKS and LAB_CHECKS are made further down: after DATA_CHECKS).
__all__ += ["check_desk_service"]
CONTROL_REPO_CHECKS += ("desk_service",)
CONTROL_REPO_CHECKS += ("stopped_cards",)
# New cards made from stopped tickets in a day: never an alarm under the floor, always one at the ceiling, and between
# them when a day is well over the week before it.
STOPPED_CARDS_FLOOR, STOPPED_CARDS_CEILING, STOPPED_CARDS_OVER = 60, 150, 1.5


def check_stopped_cards(github: dict, lab: dict | None = None) -> list[Finding]:
    """How many new tracker cards stopped tickets made in a day
    (docs/shift-doctor.md, `stopped_cards`). 2026-12-18: 771 stopped tickets
    had made 1,237 cards since 2 December, 47% of all the engine wrote, and
    no one saw it. From the Tracker ledger (`stopped_cards`: the last eight
    days, newest first, each {all, refiled, rests}): the number every day, and one
    ticket a day on the coordinator's lane while it is high."""
    days = github.get("stopped_cards")
    if not isinstance(days, list) or not days or not all(
            isinstance(d, dict) and all(isinstance(d.get(k), int) and not isinstance(d[k], bool) for k in ("all", "refiled", "rests")) for d in days):
        return []
    made = [d["refiled"] + d["rests"] for d in days]
    today, week = made[0], made[1:]
    usual = sum(week) / len(week) if week else 0.0
    if today < STOPPED_CARDS_FLOOR or (today < STOPPED_CARDS_CEILING and (not week or today < usual * STOPPED_CARDS_OVER)):
        return []
    share = round(100 * today / max(1, days[0]["all"]))
    said = (f"Stopped tickets made {today} new cards in the last day ({days[0]['refiled']} filed again, {days[0]['rests']} the rest of a narrowed "
            f"ticket), {share}% of all new cards; the week before: {usual:.0f} a day")
    evidence = [said + ".", "A day each, the newest first: " + ", ".join(str(n) for n in made) + "."]
    body = ("One stopped ticket should stay one card: a new one only when the work is truly split (docs/lead.md, \"One ticket stays one card\").\n\n"
            "## Evidence\n\n" + "\n".join(f"- {e}" for e in evidence)
            + "\n\n## What to do\n\nRead ten of the day's `unstick/` items in the Tracker ledger. Filed again though it is the same work: the lead says "
              "`same: false` too easily, or the ticket's own item was not found (`unstick_home`). The same rest filed twice: `unstick.same_rest` misses it. "
              "Many real splits: too many tickets stop, so look at why they stop.\n\n## Done when\n\nA day passes under the alarm, and this ticket closes itself.")
    day = str(github.get("taken_at") or "")[:10]
    return [Finding(f"stopped_cards:{day}", "stopped_cards", "slow", "Stopped tickets make too many new cards", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), {"day": day}, body, ticket_title="Stopped tickets make too many new cards",
                    lane="coordinator", kind="ops")]


# The lab's alarm that its log store takes nothing (lab-infra helm/kube-prometheus-stack, `loki-self`): no write
# has succeeded for 15 minutes, counted where the lines are sent from. From 2026-12-06 to 12-12 the store
# refused every line while its pod said ready, and a week of every pod's logs is lost. Read through
# `lab_alarms`, so it needs no query of its own, and none of the logs it is about.
LOGS_LOST_ALARM = "LokiStoresNothing"


def check_logs_lost(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lab's log store takes no line, so every pod's logs are being lost now. From `lab_alarms` (the
    alarms firing now); nothing while the lab does not answer it. One ticket a day."""
    if not any(str(item["labels"].get("alertname") or "") == LOGS_LOST_ALARM and float(item["value"]) > 0
               for item in lab_series(lab, "lab_alarms") or []):
        return []
    day = str(github.get("taken_at") or "")[:10]
    evidence = [f"The lab's alarm {LOGS_LOST_ALARM} is firing: for 15 minutes or more, Loki has accepted no log line from any sender.",
                "Every pod's lines since then are being lost: the senders try again for minutes, not for hours.",
                "The container `takes-writes` of the pod `loki-0` writes a line every 30 seconds and logs why one fails "
                "(`kubectl --context default -n monitoring logs loki-0 -c takes-writes`)."]
    return [Finding(f"logs_lost:{day}", "logs_lost", "block", "The lab's log store takes nothing: every pod's logs are being lost",
                    evidence[0], evidence, "ticket", str(github.get("control_repo") or ""), {"day": day},
                    "The shift doctor found that the lab's log store (Loki) takes no line.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nRead that container's log. `stale file handle` or `input/output error` is its storage: the pod has "
                      "to be made anew through the lab's repository (docs/storage.md there, \"Loki's write-ahead log on local disk\"); a "
                      "container that restarts keeps the same mount. If the pod is ready and takes its own lines, the senders are at fault: "
                      "read the `alloy` pods.\n\n## Done when\n\n- The alarm has stopped, and a line written now can be read back.",
                    lane="lead")]


__all__ += ["check_logs_lost"]
CONTROL_REPO_CHECKS += ("logs_lost",)

# The lab's alarm for Plane's webhook (lab-infra helm/plane prometheusrule.yaml):
# its keeper (`plane-webhook-keeper`, every 5 minutes) has not succeeded for
# 15 minutes. Read through the broker's `lab_alarms` query: the broker takes
# at most 40 queries (lab-infra #935), so this check adds none of its own.
PLANE_WEBHOOK_ALARM = "PlaneWebhookNotDelivering"
PLANE_NAMESPACE = "plane"


def check_plane_webhooks(github: dict, lab: dict | None = None) -> list[Finding]:
    """Plane's webhook to the account broker is off or not delivering
    (docs/plane.md, "The early tick"; the lab's helm/plane
    `plane-webhook-keeper` CronJob, every 5 minutes). Plane switches a
    webhook off after 5 failed deliveries and keeps no event while it is
    off, so an assignment or a ready label then waits for the next
    resync instead of waking the fleet within a minute. The keeper turns the
    webhook back on itself; its run fails when a work item or comment
    changed more than 10 minutes ago and no delivery succeeded since, and
    after 15 minutes without a success the lab's alarm
    PLANE_WEBHOOK_ALARM fires. From `lab_alarms` (the alarms firing now);
    nothing while the lab does not answer it. One ticket a day."""
    firing = [item for item in lab_series(lab, "lab_alarms") or []
              if str(item["labels"].get("alertname") or "") == PLANE_WEBHOOK_ALARM and float(item["value"]) > 0]
    if not firing:
        return []
    namespace = PLANE_NAMESPACE
    day = str(github.get("taken_at") or "")[:10]
    evidence = [f"The lab's alarm {PLANE_WEBHOOK_ALARM} is firing: Plane's webhook keeper in `{namespace}` has not succeeded for 15 minutes "
                "or more (it runs every 5 minutes), so work items or comments changed and Plane delivered nothing to the broker since.",
                "Plane switches a webhook off after 5 failed deliveries and keeps no event while it is off, so the fleet wakes only on "
                "its 10-minute resync, not within a minute of a change.",
                f"The keeper's log says what it saw (`kubectl --context default -n {namespace} get jobs -l app=plane-webhook-keeper`, "
                "then `logs job/<the newest failed>`)."]
    return [Finding(f"plane_webhooks:{namespace}:{day}", "plane_webhooks", "block", "Plane's webhook to the broker is off or not delivering",
                    evidence[0], evidence, "ticket", str(github.get("control_repo") or ""), {"namespace": namespace, "day": day},
                    "The shift doctor found that Plane's webhook to the account broker is off or not delivering (docs/plane.md, "
                    "\"The early tick\").\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\nRead the newest failed run's log. `switched back on` means Plane had turned the webhook off "
                      "and the keeper turned it on again; `not delivering` names the newest change and the newest delivery with its "
                      "status: a refused delivery (401, 403) is the webhook's secret against the broker's, a connection error is the "
                      "broker's webhook port or the network policy between them. To run the keeper again at once, an operator runs "
                      f"`kubectl --context default -n {namespace} create job --from=cronjob/plane-webhook-keeper plane-webhook-keeper-now`.\n\n"
                      "## Done when\n\nA run of the keeper succeeds, the alarm stops, and the next shift doctor run files nothing.",
                    ticket_title="Fix Plane's webhook to the broker: it is off or not delivering", lane="lead")]


# The lab's GPU render job (lab-infra helm/blender-render, its PrometheusRule):
# the ghosts' final Blender renders on the RTX 5090, asked for through the
# account broker's media port (docs/media.md, "Renders on the lab's GPU").
# Read through `lab_alarms`, so this check adds no query of its own.
GPU_RENDER_NAMESPACE = "blender-render"
GPU_RENDER_ALARMS = {
    "BlenderRenderDown": ("down", "no render job pod has answered Prometheus for 15 minutes"),
    "BlenderRenderFailing": ("failing", "3 or more renders failed in 6 hours and none finished"),
    "BlenderRenderQueueStuck": ("stuck", "a render has waited 45 minutes and none started since"),
}


def check_gpu_render(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lab's GPU render job is down, fails every render, or its queue does
    not move: one of GPU_RENDER_ALARMS fires (`lab_alarms`). A ghost's
    `media gpu-render` then waits an hour and gives up, and the final renders a
    3D or art ticket asks for are not made. A namespace `outages` already
    reports is left to it. One ticket a day in the lab's repository, on the
    lead's lane; nothing while the lab does not answer."""
    firing = sorted({str(item["labels"].get("alertname") or "") for item in lab_series(lab, "lab_alarms") or []
                     if str(item["labels"].get("alertname") or "") in GPU_RENDER_ALARMS and float(item["value"]) > 0})
    if not firing:
        return []
    namespace = GPU_RENDER_NAMESPACE
    if namespace in {str(f.facts.get("namespace")) for f in check_outages(github, lab)}:
        return []
    day = str(github.get("taken_at") or "")[:10]
    lab_repo = str(github.get("lab_repo") or github.get("control_repo") or "")
    signals = [GPU_RENDER_ALARMS[a][0] for a in firing]
    evidence = [f"The lab's alarm `{a}` is firing: {GPU_RENDER_ALARMS[a][1]} (`{namespace}`)." for a in firing]
    steps = [f"- Read what the job says, read-only: `kubectl --context default -n {namespace} get pods,events` and "
             f"`kubectl --context default -n {namespace} logs deploy/blender-render --tail=100`."]
    if "down" in signals:
        steps.append("- **Down**: a Pending pod wants the 5090's time slice or memory (the render job's PriorityClass never preempts, so "
                     "another GPU pod holds it); ImagePullBackOff is the image pin (lab-infra `pins/sources.yaml`, blender-render).")
    if "failing" in signals:
        steps.append("- **Failing**: each job's error is in the log. \"Cycles found no GPU\" or \"finds no GPU\" is the NVIDIA runtime or "
                     "driver in the pod (`NVIDIA_DRIVER_CAPABILITIES`, the operator's toolkit); \"the GPU stayed busy\" is the card with under "
                     "`queue.minFreeMiB` free for 30 minutes (ComfyUI or TimeLens holding it): a budget question in "
                     "docs/ai-model-stack.md, not a restart.")
    if "stuck" in signals:
        steps.append("- **Stuck**: the job's worker has stopped taking renders; its log's last lines say where. A fix in "
                     "`helm/blender-render/files/server.py`, never a restart by hand.")
    body = ("The shift doctor found the lab's GPU render job unhealthy (lab-infra `helm/blender-render`; agents docs/media.md, "
            "\"Renders on the lab's GPU\"). Ghosts' `media gpu-render` waits on it, then gives up, so the final renders their tickets ask "
            "for are not made.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\n" + "\n".join(steps)
            + "\n\nFix it in Git (the chart or its image in this repository); never restart or patch the lab by hand."
            + "\n\n## Done when\n\nNone of " + ", ".join(f"`{a}`" for a in firing) + " fires in two shift doctor runs in a row, and a "
              "render through `media gpu-render` finishes.")
    return [Finding(f"gpu_render:{namespace}:{day}", "gpu_render", "slow", "The lab's GPU render job is unhealthy", evidence[0], evidence,
                    "ticket", lab_repo, {"namespace": namespace, "day": day, "signals": signals}, body,
                    ticket_title="Fix the lab's GPU render job: " + ", ".join(signals), lane="lead", kind="ops")]


_JOIN_KEY_RE = re.compile(r"dsj_[0-9a-f]{24}")
_JOINS_WHY = {"off": "the broker's joins by the calendar do not run for this company",
              "not_signed_in": "the broker's Google sign-in for this company is missing, so it reads no calendar",
              "no_desk_starter": "the broker has no desk starter for this company (events `desk_starter`), so it can start no desk"}


def check_desk_calls(github: dict, lab: dict | None = None) -> list[Finding]:
    """A call VECTOR was invited to that no desk run joined (docs/desk.md,
    "Joining by the calendar"; the broker's observe block `desk_calls`,
    meetjoins.observed). 2026-12-11: a company's founders' call invited its
    seat, no desk joined, and nothing said so for days: the lab never set
    `meet.seat`, so the broker's joins never started. Two findings:

    * `desk_calls:setup:<why>`: the company has VECTOR's desk but its joins
      cannot run: no seat in the broker's Google configuration, no Google
      sign-in, or no desk starter. Every invited call goes unjoined.
    * `desk_calls:<join>`: an invited call that began over
      `grace_minutes` ago and no desk took its ticket (the dispatch was
      refused, the workflow never ran, its runner pool was down, its
      prepare job refused it), or the broker missed its time.

    A ticket each, in the control repository, on the lead's lane; nothing
    while the lab is unread (`desk_calls` comes with the lab's numbers)."""
    block = (lab or {}).get("desk_calls")
    if not isinstance(block, dict) or block.get("schema") != 1 or block.get("desk") is not True:
        return []
    control = str(github.get("control_repo") or "")
    out = []
    why = "no_seat" if block.get("seat") is not True else str(block.get("joins") or "")
    if why != "on":
        said = ("VECTOR's seat is not in the broker's Google configuration (`meet.seat`): no invited call starts the desk"
                if why == "no_seat" else _JOINS_WHY.get(why, f"the broker's joins by the calendar do not run ({why[:40]})"))
        evidence = [f"{said}.", "Every call VECTOR's seat is invited to goes without VECTOR until this is fixed; a person's run of the Desk "
                    "workflow still works."]
        fix = ("In the lab's repository, `helm/agent-broker` renders `desk.seat` as google.json's `meet.seat`: set `desk.seat` for this "
               "company there (lab-infra, 2026-12-11), then check the broker's log for `meet_joins` lines." if why == "no_seat" else
               "Connect the company's Google account again (docs/google.md, \"The lab side\")" if why == "not_signed_in" else
               "Set `desk_starter: true` under the company's `events` in the lab's broker values" if why == "no_desk_starter" else
               "Read the broker's `meet_joins` log lines for why.")
        out.append(Finding(f"desk_calls:setup:{why[:40]}", "desk_calls", "block", "VECTOR joins no call it is invited to", evidence[0], evidence,
                           "ticket", control, {"why": why},
                           "The shift doctor found that VECTOR's desk cannot join the calls its seat is invited to (docs/desk.md, \"Joining "
                           "by the calendar\").\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What to do\n\n{fix}.\n\n## Done when\n\nThe broker's observe answer says the joins are `on` for this "
                             "company and the next shift doctor run files nothing.",
                           ticket_title="VECTOR joins no call it is invited to: fix the desk's joins by the calendar", lane="lead", kind="ops"))
        return out
    taken_at = _when(str(lab.get("taken_at") or ""))
    grace = block.get("grace_minutes") if isinstance(block.get("grace_minutes"), int) and not isinstance(block.get("grace_minutes"), bool) else 10
    for item in block.get("items") or []:
        if not isinstance(item, dict) or not _JOIN_KEY_RE.fullmatch(str(item.get("join") or "")) or item.get("taken") is True:
            continue
        if item.get("state") == "cancelled":
            continue
        start = _when(str(item.get("start") or ""))
        if start is None or taken_at is None or (taken_at - start).total_seconds() < grace * 60:
            continue
        state = str(item.get("state") or "")
        how = ("the broker dispatched the Desk workflow, but no desk run took its ticket (the workflow did not run, its runner pool was "
               "down, or its prepare job refused it)" if state in ("dispatched", "ended") else
               "the broker never dispatched it in time" if state == "missed" else f"its join is `{state[:20]}`")
        evidence = [f"The call that began {item['start']} invited VECTOR's seat, and no desk joined it: {how}.",
                    f"Its join is `{item['join']}` (the broker's id of the calendar event; no title or link leaves the broker).",
                    "Look at the company's Desk workflow runs around that time and the broker's `meet_joins` and `desk_starter` log lines "
                    "for this join."]
        out.append(Finding(f"desk_calls:{item['join']}", "desk_calls", "block", "VECTOR was invited to a call and no desk joined it",
                           evidence[0], evidence, "ticket", control, {"join": item["join"], "state": state},
                           "The shift doctor found a call VECTOR's seat was invited to that no desk run joined (docs/desk.md, \"Joining "
                           "by the calendar\").\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\nFind which step failed (the dispatch, the workflow's run, its runner, its prepare "
                             "job's line) and fix it, so the next invited call is joined.\n\n## Done when\n\nThe next call VECTOR is invited "
                             "to is joined (its join is `taken` in the broker's observe answer).",
                           ticket_title="VECTOR missed a call it was invited to: find the broken step", lane="lead", kind="ops"))
    return out


def _when(value: str):
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def check_mcp_cache(github: dict, lab: dict | None = None) -> list[Finding]:
    """Ghost runs that installed their MCP SDK from PyPI although this run's
    trusted jobs announced the kit in the business's sandbox cache, because
    the cache let them down (the Runs ledger's `agent-mcp-cache` lines of the
    last 24 hours): the front refused the archive, did not
    answer, served another one, or one that did not unpack. Each run still
    got its SDK, from PyPI, so nothing else says so: in 2026-12 the front
    refused every fetch as `no-key` for about five days (lab-infra#731) and
    nobody noticed. One finding a day, a ticket in the control repository.

    Why the front refused is only in the front's own log (its `reason`:
    `no-key`, `missing`, `s3-error`): it answers every refusal with the same
    404. The doctor cannot read that log (it reads the lab only through the
    broker's Prometheus queries, and the front has no metric), so the
    ticket says where to read it."""
    lines = [l for l in github.get("mcp_cache") or [] if isinstance(l, dict) and isinstance(l.get("repo"), str)
             and l.get("why") in markers.MCP_CACHE_WORDS]
    if not lines:
        return []
    day = str(github.get("taken_at") or iso(datetime.now(timezone.utc)))[:10]
    reasons: dict = {}
    for line in lines:
        reasons[line["why"]] = reasons.get(line["why"], 0) + 1
    said = (f"{len(lines)} ghost run(s) installed the MCP SDK from PyPI in the last 24 hours although the sandbox cache's kit was announced: "
            + ", ".join(f"{n} {markers.MCP_CACHE_WORDS[why]}" for why, n in sorted(reasons.items())) + ".")
    evidence = [said] + [f"{l['repo']}#{l.get('issue')}: run {l.get('run')}, {markers.MCP_CACHE_WORDS[l['why']]}" for l in lines[:10]]
    evidence.append("Why the front refused is only in its own log (no-key, missing, s3-error); the doctor has no route to it.")
    return [Finding(f"mcp_cache:{day}", "mcp_cache", "slow", "Ghost runs fell back to PyPI: the sandbox cache did not serve the MCP kit", said, evidence,
                    "ticket", str(github.get("control_repo") or ""), {"day": day},
                    "The shift doctor found ghost runs that installed their MCP SDK from PyPI although their trusted jobs announced the kit "
                    "in the business's sandbox cache (docs/caches.md, \"The MCP kit in a run\"): the cache front did not serve it. The runs "
                    "still got the SDK, so nothing else says so.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\n"
                      "- `refused`: the front answers 404 to everything it will not serve. Read why in its log, one JSON line per request: "
                      "`kubectl -n sandbox-cache-<business> logs deploy/sandbox-cache-front | grep -v '\"reason\": \"served\"'`. "
                      "`no-key`: the front cannot read its reader key (its pod's `fsGroup`, lab-infra#731; the key's two files from Vault); "
                      "`missing`: the bucket lacks the announced archive (cache.yml's build, or the broker's lookup); `s3-error`: RustFS "
                      "(the lab's docs/sandbox-cache.md).\n"
                      "- `unreachable`: the front's pods, its NetworkPolicy (the business's shells to the front on 8080) and DNS.\n"
                      "- `hash`: the bucket holds another archive under the announced name; rebuild the kit (cache.yml).\n"
                      "- `unpack`: the archive's format is not the stored zstd this engine reads (agentlib/depcache.py).\n\n"
                      "## Done when\n\nA day passes with no such run.")]


def check_act_unknown(github: dict, lab: dict | None = None) -> list[Finding]:
    """Planned actions Act had no handler for (the Runs ledger's
    `agent-act-unknown` lines of the last 24 hours): the tick skipped them, so
    what the planner decided never happened. One finding per action type, a
    ticket in the control repository. 2026-12-12: the planner's
    `lapse_block` had no handler, and until then Act's exit code 1 failed
    every tick that planned one (tests/test_act_handlers.py now holds the
    two in step)."""
    lines = [l for l in github.get("act_unknown") or [] if isinstance(l, dict) and isinstance(l.get("type"), str) and l["type"]]
    if not lines:
        return []
    control = str(github.get("control_repo") or "")
    kinds: dict = {}
    for line in lines:
        kinds.setdefault(line["type"], []).append(line)
    out = []
    for kind, seen in sorted(kinds.items()):
        count = sum(int(l.get("count") or 0) for l in seen)
        said = (f"Act had no handler for the planned action `{kind}`: {len(seen)} tick(s) in the last 24 hours skipped it, "
                f"{count} time(s) in all, so what the planner decided there never happened.")
        evidence = [said] + [f"Tick run {l.get('run')} at {l.get('at')}: {l.get('words') or ''}".strip() for l in seen[:5]]
        body = ("The shift doctor found a plan action Act cannot carry out: the planner emits it (`self.act(\"" + kind + "\", ...)` in "
                "scripts/agentlib), and scripts/act.py has no method of that name in `ORDER`. The tick skips it and goes on.\n\n## Evidence\n\n"
                + "\n".join(f"- {e}" for e in evidence)
                + "\n\n## What to do\n\nAdd the handler to scripts/act.py (a method `Actor." + kind + "` and its place in `ORDER`), as the "
                  "pull request that added the planner's action intended (`git log -S'\"" + kind + "\"' -- scripts/agentlib`), or stop the "
                  "planner emitting it. tests/test_act_handlers.py fails while the two differ.\n\n"
                  "## Done when\n\nA day passes with no `agent-act-unknown` line for `" + kind + "`.")
        out.append(Finding(f"act_unknown:{kind}", "act_unknown", "slow", f"Act skips the planned action `{kind}`: no handler", said, evidence,
                           "ticket", control, {"type": kind}, body,
                           ticket_title=f"Act has no handler for the planner's `{kind}` action", lane="coordinator", kind="ops"))
    return out


def check_repo_cache(github: dict, lab: dict | None = None) -> list[Finding]:
    """Ghost runs that downloaded their repository's dependencies although
    the cachelookup job announced its prepared caches for the run's machine,
    because the sandbox cache let them down (the Runs ledger's
    `agent-repo-cache` lines of the last 24 hours), counted the
    way `check_mcp_cache` counts the MCP kit's: the front refused the
    archive, did not answer, served another one, or one that did not unpack.
    Each run still got its dependencies, from the registries, so nothing
    else says so. One finding a day, a ticket in the control repository."""
    lines = [l for l in github.get("repo_cache") or [] if isinstance(l, dict) and isinstance(l.get("repo"), str)
             and l.get("why") in markers.REPO_CACHE_WORDS]
    if not lines:
        return []
    day = str(github.get("taken_at") or iso(datetime.now(timezone.utc)))[:10]
    reasons: dict = {}
    for line in lines:
        reasons[line["why"]] = reasons.get(line["why"], 0) + 1
    said = (f"{len(lines)} ghost run(s) downloaded their repository's dependencies in the last 24 hours although its prepared caches were announced: "
            + ", ".join(f"{n} {markers.REPO_CACHE_WORDS[why]}" for why, n in sorted(reasons.items())) + ".")
    evidence = [said] + [f"{l['repo']}#{l.get('issue')}: run {l.get('run')}, {markers.REPO_CACHE_WORDS[l['why']]}" for l in lines[:10]]
    return [Finding(f"repo_cache:{day}", "repo_cache", "slow", "Ghost runs did not start from their prepared sandbox: the sandbox cache did not serve it", said,
                    evidence, "ticket", str(github.get("control_repo") or ""), {"day": day},
                    "The shift doctor found ghost runs that downloaded their repository's dependencies although the cachelookup job announced "
                    "its prepared caches for the run's machine (docs/caches.md, \"A repository's caches in a run\"): the cache front did not "
                    "serve them. The runs still got their dependencies, so nothing else says so.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\n"
                      "- `refused`: the front answers 404 to everything it will not serve. Read why in its log: "
                      "`kubectl -n sandbox-cache-<business> logs deploy/sandbox-cache-front | grep -v '\"reason\": \"served\"'`.\n"
                      "- `unreachable`: the front's pods, its NetworkPolicy (the business's shells to the front on 8080) and DNS.\n"
                      "- `hash`: the bucket holds another archive under the announced name; rebuild the cache (cache.yml).\n"
                      "- `unpack`: the archive's format is not the stored zstd this engine reads (agentlib/depcache.py).\n\n"
                      "## Done when\n\nA day passes with no such run.")]


def check_sandbox(github: dict, lab: dict | None = None) -> list[Finding]:
    """Runs killed for memory, or that used 80% or more of their sandbox, in
    the last 7 days (the Runs ledger's `agent-sandbox` lines; ticket 432/433):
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
        on = {size: sum(l["size"] == size for l in killed) for size in ("small", "standard", "large")}
        children = [l for l in lines if l.get("children") and not l.get("killed")]
        size = lines[-1]["size"]
        said = (f"`{repo}` ran out of room in its `{size}` sandbox in the last 7 days: {len(killed)} run(s) killed for memory"
                + (" (" + ", ".join(f"{n} on `{s}`" for s, n in on.items() if n) + ")" if killed else "") + ", "
                + (f"{len(children)} whose commands were killed for memory while the run went on, " if children else "")
                + f"{len(lines) - len(killed) - len(children)} at 80% or more of it.")
        evidence = [said] + [f"#{l.get('issue')}: run {l.get('run')} on `{l['size']}`, "
                             + (f"peak {round(int(l.get('peak') or 0) / 1024, 1)} of {round(int(l.get('total') or 0) / 1024, 1)} GiB" if l.get("total") else "no peak known")
                             + (" (killed)" if l.get("killed") else f" ({l['children']} of its commands' processes killed, the run went on)" if l.get("children") else "")
                             for l in sorted(lines, key=lambda l: (not l.get("killed"), -int(l.get("children") or 0)))[:8]]
        out.append(Finding(f"sandbox:{repo.lower()}:{year}w{week:02d}", "sandbox", "slow", f"`{repo}`'s sandbox may be too small", said, evidence, "ticket",
                           str(github.get("control_repo") or ""), {"repo": repo.lower(), "week": f"{year}w{week:02d}"},
                           "The shift doctor found runs of a repository that ran out of room in their work sandbox "
                           "(docs/how-it-works.md, \"Sandbox sizes\").\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + "\n\n## What to do\n\n"
                           + ("- Commands were killed, not the runs: first find what filled the machine (the runs' sessions, near the peak). A tool that "
                              "starts one job a CPU sees the host's CPUs: give it fewer jobs.\n" if children else "")
                           + f"- If it recurs, raise `sandbox:` for `{repo}` in projects.yml (small → standard → large).\n"
                             "- A run killed for memory already retried once on `large` by itself; this ticket is about the default.\n\n"
                             "## Done when\n\nA week passes with no such run, or the size is raised."))
    return out


def check_loop_guard(github: dict, lab: dict | None = None) -> list[Finding]:
    """The loop guard's live measure, weekly (GS-886; agentlib/loopwatch.py):
    the lab's runs since its switch to stop_first against the same length of
    time before, by pass rate (the change merged) and tokens per run. One
    finding an ISO week: the numbers, and a ticket in the control repository
    when the pass rate fell more than ten points or the median run's tokens
    rose more than a tenth, with enough runs on both sides."""
    found = github.get("loop_guard")
    if not isinstance(found, dict) or not isinstance(found.get("before"), dict) or not isinstance(found.get("after"), dict):
        return []
    year, week, _ = datetime.fromisoformat(str(github.get("taken_at") or iso(datetime.now(timezone.utc))).replace("Z", "+00:00")).isocalendar()
    stamp = f"{year}w{week:02d}"

    def side(name: str, numbers: dict) -> str:
        rate = numbers.get("pass_rate")
        tokens = numbers.get("tokens_median")
        return (f"{name}: {numbers.get('runs', 0)} run(s), {numbers.get('passed', 0)} merged"
                + (f" ({rate:.0%})" if isinstance(rate, (int, float)) else "")
                + (f", median {tokens:,.0f} tokens a run" if isinstance(tokens, (int, float)) else "")
                + f", {int(numbers.get('tokens_total') or 0):,} in all")

    before, after = side("Before the switch", found["before"]), side("Since it (stop_first)", found["after"])
    switched = str(found.get("switch_at") or "")[:10]
    worse = [str(w) for w in found.get("regression") or []]
    evidence = [before, after, f"The switch: the first lab run with stop_first, {switched}. Each side is at most 28 days; a run counts once merged or 3 days old."]
    facts = {"week": stamp}
    if not found.get("enough"):
        said = f"The loop guard's live measure: too few lab runs to judge yet. {before}. {after}."
        return [Finding(f"loop_guard:{stamp}", "loop_guard", "info", "The loop guard's live measure", said, evidence, "none", "", facts)]
    if not worse:
        said = f"The loop guard's live measure: no regression since stop_first. {before}. {after}."
        return [Finding(f"loop_guard:{stamp}", "loop_guard", "info", "The loop guard's live measure", said, evidence, "none", "", facts)]
    said = f"Since the loop guard stops lab runs at their first loop, {' and '.join(worse)}."
    return [Finding(f"loop_guard:{stamp}", "loop_guard", "slow", "Lab runs did worse since the loop guard stops at the first loop", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), facts,
                    "The shift doctor's weekly measure of the loop guard (agentlib/loopwatch.py; GS-886) found the lab's live runs doing worse "
                    "since the guard was switched to stop at the first confirmed loop (business.yml `work_local.loop_guard: stop_first`). "
                    "The bench that chose it lost no passes, but only 17 of its 30 cases could be scored.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in [said, *evidence])
                    + "\n\n## What to do\n\n- Read a few of the runs since the switch that did not merge: did the guard stop them "
                      "(their log says `opencode-layer: loop guard (stop_first) stopped the run`) where they would have finished?\n"
                      "- If so, set `work_local.loop_guard: redirect` in business.yml and say why on the loop-guard Dossier.\n"
                      "- If not, the cause is elsewhere (the model, the tickets): say so here and close.\n\n"
                      "## Done when\n\nThe cause is named, and either the setting is changed or the week's measure shows no regression.")]


def check_routing_evidence(github: dict, lab: dict | None = None) -> list[Finding]:
    """Which model for which job, weekly (agentlib/routingwatch.py; the
    Dossier "Which model for which job (16 Dec)"): the last two weeks of our
    own Runs and Reviews ledgers by writer family, review seat, reviewer
    model and prompt cache. One finding an ISO week: the numbers (info), or a
    ticket in the control repository naming each routing choice they clearly
    beat, with the setting to look at."""
    from agentlib import routingwatch
    found = github.get("routing_evidence")
    if not isinstance(found, dict) or not isinstance(found.get("writers"), dict):
        return []
    year, week, _ = datetime.fromisoformat(str(github.get("taken_at") or iso(datetime.now(timezone.utc))).replace("Z", "+00:00")).isocalendar()
    stamp = f"{year}w{week:02d}"
    evidence = routingwatch.summary_lines(found)
    facts = {"week": stamp}
    lost = routingwatch.beaten(found)
    # What each choice was to cost a month, against the gateway's last seven days.
    costs = github.get("routing_costs")
    if isinstance(costs, dict) and isinstance(costs.get("rows"), list):
        from agentlib import routingcost
        wrong, spent = routingcost.compare(costs, lambda name: lab_series(lab, name))
        lost, evidence = [*lost, *wrong], [*evidence, *spent]
    if not lost:
        said = f"Which model for which job: no routing choice is clearly beaten over the last {found.get('days', routingwatch.WINDOW_DAYS)} days."
        return [Finding(f"routing_evidence:{stamp}", "routing_evidence", "info", "Which model for which job: the week's numbers", said, evidence, "none", "", facts)]
    kinds = sorted({item["kind"] for item in lost})
    facts["kinds"] = ",".join(kinds)
    said = f"Our own numbers beat {len(lost)} routing choice(s) ({', '.join(kinds)}) over the last {found.get('days', routingwatch.WINDOW_DAYS)} days."
    body = ("The shift doctor's weekly routing check (agentlib/routingwatch.py) re-read the Runs and Reviews ledgers and found routing "
            "choices our own numbers clearly beat. The Dossier \"Which model for which job (16 Dec)\" has the reasons each was chosen.\n\n"
            "## Beaten\n\n" + "\n".join(f"- {item['said']}. Look at: {item['fix']}." for item in lost)
            + "\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\n- For each line above, read a few of the runs or reviews behind it: is the gap the model, or the "
              "tickets it got?\n- If the model, change the named setting in a reviewed pull request (business.yml or the lab's LiteLLM values), "
              "with a test, and add the week's numbers to the Dossier.\n- If not, say why here; the next week's measure is the check.\n\n"
              "## Done when\n\nEach line is either changed in a merged pull request or explained here, and the next weekly measure no "
              "longer names it.")
    return [Finding(f"routing_evidence:{stamp}", "routing_evidence", "slow", "A routing choice is beaten by our own numbers", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), facts, body)]


def check_ghosts_tool(github: dict, lab: dict | None = None) -> list[Finding]:
    """Runs that should have had the ghosts tool (a session grant came with
    their token) and went on without it, because its MCP SDK could not be
    installed (the Runs ledger's `agent-mcp` lines of the last 24 hours): such a run cannot ask a person or report on its session,
    and nothing else says so. One finding a day, a ticket in the control
    repository, with each run and its reason."""
    lines = [l for l in github.get("ghosts_tool") or [] if isinstance(l, dict) and isinstance(l.get("repo"), str)
             and l.get("why") in ("no_script", "timeout", "install")]
    if not lines:
        return []
    day = str(github.get("taken_at") or iso(datetime.now(timezone.utc)))[:10]
    words = {"no_script": "the engine had no scripts/ensure-mcp.sh", "timeout": "installing the MCP SDK timed out",
             "install": "the MCP SDK could not be installed (PyPI, apt or the network)"}
    reasons = {}
    for line in lines:
        reasons[line["why"]] = reasons.get(line["why"], 0) + 1
    said = (f"{len(lines)} run(s) went on without the ghosts tool in the last 24 hours: "
            + ", ".join(f"{n} {words[why]}" for why, n in sorted(reasons.items())) + ".")
    evidence = [said] + [f"{l['repo']}#{l.get('issue')}: run {l.get('run')}, {words[l['why']]}" for l in lines[:10]]
    return [Finding(f"ghosts_tool:{day}", "ghosts_tool", "slow", "Runs went on without the ghosts tool", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), {"day": day},
                    "The shift doctor found ghost runs that went on without their `ghosts` tool: their MCP SDK could not be installed "
                    "(scripts/agentlib/mcpkit.py, scripts/ensure-mcp.sh; docs/media.md, \"The ghosts tool's protocol\"), so they could "
                    "not ask a person or report on their session.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\n- `install`: read the run's log for the `::warning::` line; a business lane installs from PyPI "
                      "and Ubuntu's archive through its egress proxy (the egress check names a refusal).\n"
                      "- `timeout`: the install took over 10 minutes; the lane's network or its proxy.\n"
                      "- `no_script`: the engine checkout lacks scripts/ensure-mcp.sh.\n\n"
                      "## Done when\n\nA day passes with no such run.")]


def check_carried_on(github: dict, lab: dict | None = None) -> list[Finding]:
    """No work is lost (agentlib/stoppedwork.py): of the repeat attempts that
    ended in the last stoppedwork.COUNT_DAYS (their handoff notes in the
    Reviews ledger), how many carried on from the last attempt's work (its
    pushed ref, or the agent branch) and how many started over from the
    default branch. Counts every run, said as an info finding; a ticket on
    VECTOR's lane once more than stoppedwork.RESTART_SHARE of them started
    over while a stopped attempt's work was there to carry on from."""
    from . import stoppedwork
    data = github.get("carried_on") if isinstance(github.get("carried_on"), dict) else {}
    counts = {k: int(v) for k, v in (data.get("counts") or {}).items() if isinstance(v, int)}
    carried, over = counts.get("handed-on", 0) + counts.get("branch", 0), counts.get("default", 0)
    if not carried + over:
        return []
    lost = [w for w in data.get("lost") or [] if isinstance(w, dict) and w.get("repo") and w.get("issue")]
    what = (f"In the last {stoppedwork.COUNT_DAYS} days, {carried} repeat attempt(s) carried on from the last attempt's work "
            f"({counts.get('handed-on', 0)} from a stopped attempt's ref, {counts.get('branch', 0)} from the agent branch) and {over} started over "
            "from the default branch" + (f"; {len(lost)} of those started over while a stopped attempt's work was there." if lost else "."))
    facts = {"carried": carried, "over": over, "lost": len(lost)}
    out = [Finding("carried_on:counts", "carried_on", "info", f"Repeat attempts: {carried} carried on, {over} started over", what, [what], "none",
                   str(github.get("control_repo") or ""), facts)]
    if lost and len(lost) > stoppedwork.RESTART_SHARE * (carried + over):
        evidence = [f"- {w['repo']}#{w['issue']}: run {w.get('run')} started over; {w.get('ref')} held the work" for w in lost[:20]]
        body = (f"## Why\n\n{what} An attempt that starts over throws away what the one before it did: the clone did not find, or did not "
                "take, the work the last attempt pushed.\n\n## Evidence\n\n" + "\n".join(evidence)
                + "\n\n## If accepted\n\nRead a listed run's prepare log (\"Carrying on from\" or the warning that the work is gone or moved) "
                "and fix why it was not taken.\n\n## If declined\n\nThose attempts keep starting over.\n\n## Size\n\nSmall.\n\n## Done when\n\n"
                "The next shift doctor finds no attempt that started over while a stopped attempt's work was there.\n\n---\n"
                "Shift doctor, `carried_on` (docs/shift-doctor.md).")
        out.append(Finding("carried_on:lost", "carried_on", "slow", "Attempts started over though work was handed on", what, evidence, "ticket",
                           str(github.get("control_repo") or ""), {"lost": sorted(f"{w['repo']}#{w['issue']}" for w in lost)}, body,
                           ticket_title=f"Handed-on work: {len(lost)} attempt(s) started over", lane="lead", kind="carried_on"))
    return out


def check_nameless_ghosts(github: dict, lab: dict | None = None) -> list[Finding]:
    """Work that started without a ghost of the cast (docs/ghosts.md, "Never
    a nameless ghost"): the Runs ledger's start, hand-over and review start
    lines of the last 24 hours whose `ghost=` is missing or not one of
    ghosts/cast.json's ids (an old roster id, or none). Every screen then
    has only the role to show for it, so it is a bug: one finding a day, a
    ticket in the control repository, with each line."""
    lines = [l for l in github.get("nameless_ghosts") or [] if isinstance(l, dict) and isinstance(l.get("repo"), str)]
    if not lines:
        return []
    day = str(github.get("taken_at") or iso(datetime.now(timezone.utc)))[:10]
    said = f"{len(lines)} start line(s) in the last 24 hours named no ghost of the cast."
    evidence = [said] + [f"{l['repo']}#{l.get('issue')}: run {l.get('run')}, {l.get('kind')} line, ghost {l.get('ghost') or 'none'}" for l in lines[:10]]
    return [Finding(f"nameless_ghosts:{day}", "nameless_ghosts", "slow", "Work started without a named ghost", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), {"day": day},
                    "The shift doctor found work that started without a ghost of the cast (\"Builder · Max\", ghosts/cast.json), so the "
                    "screens could only show its role.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\n- An old roster id: the planner's checkout has an old ghosts/cast.json or none; the engine's "
                      "take brings it.\n- None: the role has no ghost in the cast (`roles` in ghosts/cast.json), or ghosts.yml's "
                      "`pool: pinned-only` left the seat empty. Give the role a ghost.\n\n## Done when\n\nA day passes with no such line.")]


# Starts a broker restart may void in a week before the doctor files it
# (ticket 650: 13.5% of one business's starts on 2 Dec 2026; the aim is under 3%),
# and the fewest starts a share is worth judging on.
RESTART_VOIDED_SHARE = 0.03
RESTART_MIN_STARTS = 20
RESTART_CAUSE_WORDS = {"shutdown": "stopped (a new image or a lab update)", "crash": "crashed", "first": "first start on a new state directory",
                       "unknown": "cause unknown"}


def check_lost_runs(github: dict, lab: dict | None = None) -> list[Finding]:
    """Starts and hand-overs of the last day that no work run followed within
    LOST_AFTER_MINUTES (`lost_starts`: the Runs ledger against the control
    repository's runs, scripts/doctor.py): a dispatch GitHub took no run for.
    A label left on after its run ended is not one (the status feed says
    "Workflow finished · awaiting next plan" for that). One finding a day, a
    ticket in the control repository."""
    lost = [l for l in github.get("lost_starts") or [] if isinstance(l, dict) and l.get("repo") and l.get("at")]
    if not lost:
        return []
    lost.sort(key=lambda l: str(l["at"]))
    day = str(github.get("taken_at") or lost[-1]["at"])[:10]
    org, control = str(github.get("org") or ""), str(github.get("control_repo") or "")
    evidence = [f"{len(lost)} start(s) in the last 24 hours had no work run within {LOST_AFTER_MINUTES} minutes, first at {lost[0]['at']}, last at {lost[-1]['at']}."]
    for l in lost[:12]:
        tick = f"[run {l.get('run')}](https://github.com/{org}/{control}/actions/runs/{l.get('run')})" if org and control and l.get("run") else f"run {l.get('run')}"
        evidence.append(f"{l['repo']}#{l.get('issue')}: {l.get('kind')} at {l['at']} by {tick}, and no `work {l['repo']}#{l.get('issue')}` run after it")
    if len(lost) > 12:
        evidence.append(f"and {len(lost) - 12} more")
    return [Finding(f"lost_runs:{day}", "lost_runs", "slow", f"{len(lost)} start(s) got no work run", evidence[0], evidence, "ticket", control, {"day": day},
                    "The shift doctor found starts the planner wrote in the Runs ledger that no work run followed: the dispatch was accepted or "
                    "assumed, and GitHub has no run for it, so the ticket waits under a working label until the stale check frees it "
                    "(docs/shift-doctor.md, \"lost_runs\").\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to look at\n\nThe tick run named on each line: its Act step's dispatch answer (a 403 for GitHub's allowance, a 422 for "
                      "the workflow's inputs, a timeout), and whether the work workflow was disabled or its file changed at that time.\n\n"
                      "## Done when\n\nA day passes with no start that got no work run.\n")]


def check_infra_holds(github: dict, lab: dict | None = None) -> list[Finding]:
    """The paths the infrastructure broke and the planner holds new starts on
    (`infra_holds`: agentlib/infrahold.py): one finding per cause
    and path a day, a ticket in the control repository that names what broke
    and what fixes it ("the shell has no `flutter`: ..."). The hold clears by
    itself when a run on the path succeeds; the ticket is for the fix. A git
    mirror that is away is one finding, however many repositories wait on it."""
    out = []
    taken = str(github.get("taken_at") or iso(datetime.now(timezone.utc)))[:10]
    tools: dict = {}
    mirror: list = []
    unkept: list = []
    for hold in github.get("infra_holds") or []:
        if not isinstance(hold, dict) or not hold.get("cause") or not hold.get("path"):
            continue
        if hold["cause"] == "tool_missing" and _TOOL_NAME.fullmatch(str(hold.get("tool") or "")):
            tools.setdefault(hold["tool"], []).append(hold)
            continue
        if hold["cause"] == "mirror_down":
            mirror.append(hold)
            continue
        if hold["cause"] == "verdict_unkept":
            unkept.append(hold)
            continue
        where = "every start" if hold["path"] == "*" else hold["path"].replace("repo:", "the repository ").replace("shell:", "the shell ") or "the shell"
        tool = f" (`{hold['tool']}`)" if hold.get("tool") else ""
        said = (f"New starts on {where} are held: {hold.get('failures')} run(s) since {hold.get('first')} failed on the infrastructure, "
                f"{hold['cause']}{tool}. {str(hold.get('fix') or '').capitalize()}.")
        evidence = [f"cause: {hold['cause']}{tool}", f"path: {hold['path']}", f"failures: {hold.get('failures')} since {hold.get('first')}",
                    f"held until {hold.get('until')}, or until a run on the path succeeds"]
        if hold.get("tickets_until"):
            evidence.append(f"the tickets that failed there twice wait until {hold['tickets_until']}; the others check the path one at a time")
        health = runner_path_health(lab, hold["path"])
        if health is not None:
            evidence.append({True: "its runner now: healthy", False: "its runner now: not healthy", None: "its runner now: unknown"}[health["healthy"]]
                            + f" ({health['why']}), read from the lab without starting a run")
        out.append(Finding(f"infra_holds:{hold['cause']}:{hold['path']}:{taken}", "infra_holds", "block", f"Held: {hold['cause']} on {where}{tool}", said, evidence,
                           "ticket", str(github.get("control_repo") or ""), {"cause": hold["cause"], "path": hold["path"], "day": taken},
                           "The planner holds new starts on a path the infrastructure broke, so no plan is spent on runs that would fail the same way "
                           "(docs/how-it-works.md, \"When a run fails on infrastructure\").\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What fixes it\n\n{str(hold.get('fix') or '').capitalize()}.\n"))
    if unkept:
        runs = sum(int(h.get("failures") or 0) for h in unkept)
        evidence = [f"{h['path'].replace('repo:', '')}: {h.get('failures')} run(s) since {h.get('first')}, on {h.get('waiting') or 0} ticket(s)" for h in unkept]
        said = (f"In the last day {runs} run(s) on our own Git server had a verdict that the lab did not keep, so nothing they made went on. "
                "The refused starts do not count, and no other start waits.")
        out.append(Finding(f"infra_holds:verdict_unkept:{taken}", "infra_holds", "block", "A review's verdict was not kept by the lab", said, evidence,
                           "ticket", str(github.get("control_repo") or ""), {"cause": "verdict_unkept", "day": taken},
                           "On our own Git server the session store writes the line of a review's verdict, and it takes only what its rule knows. Where it "
                           "refuses one, or does not answer, the run ends without a verdict (docs/how-it-works.md, \"A verdict the lab did not keep\"). "
                           "A kind of line it refuses once it refuses every time.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What fixes it\n\n{str(unkept[0].get('fix') or '').capitalize()}.\n\n## Done when\n\nA day passes with none.\n",
                           ticket_title="Find out why the lab did not keep a review's verdict", lane="lead"))
    if mirror:
        repos = sorted(str(h["path"]).replace("repo:", "") for h in mirror)
        first = min(str(h.get("first") or "") for h in mirror)
        waiting = sum(int(h.get("waiting") or 0) for h in mirror)
        said = (f"Finished work on {', '.join(repos)} is not published: since {first} it could not be compared with the company's private code, "
                "because the lab's git mirror did not answer.")
        evidence = [f"{h['path'].replace('repo:', '')}: {h.get('failures')} run(s) since {h.get('first')}, {h.get('waiting') or 0} ticket(s) waiting" for h in mirror]
        out.append(Finding(f"infra_holds:mirror_down:{taken}", "infra_holds", "block", "Public work waits for the lab's git mirror", said, evidence,
                           "ticket", str(github.get("control_repo") or ""), {"cause": "mirror_down", "repos": repos, "day": taken, "waiting": waiting},
                           "A change to a public repository goes out only after it was compared with the company's private code, and the copy it is "
                           "compared with is away. The commits are kept and no plan is spent; each ticket goes on by itself once the mirror answers "
                           "(docs/security.md, \"Private code\").\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                           + f"\n\n## What fixes it\n\n{str(mirror[0].get('fix') or '').capitalize()}. Never switch the comparison off for it.\n\n"
                             "## Done when\n\nA run on each of these repositories ends well.\n",
                           ticket_title="Bring the lab's git mirror back: public work waits for it", lane="lead"))
    # A missing program: one ticket per program while it is missing, however
    # many repositories and days it holds (the fingerprint is the program),
    # for the lab's repository, whose shell image gets it. The tickets that
    # failed on it wait meanwhile (infrahold: once is enough for a tool).
    lab_repo = str(github.get("lab_repo") or "") or str(github.get("control_repo") or "")
    for tool, holds in sorted(tools.items()):
        where = ", ".join(sorted(h["path"].replace("repo:", "") for h in holds))
        failures = sum(int(h.get("failures") or 0) for h in holds)
        evidence = [f"cause: tool_missing (`{tool}`)", f"held on: {where}",
                    f"failures: {failures} since {min(str(h.get('first')) for h in holds)}",
                    "the tickets that failed on it wait until a run there succeeds, or a day after their failure; they are not started again meanwhile"]
        said = (f"The ghosts' shell has no `{tool}`: {failures} run(s) of {where} failed on it, and new starts there are held. "
                f"Add it to the shell image.")
        out.append(Finding(f"infra_holds:tool_missing:{tool}", "infra_holds", "block", f"Held: the ghosts' shell has no `{tool}` ({where})", said, evidence,
                           "ticket" if lab_repo else "none", lab_repo, {"cause": "tool_missing", "tool": tool},
                           "Ghost runs failed because the shell they check their work in has no `" + tool + "`. The planner holds new starts "
                           "on those repositories and does not start the failed tickets again until a run there succeeds "
                           "(docs/how-it-works.md, \"When a run fails on infrastructure\").\n\n## Evidence\n\n"
                           + "\n".join(f"- {line}" for line in evidence) + f"\n\n## What fixes it\n\n{TOOL_FIX.format(tool=tool)}\n\n"
                           "## Done when\n\nA run of a held repository gets past the check that called `" + tool + "`.\n",
                           ticket_title=f"The ghosts' shell has no `{tool}`: add it to the shell image"))
    return out


def check_signed_out(github: dict, lab: dict | None = None) -> list[Finding]:
    """The Claude accounts that are signed out now (`signed_out`: the Accounts
    ledger's signed-out lines of the last day, scripts/work.py; agentlib/
    claude_cli.py `signed_out`, a 401), as ONE card on the owner's lane with
    the exact command that signs each in again.

    An account is signed out now when the API refused it on a run and no
    run on it has answered since (`accounts_answered`: when each account's
    latest usage line was written, from the same ledger). A sign-in is the
    owner's and lasts until he signs out by hand, so one refused and then
    answering again was never signed out: on 2026-12-13 between 02:36 and
    03:57 UTC eight runs on all four accounts ended "401 OAuth access token
    is invalid", each after one of the account broker's restarts, which then
    forgot the token it held for a running job (broker/egress.py, kept
    across a restart since 2026-12-14); every account answered on its next
    run, and this check then filed four tickets that told the owner to make
    new tokens. Each refused run already handed its work to another account
    and kept the refused one off new work for an hour.

    The fingerprint is the accounts and when the first of them stopped
    answering, so the card stays one card while they stay signed out, and a
    new one is made only when the set changes."""
    lines = [l for l in github.get("signed_out") or [] if isinstance(l, dict) and isinstance(l.get("account"), int)
             and not isinstance(l.get("account"), bool) and parse_time(l.get("at")) is not None]
    raw = github.get("accounts_answered") if isinstance(github.get("accounts_answered"), dict) else {}
    answered = {}
    for key, value in raw.items():
        when = parse_time(value)
        if str(key).isdigit() and when is not None:
            answered[int(key)] = when
    out_now: dict = {}
    for line in lines:
        at = parse_time(line["at"])
        last_ok = answered.get(line["account"])
        if last_ok is None or at > last_ok:
            out_now.setdefault(line["account"], []).append(line)
    if not out_now:
        return []
    accounts = sorted(out_now)
    for items in out_now.values():
        items.sort(key=lambda l: str(l["at"]))
    since = min(str(items[0]["at"]) for items in out_now.values())
    names = ", ".join(str(n) for n in accounts[:-1]) + (" and " if len(accounts) > 1 else "") + str(accounts[-1])
    plural = len(accounts) > 1
    template = github.get("claude_sign_in_command") if isinstance(github.get("claude_sign_in_command"), str) else ""
    commands = "\n".join(template.replace("{n}", str(n)) for n in accounts) if "{n}" in template else ""
    evidence = []
    for account in accounts:
        items = out_now[account]
        keys = sorted({str(l.get("key") or "") for l in items if l.get("key")})
        last = answered.get(account)
        evidence.append(f"Account {account}: {len(items)} run(s) refused (401) from {items[0]['at']} to {items[-1]['at']}, "
                        + (f"and none has answered on it since its last reading at {iso(last)}" if last else "and no run has answered on it since")
                        + (f"; work it refused: {', '.join(keys[:6])}" + (f" and {len(keys) - 6} more" if len(keys) > 6 else "") if keys else "") + ".")
    said = (f"Claude account{'s' if plural else ''} {names} {'are' if plural else 'is'} signed out: the API has refused "
            f"{'them' if plural else 'it'} since {since}, and no run on {'them' if plural else 'it'} has answered since.")
    title = f"Sign Claude account{'s' if plural else ''} {names} in again"
    body = ("The shift doctor found Claude account" + ("s" if plural else "") + f" {names} signed out: the API refuses "
            + ("their" if plural else "its") + " sign-in (401), and no run on " + ("them" if plural else "it") + " has answered since "
            "(docs/accounts.md, \"A refused sign-in\"). Their work goes to the other accounts meanwhile.\n\n## Evidence\n\n"
            + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do (an owner's step)\n\n"
            + (("On your own computer, signed in to the lab's command line, run:\n\n```\n" + commands
                + "\n```\n\nEach one opens Claude's sign-in in the browser for that subscription, checks the new token with one small "
                  "request and stores it in the lab for every company; it never shows the token. ") if commands else
               ("Sign each account in again and store its new token in the lab (docs/accounts.md, \"The Claude pool: adding, rotating "
                "or labelling an account\"; set `accounts.sign_in_command` in business.yml to put the one command here). "))
            + "Never paste a token into an issue, a pull request or a chat.\n\n## Done when\n\nA run on each account answers again (a usage line for it in the Accounts ledger "
              "after the command), and the next shift doctor run files nothing.\n")
    return [Finding(f"signed_out:{'+'.join(str(n) for n in accounts)}:{since[:16]}", "signed_out", "block", title, said, evidence,
                    "ticket", str(github.get("control_repo") or ""), {"accounts": accounts, "since": since[:16]}, body,
                    ticket_title=title, lane="owner")]


# A usage reading older than this counts as none: the broker reads each
# account every few minutes, or pings it every half hour (broker/planusage.py),
# so twelve hours without one is a reading that stopped, not a quiet account.
ACCOUNT_READING_HOURS = 12
_WINDOW_WORDS = {"week": "weekly", "five_hour": "five-hour"}


def _reading_at(value) -> tuple[bool, datetime | None]:
    """(whether `value` is a usage share, when it was read) of one window of
    a status feed account: a share is a number, 0 included, never a bool."""
    if not isinstance(value, dict):
        return False, None
    used = value.get("utilization")
    return isinstance(used, (int, float)) and not isinstance(used, bool), parse_time(value.get("as_of"))


def check_account_usage(github: dict, lab: dict | None = None) -> list[Finding]:
    """The Claude accounts with no five-hour or no weekly usage reading
   , from the tick's status feed `accounts[]` (`account_usage`;
    docs/status-feed.md, the same reading the store shows as `used_pct`),
    for every configured account (`claude_accounts`; one the feed does not
    list has neither). A reported 0 is a reading; one older than
    ACCOUNT_READING_HOURS is not. On 16 Dec 2026 account 3 had no week
    reading while it started more runs than the other three together: the
    planner ranks an unread account first, so it may be used up unseen.

    One card on VECTOR's lane for all such accounts, fingerprinted by the
    accounts and windows, so it stays one card while they stay unread. It
    names no cause: a sign-out has its own check (`signed_out`), and the
    broker's read can fail for other reasons. An unread feed files nothing,
    and its silence proves nothing (DATA_CHECKS)."""
    entries, now = github.get("account_usage"), parse_time(github.get("taken_at"))
    if not isinstance(entries, list) or now is None:
        return []
    listed: dict = {}
    for entry in entries:
        number = entry.get("number") if isinstance(entry, dict) else None
        if isinstance(number, int) and not isinstance(number, bool) and number >= 1:
            listed[number] = entry
    count = github.get("claude_accounts")
    count = count if isinstance(count, int) and not isinstance(count, bool) else 0
    oldest = now - timedelta(hours=ACCOUNT_READING_HOURS)
    missing: dict = {}
    lines = []
    for number in range(1, max([count, *listed]) + 1 if (count or listed) else 1):
        entry = listed.get(number) or {}
        # The feed's top-level share is the week's; a five-hour one there
        # (a binding window a run named) is the five-hour reading, not a week.
        top_five = entry.get("window") == "five_hour"
        five = entry if top_five and not isinstance(entry.get("five_hour"), dict) else entry.get("five_hour")
        gaps, said = [], []
        for window, value in (("five_hour", five), ("week", None if top_five else entry)):
            known, at = _reading_at(value)
            if not known:
                gaps.append(window)
                said.append(f"no {_WINDOW_WORDS[window]} reading")
            elif at is not None and at < oldest:
                gaps.append(window)
                said.append(f"no {_WINDOW_WORDS[window]} reading since {iso(at)}")
        if gaps:
            missing[str(number)] = sorted(gaps)
            lines.append(f"Account {number}: " + ", ".join(reversed(said)) + ("" if number in listed else " (the status feed does not list it)") + ".")
    if not missing:
        return []
    accounts = sorted(missing, key=int)
    names = ", ".join(accounts[:-1]) + (" and " if len(accounts) > 1 else "") + accounts[-1]
    plural = len(accounts) > 1
    title = f"Find why Claude account{'s' if plural else ''} {names} {'have' if plural else 'has'} no usage reading"
    said = (f"Claude account{'s' if plural else ''} {names} {'have' if plural else 'has'} no current five-hour or weekly usage reading "
            f"in the status feed, while the planner still ranks {'them' if plural else 'it'} for new work.")
    body = ("The shift doctor found Claude account" + ("s" if plural else "") + f" {names} without a current usage reading in the tick's "
            "status feed (`accounts[]`, docs/status-feed.md; the store shows it as `used_pct` null). The planner ranks an unread account "
            "first, so it may be used up unseen, and pacing cannot weigh it.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in lines)
            + f"\n\nA reading older than {ACCOUNT_READING_HOURS} hours counts as none; a reported 0% is a reading.\n\n"
            "## Where to look\n\n- The account broker's usage read for the account (broker/planusage.py; the tick's `usage_unread`).\n"
            "- Whether runs on the account write usage lines to the Accounts ledger (docs/accounts.md).\n"
            "- A sign-out has its own card (the `signed_out` check); this one assumes none.\n\n"
            "## Done when\n\nThe status feed carries a five-hour and a weekly reading for each account above, and the next shift doctor run "
            "files nothing.\n")
    key = "account_usage:" + "+".join(f"{n}={'/'.join(missing[n])}" for n in accounts)
    return [Finding(key, "account_usage", "slow", title, said, lines, "ticket", str(github.get("control_repo") or ""), {"missing": missing},
                    body, ticket_title=title, lane="lead", kind="ops")]


def _restart_refund_report(github: dict, counts: dict, refunds: list) -> Finding:
    summary = f"{len(counts)} broker restart(s) with refunds in the last 7 days."
    evidence = [summary]
    runs: dict[str, list[str]] = {}
    for refund in refunds:
        ticket = f"{refund['repo']}#{refund['issue']}"
        run = refund["run"]
        label = f"{ticket} (run ID unavailable)"
        if run:
            url = f"https://github.com/{github['org']}/{github['control_repo']}/actions/runs/{run}"
            label = f"[run {run}]({url}) ({ticket})"
        runs.setdefault(refund["restart"], []).append(label)
    for restart, count in sorted(counts.items()):
        started = markers.parse_epoch(restart)
        when = iso(started) if started else restart
        warning = "Warning: " if count > 2 else ""
        evidence.append(f"{warning}{when}: {count} refund(s); " + ", ".join(runs[restart]))
    severity = "slow" if any(count > 2 for count in counts.values()) else "info"
    return Finding("broker_restarts:refund_report", "broker_restarts", severity, "Broker restart refunds", summary, evidence)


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
    counts = data.get("refund_counts")
    findings = [_restart_refund_report(github, counts, refunds)] if isinstance(counts, dict) else []
    starts = data.get("starts") if isinstance(data.get("starts"), int) else 0
    if not refunds:
        return findings
    if not isinstance(counts, dict):
        # Older snapshots and partial reads have the parsed refunds only.
        counts = markers.restart_refunds([dict(r, kind="refund") for r in refunds])
    restarts: dict = {}
    for r in refunds:
        entry = restarts.setdefault(r["restart"], {"day": str(r.get("day") or "")[:10],
                                                  "voided": counts[r["restart"]], "cause": "unknown"})
        if r.get("cause") in RESTART_CAUSE_WORDS and r["cause"] != "unknown":
            entry["cause"] = r["cause"]
    voided = sum(counts.values())
    crashes = [k for k, v in restarts.items() if v["cause"] == "crash"]
    share = voided / starts if starts else 1.0
    if not crashes and (starts < RESTART_MIN_STARTS or share <= RESTART_VOIDED_SHARE):
        return findings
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
    return findings + [Finding(f"broker_restarts:{year}w{week:02d}", "broker_restarts", "slow", "Broker restarts are voiding starts", said, evidence[:12], "ticket",
                    str(github.get("control_repo") or ""), {"week": f"{year}w{week:02d}"},
                    "The shift doctor counted the account broker's restarts that voided work runs (docs/shift-doctor.md, \"Broker restarts\"). "
                    "Each voided start is taken back and started again, but it was paid for once already.\n\n## Evidence\n\n"
                    + "\n".join(f"- {line}" for line in evidence)
                    + "\n\n## What to do\n\n- A crash: read the broker's log around that start (its `event=start` line says `previous_stop`), "
                      "and fix what killed it (memory, a liveness probe, an unhandled error).\n"
                      "- Stops for a new image or a lab update: roll the broker when few runs hold its grants, or batch its pins.\n\n"
                      "## Done when\n\nA week passes with restarts voiding under 3% of starts and no crash.")]


WATCH_WORDS = {"starts": "Ready work is not being started", "grooming": "Grooming is promoting nothing", "stuck": "Stuck work is growing",
               "idle": "Writers stand free and nothing starts"}


# The idle fleet: tickets wait to start while work slots stand free, on every
# tick for this long. Any free slot counts and any waiting ticket: until
# 2026-12-21 it took more than 5 ready and under a quarter of the slots in
# use, and 6 of 24 in use with 108 waiting said nothing.
IDLE_FLEET_MINUTES = 30


def check_idle_fleet(github: dict, lab: dict | None = None) -> list[Finding]:
    """Work waits while slots stand free (docs/shift-doctor.md, `idle_fleet`):
    every tick over IDLE_FLEET_MINUTES or more, from the newest back (their
    Plan cost lines, `watch_ticks`), left tickets that only waited to start
    (`ready`) while it had a work slot free after its own starts (`free`, of
    `work_capacity`, business.yml `limits.max_parallel_work`). One blocking
    ticket a day on the lead's lane that says what holds them: the planner's
    own words from the newest status feed (`queued_why`), else the tick's
    `queued=` codes, and what lifts a hold on every start (`infra_holds`)."""
    from . import watchdog
    capacity = github.get("work_capacity")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1 or taken is None:
        return []
    run = []
    for tick in github.get("watch_ticks") or []:
        if not isinstance(tick, dict):
            continue
        at, free, ready = parse_time(tick.get("at")), tick.get("free"), tick.get("ready")
        if at is None or not isinstance(free, int) or not isinstance(ready, int) or free < 1 or ready < 1:
            break
        run.append((at, ready, min(free, capacity), tick))
    if not run or (run[0][0] - run[-1][0]).total_seconds() < IDLE_FLEET_MINUTES * 60:
        return []
    minutes_ = int((run[0][0] - run[-1][0]).total_seconds() // 60)
    _at, ready, free, newest = run[0]
    why = [(str(words), int(count)) for words, count in github.get("queued_why") or []]
    if not why:
        codes = Counter({str(k): int(v) for k, v in (newest.get("queued") or {}).items() if isinstance(v, int)})
        why = [(watchdog.WORDS.get(code, code.replace("_", " ")), count) for code, count in codes.most_common(5)]
    reasons = [f"{count}: {words}" for words, count in why[:5]] or ["the tick gave no reason"]
    lifts = [f"{h['cause'].replace('_', ' ')}: {h['fix']}" for h in github.get("infra_holds") or []
             if isinstance(h, dict) and h.get("path") == "*" and h.get("cause") and h.get("fix")]
    said = f"{ready} tickets wait to start while {free} of {capacity} work slots are free, for {minutes_} minutes over {len(run)} ticks. What holds them: {reasons[0]}"
    evidence = [said] + [f"{iso(at)}: {r} waiting, {f} of {capacity} slots free" for at, r, f, _t in run[:8]]
    day = taken.strftime("%Y-%m-%d")
    body = (f"Tickets wait to start while work slots stand free: every tick for {minutes_} minutes (docs/shift-doctor.md, `idle_fleet`).\n\n"
            "## What holds them\n\n" + "\n".join(f"- {line}" for line in reasons)
            + ("\n\n## What lifts it\n\n" + "\n".join(f"- {line}" for line in lifts) if lifts else "")
            + "\n\n## The ticks\n\n" + "\n".join(f"- {line}" for line in evidence[1:])
            + "\n\n## What to do\n\nThe largest reason first, at its cause: an engine fix, a hold past its time, a switch.\n\n"
              f"## Done when\n\nNo tick for {IDLE_FLEET_MINUTES} minutes leaves a ticket waiting with a slot free.")
    return [Finding(f"idle_fleet:{day}", "idle_fleet", "block", "Work waits while slots stand free", said, evidence, "ticket",
                    str(github.get("control_repo") or ""), {"what": "idle_fleet", "day": day}, body,
                    ticket_title=f"{ready} tickets wait while {free} of {capacity} work slots are free ({day})",
                    lane="lead")]


# Runs `waiting` or `queued` this long are stuck (`ghost_runs`).
GHOST_RUN_MINUTES = 60
# GitHub ghost runs: stuck runs that refuse every cancel, the owner's
# force-cancel included ("Cannot cancel a workflow run that is completed").
# Named once, never again as new; the code steps past the groups they hold
# (2026-12-15: 48584782925 held `schedule-ideas-filer` for five days).
KNOWN_GHOST_RUNS = {48584782925: "ideas-filer of 2026-12-10, waiting on the `agents` environment; held `schedule-ideas-filer` (schedule.yml now uses `schedule-2-<id>`)",
                    47899783263: "Session store of 2026-12-07, queued", 47900418693: "Session store of 2026-12-07, queued",
                    47900342569: "an untitled Schedule of 2026-12-07, queued", 47900902981: "lead's merge queue for #1806 of 2026-12-07, queued"}
# A run `queued` over GHOST_RUN_MINUTES whose jobs GitHub lists as none was
# lost: nothing will ever start it, so `ghost_runs` cancels it (the file job's
# rerun token, as `stranded_runs`), at most LOST_RUN_CANCELS a run of the
# doctor (2026-12-23, control#5448: three merge-queue runs had waited 4 to 13
# hours on "no job yet", long after the queue built their entries again). One
# still there LOST_RUN_TICKET_HOURS after it was made outlived the cancels of
# earlier hours, so it is a ghost: its ticket adds it to `KNOWN_GHOST_RUNS`.
# A ticket never asks to cancel a run: no work run can (2026-12-24: 18 runs on
# 13 tickets in a day were spent on trying).
LOST_RUN_CANCELS = 5
LOST_RUN_TICKET_HOURS = 3


def concurrency_group(workflow: str, title: str = "") -> str:
    """The concurrency group a workflow's text names, as a run titled `title`
    has it: a fixed name as is; schedule.yml's `format('<name>-{0}',
    inputs.schedule)` with the schedule its title names; '' when it names
    none or one this cannot read."""
    found = re.search(r"^concurrency:\s*\n(?:[ \t]*#[^\n]*\n)*[ \t]+group:[ \t]*([^\n]+)", workflow or "", re.M)
    if not found:
        return ""
    group = found.group(1).strip()
    shaped = re.search(r"format\('([A-Za-z0-9._-]*\{0\}[A-Za-z0-9._-]*)', inputs\.schedule\)", group)
    if shaped:
        named = re.match(r"schedule ([a-z0-9][a-z0-9-]{0,60})\b", title or "")
        return shaped.group(1).replace("{0}", named.group(1)) if named else shaped.group(1)
    return group if re.fullmatch(r"[A-Za-z0-9._-]{1,100}", group) else ""


def check_ghost_runs(github: dict, lab: dict | None = None) -> list[Finding]:
    """Runs stuck `waiting` or `queued` for over GHOST_RUN_MINUTES (`stuck_runs`):
    a job's time limit starts only when the job does, so nothing else ends
    them, and a stuck run that holds a concurrency group stops every later
    run of it (2026-12-15: 48584782925 held ideas-filer for five days).
    One ticket on the coordinator's lane per new stuck run that holds a
    group, naming what it waits on, once, and one for all that outlived the
    doctor's own cancels; those that hold none and still wait for a runner
    are a line of the report; the known GitHub ghost runs
    (KNOWN_GHOST_RUNS, which refuse every cancel) in one finding, filed once."""
    runs = [r for r in github.get("stuck_runs") or [] if isinstance(r, dict) and isinstance(r.get("id"), int)]
    out = []
    known = [r for r in runs if r["id"] in KNOWN_GHOST_RUNS]
    if known:
        evidence = [f"run {r['id']} ({r.get('path')}): {KNOWN_GHOST_RUNS[r['id']]}" for r in known]
        out.append(Finding("ghost_runs:known", "ghost_runs", "info", f"{len(known)} GitHub ghost run(s) that refuse every cancel",
                           f"{len(known)} run(s) stuck since 2026-12-07 to 12-10 refuse every cancel ('completed'); the code steps past the groups they hold",
                           evidence, "ticket", str(github.get("control_repo") or ""), {"what": "ghost_runs", "known": sorted(KNOWN_GHOST_RUNS)},
                           "GitHub ghost runs: stuck `waiting` or `queued`, and every cancel, the owner's force-cancel included, answers "
                           "\"Cannot cancel a workflow run that is completed\". Nothing can end them, so the code steps past them: a "
                           "workflow whose concurrency group one holds takes a new name (schedule.yml's `schedule-2-<id>`).\n\n## The runs\n\n"
                           + "\n".join(f"- {line}" for line in evidence) + "\n\n## Done when\n\nNo workflow uses a group one of these holds; "
                           "if GitHub support removes them, say so here and drop them from `KNOWN_GHOST_RUNS`.",
                           ticket_title="GitHub ghost runs that refuse every cancel", lane="coordinator", kind="ops"))
    queued: list[str] = []
    named: list[int] = []
    refused: list[str] = []
    now, cancels = parse_time(github.get("taken_at")), 0
    for run in runs:
        if run["id"] in KNOWN_GHOST_RUNS:
            continue
        group = str(run.get("group") or "")
        said = (f"run {run['id']} ({run.get('title') or run.get('path')}) has been {run.get('status')} since {run.get('created')}, "
                f"waiting on {run.get('waits_on') or 'nothing it names'}" + (f"; it holds the concurrency group `{group}`" if group else ""))
        made = parse_time(run.get("created"))
        # Only a count GitHub answered: `jobs` is None when the list could not be read.
        lost = run.get("status") == "queued" and type(run.get("jobs")) is int and run["jobs"] == 0
        if lost and cancels < LOST_RUN_CANCELS:
            cancels += 1
            repo = str(github.get("control_repo") or "")
            evidence = [said, "GitHub lists no job for it, so nothing will ever start it: cancelled.",
                        "If GitHub refuses the cancel as \"completed\" (409), it is a ghost: `KNOWN_GHOST_RUNS` names it."]
            out.append(Finding(f"ghost_runs:lost:{run['id']}", "ghost_runs", "slow", f"A run lost before any job: {run.get('title') or run['id']}; cancelled"[:120],
                               said, evidence, "cancel", repo, {"what": "ghost_runs", "lost": run["id"]},
                               rerun={"repo": repo, "run_id": run["id"], "cancel": True}))
            if not (now and made and minutes(made, now) >= LOST_RUN_TICKET_HOURS * 60):
                continue
            refused.append(said)
            continue
        elif lost:
            said += f"; GitHub lists no job for it, past this run's {LOST_RUN_CANCELS} cancels: the next run of the doctor cancels it"
        if not group:
            named.append(run["id"])
            queued.append(said)
            continue
        out.append(Finding(f"ghost_runs:{run['id']}", "ghost_runs", "slow", f"A run stuck {run.get('status')}: {run.get('title') or run['id']}"[:120],
                           said, [said], "ticket", str(github.get("control_repo") or ""), {"what": "ghost_runs", "run": run["id"]},
                           f"{said}.\n\nA job's time limit starts only when the job does, so nothing ends a run stuck before it; "
                           "while it holds its group, every later run of that group pends and is replaced (docs/shift-doctor.md, `ghost_runs`)."
                           "\n\n## What to do\n\nFind the cause in the repository. Don't try to cancel the run: a work run can't, and the doctor cancels "
                           "the ones GitHub lost.\n\n- If it waits on a runner label, check that a runner set serves it.\n- If it waits on an environment, "
                           "say which rule holds it.\n- If it must not hold the others up, give the workflow's concurrency group a new name."
                           "\n\n## Done when\n\nThe run is gone, or the workflow no longer waits behind it.",
                           ticket_title=f"A run stuck {run.get('status')} for over an hour: {run.get('title') or run['id']}"[:110],
                           lane="coordinator", kind="ops"))
    if refused:
        out.append(Finding("ghost_runs:refused", "ghost_runs", "slow", f"{len(refused)} lost run(s) outlived every cancel", refused[0],
                           refused, "ticket", str(github.get("control_repo") or ""), {"what": "ghost_runs", "refused": True},
                           "\n".join(f"- {line}" for line in refused)
                           + f"\n\nGitHub lists no job for them, and the doctor's own cancels of {LOST_RUN_TICKET_HOURS} hours have not ended them: they are "
                           "ghosts (docs/shift-doctor.md, `ghost_runs`).\n\n## What to do\n\nAdd each to `KNOWN_GHOST_RUNS` in scripts/agentlib/doctor.py: "
                           "its id, and what it was, when, and its status. If one holds a concurrency group, give that group a new name too."
                           "\n\n## Done when\n\nEvery run listed here is in `KNOWN_GHOST_RUNS`, or is gone.",
                           ticket_title="Name the lost runs that refuse every cancel", lane="coordinator", kind="ops"))
    if queued:
        # A line of the report, no ticket: they stop no other run, and nobody but the doctor can end one (a ticket a run was
        # 206 tickets from 2026-12-17 to 12-22; one for all of them still asked a ghost to cancel them). Full runners have a
        # check of their own (`stuck`). Each run past the first 40 still named, by its id alone.
        listed = queued[:40] + ([f"and {len(queued) - 40} more: " + ", ".join(f"run {n}" for n in named[40:])] if len(queued) > 40 else [])
        out.append(Finding("ghost_runs:waiting", "ghost_runs", "info", f"{len(queued)} run(s) have waited over an hour for their job to start", queued[0],
                           listed, "none", str(github.get("control_repo") or ""), {"what": "ghost_runs", "waiting": True}))
    return out


# More runner deaths than this under a job in 24 h, in one set, files the day's ticket.
RUNNER_DEATHS_A_DAY = 3


def check_runner_deaths(github: dict, lab: dict | None = None) -> list[Finding]:
    """Runner sets whose pods died under a job more than RUNNER_DEATHS_A_DAY
    times in 24 h (`ci_runner_died_with_job_24h`, the lab's busy-runner
    marker: exit 255 or 137, the VM's memory limit; 2026-12-15 one ticket lost
    three runs so, with no log, and only a hunt found it). One ticket a day per
    set on the coordinator's lane, naming the tickets whose work runs failed
    or were cancelled in those 24 h on that set (`failed_work_runs`: their
    title's target and their start's shell), since the dead runner's own
    repository is always the control repository."""
    series = lab_series(lab, "ci_runner_died_with_job_24h")
    if not series:
        return []
    taken = parse_time(github.get("taken_at")) or datetime.now(timezone.utc)
    day = taken.strftime("%Y-%m-%d")
    deaths: dict = {}
    for item in series:
        labels = item.get("labels") or {}
        rset, namespace = str(labels.get("set") or ""), str(labels.get("namespace") or "")
        try:
            count = int(round(float(item.get("value") or 0)))
        except (TypeError, ValueError):
            continue
        if rset:
            deaths[(namespace, rset)] = deaths.get((namespace, rset), 0) + count
    out = []
    runs = [r for r in github.get("failed_work_runs") or [] if isinstance(r, dict)]
    for (namespace, rset), count in sorted(deaths.items()):
        if count <= RUNNER_DEATHS_A_DAY:
            continue
        mine = [r for r in runs if r.get("shell") == rset]
        targets = sorted({f"{r['repo']}#{r['issue']}" for r in mine if r.get("repo") and isinstance(r.get("issue"), int)})
        said = (f"{count} runner pods of `{rset}` ({namespace}) died under a job in 24 h (exit 255 or 137: the VM's memory limit)"
                + (f"; the tickets whose work runs failed there: {', '.join(targets[:12])}" if targets else "; no failed work run there names its ticket"))
        evidence = [said] + [f"run {r['run']}: {r['repo']}#{r['issue']} ({r.get('conclusion')})" for r in mine[:10]]
        out.append(Finding(f"runner_deaths:{rset}:{day}", "runner_deaths", "block", f"Runners of {rset} die under their jobs", said, evidence,
                           "ticket", str(github.get("control_repo") or ""), {"what": "runner_deaths", "set": rset, "day": day},
                           f"{said}.\n\nThe runner's VM hit its memory limit mid-job: ARC logs only \"Deleting the ephemeral runner that has a "
                           "job assigned but the pod has failed\", and the job leaves no log (docs/shift-doctor.md, `runner_deaths`).\n\n## The runs\n\n"
                           + "\n".join(f"- {line}" for line in evidence[1:] or ["(none found in the last 24 h)"]) +
                           "\n\n## What to do\n\n- Raise the set's VM memory (the lab's runner values), or move these tickets to a "
                           "larger sandbox (projects.yml `sandbox:`).\n- Read the busy-runner marker's `runner-died-with-job` lines for each job.\n\n"
                           "## Done when\n\nA day passes with no more than three deaths in the set.",
                           ticket_title=f"Runners of {rset} die under their jobs: {count} in 24 h ({day})", lane="coordinator", kind="ops"))
    return out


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
    stalled = watchdog.escalation(ticks)
    if stalled is not None:
        # Past the lead's ticket: the coordinator's lane, for a builder.
        evidence = [stalled["line"] + "."] + stalled["evidence"]
        body = ("Ready tickets wait and no work starts, for longer than the lead's watchdog ticket could end it "
                f"(`watchdog.ESCALATE_MINUTES`, {watchdog.ESCALATE_MINUTES} min, or {watchdog.ESCALATE_TICKS} ticks in a row; "
                "docs/shift-doctor.md, \"The watchdog\"). What holds them is then most often the engine's own fault or a hold nobody "
                "else can lift.\n\n## What the ticks saw\n\n" + "\n".join(f"- {line}" for line in evidence) +
                "\n\n## What to do\n\n- Read the newest Tick's Plan step: its \"Ready tickets\" line, and in its `cycle-plan` artifact the "
                "`waiting` entries of kind `queued` (their `why` is the planner's own words) and `infra_holds`.\n"
                "- Fix what holds them: an engine change on a branch for a builder, a hold lifted at its cause, a switch in business.yml.\n"
                "- If no ticket can start until a person acts, say which step is theirs, as a command.\n\n## Done when\n\n"
                "A tick starts work again, and the newest work start is under "
                f"{watchdog.IDLE_MINUTES} minutes old.")
        out.append(Finding("watchdog:escalated", "watchdog", "block", "The fleet has started no work", evidence[0], evidence, "ticket",
                           github.get("control_repo") or "", {"condition": "escalated", "day": day}, body,
                           ticket_title=f"The fleet has started no work for {stalled['hours'] + ' h' if stalled['hours'] else str(stalled['ticks']) + ' ticks'}: "
                                        f"fix what holds it ({day})", lane="coordinator", kind="ops"))
    return out


def check_plan_incremental(github: dict, lab: dict | None = None) -> list[Finding]:
    """The incremental Plan, its three shadows: the per-issue reads
    (`_incremental_issues`), and the engine's pull request reads and the
    check reads, judged by the bus (`_incremental_pulls`,
    `_incremental_checks`). Each files its own tickets."""
    return _incremental_issues(github) + _incremental_pulls(github) + _incremental_checks(github)


def _incremental_issues(github: dict) -> list[Finding]:
    """The incremental Plan (agentlib/incremental.py; docs/how-it-works.md,
    "The incremental Plan"): a tick in `shadow` or `on` whose per-issue
    answers, or whose since-list, differed from what memory would have
    given is one engine ticket a day in the control repository, with each
    such tick's numbers. In `on` a difference means a decision may have
    been made from an answer GitHub would not have given. A `late` read
    (`incr_late`: GitHub's answer had only caught up, or changed during the
    tick) is no difference and blocks neither this nor the switch."""
    ticks = [t for t in github.get("incremental_ticks") or [] if isinstance(t, dict)]
    bad = [t for t in ticks if int(t.get("differ") or 0) > 0 or int((t.get("lists") or [0, 0, 0])[1]) > 0]
    taken = parse_time(github.get("taken_at"))
    day = (taken or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    if not bad:
        return _incremental_switch(github, ticks, taken or datetime.now(timezone.utc))
    live = any(t.get("mode") == "on" for t in bad)
    kinds: dict = {}
    for tick in bad:
        for kind, pair in (tick.get("kinds") or {}).items():
            if isinstance(pair, (list, tuple)) and len(pair) == 2 and int(pair[1]) > 0:
                kinds[kind] = kinds.get(kind, 0) + int(pair[1])
    evidence = [f"{len(bad)} of {len(ticks)} tick(s) in the last 24 hours differed" + (" (in `on`)" if live else " (in the shadow)")
                + (": " + ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items(), key=lambda kv: -kv[1])) if kinds else "") + "."]
    evidence += [f"run {t.get('run')} at {t.get('at')} ({t.get('mode')}): {t.get('same', 0)} same, {t.get('differ', 0)} differ; "
                 f"since-lists {'/'.join(str(n) for n in (t.get('lists') or [0, 0, 0]))}" for t in bad[:8]]
    title = "Find why the incremental Plan's memory differed from GitHub"
    body = (f"{title}: a per-issue read, or a since-list, whose issue's `updated_at` did not move gave another answer than the tick before's "
            "(the `incr_differ` and `incr_lists` fields of the `Plan cost` lines; docs/how-it-works.md, \"The incremental Plan\").\n\n"
            "## What the ticks saw\n\n" + "\n".join(f"- {line}" for line in evidence) + "\n\n## What to do\n\n"
            + ("- `on` is answering from memory: a pull request setting business.yml's `plan.incremental` back to `\"shadow\"` until this is "
               "fixed, or naming the differing kinds in `plan.incremental_skip`.\n" if live else "")
            + "- Read the tick's log line \"Incremental Plan (...)\" for the issues that differed, and find which change to them did not move "
              "`updated_at` (a reaction, a label's rename, a timeline event GitHub does not count): that kind cannot be answered from memory "
              "and goes in business.yml's `plan.incremental_skip`, or out of agentlib/incremental.py KINDS.\n"
              "- A since-list difference: an item the list's margin missed; widen `LIST_MARGIN`.\n\n"
              "## Done when\n\nA day of ticks in `shadow` or `on` with `incr_differ=0` and no since-list difference.")
    return [Finding("plan_incremental:differ", "plan_incremental", "block" if live else "slow", title, evidence[0], evidence, "ticket",
                    github.get("control_repo") or "", {"day": day}, body, ticket_title=f"{title} ({day})", lane="coordinator", kind="plan_incremental")]


# The incremental Plan may be switched on once a whole day of shadow ticks
# (the oldest of the last 24 hours at least this old) answered the same at
# least this many times, over at least this many ticks (half a day's), and
# never differently.
SWITCH_SPAN_HOURS = 23
SWITCH_COMPARISONS = 500
SWITCH_TICKS = 72


def _incremental_switch(github: dict, ticks: list, taken: datetime) -> list[Finding]:
    """A day of shadow ticks that never differed from GitHub, with enough
    comparisons, is one decision-ready ticket: switch business.yml's
    `plan.incremental` to "on", with the evidence and the one-line change.
    Filed once (its fingerprint holds no day); nothing when any tick of
    the day was already `on`, or the day is not whole."""
    shadow = [t for t in ticks if t.get("mode") == "shadow"]
    if len(shadow) < SWITCH_TICKS or len(shadow) != len(ticks):
        return []
    times = [parse_time(t.get("at")) for t in shadow]
    if any(when is None for when in times) or min(times) > taken - timedelta(hours=SWITCH_SPAN_HOURS):
        return []
    same = sum(int(t.get("same") or 0) for t in shadow)
    late = sum(int(t.get("late") or 0) for t in shadow)
    lists = sum(int((t.get("lists") or [0, 0, 0])[0]) for t in shadow)
    if same < SWITCH_COMPARISONS:
        return []
    kinds: dict = {}
    for tick in shadow:
        for kind, pair in (tick.get("kinds") or {}).items():
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                kinds[kind] = kinds.get(kind, 0) + int(pair[0])
    hours = round((taken - min(times)).total_seconds() / 3600, 1)
    evidence = [f"{len(shadow)} shadow tick(s) over {hours} hours: {same} per-issue read(s) answered the same as the tick before and 0 "
                f"differently" + (f" ({late} late: GitHub's answer caught up with a change it dates before the issue's `updated_at`, or one "
                                  f"made during the tick; not a difference)" if late else "") + f"; since-lists {lists} same, 0 different.",
                "By kind: " + ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items())) + "." if kinds else "By kind: none said."]
    title = "Switch the incremental Plan on"
    body = ("## What this is\n\nThe Plan, the part of each tick that reads GitHub to decide what to start, can answer an issue's comments, "
            "labels, edits and author from what it read ten minutes before, when GitHub says the issue has not changed. For a day it has "
            "checked that idea on every tick without using it (the shadow), and memory always gave GitHub's answer.\n\n"
            "## Why it matters\n\nEvery tick spends the shared GitHub allowance re-reading issues that did not change: about 140 of a "
            "Plan's calls (14 December 2026). The goal is under 150 calls a Plan.\n\n"
            "## If you accept\n\nA one-line pull request sets `plan.incremental` to `\"on\"` in business.yml. From the next tick the Plan "
            "answers those reads from the lab's copy, still reads each issue afresh about once an hour, and keeps comparing: this check "
            "files a ticket on the first difference. Nothing you see changes.\n\n"
            "## If you decline\n\nThe shadow goes on comparing, and each tick keeps spending those calls.\n\n"
            "## Size and risk\n\nSmall: one line. The risk is a decision made from an answer GitHub would have given differently; a "
            "day of shadow ticks found none, and setting it back to `\"shadow\"` takes effect on the next tick.\n\n"
            "## Who raised it\n\nThe shift doctor's `plan_incremental` check, from each tick's `Plan cost` line.\n\n"
            "## Details for whoever does the work\n\n" + "\n".join(f"- {line}" for line in evidence) +
            "\n\nThe change, in business.yml:\n\n```diff\n plan:\n-  incremental: \"shadow\"\n+  incremental: \"on\"\n```\n\n"
            "Before merging: the lab's broker and session store carry the plan answers routes (agents #2969, #2973), or `on` reads "
            "GitHub as before and says so in the tick's log.\n\n"
            "## Done when\n\nThe ticks' `Plan cost` lines say `incr=on` with `incr_answered` above 0 and `incr_differ=0`.")
    return [Finding("plan_incremental:switch", "plan_incremental", "info", title, evidence[0], evidence, "ticket", github.get("control_repo") or "",
                    {"switch": "on"}, body, ticket_title=title, lane="coordinator", kind="plan_incremental")]


# Starting from the Plane item may be switched on once a whole day of ticks
# (the oldest of the last 24 hours at least this old), at least this many,
# found every ready item with an open copy reading the same from the item
# as from its copy, at least this many times, and never otherwise.
DIRECT_SPAN_HOURS = 23
DIRECT_TICKS = 24
DIRECT_COMPARISONS = 24


# The coordinator's list of the repositories the lab queue drives (its gate
# enqueues and waits; the workstation never steps them).
MERGE_QUEUE_LAB_DRIVEN = "merge-queue.lab-driven"


def check_merge_queue_next(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lab merge queue's week: once every repository it drives has
    driven a whole week (`shadow_max_7d` 0 with its series six days old)
    with no lost merge (`lost_7d` 0) and merges landing (`merged_7d` above
    0), one decision-ready ticket on the coordinator's lane: drive the next
    repository of the doctor's `merge_queue_order` that still watches. It carries the exact
    lab-infra change and the coordinator's line. Filed once per repository
    (the fingerprint holds no day); nothing while the lab does not answer,
    while any driven repository's week is short or unclean, or once every
    repository drives, or with no order in the schedule. The same pattern
    as `plane_direct`."""
    series = lab_series(lab, "merge_queue_week")
    if not series:
        return []
    by: dict[str, dict[str, float]] = {}
    for s in series:
        repo, what = str(s["labels"].get("repo") or ""), str(s["labels"].get("what") or "")
        if repo and what:
            by.setdefault(repo, {})[what] = float(s["value"])
    driven = sorted(r for r, v in by.items() if v.get("shadow_now") == 0)
    order = [str(r) for r in github.get("merge_queue_order") or [] if isinstance(r, str)]
    nxt = next((r for r in order if by.get(r, {}).get("shadow_now") == 1), "")
    if not driven or not nxt:
        return []
    for repo in driven:
        v = by[repo]
        if v.get("shadow_max_7d", 1) != 0 or v.get("samples_6d_ago", 0) <= 0 or v.get("lost_7d", 1) > 0 or v.get("merged_7d", 0) <= 0:
            return []
    evidence = [f"{repo}: driven by the lab queue the whole week, {by[repo]['merged_7d']:.0f} merged, 0 lost" for repo in driven]
    title = f"Lab merge queue: drive {nxt}"
    change = (f"In lab-infra `helm/merge-queue/values.yaml`, `repos`: the `{nxt}` line drops `shadow: true` "
              f"(keep its `build`), and the chart test that lists the repositories says `{nxt}` without `shadow`.")
    body = ("## What this is\n\nThe lab merge queue (lab-infra helm/merge-queue) drives "
            + ", ".join(driven) + f" under its own GitHub App. Each has had a whole week with no lost merge. The next repository in the "
            f"cut-over's order ({', '.join(order)}; the doctor's schedule, `merge_queue_order`) is `{nxt}`, which it still only watches (shadow).\n\n"
            "## Why it matters\n\nUntil every repository moves, the workstation's queue keeps merging under the owner's sign-in, and from the "
            "shared GitHub allowance.\n\n"
            f"## If you accept\n\nIn the same hour:\n\n1. A lab-infra pull request: {change}\n"
            f"2. On the coordinator's side, add `{nxt}` to the coordinator's `{MERGE_QUEUE_LAB_DRIVEN}` list. The gate still enqueues and waits, but the "
            "workstation never steps it.\n\n"
            f"## If you decline\n\n`{nxt}` stays with the workstation's queue; the lab keeps watching it.\n\n"
            "## Size and risk\n\nSmall: one values line and one list line. The risk is a lost merge, which `MergeQueueLostMerge` raises at "
            "once. Taking the line back out returns the repository to the workstation.\n\n"
            "## Who raised it\n\nThe shift doctor's `merge_queue_next` check, from the lab's `merge_queue_week` query.\n\n"
            "## Details for whoever does the work\n\n" + "\n".join(f"- {line}" for line in evidence) + "\n\n"
            f"## Done when\n\nThe lab queue's log says `{nxt} (drive)` and `this process drives the queue now`, then a "
            f"`{github.get('org') or '<org>'}/{nxt}#N merged` line, with `merge_queue_merged_total{{repo=\"{nxt}\"}}` rising and "
            f"`merge_queue_lost_total{{repo=\"{nxt}\"}}` at 0.")
    return [Finding(f"merge_queue_next:{nxt}", "merge_queue_next", "info", title, evidence[0], evidence, "ticket", github.get("control_repo") or "",
                    {"next": nxt}, body, ticket_title=title, lane="coordinator", kind="merge_queue_next")]


# The one step that lets the lab merge queue's App push merged workflow files (docs/merge-queue.md, "Workflow files").
WORKFLOWS_PERMISSION_STEP = ("On GitHub, the organisation's Settings, Developer settings, GitHub Apps, the merge queue's App, Permissions & events: "
                             "Repository permissions, Workflows, Read and write; Save. Then accept the new permission on the organisation's "
                             "installation (Settings, GitHub Apps, the App, Review request, Accept).")


def check_merge_queue_workflows(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lab merge queue took out an entry this week because its queue commit would have merged workflow files,
    which its App may not push (`merge_queue_workflow_refused_total`, the lab's `merge_queue_week` query as
    `workflow_refused_7d`). Each such pull request is back with its writer to rebase, so nothing is stuck; this
    is the one decision-ready ticket per repository on the coordinator's lane that says it happens, and the owner's
    one step that would end it. Filed once per repository (no day in the fingerprint); nothing while the lab does not
    answer."""
    series = lab_series(lab, "merge_queue_week")
    found = []
    for s in series or []:
        repo, what = str(s["labels"].get("repo") or ""), str(s["labels"].get("what") or "")
        if what != "workflow_refused_7d" or not repo or float(s["value"]) < 1:
            continue
        times = int(float(s["value"]))
        title = f"Lab merge queue: {repo}'s changes to workflow files go back to be rebased"
        evidence = [f"{repo}: {times} queue commit(s) in 7 days would have merged a workflow file the queue's App may not push"]
        body = ("## What this is\n\nThe lab merge queue tests each pull request on a queue commit it pushes. When a pull request "
                "and what the default branch gained since both changed the same file under `.github/workflows/`, that commit holds "
                "workflow content GitHub has not seen, and GitHub lets the queue's App push no new workflow content: its App has no "
                "`workflows` permission. So the queue takes the entry out at once as a conflict, and its writer rebases it.\n\n"
                "## Why it matters\n\nEach such pull request costs a rebase and another CI run before it can land, and a person's own "
                "pull request needs its author.\n\n"
                f"## If you accept\n\nThe owner's one step: {WORKFLOWS_PERMISSION_STEP} Then a lab-infra pull request sets "
                f"`workflows: app` on `{repo}` in `helm/merge-queue/values.yaml`, and the queue pushes such commits like any other.\n\n"
                "## If you decline\n\nNothing changes: these entries keep going back to be rebased, and the App can change no workflow "
                "file. That is the safer default.\n\n"
                "## Size and risk\n\nOne setting on the App and one values line. The App could then write any workflow file in the "
                "repositories it is installed on, as it can already write any other file.\n\n"
                "## Who raised it\n\nThe shift doctor's `merge_queue_workflows` check, from the lab's `merge_queue_week` query.\n\n"
                "## Details for whoever does the work\n\n" + "\n".join(f"- {line}" for line in evidence) + "\n\n"
                f"## Done when\n\nAccepted: `merge_queue_workflow_refused_total{{repo=\"{repo}\"}}` stays flat while workflow changes "
                "land. Declined: this ticket is closed with the reason.")
        found.append(Finding(f"merge_queue_workflows:{repo}", "merge_queue_workflows", "info", title, evidence[0], evidence, "ticket",
                             github.get("control_repo") or "", {"repo": repo, "times": times}, body, ticket_title=title, lane="coordinator",
                             kind="merge_queue_workflows"))
    return found


def check_merge_queue_unread(github: dict, lab: dict | None = None) -> list[Finding]:
    """The lab merge queue's list of a repository's line is not GitHub's: ten minutes on, it still reads another number
    of labelled pull requests than GitHub counts (`merge_queue_labelled` and `merge_queue_read`, the lab's
    `merge_queue_week` query as `unread_10m`). What it did not read waits for ever without a word: on 2026-12-22 it read
    the oldest 50 of 61, and three queued changes were gone. A change labelled between two reads is no finding; a page
    that cannot be read is none either (the queue keeps its list, and the lab alerts when its steps stop)."""
    found = []
    for s in lab_series(lab, "merge_queue_week") or []:
        repo, what = str(s["labels"].get("repo") or ""), str(s["labels"].get("what") or "")
        if what != "unread_10m" or not repo or float(s["value"]) < 1:
            continue
        lacks = int(float(s["value"]))
        title = f"Lab merge queue: {repo}'s line is not every labelled change"
        evidence = [f"{repo}: for ten minutes the queue has read {lacks} fewer (or more) than GitHub counts with the label"]
        body = ("## What this is\n\nThe lab merge queue asks GitHub for every pull request with its label. The number it gets is not the number "
                "GitHub counts, and that has not passed for ten minutes.\n\n"
                "## Why it matters\n\nA change the queue does not see is not tested and does not land, and nothing on the change says so.\n\n"
                "## If you accept\n\nThe reading is repaired, and the changes it missed go on in their places.\n\n"
                "## If you decline\n\nChanges stay in the line that nobody drives.\n\n"
                "## Size and risk\n\nSmall: one read in `mergequeue/merge_queue.py` (`every_node`, `Queue.read`), then the image's pin in lab-infra.\n\n"
                "## Who raised it\n\nThe shift doctor's `merge_queue_unread` check, from the lab's `merge_queue_week` query.\n\n"
                "## Details for whoever does the work\n\n" + "\n".join(f"- {line}" for line in evidence) + "\n"
                "- The queue's log has one line a round, `N labelled, N read`, and `python3 merge_queue.py status <repository>` lists what it reads.\n\n"
                f"## Done when\n\n`merge_queue_labelled` and `merge_queue_read` of `{repo}` are the same.")
        found.append(Finding(f"merge_queue_unread:{repo}", "merge_queue_unread", "block", title, evidence[0], evidence, "ticket",
                             github.get("control_repo") or "", {"repo": repo}, body, ticket_title=title, lane="coordinator",
                             kind="merge_queue_unread"))
    return found


def check_plane_direct(github: dict, lab: dict | None = None) -> list[Finding]:
    """The shadow of starting from the Plane item (planeitem `compare_copy`;
    docs/plane.md, "The shadow, now"): a whole day of ticks whose
    "From the item itself (shadow)" counts were all `same` (no item edited
    in Plane since its copy, none with another issue) is one decision-ready
    ticket in the control repository: set business.yml
    `tickets.plane.direct` to true, with the evidence and the one-line
    change. Filed once (its fingerprint holds no day), and never while the
    switch is on or the business has no Plane. Mirrors the incremental
    Plan's switch tickets (`_incremental_switch`)."""
    if github.get("plane_direct_switch") != "off":
        return []
    ticks = [t for t in github.get("plane_direct_ticks") or [] if isinstance(t, dict)]
    taken = parse_time(github.get("taken_at")) or datetime.now(timezone.utc)
    times = [parse_time(t.get("at")) for t in ticks]
    if len(ticks) < DIRECT_TICKS or any(when is None for when in times) or min(times) > taken - timedelta(hours=DIRECT_SPAN_HOURS):
        return []
    same = sum(int(t.get("same") or 0) for t in ticks)
    edited = sum(int(t.get("edited") or 0) for t in ticks)
    other = sum(int(t.get("other") or 0) for t in ticks)
    if edited or other or same < DIRECT_COMPARISONS:
        return []
    hours = round((taken - min(times)).total_seconds() / 3600, 1)
    evidence = [f"{len(ticks)} tick(s) over {hours} hours compared {same} ready item(s) with their open GitHub copies: every one the same task "
                f"from the item as from its copy; 0 edited in Plane since their copy, 0 with another issue."]
    title = "Start Plane work from the item itself, not its GitHub copy"
    body = ("## What this is\n\nToday each Plane item handed to a ghost is first copied into a GitHub issue, and the ghost works from the copy. "
            "The engine can start from the item itself instead (P4b; docs/plane.md, \"The planner starts from the item\"). For a day, every tick "
            "checked that idea without using it (the shadow): for every ready item with a copy, the item's own text gave the same task as "
            "the copy.\n\n"
            "## Why it matters\n\nThe copies cost GitHub calls on every tick, from the shared allowance that stalled the fleet, and an edit made "
            "in Plane after the copy never reaches the ghost.\n\n"
            "## If you accept\n\nA one-line pull request sets `tickets.plane.direct: true` in business.yml. From the next tick a ready item a "
            "member hands over starts a work run of its own, with no issue copy; its pull request names the item, and what happens is said "
            "on the item. The copy stays the fallback whenever the broker cannot read the one item. A person still merges the item's pull "
            "request unless `direct_merge` is set too.\n\n"
            "## If you decline\n\nThe copies go on, and the shadow keeps comparing on every tick.\n\n"
            "## Size and risk\n\nSmall: one line. The risk is a start from an item text the copy would have read differently; a day of "
            "ticks found none, and removing the line takes effect on the next tick (items already started keep their runs).\n\n"
            "## Who raised it\n\nThe shift doctor's `plane_direct` check, from each tick's `Plan cost` line (`pd_*`).\n\n"
            "## Details for whoever does the work\n\n" + "\n".join(f"- {line}" for line in evidence) +
            "\n\nThe change, in business.yml:\n\n```diff\n tickets:\n   plane:\n+    direct: true\n```\n\n"
            "Before merging: the tick's Plane line says \"Starting from the item: on\" (the broker reads one item by its reference).\n\n"
            "## Done when\n\nA tick's Plane line says \"started from the item\" for a ready item, and its run's pull request names the item.")
    return [Finding("plane_direct:switch", "plane_direct", "info", title, evidence[0], evidence, "ticket", github.get("control_repo") or "",
                    {"switch": "direct"}, body, ticket_title=title, lane="coordinator", kind="plane_direct")]


def _incremental_pulls(github: dict) -> list[Finding]:
    """The engine's pull request reads (agentlib/prshadow.py; the cost
    line's `prs_*`): a tick of the last 24 hours whose read differed from
    memory with no bus event to say so is one engine ticket a day with the
    differing kinds. A day without one asks for nothing: those reads stay
    GitHub's (agentlib/config.py `plan.incremental_pulls` says why)."""
    ticks = [t for t in github.get("incremental_ticks") or [] if isinstance(t, dict)]
    judged = [t for t in ticks if isinstance(t.get("prs"), dict)]
    taken = parse_time(github.get("taken_at")) or datetime.now(timezone.utc)
    day = taken.strftime("%Y-%m-%d")
    bad = [t for t in judged if int(t["prs"].get("differ") or 0) > 0]
    if bad:
        kinds: dict = {}
        for tick in bad:
            for kind, pair in (tick["prs"].get("kinds") or {}).items():
                if isinstance(pair, (list, tuple)) and len(pair) == 2 and int(pair[1]) > 0:
                    kinds[kind] = kinds.get(kind, 0) + int(pair[1])
        evidence = [f"{len(bad)} of {len(judged)} tick(s) in the last 24 hours read a pull request that memory would have answered differently, "
                    "with no event on the bus to say it changed" + (": " + ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items(), key=lambda kv: -kv[1]))
                                                                    if kinds else "") + "."]
        evidence += [f"run {t.get('run')} at {t.get('at')}: {t['prs'].get('same', 0)} same, {t['prs'].get('differ', 0)} differ, "
                     f"{t['prs'].get('moved', 0)} moved, {t['prs'].get('late', 0)} late" for t in bad[:8]]
        title = "Find why pull requests changed with no event on the bus"
        body = ("## What this is\n\nThe Plan checks, without using it, whether the engine's pull request reads could be answered from the "
                "tick before's answer when the lab's event bus has no event of that pull request since. Some could not: GitHub's answer "
                "changed and the bus said nothing.\n\n## Why it matters\n\nUntil that is explained, those reads cannot leave GitHub "
                "(about 50 calls a Plan).\n\n## Details for whoever does the work\n\n" + "\n".join(f"- {line}" for line in evidence) +
                "\n\nThe tick's log line \"Pull requests, by the bus\" names the reads that differed and, after \"What changed:\", their fields "
                "that changed. Find which change to them sends no "
                "`pull_request` event, or is missing from the bus (the relay's kept types in the lab repository's session-store values, `eventRelay.types`), "
                "or is a field that moves on its own and belongs in agentlib/prshadow.py VOLATILE.\n\n"
                "## Done when\n\nA day of ticks with `prs_differ=0` on their `Plan cost` lines.")
        live = any(t["prs"].get("mode") == "on" for t in bad)
        if live:
            body = body.replace("## Done when", "## What to do now\n\n`plan.incremental_pulls` is `on`: decisions may have been made from a pull "
                                "request's old answer. Set it back to `\"shadow\"` in business.yml, or name the differing kinds in "
                                "`plan.incremental_skip`, until this is explained.\n\n## Done when")
        return [Finding("plan_incremental:prs_differ", "plan_incremental", "block" if live else "slow", title, evidence[0], evidence, "ticket", github.get("control_repo") or "",
                        {"day": day}, body, ticket_title=f"{title} ({day})", lane="coordinator", kind="plan_incremental")]
    return []


# The check reads may be answered from memory once a whole day of shadow
# ticks, each with the bus read, judged at least this many the same and none
# differently. Only a settled read with no check event of its commit since
# is judged, about 8 a tick (14 December 2026), so a whole day of about 144
# ticks gives about 1,150 and the fewest ticks a day may have
# (SWITCH_TICKS, 72) about 575: 300 is met by any ordinary day and missed by
# one where almost nothing settled. With none different in 300, the share
# that would differ is under 1% (the rule of three: 3/300, at 95%).
CHECKS_COMPARISONS = 300


def _incremental_checks(github: dict) -> list[Finding]:
    """The check reads (agentlib/checkshadow.py; the cost line's
    `checks_*`), as `_incremental_pulls` for pull requests: a tick of the
    last 24 hours whose settled read differed from memory with no check
    event on the bus is one engine ticket a day with the differing kinds; a
    whole day of shadow ticks, every one with the bus, none differing, none
    with a run started since (`started`: explained, files nothing, but
    memory would have missed that run) and at least CHECKS_COMPARISONS the
    same, is one decision-ready ticket, filed once: answer those reads from
    memory."""
    ticks = [t for t in github.get("incremental_ticks") or [] if isinstance(t, dict)]
    judged = [t for t in ticks if isinstance(t.get("checks"), dict)]
    taken = parse_time(github.get("taken_at")) or datetime.now(timezone.utc)
    day = taken.strftime("%Y-%m-%d")
    # In `on` a `started` read is one memory answered while a run it never heard of was going (control#6952): a mismatch that
    # may have decided something, so it blocks as a difference does. In `shadow` it decided nothing and is explained.
    bad = [t for t in judged if int(t["checks"].get("differ") or 0) > 0
           or (t["checks"].get("mode") == "on" and int(t["checks"].get("started") or 0) > 0)]
    if bad:
        kinds: dict = {}
        for tick in bad:
            for kind, pair in (tick["checks"].get("kinds") or {}).items():
                if isinstance(pair, (list, tuple)) and len(pair) == 2 and int(pair[1]) > 0:
                    kinds[kind] = kinds.get(kind, 0) + int(pair[1])
        evidence = [f"{len(bad)} of {len(judged)} tick(s) in the last 24 hours read a commit's checks that memory would have answered differently, "
                    "with no check event on the bus to say they changed" + (": " + ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items(), key=lambda kv: -kv[1]))
                                                                            if kinds else "") + "."]
        evidence += [f"run {t.get('run')} at {t.get('at')}: {t['checks'].get('same', 0)} same, {t['checks'].get('differ', 0)} differ, "
                     f"{t['checks'].get('moved', 0)} moved, {t['checks'].get('pending', 0)} pending"
                     + (f", {t['checks']['started']} started" if t["checks"].get("started") else "") for t in bad[:8]]
        title = "Find why checks changed with no event on the bus"
        body = ("## What this is\n\nThe Plan checks, without using it, whether a commit's check runs, statuses and workflow runs could be "
                "answered from the tick before's answer when that answer was settled (every run finished, no status pending) and the lab's "
                "event bus has no check event of the commit since. Some could not: GitHub's answer changed and the bus said nothing.\n\n"
                "## Why it matters\n\nUntil that is explained, those reads cannot leave GitHub (about 25 calls a Plan).\n\n"
                "## Details for whoever does the work\n\n" + "\n".join(f"- {line}" for line in evidence) +
                "\n\nThe tick's log line \"Checks, by the bus\" names the reads that differed. Find which change to them sends no "
                "`check_suite`, `check_run` or `workflow_run` event, or is missing from the bus (the relay's kept types in the lab repository's "
                "session-store values, `eventRelay.types`): a status posted by an outside service sends none, so a `statuses` difference may "
                "mean that kind belongs in `plan.incremental_skip`; a run re-run on a settled commit should send one.\n\n"
                "## Done when\n\nA day of ticks with `checks_differ=0` on their `Plan cost` lines.")
        live = any(t["checks"].get("mode") == "on" for t in bad)
        if live:
            body = body.replace("## Done when", "## What to do now\n\n`plan.incremental_checks` is `on`: decisions may have been made from a "
                                "commit's old checks (a pull request merged or held on them). Set it back to `\"shadow\"` in business.yml, or name "
                                "the differing kinds in `plan.incremental_skip`, until this is explained.\n\n## Done when")
        return [Finding("plan_incremental:checks_differ", "plan_incremental", "block" if live else "slow", title, evidence[0], evidence, "ticket",
                        github.get("control_repo") or "", {"day": day}, body, ticket_title=f"{title} ({day})", lane="coordinator", kind="plan_incremental")]
    shadow = [t for t in judged if t["checks"].get("mode", "shadow") == "shadow" and t["checks"].get("bus") == "ok"]
    if len(shadow) < SWITCH_TICKS or len(shadow) != len(ticks):
        return []
    times = [parse_time(t.get("at")) for t in shadow]
    if any(when is None for when in times) or min(times) > taken - timedelta(hours=SWITCH_SPAN_HOURS):
        return []
    total = {name: sum(int(t["checks"].get(name) or 0) for t in shadow) for name in ("same", "moved", "pending", "unknown", "saved")}
    if total["same"] < CHECKS_COMPARISONS:
        return []
    # A run started on a settled commit (`started`, control#6952) is a read memory would have answered wrongly: the events App
    # hears of a run only when it ends (`check_suite.completed`), so no switch is proposed while a day has any.
    if any(int(t["checks"].get("started") or 0) > 0 for t in shadow):
        return []
    kinds: dict = {}
    for tick in shadow:
        for kind, pair in (tick["checks"].get("kinds") or {}).items():
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                kinds[kind] = kinds.get(kind, 0) + int(pair[0])
    hours = round((taken - min(times)).total_seconds() / 3600, 1)
    per_tick = round(total["saved"] / len(shadow))
    evidence = [f"{len(shadow)} shadow tick(s) over {hours} hours, each with the bus: {total['same']} settled check read(s) memory would have answered "
                f"as GitHub did and 0 differently ({total['saved']} calls, about {per_tick} a tick); {total['moved']} moved on the bus, "
                f"{total['pending']} not settled, {total['unknown']} not judged.",
                "By kind: " + ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items())) + "." if kinds else "By kind: none said."]
    title = "Answer the engine's check reads from memory"
    body = ("## What this is\n\nThe Plan reads a commit's checks from GitHub every tick: its check runs, statuses and workflow runs, and "
            "the default branch's, to decide whether a pull request is green and whether the default branch is red. For a day it has "
            "checked, without using it, whether the tick before's answer would do when that answer was settled (every run finished, no "
            "status pending) and the lab's event bus has no check event of the commit since; it always would have.\n\n"
            f"## Why it matters\n\nAbout {per_tick} of each Plan's GitHub calls go on those settled reads. The goal is under 150 calls a "
            "Plan.\n\n"
            "## If you accept\n\nA one-line pull request sets `plan.incremental_checks` to `\"on\"` in business.yml. From the next tick the "
            "Plan answers a settled check read from the lab's copy when the bus has no check event of its commit, still reads each commit's "
            "checks afresh about once an hour, reads every pending or moved one from GitHub as now, and keeps comparing: this check files a "
            "ticket on the first difference. Nothing you see changes.\n\n"
            "## If you decline\n\nThe shadow goes on comparing, and each tick keeps spending those calls.\n\n"
            "## Size and risk\n\nSmall: one line. The risk is a merge or a hold decided from a commit's old checks when the bus missed its "
            "event; a day of shadow ticks found none. Setting it back to `\"shadow\"`, or naming a kind in `plan.incremental_skip`, takes "
            "effect on the next tick.\n\n"
            "## Who raised it\n\nThe shift doctor's `plan_incremental` check, from each tick's `Plan cost` line (`checks_*`).\n\n"
            "## Details for whoever does the work\n\n" + "\n".join(f"- {line}" for line in evidence) +
            "\n\nThe change, in business.yml:\n\n```diff\n@@ plan: @@\n-  incremental_checks: \"shadow\"\n+  incremental_checks: \"on\"\n```\n\n"
            "It needs `plan.incremental` in `\"shadow\"` or `\"on\"`, and the lab's broker and store with the plan answers routes "
            "(agents #2969, #2973) and the check events (agents #3015).\n\n"
            "## Done when\n\nThe ticks' `Plan cost` lines show `checks_answered` above 0 and `checks_differ=0`.")
    return [Finding("plan_incremental:checks_switch", "plan_incremental", "info", title, evidence[0], evidence, "ticket", github.get("control_repo") or "",
                    {"switch": "checks"}, body, ticket_title=title, lane="coordinator", kind="plan_incremental")]


def check_friction(github: dict, lab: dict | None = None) -> list[Finding]:
    """The friction pass (agentlib/friction.py): over the last
    FRICTION_HOURS, repeated findings, stops, or owner-authored reverts
    each produce one
    decision-ready engine ticket on VECTOR's lane, once a day per pattern
    (its fingerprint is the pattern and the day): the tickets and counts as
    evidence, never a finding's own text."""
    from . import friction
    data = github.get("friction") if isinstance(github.get("friction"), dict) else {}
    taken = parse_time(github.get("taken_at")) or datetime.now(timezone.utc)
    reviews = [dict(r, at=parse_time(r.get("at"))) for r in data.get("reviews") or [] if isinstance(r, dict) and parse_time(r.get("at"))]
    stops = [dict(s, at=parse_time(s.get("at"))) for s in data.get("stops") or [] if isinstance(s, dict) and parse_time(s.get("at"))]
    corrections = []
    for row in data.get("corrections") or []:
        if isinstance(row, dict) and isinstance(row.get("ref"), str) and (at := parse_time(row.get("at"))):
            corrections.append({"ref": row["ref"], "at": at})
    day = taken.strftime("%Y-%m-%d")
    out = []
    clusters = ((github.get("lab_reads") or {}).get("clusters") or []) if isinstance(github.get("lab_reads"), dict) else []
    for pattern in friction.evaluate(reviews, stops, taken, clusters=clusters, corrections=corrections):
        listed = ", ".join(pattern["tickets"]) + (" and more" if pattern["how_many"] > len(pattern["tickets"]) else "")
        evidence_by = ""
        every = pattern.get("every") or pattern["tickets"]
        if pattern["kind"] == "finding":
            what = (f"The reviewer gave the same finding, \"{pattern['key']}\", {pattern['count']} times on {pattern['how_many']} tickets in the "
                    f"last {friction.FRICTION_HOURS} hours ({listed}).")
            # Decision-ready (control#7147): the reviews read, ranked by cause, and one action they back, never a menu of fixes.
            fix, done = _one_action(
                f"the reviews that gave the finding \"{pattern['key']}\" on each of the {pattern['how_many']} tickets: the Reviews ledger's "
                "verdicts with that heading, and the finding's words in each", every, "what each writer missed that the finding names",
                "the one change, made before the review, that would have kept the top cause's example tickets from drawing this finding: "
                "the line their writers' work brief lacked (prompts/), naming what the finding says they missed", "reviews",
                "what one of those example tickets did (its diff or its text) is now caught before the review")
        elif pattern["kind"] == "correction":
            what = (f"{pattern['how_many']} owner-authored pull requests titled as reverts merged into default branches in the last "
                    f"{friction.FRICTION_HOURS} hours ({listed}).")
            fix, done = _one_action(
                "each revert pull request, the change it reverted and what the owner wrote on it", every,
                "what the reverted change broke or got wrong", "the check that would have refused the top cause's reverted changes "
                "before they merged", "reverts", "the check refuses one of those reverted changes (or its diff)", noun="pull requests")
        else:
            what = f"{pattern['how_many']} tickets {friction.STOP_WORDS[pattern['class']]} in the last {friction.FRICTION_HOURS} hours ({listed})."
            if pattern["class"] in friction.BY_CAUSE:
                # Declined questions (control#7024): every ticket with the step it stopped at, the reason its run gave and the
                # decline VECTOR recorded, what is not recorded said so, and the causes they share; none is left out.
                what, fix, evidence_by = _declined_words(pattern, what)
                done = (_one_action("", [], "", "", "declines", "one of those example tickets (or its text) no longer meets the same "
                                    "decline")[1]
                        if any(c.get("resolved") for c in pattern.get("causes") or []) else
                        _no_cause_done(pattern))
            elif pattern["class"] in friction.BY_FINDING:
                # Tickets that used up their reviews (control#7158): each with the reviewer's findings on it, grouped by those
                # repeated across them; a ticket whose findings no other shares, or with none recorded, listed apart.
                what, fix, evidence_by, done = _capped_words(pattern, what)
            elif pattern.get("step") and pattern.get("unknown") and pattern["step"] == friction.UNKNOWN:
                # Stops on a question the engine's comments say nothing of (control#6204): their own group, never merged into a known one.
                what += (" No step or reason could be read for these: the engine's comment where each stopped could not be read, was not "
                         "read this run, or starts with none of the headings the engine writes over a run's own words.")
                # Why no step shows, by ticket (control#7147): a read that failed or never ran is the doctor's own gap, not a
                # missing heading, so the action follows the group with the most tickets.
                groups = pattern.get("unread") or [(friction.READ_UNSAID, every)]
                what += " Why no step shows, most tickets first: " + "; ".join(
                    f"{len(cards)} ticket(s): {friction.READ_WORDS[why]} ({', '.join(cards)})" for why, cards in groups) + "."
                action, test = _unread_action(groups[0][0])
                fix, done = _one_action(
                    f"the engine's comments on each of the {pattern['how_many']} tickets around where it stopped, and why the doctor "
                    "shows no step for it (listed in Why)", every, "why no step shows for each one, and, where its comments can be read, "
                    "the step that stopped it", action, "comments", test)
            elif pattern.get("step"):
                # A stop on a question, by the engine step that wrote it and the reason its run gave (control#6204).
                reason = ("no reason the friction pass can name (`reason=unknown`)" if pattern["reason"] == friction.UNKNOWN
                          else f"the same reason, `{pattern['reason']}`")
                what += f" Each was stopped by the same step, `{pattern['step']}`, for {reason}."
                # The one action is the one the recorded reason points at (control#7147), never a choice left to the reader.
                action, test = _step_action(pattern["step"], pattern["reason"])
                fix, done = _one_action(
                    f"the engine's comment where each of the {pattern['how_many']} tickets stopped at `{pattern['step']}`, and the "
                    f"reason its run gave (`{pattern['reason']}`)", every, "the gap each run's words name", action, "stop reasons", test)
            elif pattern.get("rule"):
                # A hold before a start, by the step that held it (the Waits ledger's rule; control#6062).
                what += f" Each was held by the same step: the planner's `{pattern['rule']}` (the Waits ledger's `rule={pattern['rule']}`)."
                # Decision-ready (control#6943): the reasons read, ranked by cause, and one action they back, never a menu of fixes.
                every = pattern.get("every") or pattern["tickets"]
                where = friction.HOLD_RECORDS.get(pattern["rule"]) or ("the words the tick held it with (the lead's card, \"Held before a "
                                                                        "start: ...\")")
                fix = (f"1. Read the recorded hold reason of each of the {pattern['how_many']} tickets: {where}. The tickets: "
                       f"{', '.join(every)}.\n2. Group them by cause, the gap each reason names, and write a ranked breakdown by cause: "
                       "most tickets first, each cause with its number of tickets and up to three example tickets (each of them, for a cause "
                       "of one or two).\n3. Make one corrective "
                       "action, for the top cause: when its reasons show tickets that could pass as written, the change to "
                       f"`{pattern['rule']}` that lets them; when they show a gap the tickets really leave, the change to what wrote those "
                       "tickets (the job or the step that filed the examples) that closes it. Cite the reasons it rests on, and never "
                       "by loosening the check for tickets it rightly holds.")
                done = ("The pull request of the corrective action carries the ranked breakdown by cause (each cause, its number of tickets "
                        "and its example tickets, most tickets first), makes one corrective action for the top cause, cites at least two of "
                        "the hold reasons it rests on (the one there is, when the top cause holds a single ticket), and adds a test that one "
                        "of those example tickets (or its text) no longer meets the "
                        "same hold.")
            else:
                action = CLASS_ACTIONS.get(pattern["class"]) or (
                    f"the change to the engine step that records `{pattern['class']}` (agentlib/unstick.py) so the top cause's tickets "
                    "are moved on by the step that owns them instead of stopping there")
                fix, done = _one_action(
                    f"the Unstick ledger's `{pattern['class']}` line of each of the {pattern['how_many']} tickets, and the engine's "
                    "comments where it stopped", every, "the step each one stopped on and why", action, "stops",
                    f"one of those example tickets (or its text) no longer stops as `{pattern['class']}`")
        title = f"Friction: {pattern['words']} ({day})"[:120]
        # Declines are not claimed to share one fix (control#7024): their causes are listed instead.
        impact = ("" if pattern["kind"] == "correction" or (pattern["kind"] == "stop" and pattern.get("class") in friction.BY_CAUSE + friction.BY_FINDING)
                  else " One fix answers them all; each ticket fixed by hand does not.")
        evidence = "pull requests" if pattern["kind"] == "correction" else "tickets"
        body = (f"## Why\n\n{what}{impact}\n\n{evidence_by}## If accepted\n\n{fix}\n\n"
                f"## If declined\n\nThe same friction keeps costing runs and reviews, ticket by ticket.\n\n## Size\n\nSmall to medium.\n\n"
                f"## Done when\n\n{done}\n\n---\nFriction pass ({pattern['kind']} {pattern['key']}, "
                f"{pattern['how_many']} {evidence}, {pattern['count']} times; docs/shift-doctor.md).")
        out.append(Finding(f"friction:{pattern['kind']}:{pattern['key'][:80]}", "friction", "slow", f"Friction: {pattern['words']}", what,
                           [f"- {t}" for t in pattern["tickets"]], "ticket", github.get("control_repo") or "",
                           {"kind": pattern["kind"], "key": pattern["key"], "day": day}, body, ticket_title=title, lane="lead", kind="friction"))
    return out


def _capped_words(pattern: dict, what: str) -> tuple[str, str, str, str]:
    """(why, fix, evidence section, Done when) of a friction pattern of tickets that used up their reviews (friction.BY_FINDING;
    control#7158): each stop with the findings' headings the Reviews ledger recorded for its ticket, the findings repeated
    across them ranked by tickets, and apart the tickets whose findings no other shares and those with none recorded.
    Headings only, never a finding's own text; every stop is listed."""
    each, repeated = pattern.get("each") or [], pattern.get("repeated") or []
    unrelated, missing = pattern.get("unrelated") or [], pattern.get("missing") or []
    every = pattern.get("every") or pattern["tickets"]

    def quoted(headings):
        return ", ".join(f"\"{h}\"" for h in headings)
    rows = [f"- {e['card']} ({e['at'].strftime('%Y-%m-%d %H:%M') if hasattr(e['at'], 'strftime') else e['at']}): "
            + (f"findings {quoted(e['findings'])}" if e["findings"] else "no finding recorded on the Reviews ledger") + "." for e in each]
    if repeated and len(repeated[0]["tickets"]) == len(every) and not missing:
        what += f" Every one was told the same finding, \"{repeated[0]['finding']}\"."
    elif repeated:
        what += (f" {len(repeated)} finding(s) recur across them, the most on {len(repeated[0]['tickets'])} of the {len(every)} tickets; "
                 "the outcome they share is not shown to be one cause, so no one fix is claimed for all of them.")
    else:
        what += " No finding recurs across them: the outcome they share is not shown to be one cause, so no one fix is claimed."
    if unrelated:
        what += f" {len(unrelated)} had only findings no other of them shares ({', '.join(unrelated)})."
    if missing:
        what += f" For {len(missing)} no finding is recorded in the window ({', '.join(missing)})."
    evidence = ("## Evidence by ticket\n\nEach stop, oldest first, with the headings of the reviewer's findings on its ticket "
                "(the Reviews ledger, in the window, up to the stop).\n\n" + "\n".join(rows) + "\n\n")
    if repeated:
        evidence += ("## Repeated findings\n\nFindings on two of these tickets or more, most tickets first.\n\n"
                     + "\n".join(f"{n}. \"{g['finding']}\": {len(g['tickets'])} ticket(s), {g['count']} time(s) ({', '.join(g['tickets'])})"
                                 for n, g in enumerate(repeated, 1)) + "\n\n")
    alone = {e["card"]: e for e in each}
    if unrelated:
        evidence += ("## Unrelated findings\n\nTickets whose findings no other of these tickets has; none is in a group above.\n\n"
                     + "\n".join(f"- {c}: {quoted(alone[c]['alone'])}" for c in unrelated) + "\n\n")
    if missing:
        evidence += ("## No finding recorded\n\nTickets with no verdict that found something on the Reviews ledger in the window; "
                     "none is in a group above.\n\n" + "\n".join(f"- {c}" for c in missing) + "\n\n")
    # Decision-ready (control#7147): every ticket's reviews read, ranked by cause, and one action for the top cause; the action
    # is the one the evidence points at, the finding most of them repeat, and never the review cap itself.
    if repeated:
        top = repeated[0]
        action = (f"the line the work brief of the writers of {', '.join(top['tickets'])} lacked (prompts/), naming what the finding "
                  f"\"{top['finding']}\" says they missed, so it is caught before the review; the review cap itself stays as it is")
    else:
        action = ("the line the top cause's writers' work brief lacked (prompts/), naming what its findings say they missed, so it is "
                  "caught before the review; the review cap itself stays as it is")
    fix, done = _one_action(
        f"the reviews of each of the {pattern['how_many']} tickets up to its stop: the Reviews ledger's verdicts, and the words of each "
        "finding whose heading Evidence by ticket lists", every, "the finding each was refused for (a finding repeated across tickets "
        "one cause, a ticket whose findings no other shares a cause of its own)", action, "reviews",
        "what one of those example tickets did (its diff or its text) is now caught before the review")
    if missing:
        fix += (" The tickets with no finding recorded are read before they are counted in any cause, never put in one by their outcome "
                "alone.")
    return what, fix, evidence, done


# The one corrective action for a stop at an engine step, chosen by the reason its run gave (control#7147): what each
# reason shows the ticket or the engine lacked. Never "fix the step, or the tickets": the reason already says which.
REASON_ACTIONS = {
    "needs_split": ("the change to what wrote those tickets (the job or the step that filed the examples) so it files each part a run "
                    "cannot deliver alone (another repository, a closed file, more than one attempt) as a ticket of its own, since "
                    "each run said its ticket needs a split"),
    "needs_file": ("the change to the planner's pre-flight (agentlib/planner.py `preflight_hold`) so a ticket whose work needs a "
                   "protected file waits for that file to be opened before a run starts, since each run stopped only to name that "
                   "file on an `agent-may-edit:` line"),
    "waits_on_question": ("the change to what wrote those tickets (the job or the step that filed the examples) so each states the "
                          "choice its run had to ask about (a Q-n), since each run stopped on that question"),
}
# For a stop the Unstick ledger records without a step (agentlib/unstick.py CLASSES): the step its class names.
CLASS_ACTIONS = {
    "unreviewed": "the change to the review step (scripts/review.py) so the top cause's pull requests get a verdict",
    "no_checks": "the change to what starts a pull request's checks so the top cause's pull requests get their checks run",
    "aged": "the change to the step that should move the top cause's tickets on (agentlib/unstickplan.py) so each gets a mover",
    "free_wait": ("the change to the step that wrote the top cause's waits so each names who it waits on (a ticket, a person's "
                  "question or a run) in words the system owns"),
    "too_large": ("the change to what wrote those tickets (the job or the step that filed the examples) so it files them at a size one "
                  "attempt can do, as the size check (agentlib/sizecheck.py) measures it"),
}
for _klass in ("review_cap", "turned_down", "starts", "checks", "no_progress", "same_commit", "no_pr", "needs_file", "cannot_pass"):
    # A run that spent its rounds, starts or reviews on the same miss: what its writers were not given before the review.
    CLASS_ACTIONS.setdefault(_klass, ("the line the top cause's writers' work brief lacked (prompts/), naming "
                                      "the miss their stops show, that would have let those runs finish"))


def _step_action(step: str, reason: str) -> tuple[str, str]:
    """(action, what its test shows) for stops at engine step `step` for `reason` (friction.REASON_WORDS, or a
    machine's need `machine_<need>`): one action, the one the reason points at (control#7147)."""
    from . import friction
    test = f"one of those example tickets (or its text), as the changed code now handles it, no longer stops at `{step}` for `{reason}`"
    if reason in REASON_ACTIONS:
        return REASON_ACTIONS[reason], test
    if reason.startswith("machine_"):
        need = reason[len("machine_"):]
        return (f"the change to where such tickets start (agentlib/envfit.py, the `needs:` labels) so the top cause's tickets start only "
                f"on a machine that has `{need}`, since each run stopped for want of it"), test
    if reason == friction.UNKNOWN:
        return (f"make `{step}` (scripts/work.py) write the run's reason in words the friction pass reads (agentlib/friction.py "
                "`_REASONS`), since no reason could be read for any of them"), (f"a stop of one of those example tickets, as `{step}` now "
                                                                                  "writes it, is read with its reason (agentlib/friction.py "
                                                                                  "`stop_evidence`)")
    return (f"the change to what wrote those tickets (the job or the step that filed the examples) that closes the gap `{reason}` "
            "names"), test


def _unread_action(why: str) -> tuple[str, str]:
    """(action, what its test shows) for stops on a question with no step, by why the most of them show none
    (friction.READ_WORDS; control#7147): a missing heading is the engine's gap, a failed or missing read the doctor's."""
    from . import friction
    if why == friction.NO_HEADING:
        return ("make the step that stopped the top cause's tickets write its own heading over the run's words (scripts/work.py), so "
                "the friction pass reads their step and reason, since their comments were read and none carries one"), (
                "a stop of one of those example tickets, as that step now writes it, is read with its step (agentlib/friction.py "
                "`stop_evidence`)")
    if why in (friction.UNREADABLE, friction.NOT_READ):
        return ("the change to the doctor's read of those comments (scripts/doctor.py, the friction pass's `comments_many` and the "
                "read of each place it did not answer) so the next pass reads them, since the evidence was never in hand: no heading "
                "is claimed missing"), ("the friction pass, given the comments of one of those example tickets as the read now "
                                         "returns them, reads that stop with its step (agentlib/friction.py `with_evidence`)")
    return ("the change to the doctor's collection of these stops (scripts/doctor.py, agentlib/friction.py `with_evidence`) so each "
            "line says why no step shows, since none of them says it"), ("a stop with no step, as the collection now writes it, "
                                                                         "says why (agentlib/friction.py `with_evidence`)")


# What a decline's evidence lacks, by what the doctor can tell of it (control#7147). A missing step is told apart by why
# (friction.READ_WORDS); a missing reason counts only where the step shows, since no step means no reason was read either.
DECLINE_GAP_WORDS = {
    "step:no_heading": "no step: its comments were read and none starts with a heading the engine writes",
    "step:unreadable": "no step: the doctor's read of its comments failed",
    "step:not_read": "no step: its comments were not read this run",
    "step:unsaid": "no step: its line does not say why",
    "reason": "no reason: the run's words name none the friction pass reads",
    "decline": "no decline reason: VECTOR's Unstick line has no why",
    "move": "no decline move the friction pass knows: VECTOR's Unstick line has a why, and a move the pass does not name",
}


def _no_cause_done(pattern: dict) -> str:
    """Done when of a decline ticket with no cause recorded: the ranked gaps, one action for the top gap, its test."""
    gaps = _decline_gaps(pattern.get("each") or [])
    test = _decline_gap_action(gaps[0][0])[1] if gaps else "one of those declines is read with its step, reason and decline"
    return ("The pull request of the corrective action carries the ranked breakdown of what the declines' evidence lacks (each gap, its "
            "number of tickets and up to three example tickets, most tickets first), makes one corrective action for the top gap, cites "
            "at least two of the declines it rests on (the one there is, when the top gap holds a single ticket), and adds a test that "
            f"{test}.")


def _decline_gaps(each: list[dict]) -> list[tuple[str, list[str]]]:
    """[(gap, cards)] of the declines' missing evidence, most tickets first (DECLINE_GAP_WORDS order breaks ties)."""
    from . import friction
    found: dict = {}
    for e in each:
        gaps = []
        if "step" in e["missing"]:
            gaps.append(f"step:{e.get('read') if e.get('read') in friction.READ_WORDS else friction.READ_UNSAID}")
        elif "reason" in e["missing"]:
            gaps.append("reason")
        if "decline" in e["missing"]:
            # No why, or a why with a move friction.DECLINE_WORDS does not name (friction.decline_cause): two different gaps.
            gaps.append("move" if e.get("why") else "decline")
        for gap in gaps:
            found.setdefault(gap, []).append(e["card"])
    order = list(DECLINE_GAP_WORDS)
    return sorted(((g, sorted(set(c))) for g, c in found.items()), key=lambda g: (-len(g[1]), order.index(g[0])))


def _decline_gap_action(gap: str, moves: list[str] | None = None) -> tuple[str, str]:
    """(action, what its test shows) for the top gap in the declines' evidence (control#7147): one action, the gap's own.
    `moves`: for the `move` gap, the moves those lines record."""
    if gap.startswith("step:"):
        return _unread_action(gap[len("step:"):])
    if gap == "reason":
        return ("make the step that stopped those runs write the run's reason in words the friction pass reads (agentlib/friction.py "
                "`_REASONS`), since their step shows and no reason does"), ("a stop of one of those example tickets, as the step now "
                                                                            "writes it, is read with its reason (agentlib/friction.py "
                                                                            "`stop_evidence`)")
    if gap == "move":
        # unstick.comment writes only a move of unstick.MOVES, so a why with an unknown move is a move this pass does not name.
        named = ", ".join(f"`{m}`" for m in moves or []) or "the moves those lines record"
        return (f"teach the friction pass the decline move {named} (agentlib/friction.py `DECLINE_WORDS` and `decline_cause`), "
                "since those declines' Unstick lines record VECTOR's reason and a move it does not name"), (
                "one of those example tickets' decline, as its Unstick line records it, is read with its cause (agentlib/friction.py "
                "`causes_of`)")
    return ("make VECTOR's move write its reason on its Unstick line (agentlib/unstick.py `comment`), since those declines' lines have "
            "no why"), "one of those example tickets' decline, as the move now writes it, is read with its cause (agentlib/friction.py `causes_of`)"


def _one_action(read: str, every: list[str], group: str, action: str, cite: str, test: str, *, noun: str = "tickets") -> tuple[str, str]:
    """(If accepted, Done when) of a friction ticket that is decision-ready (control#7147, as control#6943 for a hold before a
    start): read the recorded evidence of every one of `every`, a ranked breakdown by cause with example `noun`, and one
    corrective `action` for the top cause that cites the `cite` it rests on and never loosens a check; its Done when is
    that breakdown, that action and a test that `test`. Never a menu of fixes, nor a week of quiet no run can check."""
    fix = (f"1. Read {read}. The {noun}: {', '.join(every)}.\n2. Group them by cause, {group}, and write a ranked breakdown by cause: "
           f"most {noun} first, each cause with its number of {noun} and up to three example {noun} (each of them, for a cause of one "
           f"or two).\n3. Make one corrective action, for the top cause: {action}. Cite the {cite} it rests on, and never by loosening "
           f"a check or a review for what it rightly holds.")
    done = (f"The pull request of the corrective action carries the ranked breakdown by cause (each cause, its number of {noun} and "
            f"its example {noun}, most {noun} first), makes one corrective action for the top cause, cites at least two of the {cite} "
            f"it rests on (the one there is, when the top cause holds a single {noun[:-1]}), and adds a test that {test}.")
    return fix, done


def _declined_words(pattern: dict, what: str) -> tuple[str, str, str]:
    """(why, fix, evidence section) of a friction pattern of declined questions (friction.BY_CAUSE; control#7024): each
    stop's step, the run's reason and VECTOR's recorded decline, "not recorded" where the evidence is missing, and the
    causes ranked by tickets. Every stop is listed: a decline is never dropped from its own ticket."""
    from . import friction

    def step_words(step):
        return ("step: not recorded (no engine comment where it stopped starts with a heading the engine writes, or it could not be read)"
                if step == friction.UNKNOWN else f"stopped at {friction.STEP_WORDS[step]} (`{step}`)")

    def reason_words(reason):
        return ("run's reason: not recorded (its words name none the friction pass knows)" if reason == friction.UNKNOWN
                else f"for {friction.REASON_WORDS.get(reason) or friction._need_words(reason)} (`{reason}`)")

    def decline_words(decline, why=""):
        if decline == friction.UNKNOWN:
            return ("decline reason: not recorded (its Unstick line has no why)" if not why
                    else f"decline: a move the friction pass does not know, VECTOR's recorded reason: \"{why}\"")
        return f"declined: {friction.DECLINE_WORDS[decline]} (`{decline}`)" + (f", VECTOR's recorded reason: \"{why}\"" if why else "")

    each, causes = pattern.get("each") or [], pattern.get("causes") or []
    rows = [f"- {e['card']} ({e['at'].strftime('%Y-%m-%d %H:%M') if hasattr(e['at'], 'strftime') else e['at']}): {step_words(e['step'])}; "
            f"{reason_words(e['reason'])}; {decline_words(e['decline'], e['why'])}." for e in each]

    def cause_line(n, c):
        said = f" / \"{c['said']}\"" if c.get("said") else ""
        return (f"{n}. `{c['step']}` / `{c['reason']}` / `{c['decline']}`{said}: {len(c['tickets'])} ticket(s), {c['count']} time(s) "
                f"({', '.join(c['tickets'])})")
    # A cause is shown as shared only when all of it is recorded; a group with any part not recorded is unresolved evidence, apart.
    known = [c for c in causes if c.get("resolved")]
    unresolved = [c for c in causes if not c.get("resolved")]
    missing = [e["card"] for e in each if e["missing"]]
    if len(known) > 1:
        what += (f" The evidence shows {len(known)} different causes (the step each run stopped at, the reason it gave, how VECTOR "
                 "declined it and the reason VECTOR recorded), so no one fix is claimed for all of them.")
    elif known and not unresolved:
        what += " Every one has the same recorded cause."
    elif not known:
        what += " No cause could be read for any of them: part of each one's evidence is not recorded, so no cause is claimed."
    if missing:
        what += (f" For {len(missing)} of them part of the evidence is not recorded ({', '.join(dict.fromkeys(missing))}): each says "
                 "which part below, and they are listed apart from the causes.")
    evidence = ("## Evidence by ticket\n\nEach decline, oldest first: where its run stopped, the reason it gave, and the decline as "
                "VECTOR recorded it on the Unstick ledger.\n\n" + "\n".join(rows) + "\n\n")
    if known:
        evidence += ("## Causes\n\nStep / run's reason / decline / VECTOR's recorded reason, most tickets first.\n\n"
                     + "\n".join(cause_line(n, c) for n, c in enumerate(known, 1)) + "\n\n")
    if unresolved:
        evidence += ("## Unresolved evidence\n\nDeclines with part of their evidence not recorded (`unknown`), grouped by what is known; "
                     "none of these is a cause shown.\n\n" + "\n".join(cause_line(n, c) for n, c in enumerate(unresolved, 1)) + "\n\n")
    top = known[0] if known else None
    # Decision-ready (control#7147): numbered steps over every decline, the Causes above as the ranked breakdown, and one
    # action for the top cause, the one its run's recorded reason points at; never a menu of fixes.
    every = pattern.get("every") or sorted({e["card"] for e in each})
    steps = [f"1. Read the recorded evidence of every one of the {len(every)} declined tickets (Evidence by ticket, above): "
             f"{', '.join(every)}."]
    if top:
        # Unresolved declines stay apart: the one action is the top cause's, and none is asked for them (control#7147).
        steps.append("2. In the pull request, write the ranked breakdown by cause from the Causes above: most tickets first, each cause "
                     "with its number of tickets and up to three example tickets (each of them, for a cause of one or two)"
                     + ("; the declines under Unresolved evidence stay apart, never counted as a cause, and this ticket asks no action "
                        "for them." if unresolved else "."))
        action, _test = _step_action(top["step"], top["reason"])
        steps.append(f"3. Start from the top cause, `{top['step']}` / `{top['reason']}` / `{top['decline']}` ({', '.join(top['tickets'])}): "
                     f"make one corrective action, for the top cause: {action}. Cite the declines it rests on, and never by loosening "
                     "a check for tickets it rightly stops."
                     + (" Treat each other cause as its own: one fix is not claimed for all." if len(known) > 1 else ""))
    else:
        # No cause can be ranked, so the gaps in the evidence are (control#7147): most tickets first, one action for the top gap.
        gaps = _decline_gaps(each)
        ranked = "; ".join(f"{n}. {DECLINE_GAP_WORDS[gap]}: {len(cards)} ticket(s) ({', '.join(cards[:3])}"
                           f"{' and more' if len(cards) > 3 else ''})" for n, (gap, cards) in enumerate(gaps, 1))
        steps.append("2. No cause is recorded to act on yet. Every decline has part of its evidence not recorded (Unresolved evidence, "
                     f"above), so the ranked breakdown is of what is missing, most tickets first: {ranked}.")
        moves = sorted({e["move"] for e in each if e.get("move") and e["card"] in gaps[0][1]})
        action, _test = _decline_gap_action(gaps[0][0], moves)
        steps.append(f"3. Make one corrective action, for the top gap ({', '.join(gaps[0][1])}): {action}. Cite the declines it rests "
                     "on, and never by loosening a check for tickets it rightly stops.")
    fix = "\n".join(steps)
    return what, fix, evidence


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
    review-rules.yml, on the stricter path: two reviews of different families."""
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
                f"`since` today, and its record added to `evidence` (\"{record}\"). The file is on the stricter path: two reviewers of different model families approve it.\n\n"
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
                f"`since` today and this record as its evidence. The file is on the stricter path: two reviewers of different model families approve it.\n\n## If declined\n\n"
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
    """Ghost-written skills (ticket 719, agentlib/skillscan.py): the same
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


# A program's name as a stop or a refund line gives it (markers `tool=`).
_TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{0,40}")
# What fixes a missing program, for the lab's ticket.
TOOL_FIX = ("Add `{tool}` to the ghosts' shell image: lab-infra `images/agent-shell` (its Dockerfile, and `tools.json`, which the image's build "
            "checks and this doctor reads), then let the image publish and the shells roll. If no shell should have it, say in projects.yml "
            "which repositories need it so their work goes elsewhere.")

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
            # A missing program by its name (envfit.stop_tool): one ticket per
            # program, so the fix names what to add to the shell image.
            tool = stop.get("tool") if stop["need"] == "tool" and _TOOL_NAME.fullmatch(str(stop.get("tool") or "")) else ""
            groups.setdefault((stop["need"], tool), []).append(stop)
    out = []
    for (need, tool), stops in sorted(groups.items()):
        tickets = sorted({f"{s['repo']}#{s['issue']}" for s in stops})
        lacks = f"`{tool}`" if tool else envfit.words(need)
        evidence = [f"{len(tickets)} ticket(s) stopped in the last {48} h because the shell lacks {lacks}: "
                    + ", ".join(tickets[:12]) + (f" and {len(tickets) - 12} more" if len(tickets) > 12 else "") + "."]
        for stop in sorted(stops, key=lambda s: s.get("at") or "", reverse=True)[:4]:
            evidence.append(f"{stop['repo']}#{stop['issue']} at {stop.get('at')}: \"{stop.get('why') or ''}\"")
        body = ("Ghost runs stop because their machine lacks something no model can work around. The planner now holds these tickets off "
                "the shell (wait `needs-lane`), so no more runs are spent on them, until the lab has it.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence)
                + f"\n\n## What to do\n\n{TOOL_FIX.format(tool=tool) if tool else LANE_NEED_FIX[need]}\n\nThen, in the control repository's business.yml, take `{need}` out of "
                "`environment.lacks` (when it is listed) and set `environment.fixed_since` to the time the change was live: the held tickets start "
                "again by themselves.\n\n## Done when\n\nA held ticket's next run gets past the step that stopped it.")
        out.append(Finding(f"lane_needs:{need}" + (f":{tool}" if tool else ""), "lane_needs", "slow", f"the ghost lane lacks {lacks}: {len(tickets)} ticket(s) stopped on it",
                           evidence[0], evidence, "ticket" if lab_repo else "none", lab_repo, {"need": need, **({"tool": tool} if tool else {})}, body))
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
                "look (docs/shift-doctor.md, \"What GitHub costs us\"). The owner decides on the Forgejo pilot from these numbers.\n\n"
                "## The week\n\n" + "\n".join(f"- {line}" for line in evidence) +
                "\n\n## What to do\n\nCheck that the figures stand (each names its source), then put the week's line where the forge decision "
                "is weighed: the fleet plan Dossier and the retro carry it already. If one cause dominates (an outage, the pace, polling), say "
                "which engine change answers it (the event bus, ticket 727; the ledgers in the store) and hand that to a builder.\n\n"
                "## Done when\n\nThe week's figures are checked and the cause that dominated is named on this ticket.")
        out.append(Finding(f"github_cost:{week}:over", "github_cost", "slow", f"GitHub cost us {fig['total_hours']:g} h this week", said, evidence,
                           "ticket", str(github.get("control_repo") or ""), {"week": week, "over": True}, body,
                           ticket_title=f"GitHub cost us {fig['total_hours']:g} hours in the week of {day}", lane="coordinator", kind="ops"))
    return out


def check_github_spend(github: dict, lab: dict | None = None) -> list[Finding]:
    """Who spent GitHub's hourly allowances in the last hour
    (agentlib/ghspend.py; docs/shift-doctor.md, "GitHub spend by consumer"):
    one report-only finding, its key the day, so its summary is rewritten
    every run in the doctor's issue. The runs' jobs that reported nothing
    (a run still going, one from before the ledger) are not in it."""
    from . import ghspend
    spend = github.get("github_spend")
    taken = parse_time(github.get("taken_at"))
    if not isinstance(spend, dict) or not isinstance(spend.get("budgets"), dict) or taken is None:
        return []
    budgets = {}
    for text, row in spend["budgets"].items():
        key = ghspend.key_of(text)
        if key is not None and isinstance(row, dict) and isinstance(row.get("by"), dict):
            budgets[key] = {"counted": int(row.get("counted") or 0), "free": int(row.get("free") or 0), "runs": int(row.get("runs") or 0),
                                   "by": {str(who): int(count) for who, count in row["by"].items() if isinstance(count, int)}}
    evidence = ghspend.summary(budgets) or ["No run wrote down any GitHub calls in the last hour."]
    return [Finding(f"github_spend:{taken.strftime('%Y-%m-%d')}", "github_spend", "info", "Who spent GitHub's allowances in the last hour",
                    evidence[0], evidence, "none", "", {"day": taken.strftime("%Y-%m-%d")})]


CHECKS = (("lanes", check_lanes), ("stuck", check_stuck), ("flakes", check_flakes), ("stranded", check_stranded), ("stranded_runs", check_stranded_runs), ("passed_over", check_passed_over), ("mcp_cache", check_mcp_cache), ("act_unknown", check_act_unknown), ("repo_cache", check_repo_cache), ("desk_seat", check_desk_seat), ("pins", check_pins),
          ("argo", check_argo), ("outages", check_outages), ("core_services", check_core_services), ("forge_branches", check_forge_branches), ("lab_read", check_lab_read), ("tags", check_tags), ("channel", check_channel), ("egress", check_egress), ("forge", check_forge), ("forge_writes", check_forge_writes), ("forge_refused", check_forge_refused), ("forge_unknown", check_forge_unknown), ("forge_runners", check_forge_runners), ("control_server", check_control_server),
          ("failed_workloads", check_failed_workloads), ("failed_runners", check_failed_runners), ("listeners", check_listeners), ("stopped_pods", check_stopped_pods), ("prometheus_ingest", check_prometheus_ingest), ("prometheus_backup", check_prometheus_backup), ("credentials", check_credentials), ("workflows", check_workflows), ("mirrors", check_mirrors),
          ("arch", check_arch), ("media", check_media), ("spend", check_spend), ("ci_gap", check_ci_gap), ("shell_tools", check_shell_tools), ("silent_schedules", check_silent_schedules),
          ("unpublished", check_unpublished), ("paid_runners", check_paid_runners), ("paid_runner_budget", check_paid_runner_budget), ("same_family", check_same_family), ("lead_lane", check_lead_lane), ("failing_schedules", check_failing_schedules),
          ("sandbox", check_sandbox), ("copilot", partial(check_copilot, all_thresholds=True)), ("gemini_budget", check_gemini_budget), ("no_checks", check_no_checks), ("unproven_main", check_unproven_main), ("watchdog", check_watchdog), ("runner_deaths", check_runner_deaths), ("ghost_runs", check_ghost_runs), ("idle_fleet", check_idle_fleet), ("plan_incremental", check_plan_incremental), ("plane_direct", check_plane_direct), ("merge_queue_next", check_merge_queue_next),
          ("friction", check_friction), ("skill_blocks", check_skill_blocks), ("decision_records", check_decision_records), ("lane_needs", check_lane_needs), ("review_rules", check_review_rules), ("gcp", check_gcp), ("github_cost", check_github_cost), ("github_spend", check_github_spend), ("skill_use", check_skill_use), ("house_rules", check_house_rules),
          ("tick_gaps", check_tick_gaps), ("heartbeat_failing", check_heartbeat_failing), ("status_stale", check_status_stale), ("planner_stopped", check_planner_stopped), ("broker_restarts", check_broker_restarts), ("infra_holds", check_infra_holds), ("signed_out", check_signed_out),
          ("cards_waiting_on_nobody", check_cards_waiting_on_nobody), ("cards_sweep", check_cards_sweep), ("cards_read", check_cards_read), ("stalled_pulls", check_stalled_pulls),
          ("silent_waits", check_silent_waits), ("ghosts_tool", check_ghosts_tool), ("loop_guard", check_loop_guard), ("nameless_ghosts", check_nameless_ghosts), ("carried_on", check_carried_on),
          ("held_too_long", check_held_too_long),
          ("work_flowing", check_work_flowing), ("improving", check_improving), ("shipping_stuck", check_shipping_stuck), ("yield_day", check_yield_day), ("desk_check", check_desk_check), ("desk_calls", check_desk_calls), ("schedule_filing", check_schedule_filing),
          ("report_work", check_report_work), ("owner_list", check_owner_list), ("unfiled_tickets", check_unfiled_tickets), ("lead_backlog", check_lead_backlog), ("lead_seen", check_lead_seen), ("plan_allowance", check_plan_allowance), ("forge_room", check_forge_room), ("tracker_lanes", check_tracker_lanes), ("idle_ghost", check_idle_ghost), ("plane_webhooks", check_plane_webhooks), ("lost_runs", check_lost_runs), ("git_mirror", check_git_mirror), ("missing_blockers", check_missing_blockers))
CHECKS += (("unplaced_runners", check_unplaced_runners),)
CHECKS += (("store_answer_size", check_store_answer_size),)
CHECKS += (("ticket_lists", check_ticket_lists),)
CHECKS += (("events_aside", check_events_aside),)
CHECKS += (("search_index", check_search_index),)
CHECKS += (("session_starts", check_session_starts),)
CHECKS += (("ledger_copies", check_ledger_copies),)
CHECKS += (("create_cap", check_create_cap),)
CHECKS += (("plane_reads", check_plane_reads),)
CHECKS += (("forge_claims", check_forge_claims),)
CHECKS += (("homes", check_homes),)
CHECKS += (("project_ids", check_project_ids),)
CHECKS += (("run_chain", check_run_chain),)
CHECKS += (("tick_switch", check_tick_switch),)
CHECKS += (("stopped_cards", check_stopped_cards),)
CHECKS += (("gpu_render", check_gpu_render),)
CHECKS += (("builder_lane", check_builder_lane),)
CHECKS += (("untold_tickets", check_untold_tickets),)
CHECKS += (("gated_waiting", check_gated_waiting),)
CHECKS += (("release_stalled", check_release_stalled),)
CHECKS += (("queued_again", check_queued_again),)
# On its own line, as store_answer_size: additions at the lists' ends do not meet.
CHECKS += (("owner_answers", check_owner_answers),)
CHECKS += (("answers_unmoved", check_answers_unmoved),)
CHECKS += (("early_deaths", check_early_deaths),)
CHECKS += (("same_error", check_same_error),)
CHECKS += (("orders_unheard", check_orders_unheard),)
CHECKS += (("clock_ahead", check_clock_ahead),)
CHECKS += (("tick_duration", check_tick_duration),)
CHECKS += (("updates_refused", check_updates_refused),)
CHECKS += (("github_documents", check_github_documents),)
CHECKS += (("lists_cut", check_lists_cut),)
CHECKS += (("writers_silent", check_writers_silent),)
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
    # What is not known on the forge is said whichever checks were asked for (`forge_unknown`).
    if github.get("forge_unknown"):
        wanted = [*wanted, "forge_unknown"]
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


# ------------------------------------------------- tickets close when fixed

# A finding's ticket closes itself once its check has passed again on this
# many of the doctor's runs in a row (docs/shift-doctor.md, "Tickets close
# when fixed"): two, so a check that flaps does not open and close the same
# ticket every hour. A run where the check did not run, broke, or could not
# see what it needs (the lab, for LAB_CHECKS) neither counts nor resets.
CLOSE_AFTER_PASSES = 2
# A cleared finding whose check never passes cleanly again (a lab that stays
# unread) is let go after this many days: its ticket stays open, as before.
CLEARING_DAYS = 30
MAX_CLEARING = 200
# The checks that read the lab's numbers (their `lab` argument): with the lab
# unread, their silence proves nothing. tests/test_doctor_close_when_fixed.py
# holds this equal to the functions that read it.
LAB_CHECKS = ("forge_branches", "merge_queue_next", "runner_deaths", "lanes", "stuck", "flakes", "pins", "argo", "outages", "core_services", "egress", "forge", "forge_runners", "control_server", "failed_workloads", "failed_runners", "listeners", "stopped_pods",
              "prometheus_ingest", "prometheus_backup", "credentials", "spend", "copilot", "gemini_budget", "gcp", "silent_waits", "desk_check", "desk_calls",
              "plane_webhooks", "git_mirror")
LAB_CHECKS += ("store_answer_size",)
LAB_CHECKS += ("ticket_lists",)
LAB_CHECKS += ("events_aside",)
LAB_CHECKS += ("search_index",)
LAB_CHECKS += ("session_starts",)
LAB_CHECKS += ("create_cap",)
LAB_CHECKS += ("plane_reads",)
LAB_CHECKS += ("forge_claims",)
LAB_CHECKS += ("homes",)
LAB_CHECKS += ("run_chain",)
LAB_CHECKS += ("tick_switch",)
LAB_CHECKS += ("unplaced_runners",)
LAB_CHECKS += ("gpu_render",)
LAB_CHECKS += ("plan_pace",)
CHECKS += (("plan_pace", check_plan_pace),)   # on its own line, where no other new check meets it
LAB_CHECKS += ("routing_evidence",)   # what a week cost (agentlib/routingcost.py)
# Checks whose silence proves nothing unless their data was read this run:
# the check -> its key in the collection (a list when read, None when not).
DATA_CHECKS = {"shell_tools": "shell_tools", "passed_over": "required_checks"}
CHECKS += (("desk_service", check_desk_service),)   # away from the lists' ends, where new checks meet
CHECKS += (("logs_lost", check_logs_lost),)
# Keep this baseline fixed. Append new registrations after it.
LEGACY_CHECKS = frozenset(name for name, _ in CHECKS)
CHECKS += (("routing_evidence", check_routing_evidence),)
CHECKS += (("merge_queue_workflows", check_merge_queue_workflows), ("merge_queue_unread", check_merge_queue_unread))
CONTROL_REPO_CHECKS += ("routing_evidence",)
CONTROL_REPO_CHECKS += ("merge_queue_workflows", "merge_queue_unread")
# A Claude account with no usage reading: its silence proves nothing with the feed unread.
CHECKS += (("account_usage", check_account_usage),)
CONTROL_REPO_CHECKS += ("account_usage",)
DATA_CHECKS["account_usage"] = "account_usage"
DATA_CHECKS["same_error"] = "same_errors"
DATA_CHECKS["session_starts"] = "starts_written"
LAB_CHECKS += ("desk_service",)
LAB_CHECKS += ("logs_lost",)
# The paid runners' budget reads which lab nodes are Ready (its allowance ends when one joins):
# it runs without the lab all the same; only its silence then proves nothing.
LAB_CHECKS += ("paid_runner_budget",)
LAB_CHECKS += ("merge_queue_workflows", "merge_queue_unread")
# Checks that read `lab` only to say it is missing, or only to add to what they find
# without it (`infra_holds`: a held shell set's runner health, "unknown" unread): they run,
# and pass, while it is unread.
LAB_BLIND_CHECKS = ("lab_read", "infra_holds")
_BROKE = re.compile(r"\Acheck `([A-Za-z0-9_]+)` failed")
_LAB_UNREAD = ("the lab's numbers", "lab queries")
_CLOSING_ACTIONS = ("ticket", "pr")


def checks_that_ran(github: dict, lab: dict | None, problems: list) -> set:
    """The checks whose silence this run means "nothing wrong": run (the
    schedule's `checks`, or every check but the opt-in ones), not broken on
    odd data, given all it asked GitHub for, and, for a check that reads the lab, with the lab's numbers
    all answered."""
    names = {name for name, _ in CHECKS}
    wanted = set(github.get("checks") or [n for n in names if n not in OPT_IN]) & names
    broke = {m.group(1) for m in (_BROKE.match(str(p)) for p in problems or ()) if m}
    lab_ok = (isinstance(lab, dict) and isinstance(lab.get("results"), dict) and bool(lab["results"])
              and not any(str(p).startswith(_LAB_UNREAD) for p in problems or ()))
    unread = {n for n, key in DATA_CHECKS.items() if not isinstance(github.get(key), list)}
    # A check one of whose reads failed, or that read nothing for a repository on the lab forge (scripts/doctor.py
    # `Collector.unproven`, `said`): what it didn't find may be in what it didn't see.
    unread |= {str(n) for n in github.get("unread_checks") or [] if isinstance(n, str)}
    if isinstance(lab, dict) and "run_chain" in lab and lab["run_chain"] is None:
        unread.add("run_chain")
    # An optional query: a lab that does not answer it yet has proved nothing about the router's names.
    if router_served(lab) is None:
        unread.add("router_names")
    if node_settings_compared(github, lab) is None:
        unread.add("node_settings")
    return {n for n in wanted if n not in broke and n not in unread and (lab_ok or n not in LAB_CHECKS)}


# The findings made from a repository's run list, `<kind>:<repository>:...`: a run's (its id last), or a workflow's.
_OF_A_RUN = ("flakes", "preempted")
_OF_A_WORKFLOW = ("unpublished", "publish-time", "publish-waits", "workflows")


def beyond_cut(github: dict, key: str, entry: dict, now: datetime) -> bool:
    """Is the finding `key` about something a list cut short left out
    (scripts/doctor.py `Collector.beyond`)? Its silence is then no answer,
    and only its: the check's other findings were read."""
    beyond = github.get("beyond") if isinstance(github.get("beyond"), dict) else {}
    if key in (beyond.get("keys") or ()) or key in (github.get("node_settings_unproven") or ()):
        return True
    kind, _, rest = str(key).partition(":")
    if kind == "red_default":
        # Gone from the list because it passes, or because no run of it is in the window (a workflow that runs once a week)?
        return key not in (github.get("default_green") or ())
    repo, _, last = rest.partition(":")
    oldest = (beyond.get("runs") or {}).get(repo)
    gone = parse_time(entry.get("gone_at"))
    # A run is in the list for a day, so after a day the finding is gone for that reason and no longer for the cut.
    if isinstance(oldest, int) and gone and now - gone < timedelta(hours=float(github.get("window_hours") or 24)):
        if kind in _OF_A_RUN:
            return last.isdigit() and int(last) < oldest
        if kind in _OF_A_WORKFLOW:
            return not any(isinstance(p, dict) and p.get("repo") == repo and (p.get("path") or p.get("workflow")) == last for p in github.get("published") or [])
    jobs = beyond.get("jobs")
    if isinstance(jobs, dict) and kind in ("lanes", "stuck", "passed_over"):
        since = parse_time(jobs.get("unfinished_since"))
        waited = minutes(since, now) if since else 0.0
        labels = set(rest.split("+"))
        read = sum(1 for job in github.get("jobs") or [] if isinstance(job, dict) and labels <= set(job.get("labels") or []))
        if kind == "stuck":
            return waited > STUCK_CI_MINUTES
        return read < LANE_MIN_JOBS or (kind == "passed_over" and waited >= PASSED_OVER_MINUTES)
    return False


def _check_of(key: str, entry: dict) -> str:
    """The check a state entry came from: its `check`, or (entries written
    before it was kept) the key's first part when that names a check."""
    check = str(entry.get("check") or "")
    if check:
        return check
    head = str(key).split(":", 1)[0]
    return head if head in {name for name, _ in CHECKS} else ""


# Checks that tell of what is past or of a plan's month (credits used, a merge without its review, a failed release): said
# once. No work makes them pass, so a closed ticket of theirs stays closed (schedule.py `filed_again`; stillfound.py).
NOTICES = frozenset({"copilot", "plan_pace", "same_family", "tags"})


def times_again(entry: dict) -> int:
    """How often this finding was filed again after its ticket was closed (schedule.py `filed_again`)."""
    times = entry.get("again")
    return times if isinstance(times, int) and not isinstance(times, bool) and times > 0 else 0


def pass_count(entry: dict) -> int:
    """How many runs in a row a cleared finding's check has passed, as its
    state entry keeps it. The state is JSON read back from an issue's body, so
    anything that is not a whole number above 0 (text, a float, true, a list)
    counts none: the count starts again, and never raises or closes a ticket early."""
    passes = entry.get("passes") if isinstance(entry, dict) else None
    return passes if isinstance(passes, int) and not isinstance(passes, bool) and passes > 0 else 0


def track_clearing(previous: dict, state: dict, findings: list, ran: set, now: datetime, github: dict | None = None) -> None:
    """The next state's `clearing`: each finding with an open ticket that is
    no longer found, with how many runs in a row its check has passed since
    ({key: {ticket, title, check, repo, fingerprint, gone_at, passes,
    passed_at}}). A finding that comes back with the same facts takes its
    ticket back (no second ticket); with other facts it is filed anew, as
    before, but for one whose ticket is in the tracker, which gets the new
    facts as a comment (schedule.py `plan_doctor`). A lane's egress finding
    of a day (`egress:<lane>:<day>`) counts no pass during its own day, and neither does one a cut list left out
    (`beyond_cut`). CLOSE_AFTER_PASSES passes: `due_to_close` names it, and the file
    job closes the ticket and drops the entry."""
    old = (previous or {}).get("findings") or {}
    before = (previous or {}).get("clearing") or {}
    found = {f.key: f for f in findings}
    current = state.setdefault("findings", {})
    out = {}
    snapshot = now.replace(microsecond=0)
    for key, entry in list(before.items()) + [(k, None) for k in old if k not in before]:
        if entry is None:
            held = old.get(key)
            if (not isinstance(held, dict) or not held.get("ticket") or key in found or key in current
                    or held.get("action") not in _CLOSING_ACTIONS and _check_of(key, held) != "red_default"):       # (its ticket stays while its newest run is tried again)
                continue
            after = parse_time(held.get("last_seen"))
            entry = {"ticket": held["ticket"], "title": str(held.get("title") or "")[:200], "check": _check_of(key, held), "repo": held.get("repo") or "",
                     "fingerprint": held.get("fingerprint") or "", **({"again": times_again(held)} if times_again(held) else {}), "gone_at": iso(max(snapshot, after) if after else snapshot), "passes": 0}
        elif not isinstance(entry, dict) or not entry.get("ticket"):
            continue
        else:
            entry = dict(entry)
            after = parse_time(entry.get("passed_at")) or parse_time(entry.get("gone_at"))
        if key in found:
            # Back with the same facts; or with new ones on a ticket in the
            # tracker, which takes them as a comment (schedule.py `plan_doctor`).
            same = found[key].fingerprint == entry.get("fingerprint") or str(entry.get("ticket") or "").startswith("tracker:")
            if same and key in current and not current[key].get("ticket"):
                current[key].update({"ticket": entry["ticket"], **({"again": times_again(entry)} if times_again(entry) else {})})
            continue
        gone = parse_time(entry.get("gone_at")) or now
        if now - gone > timedelta(days=CLEARING_DAYS):
            continue
        # A lane's egress finding of a day stays open while its day lasts: an
        # hour with no refusal is not the day passing (check_egress).
        same_day = egress_day_of(key) == now.astimezone(timezone.utc).date().isoformat()
        if entry.get("check") in ran and not same_day and not beyond_cut(github or {}, key, entry, now) and (after is None or snapshot > after):
            entry["passes"] = pass_count(entry) + 1
            entry["passed_at"] = iso(now)
        out[key] = entry
    if out:
        state["clearing"] = dict(sorted(out.items(), key=lambda kv: kv[1].get("gone_at") or "")[-MAX_CLEARING:])
    else:
        state.pop("clearing", None)


def due_to_close(state: dict) -> list[dict]:
    """The cleared findings whose ticket closes now: [{key, ticket, title,
    check, repo, passes, gone_at, passed_at}], oldest first."""
    due = []
    for key, entry in ((state or {}).get("clearing") or {}).items():
        if isinstance(entry, dict) and entry.get("ticket") and pass_count(entry) >= CLOSE_AFTER_PASSES:
            due.append({"key": key, **entry})
    return sorted(due, key=lambda d: (d.get("gone_at") or "", d["key"]))


# --------------------------------------------------------------------- state

STATE_START = "<!-- shift-doctor-state"
STATE_END = "shift-doctor-state -->"


# A state block is never more than this unpacked (it was 66 KB on 2026-12-17).
MAX_STATE_BYTES = 4 * 1024 * 1024


def pack_state(state: dict) -> str:
    """The state block's text: the state's JSON, compressed. 2026-12-17: the
    plain JSON was 70,000 of the issue's 106,122 characters; packed it is
    about 20,000."""
    raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return json.dumps({"schema": 1, "packed": base64.b64encode(zlib.compress(raw, 9)).decode("ascii")})


def read_state(body: str) -> dict:
    """The state block of the `Shift doctor` issue. Anything unreadable is an
    empty state: the worst a broken block does is report everything again."""
    text = body or ""
    start, end = text.find(STATE_START), text.find(STATE_END)
    if start == -1 or end == -1 or end < start:
        return {}
    try:
        data = json.loads(text[start + len(STATE_START):end])
        if isinstance(data, dict) and isinstance(data.get("packed"), str):
            data = json.loads(zlib.decompressobj().decompress(base64.b64decode(data["packed"], validate=True), MAX_STATE_BYTES))
    except (ValueError, zlib.error, RecursionError):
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
    reading = {"used": int(round(used)), "limit": allowance, "month": month, "as_of": iso(now)}
    # Each company's part (its keys' alias), for the digest's Copilot line:
    # only for a plan shared with another business (`copilot.shared_with`);
    # a plan of one business's alone is its total, and the reading is as before.
    if copilot_sharers(plan):
        reading["parts"] = copilot_parts(plan, series)
    return {"copilot": reading}


def copilot_lines(plans: dict | None) -> list[str]:
    """The digest's Copilot line (docs/copilot.md): the shared plan's month
    through the gateway, and each company's part, from the doctor's
    `plans.copilot`. [] without a reading."""
    copilot = (plans or {}).get("copilot") if isinstance(plans, dict) else None
    if not isinstance(copilot, dict) or not isinstance(copilot.get("used"), int) or not isinstance(copilot.get("limit"), int) or copilot["limit"] <= 0:
        return []
    used, limit = copilot["used"], copilot["limit"]
    lines = ["### Copilot plan", "",
             f"- {copilot.get('month')}: about {used:,} of {limit:,} credits ({used * 100 // limit}%) through the lab's gateway, an estimate "
             f"(as of {copilot.get('as_of')}; the owner's editor use is not in it)."]
    parts = copilot.get("parts")
    if isinstance(parts, dict) and parts:
        named = [f"{name} about {value:,}" for name, value in parts.items() if name != "other" and isinstance(value, int)]
        if isinstance(parts.get("other"), int):
            named.append(f"other keys about {parts['other']:,}")
        lines.append("- Each company's part: " + "; ".join(named) + ".")
    return lines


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
                 "title": finding.title[:200], "action": finding.action, "repo": finding.repo, "check": finding.check,
                 # Its level, for the session step: a `block` finding that stands goes to the founders' channel (agentlib/alertevents.py).
                 "severity": finding.severity}
        if before and before.get("ticket"):
            entry["ticket"] = before["ticket"]
        if ticketed and finding.key in ticketed:
            entry["ticket"] = ticketed[finding.key]
        current[finding.key] = entry
        if before is None:
            changes["new"].append(finding)
        elif before.get("fingerprint") != finding.fingerprint:
            changes["changed"].append(finding)
    # Keep filed shared-plan notices through gaps or dips in the gateway
    # readings so the ticket planner can still deduplicate them this month.
    month = now.astimezone(timezone.utc).strftime("%Y-%m")
    for share in ("share50", "share80"):
        key = f"copilot:{month}:{share}"
        entry = old.get(key)
        if key not in current and isinstance(entry, dict) and entry.get("ticket"):
            current[key] = entry
    changes["cleared"] = sorted(k for k in old if k not in current)
    kept = recent_preempted(previous, now)
    state = {"schema": 1, "updated_at": iso(now), "findings": current, "findings_digest": findings_digest(findings)}
    renewals = check_renewals(previous or {}, findings, now)
    if renewals:
        state["check_renewals"] = renewals
    # Kept from run to run: when the last write-up was made (`write_up_due`),
    # and when each schedule was first seen (`check_silent_schedules`).
    for name in ("written_at", "schedules_seen", "cards_seen", "held_seen", "lead_lane_seen", "workflow_cache", "skill_cache", "github_cost", "proven_main", "doc_sizes", "forge_branches_seen",
                 "improving_seen"):
        if (previous or {}).get(name):
            state[name] = previous[name]
    if kept:
        state["preempted_reruns"] = kept
    again = recent_retriggered(previous, now)
    if again:
        state["retriggered"] = again
    return state, changes


def check_renewals(previous: dict, findings: list[Finding], now: datetime) -> dict:
    """Record new registrations even when they produce no findings yet."""
    entries = (previous.get("check_renewals") or {}).copy()
    day = now.astimezone(timezone.utc).date()
    fired = {finding.check for finding in findings}
    new_snapshot = previous.get("updated_at") != iso(now)
    for name, _ in CHECKS:
        if name in LEGACY_CHECKS:
            continue
        entry = entries.get(name, {"added_on": day.isoformat(), "renew_by": (day + timedelta(days=30)).isoformat(), "fire_count": 0})
        if name in fired and new_snapshot:
            entry = {**entry, "fire_count": entry["fire_count"] + 1}
        entries[name] = entry
    return entries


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

_ACTION_WORDS = {"rerun": "rerun its failed jobs once", "cancel": "cancel the stranded run (at its branch's head, re-run it once)", "rearm": "switch the workflow back on", "pr": "a ticket that starts a ghost on the pull request", "ticket": "a ticket for a person",
                 "dispatch": "start the repository's re-shoot workflow", "open_pr": "open the re-shoot pull request", "none": "report only"}


def _finding_md(finding: Finding, done: str = "") -> str:
    lines = [f"**{finding.title}** ({finding.check}, {finding.severity}; action: {_ACTION_WORDS.get(finding.action, finding.action)})"]
    lines += [f"  - {line}" for line in finding.evidence]
    if done:
        lines.append(f"  - {done}")
    return "- " + "\n".join(lines)


def _unconfirmed_recovery(keys: list[str]) -> str:
    return "Recovery unconfirmed: " + ", ".join(f"`{key}`" for key in keys) + "."


FLOW_STEP_WORDS = {"review": "review", "merge": "merge", "pin": "lab pin", "roll": "roll-out", "publish": "publish", "check": "Done-when check"}


def _flow_ticket(entry: dict) -> str:
    where = f"{entry.get('repo')}#{entry.get('issue')}" if entry.get("issue") else f"{entry.get('repo')} pull request #{entry.get('pr')}"
    return f"[{where}]({entry['url']})" if str(entry.get("url") or "").startswith("https://") else where


def _refused_days(flow: dict) -> list:
    """The days of `starts_refused` (scripts/doctor.py) that had any."""
    return [d for d in flow.get("starts_refused") or [] if isinstance(d, dict) and d.get("day") and isinstance(d.get("causes"), dict) and d["causes"]]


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
    lines += [f"- {day['day']}: planned but refused at the last step: {refusedstarts.words(day['causes'])}" for day in _refused_days(flow)]
    week = flow.get("seven_days") or {}
    lines.append(f"- 7 days: {week.get('worked_on', '?')} worked on, "
                 f"{week.get('fully_done') if week.get('fully_done') is not None else 'unknown how many'} fully done")
    if review_waiting(flow):
        lines.append(f"- {review_waiting(flow)}")
    if not flow.get("shipping_known"):
        lines.append("- The plan said nothing of where merged changes stand (no Shipping), so nothing is called fully done.")
    counts, middle = flow.get("middle_counts") or {}, flow.get("middle") or {}
    stuck = [(step, int(counts.get(step) or 0), middle.get(step) or []) for step in FLOW_STEP_WORDS if int(counts.get(step) or 0)]
    lines += ["", "The middle, by step:" if stuck else "Nothing waits in the middle (review, merge, pin, roll-out, publish, check)."]
    for step, count, entries in stuck:
        shown = ", ".join(_flow_ticket(e) for e in entries if isinstance(e, dict))
        lines.append(f"- {FLOW_STEP_WORDS[step]}: {count}" + (f": {shown}" if shown else "") + (" (and more)" if count > len(entries) else ""))
    return lines


def review_waiting(flow: dict) -> str:
    """How many finished changes wait for a reviewer because the reviewers'
    plans are spent, and until when (the feed's `review_waiting`); '' for none."""
    found = flow.get("review_waiting")
    if not isinstance(found, dict) or type(found.get("count")) is not int or found["count"] < 1:
        return ""
    count = found["count"]
    return f"{count} finished change{'s wait' if count != 1 else ' waits'} for a reviewer, whose plans are spent, until {str(found.get('until') or 'an unknown time')[:20]}"


def flow_summary(flow: dict | None) -> str:
    """One sentence of it for the issue and the session report, or ''."""
    if not isinstance(flow, dict) or not isinstance(flow.get("days"), list) or not flow["days"]:
        return ""
    today = flow["days"][-1] if isinstance(flow["days"][-1], dict) else {}
    for day in _refused_days(flow):
        if day["day"] == today.get("day"):
            return f"Planned today but refused at the last step: {refusedstarts.words(day['causes'])}. {flow_summary(dict(flow, starts_refused=[]))}"
    counts = flow.get("middle_counts") or {}
    middle = ", ".join(f"{FLOW_STEP_WORDS[s]} {int(counts.get(s) or 0)}" for s in FLOW_STEP_WORDS if int(counts.get(s) or 0))
    done = today.get("fully_done")
    return (f"Today {today.get('worked_on') if today.get('worked_on') is not None else '?'} worked on, "
            f"{done if done is not None else 'unknown how many'} fully done" + (f"; waiting in the middle: {middle}." if middle else ".")
            + (f" {review_waiting(flow)}." if review_waiting(flow) else ""))


# ------------------------------------------------- corrections on one check

# ticket 2413: two of the doctor's own corrections that act on the same
# automated check may interfere (a flake's rerun and a stopped runner's
# re-run of one run, two dispatches of one workflow). The receipt names each
# such group under this heading, report only: a shared target is possible
# interference, not proof of a conflict, and every correction goes ahead as
# its check decided.
OVERLAP_HEADING = "### Corrections that target the same check (report only)"


def correction_target(finding: Finding) -> str:
    """The exact automated check a pending correction acts on, or '' for a
    finding that is no correction of a check (a ticket, a pull request to
    open, report only): a run (`rerun`, `cancel`: its repository and run
    id), a commit's checks (a `no_checks` retrigger: its repository and
    commit), a workflow (`dispatch`: its repository, file and ref; `rearm`:
    the control repository's workflow file)."""
    action = finding.action
    if action in ("rerun", "cancel"):
        rerun = finding.rerun if isinstance(finding.rerun, dict) else {}
        repo = str(rerun.get("repo") or finding.repo or "")
        if rerun.get("retrigger"):
            # The whole commit: two commits that share a short prefix are two checks.
            sha = str(rerun.get("sha") or "")
            return f"the checks of {repo} commit {sha}" if repo and re.fullmatch(r"[0-9a-f]{40}", sha) else ""
        run_id = rerun.get("run_id")
        if repo and type(run_id) is int:
            return f"{repo} run {run_id}"
        return ""
    if action == "dispatch":
        dispatch = finding.dispatch if isinstance(finding.dispatch, dict) else {}
        if dispatch.get("repo") and dispatch.get("workflow"):
            return f"{dispatch['repo']} workflow {dispatch['workflow']} on {dispatch.get('ref') or 'its default branch'}"
        return ""
    if action == "rearm":
        rearm = finding.rearm if isinstance(finding.rearm, dict) else {}
        path = str(rearm.get("path") or "")
        return f"{finding.repo} workflow {path} (switched off)" if finding.repo and path else ""
    return ""


def correction_overlaps(findings: list[Finding]) -> list[dict]:
    """The pending corrections grouped by the exact check they target, only
    the groups of two or more: [{target, keys}], in the findings' order. A
    correction whose target cannot be named exactly is never grouped."""
    groups: dict[str, list[str]] = {}
    for finding in findings:
        target = correction_target(finding)
        if target:
            groups.setdefault(target, []).append(finding.key)
    return [{"target": target, "keys": keys} for target, keys in groups.items() if len(keys) > 1]


def overlap_lines(findings: list[Finding]) -> list[str]:
    """The receipt's report-only section on corrections that share a check,
    or [] when none do."""
    groups = correction_overlaps(findings)
    if not groups:
        return []
    lines = [OVERLAP_HEADING, "",
             f"{len(groups)} check(s) have more than one correction. Possible interference, not proof of a conflict: "
             "each correction still goes ahead as listed above."]
    for group in groups:
        # A commit is grouped by its whole SHA and shown by its first 12 characters.
        shown = re.sub(r"\b([0-9a-f]{12})[0-9a-f]{28}\b", r"\1", group["target"]).replace("`", "")
        lines.append(f"- {shown}: " + ", ".join(f"`{key}`" for key in group["keys"]))
    return lines


def receipt_overlaps(text: str) -> list[list[str]]:
    """The groups a rendered receipt's overlap section names, each as its
    findings' keys. The section starts at the line that is the heading alone
    (a finding or a problem line that mentions it is not the section) and
    ends at the next heading."""
    groups, inside = [], False
    for line in (text or "").splitlines():
        if line.strip() == OVERLAP_HEADING:
            inside = True
            continue
        if inside and line.startswith("#"):
            break
        if inside and line.startswith("- "):
            keys = re.findall(r"`([^`]+)`", line.split(": ", 1)[1] if ": " in line else "")
            if keys:
                groups.append(keys)
    return groups


def render_receipt(findings: list[Finding], mode: str, outcomes: dict, problems: list[str], changes: dict | None = None, flow: dict | None = None,
                   plans: dict | None = None, *, warn_overlaps: bool = True) -> str:
    """The run's receipt: every finding with its evidence and what was done
    about it (or, observing, what would be); then the corrections that
    target the same check (`overlap_lines`, report only; `warn_overlaps`
    False renders the receipt as it was before them, for the replay); then,
    from the tick's feed, worked on -> fully done (`flow_lines`); then the
    Copilot plan's month and each company's part (`copilot_lines`, from the
    state's `plans`)."""
    tail = []
    for part in ((overlap_lines(findings) if warn_overlaps else []), flow_lines(flow), copilot_lines(plans)):
        if part:
            tail += ([""] if tail else []) + part
    tail = ("\n" + "\n".join(tail) + "\n") if tail else ""
    return _receipt(findings, mode, outcomes, problems, changes) + tail


def _receipt(findings: list[Finding], mode: str, outcomes: dict, problems: list[str], changes: dict | None = None) -> str:
    head = f"## Shift doctor: {len(findings)} finding(s), mode `{mode}`\n"
    if stalled_count(findings):
        head += f"\n{stalled_count(findings)}\n"
    if changes is not None:
        head += f"\nNew {len(changes['new'])}, changed {len(changes['changed'])}, no longer detected {len(changes['cleared'])}.\n"
    if problems:
        head += "\n**Could not read:**\n" + "\n".join(f"- {p}" for p in problems) + "\n"
    body = [_finding_md(f, outcomes.get(f.key, "")) for f in findings] or ["Nothing slows or blocks delivery right now."]
    if changes is not None and changes["cleared"]:
        body.extend(["", _unconfirmed_recovery(changes["cleared"])])
    return head + "\n" + "\n".join(body) + "\n"


# The drawn part of the doctor's issue, at most: the state block is what the
# next run needs, and every finding is in the run's own report.
ISSUE_PICTURE_CHARS = 8000


def render_issue(state: dict, findings: list[Finding], mode: str, run_url: str, problems: list[str], flow: dict | None = None) -> str:
    entries = state.get("findings") or {}
    lines = ["The shift doctor's open findings, rewritten every run (docs/shift-doctor.md). Mode: "
             f"`{mode}`." + (f" [Latest run]({run_url})" if run_url else ""), ""]
    if flow_summary(flow):
        lines += [f"Worked on → fully done: {flow_summary(flow)}", ""]
    if problems:
        lines += ["Could not read: " + "; ".join(problems)[:2000], ""]
    if not findings:
        lines.append("Nothing slows or blocks delivery right now.")
    elif stalled_count(findings):
        lines += [stalled_count(findings), ""]
    used, shown = sum(len(line) + 1 for line in lines), 0
    for finding in findings:
        entry = entries.get(finding.key) or {}
        ticket = entry.get("ticket")
        line = (f"- **{finding.title}**: {finding.summary} (since {entry.get('first_seen', '?')}"
                + (f"; ticket {ticket}" if ticket else "") + ")")
        if used + len(line) > ISSUE_PICTURE_CHARS:
            break
        lines.append(line)
        used, shown = used + len(line) + 1, shown + 1
    if len(findings) > shown:
        lines.append(f"- and {len(findings) - shown} more: the latest run's report lists every one.")
    return "\n".join(lines) + f"\n\n{STATE_START}\n{pack_state(state)}\n{STATE_END}\n"


# At most this many notes from the shift doctor to the ghosts whose work it found broken, a run.
MAX_GHOST_NOTES = 5


def ghost_notes(changes: dict, mode: str, org: str) -> list[dict]:
    """The shift doctor tells the ghost whose work it found broken
    (docs/shift-doctor.md, "Telling the ghost"): for each new or changed
    finding about one pull request or issue (its facts name the repository
    and the number), a note to that work, named `org/repo#n`, which the
    store hands to the ghost on it now or at its next run. Information for
    that ghost, never an instruction; a finding about no one's work sends
    nothing. [{key, to, kind, text}], at most MAX_GHOST_NOTES."""
    out, seen = [], set()
    for finding in list(changes.get("new") or []) + list(changes.get("changed") or []):
        facts = finding.facts if isinstance(finding.facts, dict) else {}
        repo, number = str(facts.get("repo") or ""), facts.get("number", facts.get("pr"))
        if not repo or type(number) is not int or number < 1:
            continue
        target = repo if "/" in repo else f"{org}/{repo}"
        if not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}", target) or target.lower() + f"#{number}" in seen:
            continue
        seen.add(target.lower() + f"#{number}")
        then = _ACTION_WORDS.get(finding.action, finding.action)
        text = (f"Shift Doctor here: {finding.title}. {finding.summary} What happens next: {then}"
                f"{'' if mode == 'act' else ' (observe mode: nothing is done by itself)'}. If you are on it, fix what this names first.")
        out.append({"key": f"doctor-note-{len(out) + 1}", "to": f"{target}#{number}", "kind": "note", "text": text[:2000]})
        if len(out) >= MAX_GHOST_NOTES:
            break
    return out


def render_report(changes: dict, findings: list[Finding], mode: str, flow: dict | None = None) -> tuple[str, list[dict]]:
    """The ghost report for the session store: at most 1000 characters, and
    up to 10 refs (links from the evidence)."""
    parts = [flow_summary(flow)] if flow_summary(flow) else []
    if changes["cleared"]:
        parts.append(_unconfirmed_recovery(changes["cleared"]))
    for word, items in (("New", changes["new"]), ("Changed", changes["changed"])):
        if items:
            parts.append(f"{word}: " + "; ".join(f"{f.title} [{f.action}{'' if mode == 'act' else ', would'}]" for f in items))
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


# ------------------------------------- the silent failures of 20-22 Dec
#
# Every problem fixed on 21-22 Dec 2026 was found by a person or a builder, not by
# this doctor: the Reviews ledger left out of the store's fetch on every tick from
# 20 Dec 16:47 UTC (it drove the App allowance loop), lab/running red for three days
# on an evicted pod, a product's main red on its faces publish job from 20 Dec, and 210
# of 322 work runs failed on 21 Dec. Each is a ticket on the coordinator's lane now,
# from the next hourly run. (The fourth, a release schedule stuck for seven days, is
# `release_stalled`'s.)

# A ledger the store's fetch left out on this many ticks in a row (`ledger_left_out`).
LEDGER_LEFT_OUT_TICKS = 3
# How far back the collector reads the `Plan cost` lines for it.
LEDGER_FETCH_HOURS = 4
# A default branch's workflow, or a lab/running status, red for longer than this (`red_default`).
RED_DEFAULT_HOURS = 2.0
# Its one failed run is run again once from here on, so that its answer is there when the ticket would be due; it is a ticket without
# one from RED_SURE_HOURS on (the App may not start it, or this run had started MAX_RERUNS). What no code failed is a ticket after RED_ANYWAY_HOURS.
RED_RERUN_HOURS = 1.0
RED_SURE_HOURS = 5.0
RED_ANYWAY_HOURS = 48.0
_RED = ("failure", "timed_out", "startup_failure")
MAX_MENDS = 40                 # the newest pushes whose jobs are read for one that ran what failed on the schedule (`mended`)
# The share of the control repository's work runs ending in the last
# WORK_FAILURE_MINUTES that failed, over at least WORK_FAILURE_MIN_RUNS (`work_failures`).
WORK_FAILURE_SHARE = 0.30
WORK_FAILURE_MIN_RUNS = 10
WORK_FAILURE_MINUTES = 60


def check_ledger_left_out(github: dict, lab: dict | None = None) -> list[Finding]:
    """A ledger the store's fetch left out on LEDGER_LEFT_OUT_TICKS ticks in a row: the tick's
    `Plan cost` line says it was read whole from GitHub because the store's lines were not
    fetched (`<ledger>_why=not_fetched`, agentlib/ledgerread.py FALLBACKS), while the store gave
    that tick at least one other ledger, so the store was up. A tick that did not read the ledger
    neither counts nor breaks the run; one that read it from the store ends it. 2026-12-20 16:47
    UTC on: the Reviews ledger, every tick, and every work run paged it from GitHub."""
    ticks = github.get("ledger_fetches")
    if not isinstance(ticks, list):
        return []
    out = []
    names = sorted({name for tick in ticks if isinstance(tick, dict) for name in (tick.get("reads") or {})})
    for name in names:
        streak = []
        for tick in ticks:                       # newest first
            read = (tick.get("reads") or {}).get(name) if isinstance(tick, dict) else None
            if not isinstance(read, dict):
                continue
            if read.get("from") == "github" and read.get("why_code") == "not_fetched" and int(tick.get("store") or 0) > 0:
                streak.append(tick)
                continue
            break
        if len(streak) < LEDGER_LEFT_OUT_TICKS:
            continue
        title = f"the {name} ledger was left out of the store's fetch on {len(streak)} ticks in a row"
        evidence = [f"Tick run {t.get('run')} at {t.get('at')}: {name} read whole from GitHub (`not_fetched`), while the store gave "
                    f"{t.get('store')} other ledger{'s' if t.get('store') != 1 else ''}" for t in streak[:10]]
        body = ("## What this is\n\n"
                f"The ticks' fetch from the session store left the {name} ledger out, so each tick and each work run read it whole from GitHub. "
                "That spends the App's hourly allowance quietly: on 20-21 Dec 2026 the Reviews ledger was left out on every tick from 16:47 UTC, "
                "and the ticks ran out of allowance for more than a day.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
                + "\n\n## What to do\n\n1. Read the newest tick's `Fetch the ledgers` step (scripts/ledgers_fetch.py): its warning names why this ledger "
                  "was not fetched.\n2. Fix what stops the fetch (the store's answer for this ledger, its size, or the step's list of ledgers).\n\n"
                  f"## Done when\n\nThe ticks' `Plan cost` lines say `{name}_from=store` again; the next shift doctor run clears this.")
        out.append(Finding(f"ledger_left_out:{name}", "ledger_left_out", "slow", title, evidence[0], evidence, "ticket", github.get("control_repo") or "",
                           {"ledger": name}, body, ticket_title=f"Fetch the {name} ledger from the store again: the ticks read it from GitHub",
                           lane="coordinator", kind="ops"))
    return out


def red_key(repo: str, workflow: str, timed: bool, check: str = "red_default") -> str:
    """The key of a red default branch: a workflow's pushes and its schedule are two."""
    return f"{check}:{repo}:{workflow}" + (":schedule" if timed else "")


def job_family(name) -> str:
    """A job's name, with the number of its part left out ("tests 2/3")."""
    return re.sub(r"\b\d+/\d+", "n/n", str(name or "?"))


def failed_families(jobs: list) -> frozenset:
    """The jobs that failed a run, by name; a part of a job cut into parts ("2/3") as its whole, for a test moves between them
    from one day to the next. A job a failure elsewhere stopped is not one."""
    jobs = [job for job in jobs if isinstance(job, dict) and job.get("conclusion") in (*_RED, "cancelled")]
    return frozenset(job_family(job.get("name")) for job in [job for job in jobs if job.get("conclusion") in _RED] or jobs)


def mended(stretch: list, pushes: list | None, jobs_of) -> tuple[bool | None, int]:
    """(does a push show that a scheduled failure is repaired, the pushes since that passed), of the failing `stretch` of a workflow's
    scheduled runs, newest first. Each job that failed in the newest passed in the newest push since that ran it. But no push
    shows anything when the schedule failed twice in a row in the same jobs, though a push between the two passed them: then they
    do something else on the schedule. (False, n): no. (None, n): not all could be read. `pushes`: the workflow's runs after a
    push since the one before the newest of the stretch, None unread. `jobs_of(run)`: its jobs, of at most MAX_MENDS of them."""
    newest, before = stretch[0], stretch[1] if len(stretch) > 1 else None
    failed = failed_families(jobs_of(newest))
    if pushes is None or not failed:
        return None if pushes is None else False, 0
    pushes = sorted((run for run in pushes if run.get("conclusion") in ("success", *_RED)), key=lambda run: str(run.get("created_at") or ""), reverse=True)
    after = [run for run in pushes if str(run.get("created_at") or "") > str(newest.get("created_at") or "")]
    passed = sum(run.get("conclusion") == "success" for run in after)

    def passes(names: frozenset, runs: list) -> bool | None:
        left = set(names)
        for run in runs[:MAX_MENDS]:
            said: dict = {}
            jobs = jobs_of(run)
            if not jobs and run.get("conclusion") == "startup_failure":
                continue                              # its file was refused: it ran nothing
            if not jobs:
                return None                           # every other finished run has some: not read
            for job in jobs:
                family = job_family(job.get("name"))
                if family in left and job.get("conclusion") != "skipped":
                    said.setdefault(family, []).append(job.get("conclusion"))
            if any(set(ends) & set(_RED) for ends in said.values()):
                return False
            left -= {family for family, ends in said.items() if set(ends) == {"success"}}
            if not left:
                return True
        return False
    repaired = passes(failed, after)
    if repaired and before and failed <= failed_families(jobs_of(before)):
        always = passes(failed, [run for run in pushes if run not in after])
        repaired = None if always is None else not always
    return repaired, passed


def check_red_default(github: dict, lab: dict | None = None) -> list[Finding]:
    """A default branch red for more than RED_DEFAULT_HOURS: a workflow whose newest finished run
    there, from a push or the schedule, failed, and whose runs have failed since that long ago
    (`red_default`, scripts/doctor.py `Collector.red_default`); and a `lab/running` status the
    lab's own workflow wrote, red on the lab's default branch since that long ago (`lab_red`,
    `Collector.lab_red`). 2026-12-20 to 22: a product's main red on its faces publish job, and
    lab/running red for three days on an evicted pod; nobody was told.

    A red branch is work in the repository that is red: its ticket is filed there and starts a ghost by itself, in the
    control repository too (STARTS_IN_CONTROL). But a run that a dead machine, GitHub or another service failed must not
    cost a ghost's run. What fails on the schedule alone is a line of its own (`timed`): a push that never ran it is no repair. Of the 35 branches red for over 2 hours in December 2026 about ten were that. So:
      - one failed run is run again once, after RED_RERUN_HOURS, and is a ticket when it fails again (or when it could
        not be run again for RED_SURE_HOURS);
      - a run in which no step failed (its machine died, or none came) is run again once and then only told, until it
        has stood for RED_ANYWAY_HOURS: whatever is red for two days is a ticket.
    A red `lab/running` goes to the lab repository's queue, with the `lab` label (`needs_lab`)."""
    now = parse_time(github.get("taken_at"))
    if now is None:
        return []
    out, org, control, reruns = [], github.get("org") or "", github.get("control_repo") or "", 0
    for entry in github.get("red_default") or []:
        since = parse_time(entry.get("since")) if isinstance(entry, dict) else None
        repo, workflow = (entry.get("repo"), entry.get("workflow")) if isinstance(entry, dict) else (None, None)
        if not repo or not workflow or since is None or now - since <= timedelta(hours=RED_RERUN_HOURS):
            continue
        hours, runs = (now - since).total_seconds() / 3600, entry.get("runs") or 1
        # The file's own name at the most: a ticket that names a workflow's path says the repair is in that file (doctorclose.ci_workflow_file).
        name = str(entry.get("name") or workflow)
        name = name if "/" not in name else str(workflow).rsplit("/", 1)[-1].split("@")[0]
        branch, at_least, broken = entry.get("branch") or "", "at least " if entry.get("at_least") else "", entry.get("broken", True)
        timed = " on its schedule" if entry.get("timed") else ""
        evidence = [f"{repo}'s `{branch or 'default branch'}`: the workflow `{name}` has failed on every finished run{timed} since {entry.get('since')}, "
                    f"{at_least}{hours:.1f} h ({runs} run{'s' if runs != 1 else ''}{', one of them started again' if entry.get('again') else ''})"
                    + (f"; [the newest, run {entry.get('run_id')}]({entry['url']})" if entry.get("url") else "")]
        evidence += [f"Failed: {job}" for job in entry.get("jobs") or []]
        if timed and entry.get("passed"):
            evidence.append(f"{entry['passed']} push(es) passed since and are no repair: none of them ran what failed, or it fails only on the schedule.")
        key, facts = red_key(repo, workflow, bool(timed)), {"repo": repo, "workflow": workflow, **({"timed": True} if timed else {})}
        title = f"{repo}'s default branch is red on {name}{timed} for {at_least}{hours:.0f} h"

        def told(action: str, why: str, **more) -> Finding:
            return Finding(key, "red_default", "slow", title, evidence[0], evidence + [why], action, control, facts, **more)       # noqa: B023 (used at once)
        # Not known to be the code's, or known not to be: a machine's, GitHub's or another service's.
        machine, unread = broken is False, broken is None
        again = (not entry.get("again") and not entry.get("moved") and entry.get("run_id") and not unread and reruns < MAX_RERUNS
                 and (hours <= RED_ANYWAY_HOURS if machine else runs == 1 and hours <= RED_SURE_HOURS))
        if again:
            reruns += 1
            out.append(told("rerun", "Its failed jobs are run again once: one failure may be a machine's, GitHub's or another service's.",
                            rerun={"repo": repo, "run_id": entry["run_id"]}))
            continue
        if (machine or unread) and hours <= RED_ANYWAY_HOURS:
            out.append(told("none", "No step of any job failed, so a machine did, and no ghost is started for it." if machine else
                            "Its jobs could not be read, so whether the code or a machine failed isn't known."))
            continue
        if hours <= RED_DEFAULT_HOURS:
            continue
        body = ("## What this is\n\n" + (f"The workflow `{name}` fails{timed} on `{branch}`" if branch else f"The workflow `{name}` fails{timed} on the default branch")
                + f" of {repo}. What is on the default branch is built, published and run, and a red one hides the next break.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence)
                + "\n\n## What to do\n\n1. Open the newest failed run and read its failing step.\n2. See whether the branch's newest commit still has the fault: someone may "
                "have repaired it since.\n3. Repair it, or take back the change that broke it. The job and its tests stay on.\n4. When a machine, GitHub or another service "
                "failed and not the code, there is nothing to repair: close this and quote the log line that shows it.\n\n## Done when\n\nWhat failed passes on the "
                f"branch's newest commit, or the log shows that the code is not at fault. The finding itself clears once a run of `{name}` there succeeded"
                + (": the next one on its schedule, one by hand, or a push that ran what failed." if timed else "."))
        out.append(Finding(key, "red_default", "block", title, evidence[0], evidence, "pr", control, facts, body,
                           ticket_title=f"Make {repo}'s default branch green again: {name} fails{timed}"[:120], file_in=repo, newer=str(entry.get("failed_at") or "")))
    lab_repo = github.get("lab_repo") or ""
    for entry in github.get("lab_red") or []:
        since = parse_time(entry.get("since")) if isinstance(entry, dict) else None
        context = entry.get("context") if isinstance(entry, dict) else None
        if not context or since is None or now - since <= timedelta(hours=RED_DEFAULT_HOURS):
            continue
        hours = (now - since).total_seconds() / 3600
        at_least = "at least " if entry.get("at_least") else ""
        sha = str(entry.get("sha") or "")
        evidence = [f"`{context}` is `{entry.get('state')}` on {lab_repo}'s default branch since {entry.get('since')}, {at_least}{hours:.1f} h"
                    + (f", on [`{sha[:12]}`](https://github.com/{org}/{lab_repo}/commit/{sha})" if re.fullmatch(r"[0-9a-f]{40}", sha) else "")
                    + (f": {entry.get('description')}" if entry.get("description") else "")]
        title = f"{context} is red on the lab for {at_least}{hours:.0f} h"
        body = ("## What this is\n\nThe lab's running check says a pinned service does not run its pin, and has said so for hours: changes "
                "waiting for it to roll out stay at the roll-out, and the service may be down.\n\n## Evidence\n\n"
                + "\n".join(f"- {line}" for line in evidence) + "\n\n## What to do\n\n1. Read the status's description and the pod it names "
                "(an evicted or crash-looping pod, a node that went away).\n2. Fix it the GitOps way in the lab's repository, or delete the stuck "
                "pod so its deployment makes a new one.\n\n## Done when\n\nThe lab's running check says `success` for it again; the next shift "
                "doctor run clears this.")
        out.append(Finding(f"lab_red:{context}", "red_default", "block", title, evidence[0], evidence, "ticket", control,
                           {"context": context}, body, ticket_title=f"Make the lab's running check green again: {context} is red"[:120],
                           file_in=lab_repo))
    return out


def check_work_failures(github: dict, lab: dict | None = None) -> list[Finding]:
    """More than WORK_FAILURE_SHARE of the control repository's work runs that ended in the last
    WORK_FAILURE_MINUTES failed, over at least WORK_FAILURE_MIN_RUNS of them (cancelled ones left
    out: a newer start cancels an older one). One ticket a day. 2026-12-21: 210 of 322 work runs
    failed, and nobody was told."""
    runs = github.get("work_runs_ended")
    now = parse_time(github.get("taken_at"))
    if not isinstance(runs, list) or now is None:
        return []
    ended = [r for r in runs if isinstance(r, dict) and r.get("conclusion") not in (None, "cancelled", "skipped")]
    failed = [r for r in ended if r.get("conclusion") in _RED]
    if len(ended) < WORK_FAILURE_MIN_RUNS or len(failed) <= WORK_FAILURE_SHARE * len(ended):
        return []
    share = len(failed) / len(ended)
    org, control = github.get("org") or "", github.get("control_repo") or ""
    targets = Counter(f"{r.get('repo')}#{r.get('issue')}" for r in failed)
    evidence = [f"{len(failed)} of the {len(ended)} work runs that ended in the last {WORK_FAILURE_MINUTES} minutes failed ({share:.0%}; "
                f"the line is {WORK_FAILURE_SHARE:.0%})"]
    evidence += [f"[run {r.get('run')}](https://github.com/{org}/{control}/actions/runs/{r.get('run')}): `{r.get('conclusion')}`, "
                 f"{r.get('repo')}#{r.get('issue')}, ended {r.get('ended')}" for r in failed[:10]]
    if targets:
        evidence.append("Most failed: " + ", ".join(f"{t} ({n})" for t, n in targets.most_common(5)))
    title = f"{share:.0%} of the work runs of the last hour failed ({len(failed)} of {len(ended)})"
    body = ("## What this is\n\nMost work runs fail, and each failure is a model's time and a start thrown away. On 21 Dec 2026 210 of 322 "
            "failed, and nobody was told.\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)
            + "\n\n## What to do\n\n1. Open three of the failed runs and read the failing step: one cause usually fails them all (a sign-in, "
              "a tool the shell lacks, a step out of time, the runner).\n2. Fix that cause, or hold new starts on what breaks them.\n\n"
              f"## Done when\n\nNo more than {WORK_FAILURE_SHARE:.0%} of an hour's work runs fail; the next shift doctor run clears this.")
    return [Finding("work_failures", "work_failures", "block" if share > 0.5 else "slow", title, evidence[0], evidence, "ticket", control,
                    {"day": now.date().isoformat()}, body, ticket_title="Find why most work runs fail, and fix it",
                    lane="coordinator", kind="ops")]


CHECKS += (("ledger_left_out", check_ledger_left_out), ("red_default", check_red_default), ("work_failures", check_work_failures))
CONTROL_REPO_CHECKS += ("ledger_left_out", "red_default", "work_failures", "release_stalled")
# A finding in the control repository is the lead's to decide (schedroute.route). Those of these checks that ask for a pull request there
# start a ghost by themselves all the same: a red main waits for no one's yes, and the lead's list is no place for it (from 23 to 25
# December 2026 none of the doctor's 143 tickets on it reached a ghost, and a red main stood there for 17 hours).
STARTS_IN_CONTROL = ("red_default",)
# The checks whose ticket for a public repository gets its linked copy there, and so starts (planner `handle_finding_copies`): each text
# says only what that repository shows anyone, and is read by the public guard before it is filed.
STARTS_IN_PUBLIC = ("red_default",)


def public_safe(finding: Finding) -> bool:
    """May this finding's ticket be filed in a public repository? Its check says only the repository's own facts (PUBLIC_SAFE);
    `red_default` says the lab's too, in what it finds on `lab/running`."""
    return finding.check in PUBLIC_SAFE and not finding.key.startswith("lab_red:")


def needs_lab(finding: Finding) -> bool:
    """Must whoever works on this finding read the lab? Every check that itself reads it (LAB_CHECKS), and a red `lab/running`,
    whose cause is seen on the lab's machines alone."""
    return finding.check in LAB_CHECKS or finding.key.startswith("lab_red:")


# What they read was not read this run: their silence proves nothing.
DATA_CHECKS.update({"ledger_left_out": "ledger_fetches", "red_default": "red_default", "work_failures": "work_runs_ended"})

def check_left_on_branch(github: dict, lab: dict | None = None) -> list[Finding]:
    """A workflow leaves its result on a branch at GitHub for somebody to bring in (projects.yml `left_on_branch`), and that file
    differs from the default branch's. One ticket while it waits: a newer result is a comment on it, and it closes itself once the
    two files are the same. A result made from a file that has changed since is said and asks nobody: the next one takes its place."""
    out = []
    for item in github.get("left_on_branch") or []:
        repo, branch, path = item.get("repo"), item.get("branch"), item.get("file")
        if not repo or not branch or not path:
            continue
        where = f"`{path}` on `{branch}` of {repo}"
        key = f"left_on_branch:{repo}:{branch}:{path}"
        if item.get("unread") or item.get("older"):
            line = (f"{where} could not be read this run: whether something waits there is not known." if item.get("unread") else
                    f"{where} was made from a file that has changed on the default branch since: not to be brought in, the workflow's next run makes it again.")
            why = "unread" if item.get("unread") else "older"
            out.append(Finding(f"{key}:{why}", "left_on_branch", "info", f"{repo}: `{branch}` " + ("not readable" if why == "unread" else "is out of date"),
                               line, [line], "none", repo, {"repo": repo, "branch": branch, "file": path, "why": why}))
            continue
        said = f"[{where}]({item.get('url')}) is not what the default branch has. Its workflow left it there on {str(item.get('made_at') or '?')[:10]}, tested."
        body = (f"A workflow made a new `{path}` and may not write the default branch itself, so it waits on a branch at GitHub.\n\n## Evidence\n\n- {said}\n\n"
                f"## What to do\n\nTake that one file, never the branch: the workflow writes the branch anew each time.\n\n```sh\ngit fetch {item.get('remote')} {branch}\n"
                f"git checkout FETCH_HEAD -- {path}\n```\n\nOpen an ordinary pull request with it, and read what changed as in any other.\n\nPaths: `{path}`.\n\n"
                f"## Done when\n\nThe default branch has the file as it is on `{branch}`. The next shift doctor runs then close this.")
        title = f"{repo}: bring in the new {path.rpartition('/')[2]} that waits on a branch"
        out.append(Finding(key, "left_on_branch", "info", title, said, [said], "ticket", repo,
                           {"repo": repo, "branch": branch, "file": path, "content": item.get("content")}, body, ticket_title=title, lane="coordinator", kind="ops"))
    return out


CHECKS += (("left_on_branch", check_left_on_branch),)


def check_red_at_github(github: dict, lab: dict | None = None) -> list[Finding]:
    """A repository lives on the lab forge, and GitHub still builds, publishes and releases from its copy: a workflow there whose
    failure nothing made good, or one that publishes and didn't start for what landed (scripts/doctor.py `Collector.red_at_github`,
    agentlib/copyruns.py). Its checks on the forge don't show it. `red_default`'s words, hours, two lines and way: one ticket a line, in
    the repository, that starts a ghost by itself. Nothing is started again there from here, so a failure by GitHub's own fault is
    told, and is a ticket once it has stood for RED_SURE_HOURS when it publishes and for RED_ANYWAY_HOURS when it doesn't."""
    now = parse_time(github.get("taken_at"))
    if now is None:
        return []
    out, control = [], github.get("control_repo") or ""
    for item in github.get("red_at_github") or []:
        repo, workflow, kind = (item.get("repo"), item.get("workflow"), item.get("kind")) if isinstance(item, dict) else (None, None, None)
        since = parse_time(item.get("since")) if repo and workflow else None
        if since is None or kind != "unstarted" and now - since <= timedelta(hours=RED_DEFAULT_HOURS):
            continue
        # Never the file's path: a ticket that names it says the repair is in that file (doctorclose.ci_workflow_file).
        name, branch, hours = str(item.get("name") or workflow).rsplit("/", 1)[-1], item.get("branch") or "main", (now - since).total_seconds() / 3600
        timed = " on its schedule" if item.get("timed") else ""
        key, sha = red_key(repo, workflow, bool(timed), "red_at_github"), str(item.get("sha") or "")[:12]
        facts = {"repo": repo, "workflow": workflow, **({"timed": True} if timed else {})}
        what = (f"{repo} lives on the lab forge. GitHub has a copy of it, and the workflow `{name}` still runs there: after a landing reaches the copy, on "
                "its schedule, or as a step of a release. The checks on the forge don't show how it ended.")
        start = "a landing that touches its paths starts it, and so does a start by hand"
        rule = "Never commit to the copy at GitHub: a commit the forge doesn't have stops it."

        def ticket(ending: str, title: str, asked: str, happened: str, todo: str, done: str, severity: str = "slow", newer: str = "") -> Finding:
            body = (f"## What this is\n\n{what} {happened}\n\n## Evidence\n\n" + "\n".join(f"- {line}" for line in evidence)            # noqa: B023 (used at once)
                    + f"\n\n## What to do\n\n{todo}\n\n## Done when\n\n{done}")
            return Finding(key + ending, "red_at_github", severity, title, evidence[0], evidence, "pr", control, facts, body, ticket_title=asked[:120],        # noqa: B023
                           file_in=repo, newer=newer)                                                                                      # noqa: B023
        if kind == "unstarted":
            evidence = [f"`{name}` has not run at GitHub for `{sha}`, which landed on `{branch}` over an hour ago. Its [last run]({item.get('url')}), of {item.get('at')}, "
                        f"was for `{str(item.get('last_sha') or '')[:12]}`.",
                        f"Its `on: push` names a file that changed since: `{item['file']}`" if item.get("file") else f"Any push to `{branch}` should start it"]
            out.append(ticket(
                ":unstarted", f"{repo}: {name} didn't start at GitHub for what landed", f"Start {name} of {repo} at GitHub: a landing did not start it",
                f"This time it did not start, so what it publishes is older than `{branch}`.",
                "1. Look at the workflow's page at GitHub: a run may be there by now.\n2. Read what starts it (`on:`) and what it waits for (`concurrency:`). When they are at "
                f"fault, repair them here in an ordinary change; the copy takes it to GitHub. {rule}\n3. When nothing here is at fault, GitHub lost the start: {start}.",
                f"`{name}` has run at GitHub for `{sha}` or a later commit. The next shift doctor run then clears this."))
            continue
        runs, how = int(item.get("runs") or 1), {"schedule": "on its schedule", "push": "after a push", "workflow_run": "after another workflow",
                                                 "workflow_dispatch": "started by a release step"}.get(item.get("event"), "by itself")
        evidence = [f"At GitHub, {repo}'s `{branch}`: the workflow `{name}` has failed{timed} since {item.get('since')}, {hours:.1f} h ({runs} run{'s' if runs != 1 else ''}, "
                    f"the newest {how}, on `{sha}`); [the newest]({item.get('url')})",
                    f"It last passed on {item['passed']}" if item.get("passed") else "No pass before that was found"]
        if timed and item.get("pushes"):
            evidence.append(f"{item['pushes']} push(es) passed since and are no repair: none of them ran what failed, or it fails only on the schedule.")
        # The same words whichever way it failed: what makes it good is the same.
        clears = f"a run of `{name}` at GitHub succeeded" + (": the next one on its schedule, one by hand, or a push that ran what failed" if timed else "")
        issue = item.get("issue") if isinstance(item.get("issue"), dict) else None
        clears += "." + (f" The issue [{repo}#{issue.get('number')}]({issue.get('url')}) there names the same run and closes itself then." if issue else "")
        if kind == "github":
            evidence.append("No machine took its jobs, the machine was lost, or GitHub refused them for the account. Nothing here is at fault.")
            publishes = publishing(name, workflow)
            if hours <= (RED_SURE_HOURS if publishes else RED_ANYWAY_HOURS):
                out.append(Finding(f"{key}:again", "red_at_github", "slow", f"{repo}: {name} failed at GitHub, and nothing here is at fault", evidence[0], evidence, "none", control, facts))
                continue
            out.append(ticket(
                ":again", f"{repo}: {name} died at GitHub {hours:.0f} h ago and nobody started it again", f"Start {name} of {repo} again at GitHub: its machine died",
                f"Its machine died, and it has not run since. {f'What it publishes is older than `{branch}`.' if publishes else 'What it tests has gone untested since.'}",
                f"Start it again; nothing here is at fault. In GitHub's words that is \"Re-run failed jobs\" on the run above. Also {start}.\n\nWhen it dies again in the same way, "
                "quote the log line here: then the machine or GitHub's account needs somebody.",
                f"The finding clears once {clears}"))
            continue
        evidence += [f"Failed: {job}" for job in [str(job) for job in item.get("failed") or []][:12]] or ["No job of it began: GitHub may have refused the workflow's file"]
        out.append(ticket(
            "", f"{repo}: {name} is red at GitHub{timed} for {hours:.0f} h", f"Make {name} of {repo} green again: it fails at GitHub{timed}",
            f"It fails there. What it builds or publishes is older than `{branch}` until it passes.",
            "1. Open the newest failed run and read its failing step.\n2. See whether the branch's newest commit still has the fault: someone may have repaired it since, and its run "
            "may be on its way.\n3. Repair it here, or take back the change that broke it. The job and its tests stay on. The copy takes the repair to GitHub, and the workflow "
            f"runs again there. {rule}\n4. When a machine, GitHub or another service failed and not the code, there is nothing to repair: close this and quote the log line that shows it.",
            f"What failed passes on the branch's newest commit, or the log shows that the code is not at fault. The finding itself clears once {clears}",
            "block", str(item.get("failed_at") or "")))
    return out


CHECKS += (("red_at_github", check_red_at_github),)
CONTROL_REPO_CHECKS += ("red_at_github",)
STARTS_IN_CONTROL += ("red_at_github",)
STARTS_IN_PUBLIC += ("red_at_github",)
PUBLIC_SAFE += ("red_at_github",)
DATA_CHECKS["red_at_github"] = "red_at_github"

# The router's names against the lab repository's (control#6066): it reads the lab, and the repository's file.
CHECKS += (("router_names", check_router_names),)
LAB_CHECKS += ("router_names",)
DATA_CHECKS["router_names"] = "router_names"

# What each machine runs with against the lab repository (control#7168).
CHECKS += (("node_settings", check_node_settings),)
LAB_CHECKS += ("node_settings",)
DATA_CHECKS["node_settings"] = "node_settings"
