"""The model accounts' usage and what each project shipped, as session-store
events (docs/sessions.md, "Accounts and releases"):

* `account.usage`, one per account, from the status feed's `accounts[]`
  (the Accounts ledger's latest usage line and any rest), in the company's
  standing session `accounts:<engine>` (adapter `accounts`). Sent every
  tick; the store writes a reading only when it changed.
* `release.published`, one per release or deploy, from the plan's `shipped`
  (agentlib/shipments.py), in the project's standing session
  `release:<repository number>` (adapter `release`), keyed by the release, so
  the store keeps each once.

* `fleet.tick`, one per tick, from the plan's `fleet` and `ready_held`
  (the work slots, the runs on each runner set, the ready tickets and how
  many started) and whether the tick's Act went through, in the company's
  standing session `wakes:engine` (adapter `wakes`), keyed by the tick's
  run; a tick that failed before it kept anything is sent as not ok, with
  nothing else. Each runner set's size comes from the shift doctor's state
  (`runner_sizes`, the lab repository's files), or is left out.

Metadata only: account numbers, windows, shares and times; tags, run ids,
commit ids, pull request numbers, runner labels and counts. Decides nothing; the planner, policy.py
and start_check.py never import it.
"""

from __future__ import annotations

import hashlib
import json
import re

from . import dispatchstatus, markers, sessionids, wakes

__all__ = ["account_events", "plan_events", "release_events", "fleet_events", "failed_tick_events", "ENGINE", "ACT_OUTCOMES", "FAILED_CONCLUSIONS"]

ENGINE = "claude"      # the status feed's accounts are the business's Claude accounts
TICK = {"kind": "planner", "id": "tick"}


def _digest(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def account_events(tenant: str, feed: dict | None) -> list:
    """Each account's reading, as the store keeps it. `tenant`: the store's
    tenant slug (the business's broker name), as every writer here takes it;
    the session id is made from its tenant id (sessionids.tenant_id)."""
    if not isinstance(feed, dict) or not isinstance(feed.get("generated_at"), str):
        return []
    anchor = f"accounts:{ENGINE}"
    session = {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(tenant), anchor), "kind": "accounts", "title": "Model accounts"}
    out = []
    for entry in feed.get("accounts") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("number"), int) or isinstance(entry.get("number"), bool):
            continue
        number = str(entry["number"])
        used = entry.get("utilization")
        known = isinstance(used, (int, float)) and not isinstance(used, bool)
        resting = entry.get("state") == "resting"
        payload = {"engine": ENGINE, "account": number, "label": f"account {number}", "state": "resting" if resting else "available",
                   "until": entry.get("until") if resting else None, "used_pct": round(used * 100) if known else None,
                   "window": entry.get("window") if known else None, "resets_at": entry.get("resets_at") if known else None,
                   # The reading's own time; with no usage line, the feed's (what it says of the rest is as of now).
                   "as_of": entry.get("as_of") or feed["generated_at"]}
        five = entry.get("five_hour")
        if isinstance(five, dict) and isinstance(five.get("utilization"), (int, float)) and not isinstance(five.get("utilization"), bool):
            # The five-hour window coding fills, beside the week, with its own reading's time.
            payload.update(five_hour_pct=round(five["utilization"] * 100), five_hour_resets_at=five.get("resets_at"), five_hour_as_of=five.get("as_of"))
        for key in ("scheduled", "coding"):
            # How much of the window went to scheduled jobs and to coding, in
            # whole percent of the week (docs/schedules.md, "Claude, in order").
            share = entry.get(key)
            if known and isinstance(share, (int, float)) and not isinstance(share, bool):
                payload[f"{key}_pct"] = round(share * 100)
        payload = {k: v for k, v in payload.items() if v is not None}
        # The key is the reading, not the tick: with no usage, the as_of is
        # the feed's and moves every tick, so it is left out of the key, and
        # the store keeps the first such reading until something in it
        # changes (sessions/sources.py `reading`, the same rule).
        reading = payload if known else {k: v for k, v in payload.items() if k != "as_of"}
        out.append({"type": "account.usage", "session": session, "occurred_at": feed["generated_at"], "actor": TICK,
                    "source": {"adapter": "accounts", "key": f"accounts/{ENGINE}/{number}/{_digest(reading)}"}, "class": "index", "payload": payload})
    return out


