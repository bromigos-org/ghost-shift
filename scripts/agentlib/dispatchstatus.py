from __future__ import annotations

import json
import os
import tempfile

from . import held, prompts
from .config import Config

KINDS = ("work", "review", "schedule")


def queued(action: dict, run: int = 0) -> None:
    action["dispatch"] = {"state": "queued", **({"run": run} if run else {})}


def asked(action: dict, why: str) -> None:
    """A start whose answer never came: it may be on its way, and the next tick asks again (agentlib/forgestarts.py)."""
    action["dispatch"] = {"state": "queued", "why": why, "answered": False}


def finish(plan: dict, cfg: Config) -> None:
    actions = [a for a in plan.get("actions", []) if a.get("type") == "work"]
    accepted = [a for a in actions if (a.get("dispatch") or {}).get("state") == "queued"]
    facts = plan.get("status") or {}
    eligible = {(i.get("repo"), i.get("number")) for i in facts.get("items", [])
             if not i.get("pull") and cfg.label("ready") in i.get("labels", []) and not cfg.is_trial(i.get("repo") or "")}
    selected = (plan.get("ready_held") or {}).get("started")
    planned_ready = {(a.get("repo"), a.get("issue")) for a in actions if a.get("mode") == "new"} & eligible
    started_ready = {(a.get("repo"), a.get("issue")) for a in accepted if a.get("mode") == "new"} & eligible
    active = (plan.get("active_runs") or {}).get("work")
    plan["execution"] = {
        "ready_started": len(started_ready) if selected == len(planned_ready) else None,
        "slots_in_use": len(active) + len(accepted) if isinstance(active, list) else None,
    }
    if isinstance(plan.get("ready_held"), dict):
        plan["ready_held"] = after_act(plan)
    if isinstance(plan.get("ready_held"), dict) and plan["ready_held"].get("line"):
        plan["ready_held"]["line"] = ready(plan)["line"]


def refused_new(plan: dict) -> int:
    """How many new starts of this plan Act refused for GitHub's allowance."""
    return sum(1 for a in plan.get("actions") or [] if a.get("type") == "work" and a.get("mode") == "new"
               and (a.get("dispatch") or {}).get("cause") == "allowance")


def after_act(plan: dict) -> dict:
    """The ready tickets' reading once Act has gone through the plan: the
    new starts it refused for GitHub's allowance are held by that
    (`allowance`), and give their slots back, so tickets the plan held for a
    slot wait for the allowance too, as many as slots are free now. On
    2026-12-23 the plan said "40 of 40 in use" and 19 ghosts worked."""
    found = dict(plan["ready_held"])
    held = dict(found.get("held") or {})
    refused = refused_new(plan)
    if not refused:
        return found
    now, waiting = slots(plan), held.get("queued-slots")
    free = max(0, now["capacity"] - now["in_use"]) if isinstance(now.get("capacity"), int) and isinstance(now.get("in_use"), int) else 0
    moved = min(waiting, free) if isinstance(waiting, int) else 0
    if moved:
        held["queued-slots"] = waiting - moved
        if not held["queued-slots"]:
            held.pop("queued-slots")
    held["allowance"] = refused + moved
    return {**found, "held": held}


def started(plan: dict) -> int | None:
    execution = plan.get("execution")
    value = execution.get("ready_started") if isinstance(execution, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    reading = plan.get("ready_held")
    return 0 if isinstance(reading, dict) and reading.get("started") == 0 else None


def slots(plan: dict) -> dict:
    fleet = plan.get("fleet")
    reading = fleet.get("slots") if isinstance(fleet, dict) else None
    found = reading.copy() if isinstance(reading, dict) else {}
    execution = plan.get("execution")
    value = execution.get("slots_in_use") if isinstance(execution, dict) else None
    capacity = found.get("capacity")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0 and isinstance(capacity, int) and capacity >= 0:
        found["in_use"] = min(value, capacity)
    else:
        found.pop("in_use", None)
    return found


def ready(plan: dict) -> dict:
    found = dict(plan.get("ready_held") or {})
    selected = found.get("started", 0)
    dispatched = started(plan)
    found["selected"], found["started"] = selected, dispatched or 0
    found["held"] = dict(found.get("held") or {})
    unconfirmed = selected - (dispatched or 0) - (refused_new(plan) if found["held"].get("allowance") else 0) if isinstance(selected, int) else 0
    if unconfirmed > 0:
        found["held"]["dispatch"] = unconfirmed
    if isinstance(found.get("ready"), int):
        outcome = f"{dispatched} dispatched" if dispatched is not None else "dispatch unconfirmed"
        found["line"] = f"{found['ready']} ready, {selected} selected, {outcome} this tick"
        if found["held"]:
            words = {**held.READY_HELD, "working": "marked working", "dispatch": "without a confirmed dispatch",
                     "allowance": "not started: what is left of GitHub's allowance is kept for the runs going (until its reset)"}
            found["line"] += "; held: " + ", ".join(f"{n} {words.get(kind, kind)}" for kind, n in found["held"].items())
        now = slots(plan)
        if isinstance(now.get("in_use"), int):
            found["line"] += f". Work slots after Act: {now['in_use']} of {now['capacity']} in use"
        if found.get("plane"):
            found["line"] += ". " + found["plane"]
        if found.get("forge"):
            found["line"] += (" " if found.get("plane") else ". ") + found["forge"]
    return found


def waiting(action: dict) -> tuple[str, str]:
    receipt = action.get("dispatch") or {}
    why = prompts.one_line(receipt.get("why") or "", 300)
    match receipt.get("state"):
        case "queued":
            return "Queued · awaiting workflow", why
        case "failed":
            return "Start failed" + (f" · {why}" if why else ""), why
        case "not_started":
            return "Not started" + (f" · {why}" if why else ""), why
        case "attempted":
            return "Dispatch attempted · outcome unconfirmed", why
        case _:
            return "Selected · dispatch unconfirmed", why


def save(path: str, plan: dict) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=parent, delete=False) as handle:
        temporary = handle.name
        try:
            json.dump(plan, handle, ensure_ascii=True)
            handle.flush()
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
