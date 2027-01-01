"""A monthly budget for paid CI runners (docs/shift-doctor.md, `paid_runner_budget`).

The owner allowed Blacksmith's hosted runners for brodec's heaviest CI jobs,
temporarily, with a hard cap of $250 a month, until the second lab CI machine
joins (2026-12-15). The jobs take the runner a repository variable names
(brodec `BRODEC_HEAVY_RUNNER`); the shift doctor sums the month's minutes on
those runners from GitHub's job timings, and at 90% of the budget its
`fallback` action sets the variable back to the lab's label and files a ticket.
Blacksmith's own spend limit (its dashboard, "Block new work") is the backstop.

The ledger lives in the doctor's state (its issue), so each run reads only the
runs that changed since the last one: `through` is the time up to which every
job that finished was counted, and each job counts in the month it finished.

Standard library only; no network and no clock of its own.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

# Each budget: the repository, the variable its jobs take their runner from,
# the lab label the guard writes back, the month's budget in dollars, and the
# workflows whose runs can hold those jobs (the variable's readers; a reusable
# workflow's jobs are in its caller's run). brodec's desktop.yml is called by
# ci.yml, and can run by hand.
BUDGETS = (
    # `default_paid`: the workflow takes the paid runner while the variable is unset (since
    # 2026-12-17: nobody allowed to write the variable could turn the allowance on), so the
    # guard writes the lab's label into an unset variable too. `until_node`: the allowance
    # ends when that lab node is Ready (the second CI machine), whatever the month's spend.
    {"repo": "brodec", "variable": "BRODEC_HEAVY_RUNNER", "lab_label": "ghost-shift-docker", "usd": 250.0,
     "default_paid": True, "until_node": "sideband",
     "workflows": (".github/workflows/ci.yml", ".github/workflows/desktop.yml")},
)
PAID_PREFIX = "blacksmith-"
# At this share of a budget the guard moves the jobs back to the lab.
FALLBACK_SHARE = 0.9
# Blacksmith's prices (blacksmith.sh/pricing, read 2026-12-15): per minute for
# 2 vCPU; a size of N vCPU costs N/2 times that. ARM is cheaper. The 3,000
# free 2-vCPU minutes a month ($12) are left out: the sum stays a ceiling.
USD_PER_2VCPU_MINUTE = 0.004
USD_PER_2VCPU_MINUTE_ARM = 0.0025
_SIZE = re.compile(r"^blacksmith-([0-9]{1,3})vcpu-")
# A run this much older than `through` is not read again: the jobs it can still
# finish are bounded by the workflows' own time limits (45 minutes at most).
LOOKBACK_HOURS = 6
# A ledger that starts fresh counts back this far (the doctor's own window).
FIRST_HOURS = 24
MONTHS_KEPT = 2


def parse_time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def paid_label(labels) -> str:
    """The job's paid runner label, or ''."""
    return next((str(label) for label in labels or [] if str(label).startswith(PAID_PREFIX)), "")


def usd_per_minute(label: str) -> float:
    """A label's price a minute; an unreadable size counts as 32 vCPU, so an odd
    label can only make the sum larger."""
    match = _SIZE.match(label)
    vcpus = int(match.group(1)) if match else 32
    rate = USD_PER_2VCPU_MINUTE_ARM if label.endswith("-arm") else USD_PER_2VCPU_MINUTE
    return rate * vcpus / 2


def start(previous, now: datetime) -> dict:
    """The ledger to add to: the previous one, or a fresh one counting from
    FIRST_HOURS back. A `through` in the future (a clock gone wrong) starts
    again from FIRST_HOURS back rather than counting nothing."""
    ledger = previous if isinstance(previous, dict) and previous.get("schema") == 1 else None
    through = parse_time((ledger or {}).get("through"))
    if ledger is None or through is None or through > now:
        return {"schema": 1, "through": iso(now - timedelta(hours=FIRST_HOURS)), "since": iso(now - timedelta(hours=FIRST_HOURS)), "months": {}}
    return {"schema": 1, "through": iso(through), "since": str(ledger.get("since") or iso(through)),
            "months": {m: dict(v) for m, v in (ledger.get("months") or {}).items() if isinstance(v, dict)},
            **({"floor": ledger["floor"]} if ledger.get("floor") else {})}


def wanted_runs(runs, budget: dict, after: datetime) -> list:
    """The runs whose jobs may have finished since `after`: of the budget's
    workflows, updated after it."""
    out = []
    for run in runs or []:
        if str(run.get("path") or "").split("@")[0] not in budget["workflows"]:
            continue
        updated = parse_time(run.get("updated_at"))
        if updated is not None and updated > after:
            out.append(run)
    return out


def add(ledger: dict, repo: str, jobs, after: datetime, upto: datetime) -> dict:
    """Count each paid job that finished in (after, upto] in its month: its
    minutes rounded up, as Blacksmith bills. Returns the ledger."""
    for job in jobs or []:
        label = paid_label(job.get("labels"))
        begun, ended = parse_time(job.get("started_at")), parse_time(job.get("completed_at"))
        if not label or begun is None or ended is None or ended < begun or not (after < ended <= upto):
            continue
        minutes = max(1, math.ceil((ended - begun).total_seconds() / 60))
        month = ended.astimezone(timezone.utc).strftime("%Y-%m")
        per_repo = ledger["months"].setdefault(month, {}).setdefault(repo, {})
        counted = per_repo.get(label) if isinstance(per_repo.get(label), list) else [0, 0]
        per_repo[label] = [int(counted[0]) + 1, int(counted[1]) + minutes]
    return ledger


def close(ledger: dict, upto: datetime) -> dict:
    """Everything up to `upto` is counted; only the newest months are kept."""
    ledger["through"] = iso(upto)
    for month in sorted(ledger["months"])[:-MONTHS_KEPT]:
        ledger["months"].pop(month)
    return ledger


def spent(ledger, month: str, repo: str) -> dict:
    """{jobs, minutes, usd, labels: {label: [jobs, minutes]}} of a repository's
    paid runners in a month, from the ledger."""
    labels = (((ledger or {}).get("months") or {}).get(month) or {}).get(repo) or {}
    labels = {label: counted for label, counted in labels.items() if isinstance(counted, list) and len(counted) == 2}
    return {"jobs": sum(int(c[0]) for c in labels.values()), "minutes": sum(int(c[1]) for c in labels.values()),
            "usd": round(sum(int(c[1]) * usd_per_minute(label) for label, c in labels.items()), 2), "labels": labels}
