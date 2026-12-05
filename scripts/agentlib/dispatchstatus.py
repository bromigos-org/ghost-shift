from __future__ import annotations

import json
import os
import tempfile

from . import held, prompts
from .config import Config

KINDS = ("work", "review", "schedule")


def queued(action: dict, run: int = 0) -> None:
    action["dispatch"] = {"state": "queued", **({"run": run} if run else {})}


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
    if isinstance(plan.get("ready_held"), dict) and plan["ready_held"].get("line"):
        plan["ready_held"]["line"] = ready(plan)["line"]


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
    if isinstance(selected, int) and selected > (dispatched or 0):
        found["held"]["dispatch"] = selected - (dispatched or 0)
    if isinstance(found.get("ready"), int):
        outcome = f"{dispatched} dispatched" if dispatched is not None else "dispatch unconfirmed"
        found["line"] = f"{found['ready']} ready, {selected} selected, {outcome} this tick"
        if found["held"]:
            words = {**held.READY_HELD, "working": "marked working", "dispatch": "without a confirmed dispatch"}
            found["line"] += "; held: " + ", ".join(f"{n} {words.get(kind, kind)}" for kind, n in found["held"].items())
        if found.get("plane"):
            found["line"] += ". " + found["plane"]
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