def _reading_event(tenant: str, engine: str, account: str, title_at: str, payload: dict) -> dict:
    """One plan's reading in `accounts:<engine>`, keyed by the reading
    without its time when it has no usage share (sessions/sources.py `reading`)."""
    anchor = f"accounts:{engine}"
    session = {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(tenant), anchor), "kind": "accounts", "title": "Model accounts"}
    payload = {k: v for k, v in payload.items() if v is not None}
    reading = payload if payload.get("used_pct") is not None else {k: v for k, v in payload.items() if k != "as_of"}
    return {"type": "account.usage", "session": session, "occurred_at": title_at, "actor": TICK,
            "source": {"adapter": "accounts", "key": f"accounts/{engine}/{account}/{_digest(reading)}"}, "class": "index", "payload": payload}


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 9 else None


def _plan_window(entry) -> dict | None:
    """One window of the ChatGPT plan's reading from the plan's
    `accounts.gpt_usage` ({utilization, resets_at, as_of}), or None."""
    if not isinstance(entry, dict):
        return None
    used = entry.get("utilization")
    if not isinstance(used, (int, float)) or isinstance(used, bool) or not 0 <= used <= 10 or not isinstance(entry.get("resets_at"), str):
        return None
    return {"used_pct": round(used * 100), "resets_at": entry["resets_at"], "as_of": entry.get("as_of") if isinstance(entry.get("as_of"), str) else None}


def plan_events(tenant: str, feed: dict | None, plan: dict, doctor_state: dict | None) -> list:
    """The plans beside the Claude accounts (sessions/plans.py):
    the ChatGPT plan's reading (engine `codex`): its used share of its week
    (and of its five-hour window), as a Claude account's, from the plan's
    `accounts.gpt_usage` (the gate's x-codex-* headers, account 0's usage
    lines); resting until its limit lifts, from account 0's limit lines in
    the plan's `accounts.gpt_until` (as of its last refusal,
    `accounts.gpt_refused_at`), or while a window reads 100% or more,
    until that window resets. And the Copilot plan's month (engine
    `copilot`: credits used of the allowance, the gateway's estimate, from
    the shift doctor's state `plans.copilot`, kept by its last run that read
    the lab). Sent every tick; the store writes a reading only when it changed."""
    if not isinstance(feed, dict) or not isinstance(feed.get("generated_at"), str):
        return []
    at = feed["generated_at"]
    accounts = (plan or {}).get("accounts") or {}
    gpt_until = accounts.get("gpt_until")
    rests = [gpt_until] if isinstance(gpt_until, str) and gpt_until > at else []
    readings = accounts.get("gpt_usage") if isinstance(accounts.get("gpt_usage"), dict) else {}
    week, five = _plan_window(readings.get("seven_day")), _plan_window(readings.get("five_hour"))
    for window in (week, five):
        if window and window["used_pct"] >= 100 and window["resets_at"] > at:
            rests.append(window["resets_at"])
    until = max(rests) if rests else None
    reading = {"engine": "codex", "account": "plan", "label": "ChatGPT plan", "state": "resting" if until else "available", "until": until, "as_of": at}
    main = week or five
    if main:
        reading.update(used_pct=main["used_pct"], window="seven_day" if week else "five_hour", resets_at=main["resets_at"], as_of=main["as_of"] or at)
    refused = accounts.get("gpt_refused_at")
    if rests and isinstance(refused, str) and refused <= at and refused > str(reading["as_of"] or ""):
        # A refusal is news of the plan too: of two companies' word on it the newer is shown (sessions/plans.py), and on
        # 2026-12-22 a reading of 16:15Z showed it available for hours between the runs it refused.
        reading["as_of"] = refused
    if week and five:
        reading.update(five_hour_pct=five["used_pct"], five_hour_resets_at=five["resets_at"], five_hour_as_of=five["as_of"])
    out = [_reading_event(tenant, "codex", "plan", at, reading)]
    copilot = ((doctor_state or {}).get("plans") or {}).get("copilot") if isinstance((doctor_state or {}).get("plans"), dict) else None
    if isinstance(copilot, dict) and _count(copilot.get("used")) is not None and _count(copilot.get("limit")) and \
            isinstance(copilot.get("month"), str) and re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", copilot["month"]) and isinstance(copilot.get("as_of"), str):
        year, month = (int(p) for p in copilot["month"].split("-"))
        resets = f"{year + (month == 12):04d}-{month % 12 + 1:02d}-01T00:00:00Z"
        out.append(_reading_event(tenant, "copilot", "plan", at, {"engine": "copilot", "account": "plan", "label": "Copilot plan", "state": "available",
                                                                  "used": copilot["used"], "limit": copilot["limit"], "resets_at": resets,
                                                                  "as_of": copilot["as_of"]}))
    return out


