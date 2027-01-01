"""An observer of each company's planner and wake-up job that runs apart
from the planner (ticket 2851, control#4397; docs/shift-doctor.md, "When the
planner stops").

The planner starts the shift doctor, and the planner watch runs in the same
company's GitHub Actions, so a company whose planner or Actions stopped can
take its alarm down with it. This is the deciding half of an observer the
lab runs on its own clock (its wiring, the schedule and the reads of each
company's kept runs through the account broker, is a ticket of its own): a
plain function of one company's runs as the session store keeps them
(scripts/planner_watch.py `store_runs`, the same shape `Collector.tick_runs`
gives) and of what the observer itself remembered from its last look.

Two signals per company, each against the company's own limit
(business.yml `limits.planner_stopped_cycles` missed cycles of
`limits.tick_minutes`; 3 of 10 minutes unless it says), judged exactly as
the doctor's `planner_stopped` judges them (`doctor.planner_status`):

    planner   tick.yml last finished a cycle
    wakeup    heartbeat.yml last succeeded

What the observer adds is memory, so the finding does not depend on how far
back a read reaches:

  - each signal's last success and latest error are kept between looks, so
    when the runs age out of the read window (or no run can be read) the
    report still says when each was last good and what last went wrong;
  - one finding per company lists each stale signal with its latest
    available error. It opens when either signal is past the limit, is kept
    while the runs cannot be read, have aged out or the company is paused,
    and clears only when both signals are fresh (a company with no timer
    pool, every beat skipped, has no wake-up signal to wait for).

`observe` takes one company, `observe_all` several; both return the new
memory for the caller to keep. No network, no clock of its own, and nothing
of the planner: the planner never imports it, and it does not import the
planner (nor its starts, start_check.py). Standard library only.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from . import doctor

__all__ = ["SIGNALS", "FAILED", "observe", "observe_all", "finding_key"]

# Each signal: the doctor's part it is, and its workflow.
SIGNALS = {"planner": "tick", "wakeup": "heartbeat"}
# A run that ended in one of these is an error of its signal.
FAILED = ("failure", "startup_failure", "timed_out")
# The part's states that count as fresh: it did its work within the limit,
# or (the wake-up job only) it does not run here at all.
_FRESH = ("running", "off")


def finding_key(company: str) -> str:
    return f"planner_observer:{company}"


def _remembered(memory, kind: str, part: str) -> dict | None:
    found = ((memory or {}).get(kind) or {}).get(part) if isinstance(memory, dict) else None
    return found if isinstance(found, dict) and doctor.parse_time(found.get("at")) else None


def _newest_failure(runs, failed) -> dict | None:
    """The newest error the runs show: the newest run of the read that ended
    in failure, or the caller's read of a failure (`failed`, with its job,
    step and error line), whichever started later; the same run's details
    are kept together (`_later`)."""
    given = None
    if isinstance(failed, dict) and failed.get("id") and doctor.parse_time(failed.get("at")):
        given = {k: failed.get(k) for k in ("id", "at", "url", "conclusion", "job", "step", "error") if failed.get(k) is not None}
    found = [r for r in runs or [] if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") in FAILED
             and doctor.parse_time(r.get("created_at"))]
    if not found:
        return given
    # When it started, as the doctor's own read of a failure says it (scripts/doctor.py `Collector.last_failure`).
    newest = max(found, key=lambda r: doctor.parse_time(r.get("created_at")))
    seen = {"id": newest.get("id"), "at": doctor.iso(doctor.parse_time(newest.get("created_at"))),
            "url": newest.get("url"), "conclusion": newest.get("conclusion")}
    return _later(given, seen)


def _later(a: dict | None, b: dict | None) -> dict | None:
    """The later of two failures by when they started. Two reads of the same
    run are one failure: every detail either read holds is kept, `a`'s first."""
    if not a or not b:
        return a or b
    if a.get("id") is not None and a.get("id") == b.get("id"):
        return {**{k: v for k, v in b.items() if v}, **{k: v for k, v in a.items() if v}}
    return a if doctor.parse_time(a["at"]) >= doctor.parse_time(b["at"]) else b


def _fingerprint(stale: list, errors: dict) -> str:
    facts = {"stale": stale, "errors": {name: (errors.get(name) or {}).get("id") for name in stale}}
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()[:16]


