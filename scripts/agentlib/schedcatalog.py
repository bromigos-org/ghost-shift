"""The job catalog for the session store (docs/sessions.md, "Schedules and the
calendar"): each scheduled job of this business as one `schedule.changed`
event in the job's standing session (anchor `schedule:<id>`), every tick,
from the files in schedules/ and the status feed's `schedules[]`.

Metadata only: what the job is called, when it runs and in which time zone,
what it reads, how many tickets it may file, its ghost and role, its model
tier, whether it is on, its next and its last run. Never the prompt, never a
digest's text, never anything a run read or wrote.

The store writes a record only when it changed (it answers `unchanged`
otherwise), so sending every job every tick is cheap and fills any gap.

Kept apart from the schedule runner (scripts/schedule.py and agentlib/
schedules.py, which decide and run jobs) on purpose: this reads their
output and decides nothing. The planner, policy.py and start_check.py never
import it (tests/test_sessions_boundary.py).
"""

from __future__ import annotations

import hashlib
import json
import re

from . import runreason, sessionids, sessions, starts

__all__ = ["ADAPTER", "catalog_events", "removed_events", "ran_ids", "tier_of"]

ADAPTER = "catalog"
# The status feed's outcome of a job's newest run, in the catalog's words.
RESULTS = {"in_progress": "running", "success": "filed", "failed": "failed"}
# A job's model, once the per-job model setting exists, by its tier: a lab
# model through the gateway is local, a named frontier model is frontier;
# without one the job runs Claude on the company's accounts.
LOCAL_MODELS = ("hive",)
# The tools the session store's catalog knows (sessions/overview.py TOOLS,
# as the store's running image has them). `goals-read` is the goals file, not
# a source a person reads about a job; a store from before it would refuse it.
STORE_TOOLS = ("github-read", "web", "lab-read", "tracker-read")
# An owners-only page job's own issue, as its session grant names it (ghosts.fleet_anchor).
PAGE_SESSION_RE = re.compile(r"github:[1-9][0-9]{0,18}#[1-9][0-9]{0,9}")


def tier_of(model: str | None) -> str:
    if not model:
        return "subscription"
    return "local" if model.split("/")[-1] in LOCAL_MODELS else "frontier"


HEALTH_KEYS = ("project", "status", "overall", "ci", "open_bugs", "untriaged_bugs", "days_since_release", "unreleased_commits", "docs_gaps",
               "checked_at", "checks")


def _health(item: dict) -> dict:
    """One project's health for the store: its keys, and the checks' names
    as the store spells keys (`ci_green` for `ci-green`)."""
    out = {key: item.get(key) for key in HEALTH_KEYS}
    out["checks"] = {str(name).replace("-", "_"): state for name, state in (item.get("checks") or {}).items()}
    return out


def _digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def _session(tenant: str, job_id: str, title: str) -> dict:
    anchor = f"schedule:{job_id}"
    return {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(tenant), anchor), "kind": "schedule", "title": title, "origin": "schedule"}


# The plan a run drew on, by its display name (the job's own screen, docs/sessions.md "Schedules"):
# from which model wrote it when the feed says, else the job's own path.
PLAN_WORDS = {"claude": "A Claude account", "gateway": "The ChatGPT plan", "local": "The lab's own model",
              "subscription": "A Claude account", "frontier": "The ChatGPT plan"}


def _filed(entry: dict, titles: dict, job_name: str, page_title: str) -> list:
    """What the last run filed, by name (the job's own screen): its tickets by
    their titles (or "A ticket in <repo>" when the tick has none), its digest,
    and the page it keeps. Never an id on its own."""
    out = []
    for ticket in entry.get("tickets") or []:
        if not isinstance(ticket, dict) or not ticket.get("repo"):
            continue
        title = sessions.line(titles.get((ticket["repo"], ticket.get("issue"))), 160) or f"A ticket in {sessions.line(ticket['repo'], 100)}"
        out.append({"title": title, "kind": "ticket", **({"url": ticket["url"]} if ticket.get("url") else {})})
    if entry.get("digest_url") and entry.get("last_outcome") == "success":
        out.append({"title": sessions.line(f"{job_name}: the digest", 160), "kind": "digest", "url": entry["digest_url"]})
    if page_title and entry.get("last_outcome") == "success":
        out.append({"title": page_title, "kind": "page"})
    return out[:10]


