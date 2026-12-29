"""What wakes the system, for the session store (docs/sessions.md, "What wakes
the system").

Every trigger and listener the engine has, each as a definition the store
keeps (`wake.defined`: what it listens for, what it starts, where it lives,
how the store counts it) and, for the ones only the tick can see, one event
per firing (`wake.fired`): the tick itself (and whether the heartbeat, the
tracker's doorbell, GitHub's clock or a person started it), the heartbeat's
beats, and what the shift doctor filed and re-ran. The other firings the store
already holds as its own events (a ghost's run starting, a review, a verdict,
a scheduled run, an answer, a choice, a note, the owner's words, an edition
published), and a definition names which (`counted_by`). One listener lives
outside the engine (the lab's alerts to the owner's messages); it is listed,
with where it lives, and never counted here.

All of it goes to the company's standing session `wakes:engine` (adapter
`wakes`); a definition is written only when it changed, a firing once by its
key. Metadata only: names, times, run ids, repositories and issue numbers.

Decides nothing; the planner, policy.py and start_check.py never import it.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

from . import markers, sessionids

__all__ = ["CATALOGUE", "COUNTED_BY", "definition_events", "tick_events", "fleet_event", "heartbeat_events", "doctor_events", "by_of", "LOOKBACK_DAYS", "ANCHOR"]

ANCHOR = "wakes:engine"
LOOKBACK_DAYS = 3
TICK = {"kind": "planner", "id": "tick"}
# How the store counts a trigger's firings (sessions/wakes.py): `fired`, the
# tick's own `wake.fired` events; the others, the store's own events of a kind;
# `outside`, not counted by the engine at all.
COUNTED_BY = ("fired", "work_starts", "review_starts", "verdicts", "schedule_runs", "wrapup_runs", "answers", "choices", "notes", "intake",
              "directions", "feedback", "editions_published", "sessions_registered", "outside")

# (id, name, what it listens for, what it starts, where it lives, counted_by)
CATALOGUE = (
    ("heartbeat", "Heartbeat", "every hour at :43 (GitHub's clock); each beat starts the next one",
     "a tick now, then waits for the tracker's doorbell until the next beat", ".github/workflows/heartbeat.yml", "fired"),
    ("tick", "Tick", "every ten minutes: started by the heartbeat, by the tracker's doorbell, by GitHub's clock at :07, :17 … as a fall-back, or by hand",
     "the planner: ghost runs, reviews, merges, scheduled jobs, tickets, the status feed and the session store", ".github/workflows/tick.yml", "fired"),
    ("bell", "Tracker doorbell", "the tracker's webhook: a work item or a comment changed in Plane",
     "the tick early, at most once every two minutes", "the account broker's webhook port and the heartbeat", "fired"),
    ("event_tick", "A verdict or a run that ended", "a review's verdict, or a ghost's run ending",
     "the tick at once, to merge, start a fix round, retry or ask (one waiting at most)", "scripts/wake_tick.py, from review.yml and work.yml", "fired"),
    ("ticket_ready", "A ticket handed to a ghost", "a ticket marked ready, or assigned to a ghost (GitHub, Plane, Linear), seen by a tick",
     "a ghost's run on it (work.yml)", "the tick's planner", "work_starts"),
    ("review", "A pull request to review", "a ghost's pull request whose checks finished, seen by a tick",
     "the gate review, and a second reviewer on high-risk paths (review.yml)", "the tick's planner", "review_starts"),
    ("verdict", "A review's verdict", "a reviewer's verdict arriving",
     "a fix round, the merge, or a person's card", "the review job and the tick", "verdicts"),
    ("schedule", "A scheduled job's time", "each scheduled job's times of day (schedules/)",
     "that job's run (schedule.yml)", "the tick's planner", "schedule_runs"),
    ("schedule_event", "Something a scheduled job starts on", "a pull request with a label merged, a release, a tracker item moving, an admin "
     "read changing (a job's `on`), seen by a tick: GitHub every 10 minutes, Plane within seconds through its doorbell",
     "that job's run (schedule.yml), each event once, under its caps", "the tick's planner and the Schedule events ledger", "schedule_runs"),
    ("meeting", "A call's record", "a call's notes and transcript arriving (Meet or the tracker)",
     "the call's wrap-up job; it skips when no new record came", "the wrap-up job's own runs", "wrapup_runs"),
    ("answer", "A card answered", "an answer to a ghost's or the lead's question, from any screen",
     "the lead files the follow-up work it asked for", "the session store and the lead", "answers"),
    ("choice", "A choice on a card", "try again, narrower, hand off, drop, accept or decline, from any screen",
     "the tick carries it out", "the session store and the tick", "choices"),
    ("note", "A note to a session", "a note from a person, a ghost or VECTOR to a session",
     "delivered between that session's turns, as information", "the session store", "notes"),
    ("owner_words", "The owner's words", "what the owner tells VECTOR (BRODEC, the watch)",
     "the lead: a start request, a question, or nothing", "the lead (from the BRODEC bridge)", "intake"),
    ("direction", "Direction", "the direction bar on any screen",
     "the lead reads it and answers", "the session store and the lead", "directions"),
    ("feedback", "Feedback", "a thumbs up or down on a session, a job or a ghost",
     "the lead drafts a change when it repeats", "the session store and the lead", "feedback"),
    ("doctor_tickets", "The shift doctor's tickets", "the shift doctor's findings, each hour",
     "a ticket for each new finding (and a ghost on it in act mode)", "the shift doctor's file job", "fired"),
    ("doctor_reruns", "The shift doctor's re-runs", "a job whose lab runner was stopped, not its code",
     "one re-run of that job", "the shift doctor's file job", "fired"),
    ("publisher", "Edition publisher", "a proof edition someone published",
     "a read-only copy off the lab", "the edition publisher (a CronJob of the session store)", "editions_published"),
    ("device_session", "A session on your computer", "a coding session starting on a person's own computer (Claude Code, Codex, BRODEC)",
     "its index in the store, and its mailbox", "the session store", "sessions_registered"),
    ("lab_alerts", "Critical lab alerts", "the lab's critical alerts",
     "a message to the owner (BRODEC)", "the lab's alert route and the BRODEC bridge (the lab's infrastructure repository), not this engine", "outside"),
)


def _digest(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def _session(tenant: str) -> dict:
    return {"anchor": ANCHOR, "id": sessionids.session_id(sessionids.tenant_id(tenant), ANCHOR), "kind": "wakes", "title": "What wakes the system"}


def _event(tenant: str, kind: str, at, key: str, payload: dict) -> dict:
    return {"type": kind, "session": _session(tenant), "occurred_at": at if isinstance(at, str) else markers.iso(at), "actor": TICK,
            "source": {"adapter": "wakes", "key": key}, "class": "index", "payload": {k: v for k, v in payload.items() if v is not None}}


def definition_events(tenant: str, now, wrapup_jobs=()) -> list:
    """Every trigger's definition (the store writes one only when it changed)."""
    out = []
    for trigger, name, listens, starts, where, counted in CATALOGUE:
        payload = {"trigger": trigger, "name": name, "listens_for": listens, "starts": starts, "where": where, "counted_by": counted}
        if counted == "wrapup_runs":
            payload["jobs"] = sorted(wrapup_jobs)[:20]
        out.append(_event(tenant, "wake.defined", now, f"wakes/{trigger}/def/{_digest(payload)}", payload))
    return out