def observe(company: dict, memory: dict | None, now: datetime) -> dict:
    """One look at one company. `company`: {name, control_repo,
    cycle_minutes, limit_cycles, enabled, workflows: {tick, heartbeat:
    {state}}, runs: the kept runs of the read window ({from, tick,
    heartbeat}) or None when they could not be read, failed: {tick,
    heartbeat: the newest failed run with its error line}}. `memory`: what
    the last look returned as `memory` (None the first time).

    Returns {company, state, line, signals, finding, event, memory}: `state`
    as `doctor.planner_status` says it (running, paused, stopped, unread),
    `line` the report line with the last planner completion and wake-up
    success, `signals` each signal's last success, state and latest error,
    `finding` the open finding or None, `event` one of opened, updated, kept,
    cleared or none."""
    name = str(company.get("name") or company.get("control_repo") or "")
    memory = memory if isinstance(memory, dict) else {}
    runs = company.get("runs")
    failed = company.get("failed") if isinstance(company.get("failed"), dict) else {}
    # What the last look knew stands in for the part of the history the read no longer holds.
    history = {}
    for part in SIGNALS.values():
        last = _remembered(memory, "last_ok", part)
        if last:
            history[part] = {"last_ok": {"at": last["at"], "url": last.get("url")}}
    data = {"control_repo": company.get("control_repo") or name, "taken_at": doctor.iso(now),
            "tick_runs": runs if isinstance(runs, dict) else {},
            "planner": {"cycle_minutes": company.get("cycle_minutes") or 10, "limit_cycles": company.get("limit_cycles") or 3,
                        "enabled": company.get("enabled") or "", "workflows": company.get("workflows") or {}, "history": history}}
    if not isinstance(runs, dict):
        # Nothing read: each part unread (its success from memory is still said), never judged.
        data["tick_runs"] = {"from": None}
    status = doctor.planner_status(data)
    finding = memory.get("finding") if isinstance(memory.get("finding"), dict) else None
    if status is None:
        return {"company": name, "state": "unread", "line": "The company's planner could not be looked at (no control repository).",
                "signals": {}, "finding": finding, "event": "kept" if finding else "none", "memory": memory}
    last_ok, errors, signals = {}, {}, {}
    for word, part in SIGNALS.items():
        found = status["parts"][part]
        last_ok[part] = ({"at": found["last_ok"], "url": found.get("last_ok_url")} if found.get("last_ok") else _remembered(memory, "last_ok", part))
        seen = _newest_failure((runs or {}).get(part) if isinstance(runs, dict) else None, failed.get(part))
        errors[part] = _later(seen, _remembered(memory, "error", part))
        signals[word] = {"workflow": found["workflow"], "state": found["state"], "last_ok": (last_ok[part] or {}).get("at"),
                         "minutes": found.get("minutes"), "error": doctor._failure_line(errors[part]) if errors[part] else None}
    stale = [word for word, part in SIGNALS.items() if part in status["stopped"]]
    fresh = not status["paused"] and all(status["parts"][part]["state"] in _FRESH for part in SIGNALS.values())
    event = "none"
    if stale:
        lines = [f"{word}: `{signals[word]['workflow']}` " + (f"last good at {signals[word]['last_ok']}" if signals[word]["last_ok"] else "never seen good")
                 + f", {signals[word]['minutes']} min, over the limit of {status['limit']:.0f} min ({status['cycles']} missed cycles of "
                 f"{status['cycle']} min). Latest error: "
                 + (signals[word]["error"] or "none read") for word in stale]
        print_ = _fingerprint(stale, {word: errors[SIGNALS[word]] for word in stale})
        opened = (finding or {}).get("opened") or doctor.iso(now)
        event = "opened" if not finding else ("kept" if finding.get("fingerprint") == print_ else "updated")
        finding = {"key": finding_key(name), "company": name, "opened": opened, "stale": stale, "lines": lines, "fingerprint": print_,
                   "summary": f"{name}: " + " and ".join(stale) + " stale. " + " ".join(lines)}
    elif finding and fresh:
        finding, event = None, "cleared"
    elif finding:
        # Paused, unread or aged past what can be judged: the finding stands as it was.
        event = "kept"
    new_memory = {"last_ok": {part: last_ok[part] for part in SIGNALS.values() if last_ok[part]},
                  "error": {part: errors[part] for part in SIGNALS.values() if errors[part]},
                  "finding": finding, "seen": doctor.iso(now)}
    return {"company": name, "state": status["state"], "line": status["line"], "signals": signals, "finding": finding, "event": event,
            "memory": new_memory}


def observe_all(companies: list, memory: dict | None, now: datetime) -> tuple[list, dict]:
    """One look at each company: (observations, the new memory by company).
    A company not in this look keeps what was remembered of it."""
    memory = dict(memory) if isinstance(memory, dict) else {}
    out = []
    for company in companies or []:
        if not isinstance(company, dict):
            continue
        seen = observe(company, memory.get(str(company.get("name") or company.get("control_repo") or "")), now)
        memory[seen["company"]] = seen["memory"]
        out.append(seen)
    return out, memory