STORE_MOST = 50      # the most the session store takes in a count of tickets (sessions/overview.py); as `may_file` it stands for `all`


def _last_run(entry: dict | None) -> dict | None:
    if not entry or not entry.get("last_run_at"):
        return None
    result = RESULTS.get(entry.get("last_outcome"))
    if result is None:
        return None
    if result == "filed" and entry.get("last_skipped"):
        # Checked, nothing new: no model ran, no digest (agentlib/quiet.py).
        result = "nothing"
    tickets = entry.get("tickets")
    out = {"at": entry["last_run_at"], "result": result, "words": sessions.line(entry.get("last_words"), 200),
           "url": entry.get("last_run_url") or None, "digest_url": entry.get("digest_url") or None,
           "tickets": len(tickets) if isinstance(tickets, list) else None}
    if entry.get("last_wrote") in ("claude", "gateway", "local") and result == "filed":
        # Which model wrote the run's digest (docs/schedules.md, "Claude, in
        # order"); only when known, so a record from before it keeps its digest.
        out["wrote"] = entry["last_wrote"]
    # A run a person started by hand (the store tells the clock, a run now
    # and a retry apart itself), and how long it took.
    if entry.get("last_by_hand"):
        out["started_by"] = "by_hand"
    elif entry.get("last_late"):
        # The tick's one late run of a slot no run was started for (docs/schedules.md, "When a job is
        # due"). Its own key, so a store from before it takes the record without it (NEWER_KEYS).
        out["late"] = True
    if isinstance(entry.get("last_duration_s"), int) and not isinstance(entry.get("last_duration_s"), bool):
        out["duration_s"] = entry["last_duration_s"]
    if result == "failed" and entry.get("last_for") in ("system", "coordinator"):
        # Whose a failed run is (docs/lead.md, "The owner's lane"): the
        # system's while it runs again, the coordinator's once it keeps failing.
        out["for"] = entry["last_for"]
        if isinstance(entry.get("failures"), int) and not isinstance(entry.get("failures"), bool):
            out["failures"] = entry["failures"]
    if result == "failed" and isinstance(entry.get("last_reason"), str) and entry["last_reason"]:
        # Why, in the engine's own words (agentlib/runreason.py), and which of the run's jobs.
        out["reason"] = sessions.line(entry["last_reason"], 200)
        if entry.get("last_failed_step") in runreason.JOBS.values():
            out["failed_step"] = entry["last_failed_step"]
    return out


def model_and_tier(job, cfg) -> tuple[str | None, str]:
    """(the model, its tier) a job runs on under business.yml
    (schedules.model_of, docs/schedules.md "Which model"): `local` is the
    lab's model through the gateway; `frontier` is Claude on the company's
    accounts, the subscription tier, with `schedule_model` when that names
    a Claude model. A job whose model cannot be worked out (model_of's
    ScheduleError) raises it: the runner refuses that job, so it is never
    shown on Claude; catalog_events reports it."""
    from . import schedules as schedules_mod

    path = schedules_mod.model_of(job, cfg)
    if path == "local":
        return (cfg.schedule_local_model or None), "local"
    if path == "gateway":
        # The gateway's stronger model (the lab's own is its fall-back).
        return (getattr(cfg, "schedule_gateway_model", "") or None), "frontier"
    named = cfg.schedule_model if cfg.schedule_model not in ("", "local") else ""
    return (named or None), "subscription"