def release_events(tenant: str, shipped) -> list:
    """Each release or deploy in the plan's `shipped`, in its project's session."""
    out = []
    for entry in shipped or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("repo_id"), int) or entry.get("kind") not in ("release", "deploy"):
            continue
        anchor = f"release:{entry['repo_id']}"
        session = {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(tenant), anchor), "kind": "release", "title": f"{entry.get('repo')} releases"}
        payload = {k: entry.get(k) for k in ("repo", "repo_id", "kind", "id", "name", "url", "at", "sha", "previous", "prerelease", "where", "workflow",
                                             "complete", "commits")}
        payload["prs"] = [{"pr": n} for n in entry.get("prs") or [] if isinstance(n, int) and n > 0][:250]
        payload = {k: v for k, v in payload.items() if v is not None}
        out.append({"type": "release.published", "session": session, "occurred_at": entry.get("at"), "actor": TICK,
                    "source": {"adapter": "release", "key": f"release/{entry['repo_id']}/{entry['kind']}/{entry.get('id')}"}, "class": "index",
                    "payload": payload})
    return out


# What the tick's Act step came to (GitHub's step outcome), as the tick kept it.
ACT_OUTCOMES = ("success", "failure", "skipped", "cancelled")
# A tick run that ended so, having kept nothing for the store, failed.
FAILED_CONCLUSIONS = ("failure", "timed_out", "startup_failure")
SETS = ("lane", "amd64", "public")
MAX_RUNNERS = 12


def fleet_events(tenant: str, run_id: int, at, plan: dict, act: str, doctor_state: dict | None) -> list:
    """One tick's fleet reading (docs/sessions.md, "The fleet"): `ok`
    (its plan was made, and Act succeeded or had nothing to do; null for a
    tick kept before the tick said), `act`, `self_starts` (one sentence
    while the merge-share guard slows the system's own tickets, else left
    out), `lead_may` (the stopped tickets the lead may move now), `started` and `ready` (the
    ready tickets, and how many of them started: the plan's `ready_held`,
    null when it could not read them), `slots` and `runners` (the plan's
    `fleet`), each set with its size from the shift doctor's state when it
    has one (`max`, `max_as_of`). Nothing is filled in that the tick did
    not say."""
    if not isinstance(run_id, int) or run_id <= 0 or not at:
        return []
    plan = plan if isinstance(plan, dict) else {}
    held = plan.get("ready_held") if isinstance(plan.get("ready_held"), dict) else {}
    fleet = plan.get("fleet") if isinstance(plan.get("fleet"), dict) else {}
    act = act if act in ACT_OUTCOMES else None
    at = at if isinstance(at, str) else markers.iso(at)
    payload = {"run_id": run_id, "at": at, "ok": None if act is None else act in ("success", "skipped"), "act": act,
               "started": dispatchstatus.started(plan), "ready": _count(held.get("ready"))}
    if isinstance(plan.get("self_starts"), str) and plan["self_starts"]:
        payload["self_starts"] = plan["self_starts"][:400]
    if isinstance(plan.get("lead_may"), list):
        payload["lead_may"] = plan["lead_may"]       # an empty one says there is nothing; absent, that the tick did not look
    slots = dispatchstatus.slots(plan)
    if slots and _count(slots.get("capacity")) is not None and _count(slots.get("in_use")) is not None:
        payload["slots"] = {"in_use": slots["in_use"], "capacity": slots["capacity"]}
    sizes = ((doctor_state or {}).get("runner_sizes") or {}) if isinstance((doctor_state or {}).get("runner_sizes"), dict) else {}
    known = sizes.get("sets") if isinstance(sizes.get("sets"), dict) else {}
    runners = []
    for entry in fleet.get("runners") or []:
        if not isinstance(entry, dict) or entry.get("set") not in SETS or not isinstance(entry.get("label"), str) or not entry["label"]:
            continue
        if _count(entry.get("running")) is None or _count(entry.get("queued")) is None:
            continue
        row = {"set": entry["set"], "label": entry["label"][:80], "running": entry["running"], "queued": entry["queued"]}
        size = _count(known.get(entry["label"]))
        if size is not None and isinstance(sizes.get("as_of"), str):
            row.update(max=size, max_as_of=sizes["as_of"])
        runners.append(row)
    if fleet:
        payload["runners"] = runners[:MAX_RUNNERS]
    return [wakes.fleet_event(tenant, run_id, at, {k: v for k, v in payload.items() if v is not None})]


def failed_tick_events(tenant: str, run: dict) -> list:
    """A tick run that failed before it kept anything for the store: its
    reading is that it was not ok, and nothing more."""
    if not isinstance(run, dict) or not isinstance(run.get("id"), int) or run.get("conclusion") not in FAILED_CONCLUSIONS:
        return []
    at = run.get("run_started_at") or run.get("created_at")
    if not isinstance(at, str) or not at:
        return []
    return [wakes.fleet_event(tenant, run["id"], at, {"run_id": run["id"], "at": at, "ok": False})]