def by_of(event: str, by: str, actor: str, triggering_actor: str) -> str:
    """What started a run, in fixed words: `clock` (GitHub's schedule),
    `heartbeat`, `bell` (the tracker's doorbell, through the heartbeat),
    `review` or `work` (a verdict or a run that ended, scripts/wake_tick.py)
    or `chain` (a heartbeat its last beat started), or `hand`."""
    if event == "schedule":
        return "clock"
    bot = actor == markers_bot() and triggering_actor == markers_bot()
    if event == "workflow_dispatch" and bot:
        # `review` and `work`: a verdict or a run that ended woke it (scripts/wake_tick.py).
        return {"heartbeat": "heartbeat", "bell": "bell", "review": "review", "work": "work"}.get(by, "chain")
    return "hand"


def markers_bot() -> str:
    from .github import ACTIONS_BOT  # the workflows' own token's login
    return ACTIONS_BOT


def tick_events(tenant: str, run_id: int, started_at, by: str) -> list:
    """This tick's own firing, and the doorbell's when it rang for it."""
    if not run_id or not started_at:
        return []
    out = [_event(tenant, "wake.fired", started_at, f"wakes/tick/{int(run_id)}", {"trigger": "tick", "at": started_at, "by": by, "run_id": int(run_id)})]
    if by == "bell":
        out.append(_event(tenant, "wake.fired", started_at, f"wakes/bell/{int(run_id)}", {"trigger": "bell", "at": started_at, "by": "tracker", "run_id": int(run_id)}))
    if by in ("review", "work"):
        out.append(_event(tenant, "wake.fired", started_at, f"wakes/event_tick/{int(run_id)}",
                          {"trigger": "event_tick", "at": started_at, "by": by, "run_id": int(run_id)}))
    return out