def catalog_events(tenant: str, business: str, schedule_list: list, feed: dict | None, registry, timezone: str, window_hours: int, now,
                   schedule_model: str = "", cfg=None, titles: dict | None = None, page_titles: dict | None = None,
                   page_anchors: dict | None = None, plan: dict | None = None, warnings: list[str] | None = None) -> list:
    """One `schedule.changed` per job, for the store's `tenant`. `business`:
    the ghosts' name for it (ghosts.tenant_slug). `registry`: agentlib.ghosts' Registry
    (or None: no ghost on the record). `feed`: the status feed this tick
    built (its `schedules[]` has the next and last runs), or None.
    `titles`: {(repo, issue): title} the tick knows, for what a run filed;
    `page_titles`: {job id: its page's title} (pages/<id>.json);
    `page_anchors`: {job id: its own issue's anchor} (`github:<repo id>#<n>`,
    planner.schedule_anchor's), for an owners-only job's page."""
    by_id = {s.get("id"): s for s in ((feed or {}).get("schedules") or []) if isinstance(s, dict)}
    # The store worker can read a newer checkout than the tick planned from.
    # Wait for a matching tick when its plan used a different clock rule.
    plan = plan or {}
    plan_rows = plan.get("schedules")
    planned = {
        row["id"]: row["when"]
        for row in (plan_rows if isinstance(plan_rows, list) else [])
        if isinstance(row, dict)
        and isinstance(row.get("id"), str) and row["id"]
        and isinstance(row.get("when"), str) and row["when"]
    }
    effective_at = plan.get("generated_at")
    tick_zone = (feed or {}).get("timezone")
    events = []
    for job in sorted(schedule_list, key=lambda s: s.id):
        entry = by_id.get(job.id) or {}
        if job.id in planned and (planned[job.id] != job.when or (tick_zone and tick_zone != timezone)):
            if warnings is not None:
                warnings.append(f"job catalog deferred {job.id}: the checkout's clock rule differs from the tick's")
            continue
        ghost = registry.schedule(business, job.id, job.ghost_role or None) if registry is not None else None
        # The model scheduled jobs run on (business.yml `schedule_model`, the
        # same for every job until a per-job setting exists); empty: Claude on
        # the company's accounts, the subscription tier.
        # With business.yml (`cfg`), each job's own path: local or Claude.
        model = getattr(job, "model", "") or schedule_model or None
        tier = tier_of(model)
        model_error = None
        if cfg is not None:
            from . import schedules as schedules_mod
            try:
                model, tier = model_and_tier(job, cfg)
            except schedules_mod.ScheduleError as error:
                # The runner refuses this job (scripts/schedule.py model_purpose): say so, and keep
                # the path the job names, never Claude in its place.
                model_error = str(error)
                model, tier = None, "local" if job.model == "local" else "frontier"
                if warnings is not None:
                    warnings.append(f"job catalog: {model_error}")
        payload = {
            "id": job.id, "title": sessions.line(job.name, 120) or job.id, "when": job.when, "timezone": timezone,
            # A retro is a digest to the store (its numbers are the file job's).
            "kind": "digest" if job.kind in ("retro", "wrapup", "corrections", "experiments", "security", "highlights", "unread") else job.kind,
            "ghost_role": job.ghost_role or "ci_doctor", "ghost": (ghost or {}).get("id"), "tools": [tool for tool in job.tools if tool in STORE_TOOLS], "may_file": min(job.may_file, STORE_MOST),
            "auto_start": job.auto_start, "visibility": job.visibility, "file_to": getattr(job, "file_to", None) or None,
            "model_tier": tier, "model": model, "enabled": bool(getattr(job, "enabled", True)) and not entry.get("paused"),
            "next_run": entry.get("next_at") or None, "window_hours": window_hours, "last_run": _last_run(entry),
        }
        # For the Schedules screen: what the job is for, its group, whether an
        # unchanged run is skipped, the lane it runs on, why the tick holds it.
        screen = {"purpose": sessions.line(getattr(job, "purpose", ""), 120) or None, "category": getattr(job, "category", "") or None,
                  "skip_unchanged": bool(getattr(job, "skip_unchanged", False)),
                  "quiet_hours": getattr(job, "quiet_hours", None) if getattr(job, "skip_unchanged", False) else None,
                  "runner": sessions.line(getattr(cfg, "lane", "") or "", 60) or None if cfg is not None else None,
                  "note": sessions.line(model_error or entry.get("held") or entry.get("events_note"), 200) or None, "template": getattr(job, "template", "") or None}
        payload.update({k: v for k, v in screen.items() if v is not None})
        # The job's own screen (docs/sessions.md, "Schedules"): the page it keeps, by its title,
        # and what its last run filed and the plan it ran on, by name.
        page_title = sessions.line((page_titles or {}).get(job.id), 120) if getattr(job, "page", False) else ""
        if getattr(job, "page", False):
            payload["page"] = True
            if page_title:
                payload["page_title"] = page_title
        if payload["last_run"] is not None and payload["last_run"]["result"] != "running":
            filed = _filed(entry, titles or {}, payload["title"], page_title)
            if filed:
                payload["last_run"]["filed"] = filed
            # With no model worked out, only what the feed says wrote the run names a plan.
            plan = PLAN_WORDS.get(entry.get("last_wrote")) or (None if model_error else PLAN_WORDS.get(tier))
            if plan:
                payload["last_run"]["plan"] = plan
        if getattr(job, "on", None):
            # What else starts it, in plain words, and how often that is
            # checked (docs/schedules.md, "Starting on an event").
            from . import schedevents
            payload["trigger"] = {"kind": "event", "words": schedevents.words(job.on, job.max_per_hour, job.max_per_day)}
        if getattr(job, "keep_days", 0):
            # Its digest's text is kept this many days in the store, then
            # removed (docs/schedules.md, "Kept only so long"). A store from
            # before it refuses the key; the record is then not sent at all.
            payload["keep_days"] = int(job.keep_days)
        if getattr(job, "audience", "members") == "owners":
            # Owners only (docs/schedules.md, "Owners only"): the store keeps
            # the job, its session and its digests to the company's owners. A
            # store from before it refuses the key, and the record is then
            # not sent at all (never once more without it: session_tick.py).
            payload["audience"] = "owners"
            anchor = (page_anchors or {}).get(job.id) if getattr(job, "page", False) else None
            if isinstance(anchor, str) and PAGE_SESSION_RE.fullmatch(anchor):
                # Its page's session (docs/pages.md, "A job's own page"): a page job's grant is on its own
                # issue, not on `schedule:<id>`, so the store marks that session the owners' too.
                payload["page_session"] = anchor
        if getattr(job, "rota", ""):
            # The project keeper's health per project (docs/schedules.md, "The
            # project keeper"): numbers and states only, as the feed has them.
            payload["projects"] = [_health(p) for p in entry.get("projects") or [] if isinstance(p, dict)][:40]
        key = f"schedule/{job.id}/{_digest(payload)}"
        # Observation time is event metadata. It does not change the job or its source key.
        if tick_zone == timezone and planned.get(job.id) == entry.get("when") == job.when and effective_at:
            payload["effective_at"] = effective_at
        events.append(sessions._event("schedule.changed", _session(tenant, job.id, payload["title"]), now, ("planner", "tick"), ADAPTER, key, payload))
    return events


def removed_events(tenant: str, known_ids, schedule_list: list, now) -> list:
    """`schedule.removed` for each job the store's catalog may still hold
    whose file is gone: the feed's previous ids and the ones given. The store
    answers `unchanged` for a job it already knows is gone."""
    present = {s.id for s in schedule_list}
    return [sessions._event("schedule.removed", _session(tenant, job_id, job_id), now, ("planner", "tick"), ADAPTER, f"schedule/{job_id}/removed",
                            {"id": job_id})
            for job_id in sorted(set(known_ids) - present)]


def ran_ids(comments: list, bot: str) -> set:
    """The jobs the Runs ledger's schedule-start lines name (the bot's own
    lines only): those a removal is sent for when their file is gone."""
    out = set()
    for comment in comments:
        if ((comment.get("user") or {}).get("login")) != bot:
            continue
        match = starts._SCHEDULE_START.match(comment.get("body") or "")
        if match:
            out.add(match.group(2))
    return out