def fleet_event(tenant: str, run_id: int, at, payload: dict) -> dict:
    """One tick's fleet reading (`fleet.tick`, agentlib/storesources.py
    `fleet_events`), beside its firing in the same session, keyed by the
    tick's run: each tick once."""
    return _event(tenant, "fleet.tick", at, f"wakes/tick/{int(run_id)}/fleet", payload)


def heartbeat_events(tenant: str, runs: list, now: datetime) -> list:
    """The heartbeat's beats of the last days (GitHub's runs of heartbeat.yml)."""
    since = now - timedelta(days=LOOKBACK_DAYS)
    out = []
    for run in runs or []:
        at = run.get("created_at")
        moment = markers.parse_time(at) if isinstance(at, str) and at else None
        if not moment or moment < since or not isinstance(run.get("id"), int):
            continue
        actor = ((run.get("actor") or {}).get("login") or "")
        trigger = ((run.get("triggering_actor") or {}).get("login") or actor)
        by = "clock" if run.get("event") == "schedule" else ("chain" if actor == markers_bot() and trigger == markers_bot() else "hand")
        out.append(_event(tenant, "wake.fired", at, f"wakes/heartbeat/{run['id']}", {"trigger": "heartbeat", "at": at, "by": by, "run_id": run["id"]}))
    return out


def doctor_events(tenant: str, digests: list, state: dict | None, now: datetime, recent_reruns) -> list:
    """What the shift doctor filed (its digests' ticket markers, one firing
    per ticket) and re-ran (its saved state's re-runs), in the last days."""
    since = now - timedelta(days=LOOKBACK_DAYS)
    out = []
    for issue in digests or []:
        created = issue.get("created_at")
        moment = markers.parse_time(created) if isinstance(created, str) and created else None
        if not moment or moment < since:
            continue
        for (repo, number), run in sorted((markers.ticket_markers(issue.get("body") or "") or {}).items()):
            out.append(_event(tenant, "wake.fired", created, f"wakes/doctor_tickets/{repo}#{int(number)}",
                              {"trigger": "doctor_tickets", "at": created, "by": "doctor", "ref": f"{repo}#{int(number)}", "run_id": run}))
    for entry in recent_reruns(state, now) if state else []:
        at = entry["at"]
        key = hashlib.sha256(f"{at}|{entry['repo']}|{entry['job']}".encode()).hexdigest()[:24]
        out.append(_event(tenant, "wake.fired", at, f"wakes/doctor_reruns/{key}", {"trigger": "doctor_reruns", "at": at, "by": "doctor",
                                                                                 "ref": f"{entry['repo']} {entry['job']}".strip()}))
    return out
