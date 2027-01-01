#!/usr/bin/env python3
"""Decide what the agents do next. Reads GitHub; changes nothing.

    GH_TOKEN=... python3 scripts/plan.py --dry-run          # print the plan as JSON
    python3 scripts/plan.py --out plan.json                 # in tick.yml

The token comes from the environment (GH_TOKEN) and needs read access to the
organisation's repositories. `act.py` carries out the plan this writes.
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import json
import os
import re
import signal
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ledgers_fetch  # noqa: E402  (the store's lines of an open ticket the fetch left out)
import tick_github  # noqa: E402
from agentlib import brokerclient, markers, tickwords  # noqa: E402
from agentlib import batchreads, config, feed, ledgerread, ghosts as ghosts_mod, lanes as lanes_mod, plancost, planner, policy as policies, projects, prompts, readonce, runtime, schedules, shipments, trackers  # noqa: E402
from agentlib import kept as kept_mod  # noqa: E402
from agentlib import readahead, turns as turns_mod  # noqa: E402
from agentlib import memtrace  # noqa: E402
from agentlib import whole  # noqa: E402
from agentlib import incremental, labpulls, prshadow  # noqa: E402
from agentlib import brokerclient, filingreceipt, ghstatus, homes, starts  # noqa: E402
from agentlib import forgestarts  # noqa: E402
from agentlib import builderprs, dispatchstatus, refusedstarts  # noqa: E402
from agentlib import infrahold, pace as pace_mod  # noqa: E402
from agentlib import github as github_mod  # noqa: E402
from agentlib import alertevents  # noqa: E402  (the allowance, for the founders' channel)
from agentlib import sampler as sampler_mod  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, OutOfTime, RateLimited, api as github_api  # noqa: E402

HISTORY_NAMED = 100         # of the runs that are history, the newest ones the log names


def render_summary(plan: dict) -> str:
    lines = [f"## Tick for {plan['business']} at {plan['generated_at']}", ""]
    # What stops a whole tick comes first, where nobody can miss it.
    for warning in plan["warnings"]:
        if warning.startswith("LEDGERS UNREADABLE"):
            lines += [f"**{cell(warning)}**", ""]
    included = plan["repos"]["included"]
    lines.append(
        f"{len(included)} repositories in scope, {len(plan['repos']['excluded'])} left out"
        + (f", {len(plan['repos'].get('trial') or [])} trial" if plan["repos"].get("trial") else "") + ". "
        f"Accounts: {plan['accounts']['count']}"
        + (f", limited: {', '.join(plan['accounts']['limited'])}" if plan["accounts"]["limited"] else "")
        + f". Runs in progress: {len(plan['active_runs']['work'])} work, {len(plan['active_runs']['review'])} review, {len(plan['active_runs']['schedule'])} schedule."
    )
    lines.append("")
    held = dispatchstatus.ready(plan)
    if held.get("line"):
        lines += [f"**Ready tickets:** {prompts.one_line(held['line'], 1200)}", ""]
    if plan["actions"]:
        lines += ["### Decisions", "", "| Action | Where | Why |", "| --- | --- | --- |"]
        for action in plan["actions"]:
            lines.append(f"| {describe(action)} | {where(action)} | {cell(action['why'])} |")
    else:
        lines.append("### Decisions\n\nNothing to do.")
    lines.append("")
    if plan["waiting"]:
        lines += ["### Looked at and left alone", "", "| Where | State | Why |", "| --- | --- | --- |"]
        for item in plan["waiting"]:
            number = f"#{item['number']}" if item.get("number") else ""
            lines.append(f"| {item['repo']}{number} | {item['kind']} | {cell(item['why'])} |")
        lines.append("")
    if plan.get("trial_waiting"):
        # Trial repositories (`scope.trial_repos`): never the business's waits.
        lines += ["### Trial repositories, left alone", "", "| Where | State | Why |", "| --- | --- | --- |"]
        for item in plan["trial_waiting"]:
            number = f"#{item['number']}" if item.get("number") else ""
            lines.append(f"| {item['repo']}{number} | {item['kind']} | {cell(item['why'])} |")
        lines.append("")
    if plan.get("job_labels"):
        lines += ["### Labels a job changed on the lab's forge", ""] + [f"- {item['repo']}#{item['number']}: {cell(item['said'])}" for item in plan["job_labels"]] + [""]
    if plan["schedules"]:
        lines += ["### Schedules", "", "| Schedule | When | Now |", "| --- | --- | --- |"]
        for item in plan["schedules"]:
            lines.append(f"| {item['id']} | {item['when']} | {'RUN: ' if item['due'] else ''}{cell(item.get('why', ''))} |")
        lines.append("")
    if plan.get("groom_report"):
        lines += ["### Grooming", ""] + [f"- {cell(line)}" for line in plan["groom_report"]] + [""]
    for source in trackers.SOURCES:
        updates, notes = plan.get(f"{source.kind}_updates"), plan.get(f"{source.kind}_notes")
        if notes or updates:
            lines += [f"### {source.name}", "", f"{len(updates or [])} update(s) for {source.name} this tick (the broker skips the ones {source.name} has).", ""]
            if notes:
                lines += ["| Item | Left alone |", "| --- | --- |"]
                lines += [f"| {cell(note.get('ref', ''))} | {cell(note.get('why', ''))} |" for note in notes]
            lines.append("")
    resend, notes = plan.get("tracker_resend") or [], plan.get("tracker_notes") or []
    if resend or notes:
        lines += ["### Tracker items", "", f"{len(resend)} item(s) of the Tracker ledger sent again this tick (the broker answers `present` for the "
                  "ones it made).", ""]
        lines += [f"- {cell(note)}" for note in notes]
        lines.append("")
    if plan.get("quick_trial"):
        lines += ["### Quick tickets on the lab first", "", cell(plan["quick_trial"]), ""]
    if (plan.get("lab_route") or {}).get("line"):
        lines += ["### Where the lab's model writes", "", cell(plan["lab_route"]["line"]), ""]
    if plan.get("model_comparison"):
        lines += ["### The scheduled jobs' model comparison", "", cell(plan["model_comparison"]), ""]
    for warning in plan["warnings"]:
        lines.append(f"- Warning: {cell(warning)}")
    return "\n".join(lines) + "\n"


def cell(text: str) -> str:
    return prompts.one_line(text, 500).replace("|", "\\|")


def describe(action: dict) -> str:
    kind = action["type"]
    if kind == "work":
        what = "clean restart" if action.get("ledger_mode") == "restart" else ("fix" if action["mode"] == "fix" else
                                                                               ("work, carrying on kept work" if action.get("resume") else "work"))
        return f"start {what} (account {action['account']}, {action['runner']})"
    if kind == "review":
        return "review"
    if kind == "merge":
        return "queue for the merge queue" if action.get("queue") else f"merge ({action['method']})"
    if kind == "stuck":
        return "mark stuck"
    if kind == "move_run":
        return f"take back a run that waits for a sandbox: {action['to']} has room"
    if kind == "clear_working":
        return "clear stale label"
    if kind == "refused_start":
        return "take back a start whose run ended at its start check"
    if kind == "schedule":
        return f"run schedule (account {action['account']})" + (" on events" if action.get("event_entry") else "")
    if kind == "schedule_event_line":
        return "write down a job's triggers (first seen)"
    if kind == "forge_lost":
        return f"take back a start whose run never started ({prompts.one_line(str(action.get('name')), 160)})"
    if kind == "forge_start":
        return f"ask the lab again for a start on its forge ({prompts.one_line(str(action.get('name')), 160)})"
    if kind == "note":
        return "leave a note"
    source = next((source for source in trackers.SOURCES if source.action == kind), None)
    if source is not None:
        return f"put the start label back on {source.name}'s ticket" if action.get("recorded") else f"file {source.name}'s ticket for a ghost and start it"
    if kind == "file_tracker_item":
        return f"write down an item for the tracker ({action.get('kind')}): {prompts.one_line(str((action.get('item') or {}).get('title')), 120)}"
    if kind == "file_ghost_ticket":
        title = prompts.one_line(str((action.get("item") or {}).get("title")), 120)
        if action.get("outcome") == "never":
            return f"write down a ghost's ticket, not filed ({action.get('rule')}): {title}"
        if action.get("recorded"):
            return "put the start label back on a ghost's ticket"
        if action.get("outcome") == "start":
            return f"file a ghost's ticket and start it: {title}"
        return f"file a ghost's ticket for a person ({action.get('where')}): {title}"
    if kind == "lane_moved":
        return f"write down a moved proposal's numbers ({action.get('number')} is now {action.get('new_number')})"
    if kind == "relane":
        return f"write down a proposal's lane, decided again ({action.get('was') or 'before triage'} to {action.get('lane')})"
    if kind == "triage":
        return f"write down the lead's decision ({action.get('decision')}) on a routine proposal"
    if kind == "size":
        words = {"whole": "start it as it is", "split": "split it into smaller tickets", "duplicate": "link it to the ticket with the same outcome",
                 "narrow": "narrow it into smaller tickets and close it", "person": "stop it for a person",
                 "big": "hold its first start for its plan"}.get(action.get("outcome"), "write it down")
        return ("finish the size check's decision: " if action.get("recorded") else "the size check: ") + f"{words} ({action.get('rule')})"
    if kind == "size_again":
        return "start it again: it was opened again after the system closed it" if action.get("said") else f"start it again, held as a copy: {action.get('says')}"
    if kind == "size_landed":
        return f"close a ticket held as a copy: #{action.get('of')} landed"
    if kind == "split_close":
        return "close a split ticket: every part is done"
    if kind == "pile_close":
        return {"supersede": f"close a digest a newer one (#{action.get('into')}) supersedes",
                "merge": f"close a finding into the same one (#{action.get('into')})",
                "file": "close an issue the lead filed in the tracker",
                "page": "close a digest: its job's report is one rolling page now",
                "fixed": "close a doctor's ticket whose check passes",
                "outdated": "close an old finding as not needed (its job files it again if it still holds)"}.get(action.get("move"), "close an issue off the pile")
    if kind == "merged_line":
        return "write down a change the merge queue merged" if action.get("by") == "tick" else "write down a change a person merged"
    if kind == "kept_verdict":
        return f"write the verdict review run {action.get('run')} finished and could not write (GitHub's rate limit)"
    if kind == "make_act":
        return f"write down an act for the business's own tools: {prompts.one_line(str((action.get('entry') or {}).get('act') or ''), 60)}"
    if kind == "propose_admin":
        return f"write down a proposal to the admin system: {prompts.one_line(str((action.get('proposal') or {}).get('why') or ''), 120)}"
    if kind == "file_lead_ticket":
        return {"start": "file the lead's ticket and start it", "propose": "file the lead's ticket as a proposal"}.get(action.get("outcome"), "write down the lead's request")
    if kind == "edit_schedule":
        return {"edit_job": "change a job", "duplicate_job": "copy a job", "remove_job": "remove a job",
                "add_job": "add a job from a template"}.get(action.get("kind"), "change a job") + ": an owner's choice on the Schedules screen"
    return kind


def where(action: dict) -> str:
    if action["type"] in ("schedule", "schedule_event_line"):
        return action["id"]
    if action["type"] in ("forge_start", "forge_lost"):
        return f"start {action['start']}"
    if action["type"] == "file_tracker_item":
        return f"{action.get('kind')} {(action.get('item') or {}).get('key')}"
    if action["type"] == "propose_admin":
        return f"admin {action.get('key')}"
    if action["type"] in ("relane", "lane_moved"):
        return f"lane {action.get('key')}"
    if action["type"] == "triage":
        return f"triage {action.get('key')}"
    if action["type"] == "make_act":
        return f"act {action.get('key')}"
    if action["type"] == "edit_schedule":
        # A change from the Schedules screen is about a job in this control
        # repository, not an issue or a pull request: it has no `repo`.
        detail = action.get("detail") or {}
        return f"job {detail.get('new_id') or detail.get('job')}"
    number = action.get("pr") or action.get("number") or action.get("issue")
    return f"{action['repo']}#{number}"


# The most the fetch step leaves (scripts/lead_tick.py takes no more from
# the broker).
MAX_LEAD_FILE_BYTES = 1024 * 1024
# How long Plan's read of older ledger lines may take in all (`ledgers_more`).
MORE_SECONDS = 60
# The tracker index for the events jobs start on (scripts/tickets_tick.py `fetch_events`).
MAX_EVENTS_FILE_BYTES = 4 * 1024 * 1024


def filed_inputs(cfg, beside: str, here, leftovers=None):
    """What the scheduled runs on the lab forge say they filed, and where to
    look for it (agentlib/filingreceipt.py `Filed`); None at GitHub, whose
    tick lists its own. `here`: the plan's own client. `leftovers`: gives the
    client for what stayed at GitHub. For two days after the tick has moved, a
    run that began there may still file there."""
    if not brokerclient.on_forge():
        return None
    try:
        with open(os.path.join(os.path.dirname(beside or ""), filingreceipt.FILE), encoding="ascii") as handle:
            chains = json.loads(handle.read(filingreceipt.MAX_FILE_BYTES + 1))["chains"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        chains = None
    held: list = []

    def there():
        if not held:
            held.append((leftovers or github_leftovers)(cfg))
        return held[0]

    class There:
        def issue(self, *asked):
            client = there()
            if client is None:
                raise GitHubError(0, "GET", "issue", "nothing of GitHub's is read any more")
            return client.issue(*asked)

    def earlier(since: str) -> list:
        client = there()
        return runtime.labelled_issues(client, cfg.org, cfg.control_repo, cfg.label("digest"), "all", since) if client is not None else []

    def ran(run: int, schedule_id: str, at) -> bool:
        try:
            client = there()
            return client is not None and starts.checked_run(client, cfg.org, cfg.control_repo, run, client.workflow_run(cfg.org, cfg.control_repo, run),
                                                             ("schedule.yml",), "main", at=at, match=lambda p: p["kind"] == "schedule" and p["id"] == schedule_id)
        except GitHubError as error:
            print(f"::warning::run {run} at GitHub could not be asked about ({error.status}); what it asked for waits for the next tick")
            return False
    return filingreceipt.Filed(chains, {"forge": here, "github": There()}, {"forge": ACTIONS_BOT, "github": ACTIONS_BOT}, earlier=earlier, ran=ran)


def github_leftovers(cfg):
    """A client that reads the control repository's issues and runs at GitHub,
    for two days after the tick moved (scripts/tick_github.py); None when they
    are over. GitHubError when nobody can say."""
    import tick_github  # noqa: PLC0415 - the forge's tick alone has it

    try:
        token = tick_github.leftovers_token(cfg)
    except tick_github.NoRead as error:
        if "no_leftovers_now" in str(error):
            return None
        raise GitHubError(0, "POST", "a token for what stayed at GitHub", str(error)) from None
    atexit.register(tick_github.give_back, token)
    return GitHub(token, api=tick_github.GITHUB_API, leftovers=True)


def lead_inputs(cfg, path: str) -> dict | None:
    """The lead's pending requests and what decides them (docs/lead.md), or
    None when there is nothing to decide.

    Only with the account broker: the requests reach the tick through it
    (the step before this one, scripts/lead_tick.py, leaves them in a
    file). With `accounts.source: github-secrets` there is no broker, no
    request ever arrives, and policy.yml is read by nothing.

    Each request is checked for its shape later, one by one
    (agentlib/policy.py `parse_request`): what is in the file is text the
    lead sent, and the lead is a service that reads what people say.

    LEAD_AUTOSTART is the switch for starts the lead asks for: anything but
    exactly `true`, and every request is proposed. A policy.yml that does
    not load does the same."""
    if cfg.accounts_source != "broker" or not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        data = None
    requests = data.get("requests") if isinstance(data, dict) else None
    if not isinstance(requests, list):
        print("::warning::the lead's requests could not be read from the file the tick fetched; none is decided this tick")
        return None
    if not requests:
        return None
    try:
        policy, problem = policies.load(), ""
    except (policies.PolicyError, OSError) as error:
        policy, problem = None, str(error)
    return {"requests": requests, "policy": policy, "policy_error": problem, "autostart": runtime.env("LEAD_AUTOSTART") == "true"}


def held_accounts(cfg, path: str) -> int | None:
    """How many Claude accounts the broker holds a token for, as the lead
    file says (scripts/lead_tick.py, from the broker's `accounts`): the
    numbers from 1 up to the first gap, since the planner picks among 1..n.
    None when the broker did not say (no broker, an older one, no file):
    then AGENT_ACCOUNT_COUNT, as before."""
    if cfg.accounts_source != "broker" or not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    held = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(held, list):
        return None
    numbers = {n for n in held if isinstance(n, int) and not isinstance(n, bool)}
    count = 0
    while count + 1 in numbers:
        count += 1
    return count


def others_ready(cfg, path: str) -> int | None:
    """The other companies' tickets waiting for a free place, summed, as the
    broker said (scripts/lead_tick.py, from its `others_ready`), or None when
    it did not say."""
    if cfg.accounts_source != "broker" or not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    found = data.get("others_ready") if isinstance(data, dict) else None
    return found if isinstance(found, int) and not isinstance(found, bool) and found >= 0 else None


def shared_starts(cfg, path: str) -> list | None:
    """The other businesses' runs on this business's Claude accounts'
    subscriptions (scripts/lead_tick.py, from the broker's `shared`; broker
    holds.py `Spends`): [(account, at)] with times parsed. The planner counts
    them as runs in flight on those accounts (planner.py `unreported`). None
    when the broker did not say."""
    if cfg.accounts_source != "broker" or not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    found = data.get("shared") if isinstance(data, dict) else None
    if not isinstance(found, list):
        return None
    out = []
    for item in found[:200]:
        at = markers.parse_time(item.get("at")) if isinstance(item, dict) and isinstance(item.get("at"), str) else None
        account = item.get("account") if isinstance(item, dict) else None
        if at is not None and isinstance(account, int) and not isinstance(account, bool) and 1 <= account <= 99:
            out.append((account, at))
    return out


def plan_usage(cfg, path: str) -> list | None:
    """Each Claude account's own usage as the broker read it from Anthropic
    (scripts/lead_tick.py, from the broker's `usage`; broker/planusage.py):
    [{account, window, utilization, resets_at, read_at}] with times parsed.
    The planner takes one over the ledger's reading of the same window when
    it is newer (planner.py `apply_plan_usage`). The ChatGPT plan's reading
    (the lead file's `gpt_usage`, read by the broker from the gateway;
    control#5496) joins them as account 0, the plan's number in the Accounts
    ledger. None when the broker said neither: the ledger's readings alone,
    as before."""
    if cfg.accounts_source != "broker" or not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    found = data.get("usage") if isinstance(data, dict) else None
    gpt = data.get("gpt_usage") if isinstance(data, dict) else None
    if not isinstance(found, list) and not isinstance(gpt, list):
        return None
    tagged = [(item, False) for item in (found if isinstance(found, list) else [])]
    tagged += [(item, True) for item in (gpt if isinstance(gpt, list) else [])]
    out = []
    for item, chatgpt in tagged:
        try:
            line = {"account": 0 if chatgpt else item["account"], "window": item["window"], "utilization": float(item["utilization"]),
                    "resets_at": markers.parse_time(item["resets_at"]), "read_at": markers.parse_time(item["read_at"])}
        except (KeyError, TypeError, ValueError):
            continue
        if (isinstance(line["account"], int) and not isinstance(line["account"], bool) and (chatgpt or 1 <= line["account"] <= 99)
                and line["window"] in ("five_hour", "seven_day") and 0 <= line["utilization"] <= 1):
            out.append(line)
    return out


def account_holds(cfg, path: str) -> dict | None:
    """The account broker's holds on Claude accounts, as the lead file says
    (scripts/lead_tick.py, from the broker's `holds`): {account: until}, the
    planner benches each until then (docs/accounts.md, "When an account hits
    its limit"). None when the broker did not say (no broker, an older one,
    no file): nothing changes."""
    if cfg.accounts_source != "broker" or not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    held = data.get("holds") if isinstance(data, dict) else None
    if not isinstance(held, list):
        return None
    out = {}
    for item in held:
        try:
            account, until = item["account"], markers.parse_time(item["until"])
        except (KeyError, TypeError, ValueError):
            continue
        if isinstance(account, int) and not isinstance(account, bool) and 1 <= account <= 99:
            out[account] = max(until, out.get(account, until))
    return out


def lead_seen_inputs(cfg, path: str) -> dict | None:
    """When the business's lead last read its feed, and since when the
    broker runs (scripts/lead_tick.py `lead_heard`): {heard_at, since} as
    datetimes (heard_at None when not since the broker started). None when
    the broker did not say (an older broker, no broker, no file): the size
    check then waits for the lead as before."""
    if cfg.accounts_source != "broker" or not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    lead = data.get("lead") if isinstance(data, dict) else None
    if not isinstance(lead, dict):
        return None
    try:
        heard = markers.parse_time(lead["heard_at"]) if lead.get("heard_at") else None
        since = markers.parse_time(lead["since"])
    except (KeyError, TypeError, ValueError):
        return None
    return {"heard_at": heard, "since": since}


def lead_expired(path: str) -> list:
    """The lead's requests that expired undecided at the broker in the last
    day, as scripts/lead_tick.py left them (`expired`); [] when it said none."""
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return []
    found = data.get("expired") if isinstance(data, dict) else None
    return [e for e in found if isinstance(e, dict)][:30] if isinstance(found, list) else []


def lead_backlog(path: str) -> dict | None:
    """The broker's queue of the lead's requests as scripts/lead_tick.py left
    it (`queue`: pending, served, oldest_age_seconds), or None."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    found = data.get("queue") if isinstance(data, dict) else None
    return found if isinstance(found, dict) else None


def founder_open(path: str) -> int | None:
    """How many founder questions the session store holds open (asked, not
    yet answered), as the broker counted them for this tick and
    scripts/lead_tick.py left them (`founder_questions.open`), or None when
    the broker did not say (an older broker, the store out of reach, no
    file): the tick's line then says it was not read."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    held = data.get("founder_questions") if isinstance(data, dict) else None
    count = held.get("open") if isinstance(held, dict) else None
    return count if isinstance(count, int) and not isinstance(count, bool) and 0 <= count < 10 ** 6 else None


def lead_basis(path: str) -> dict | None:
    """The GitHub calls the lead's basis made since the broker began, as
    scripts/lead_tick.py left them ({calls, since}), or None."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_LEAD_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_LEAD_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    basis = data.get("basis") if isinstance(data, dict) else None
    return basis if isinstance(basis, dict) else None


def ghost_inputs() -> dict:
    """What decides whether a ticket a ghost filed starts by itself
    (docs/tickets.md, "Tickets from the ghosts"): policy.yml and the
    LEAD_AUTOSTART switch. A policy.yml that does not load: every ghost's
    ticket is a proposal."""
    try:
        policy = policies.load()
    except (policies.PolicyError, OSError) as error:
        print(f"::warning::policy.yml cannot be used ({prompts.one_line(str(error), 200)}): every ticket a ghost files is a proposal")
        policy = None
    return {"policy": policy, "autostart": runtime.env("LEAD_AUTOSTART") == "true"}


def tracker_inputs(cfg, kind: str, path: str) -> dict | None:
    """The ready items of a ticket source (`plane`, `linear`) the step
    before fetched from the account broker (scripts/tickets_tick.py;
    docs/tickets.md), or None: no such tracker, no file, or one that cannot
    be read. Each item is checked for its shape later (agentlib/trackers.py
    `Source.parse_items`): what is in the file is text workspace members
    wrote. With None, what ghosts already took is still followed back."""
    source = trackers.by_kind(kind)
    if source is None or source.settings(cfg) is None or cfg.accounts_source != "broker" or not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(trackers.MAX_ITEMS_FILE_BYTES + 1)
        why = "" if len(raw) <= trackers.MAX_ITEMS_FILE_BYTES else f" (it is over {trackers.MAX_ITEMS_FILE_BYTES} bytes, the most the plan takes)"
        data = json.loads(raw.decode("utf-8")) if not why else None
    except (OSError, ValueError, RecursionError) as error:
        data, why = None, f" ({type(error).__name__})"
    if not isinstance(data, dict):
        print(f"::warning::{source.name}'s items could not be read from the file the tick fetched{why}; none is taken this tick")
        return None
    return data


def plane_inputs(cfg, path: str) -> dict | None:
    return tracker_inputs(cfg, "plane", path)


def choice_inputs(beside: str) -> dict | None:
    """The choices people made on cards (`choices.json`, which
    scripts/tickets_tick.py fetch leaves beside the trackers' files), or
    None. Held to their shape by the planner."""
    if not beside:
        return None
    try:
        with open(os.path.join(os.path.dirname(beside), "choices.json"), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def ask_inputs(beside: str) -> dict | None:
    """What VECTOR asked to be looked at first (`asks.json`, which
    scripts/tickets_tick.py fetch leaves beside the trackers' files), or
    None. Held to its shape by agentlib/vectorasks.py."""
    if not beside:
        return None
    try:
        with open(os.path.join(os.path.dirname(beside), "asks.json"), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def question_inputs(beside: str) -> dict | None:
    """The questions its ghosts' runs asked that were settled lately
    (`questions.json`, which scripts/tickets_tick.py fetch leaves beside the
    trackers' files), or None. Held to their shape by agentlib/parking.py."""
    if not beside:
        return None
    try:
        with open(os.path.join(os.path.dirname(beside), "questions.json"), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def events_inputs(beside: str) -> dict | None:
    """What the tick fetched for the events its jobs start on (`events.json`,
    which scripts/tickets_tick.py fetch leaves beside the trackers' files):
    the tracker index and the admin reads' fingerprints, or None. Held to
    their shape by agentlib/schedevents.py."""
    if not beside:
        return None
    try:
        with open(os.path.join(os.path.dirname(beside), "events.json"), encoding="utf-8") as handle:
            data = json.loads(handle.read(MAX_EVENTS_FILE_BYTES + 1)[:MAX_EVENTS_FILE_BYTES + 1])
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def desk_inputs(beside: str) -> dict | None:
    """VECTOR's desk's tickets while the call is on (`desk-tickets.json`,
    which scripts/lead_tick.py fetch leaves beside the lead's file), or
    None. Held to their shape by the planner: the people's words."""
    if not beside:
        return None
    try:
        with open(os.path.join(os.path.dirname(beside), "desk-tickets.json"), encoding="utf-8") as handle:
            data = json.loads(handle.read(MAX_LEAD_FILE_BYTES + 1)[:MAX_LEAD_FILE_BYTES + 1])
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def forge_inputs(cfg, beside: str) -> "forgestarts.Place":
    """Where each run starts (agentlib/forgestarts.py): business.yml's
    `forge_runs`, and what the lab said of the forge this tick, which
    scripts/lead_tick.py fetch leaves beside the lead's file. Not said (no
    file, or not that shape): what would start there waits a tick."""
    said = None
    if cfg.forge_runs and beside:
        try:
            with open(os.path.join(os.path.dirname(beside), forgestarts.FILE), encoding="utf-8") as handle:
                said = json.loads(handle.read(forgestarts.MAX_SHOW_BYTES))
        except (OSError, ValueError, RecursionError):
            said = None
    return forgestarts.Place(cfg, said, here=os.environ.get("AGENT_RUN_PLACE") == "forge")


def ledgers_inputs(path: str, gh=None, cfg=None) -> dict | None:
    """The ledgers' lines in the session store, as the step before left them
    (scripts/ledgers_fetch.py): {ledger: its part}, or None (no file: Plan
    reads GitHub). Each part held to its shape by agentlib/ledgerread.py;
    every line to the planner's checks. With `gh`, each line the store
    refuses is read alone from GitHub by its id into its part
    (ledgerread.resolve_refused): the planner reads the part as
    it is, and a line not read so is the whole ledger from GitHub."""
    found = ledgerread.load_file(path)
    if found and gh is not None and cfg is not None:
        for part in found.values():
            ledgerread.resolve_refused(part, lambda comment_id: ledgerread.one_comment(gh, cfg, comment_id))
    return found


def ledgers_more(path: str, cfg, brought: list):
    """How Plan has the store's lines of tickets the fetch left out (planner.py `bring`; scripts/ledgers_fetch.py): a function of the
    tick's parts and those tickets, which adds them and the runs they name, by this job's own identity token. None without a broker.
    What it brought is kept in `brought`, for the steps after (`leave_more`)."""
    if not path or cfg.accounts_source != "broker" or not runtime.env("AGENT_BROKER_URL").strip():
        return None

    def bring(parts: dict, tickets: set) -> None:
        now, broker = runtime.now(), ledgers_fetch._broker(cfg)
        waits = ledgers_fetch._Waits(ledgers_fetch.wait_seconds(), MORE_SECONDS)
        added = ledgers_fetch.bring(broker, {name: part for name, part in parts.items() if isinstance(part, dict)}, tickets, now, waits)
        # The runs those lines name, as the fetch has every other line's: GitHub is asked about one the store does not keep.
        try:
            found = ledgers_fetch.fetch_runs(broker, cfg.control_repo, added, now, with_jobs=False, end=waits.end, waits=waits)["records"]
        except ledgers_fetch.NotDone:
            found = []
        records = {(cfg.control_repo.lower(), record["id"]): record for record in found if record.get("status") == "completed"}
        github_mod.KEPT_RUNS.update(records)
        brought.append((added, list(records.values())))
        print(f"{len(tickets)} open ticket(s) with no line for a while: {sum(len(more['lines']) for more in added.values())} older line(s) read from the session store.")
    return bring


def leave_more(path: str, brought: list) -> None:
    """What Plan had to read besides, into the tick's file: Act and the Status issue decide on the same lines."""
    if not brought:
        return
    ledgers: dict = {}
    for added, _runs in brought:
        for name, more in added.items():
            mine = ledgers.setdefault(name, {"tickets": [], "lines": []})
            mine.update(tickets=mine["tickets"] + more["tickets"], lines=mine["lines"] + more["lines"], **({"revokes": more["revokes"]} if "revokes" in more else {}))
    try:
        ledgerread.add_more(path, ledgers, [record for _added, runs in brought for record in runs])
    except (OSError, ValueError) as error:
        print(f"::warning::the older lines Plan read were not left for the steps after ({type(error).__name__}): what needs them waits")


def event_ticket_inputs(beside: str) -> dict | None:
    """The event bus's tickets for alerts and their closes
    (`events-tickets.json`, which scripts/lead_tick.py fetch leaves beside
    the lead's file), or None. Held to their shape by the planner."""
    if not beside:
        return None
    try:
        with open(os.path.join(os.path.dirname(beside), "events-tickets.json"), encoding="utf-8") as handle:
            data = json.loads(handle.read(MAX_LEAD_FILE_BYTES + 1)[:MAX_LEAD_FILE_BYTES + 1])
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def meet_inputs(beside: str) -> list | None:
    """The calls Meet has written up (`meet-calls.json`, which
    scripts/lead_tick.py fetch leaves beside the lead's file), or None. Held
    to their shape by the planner."""
    if not beside:
        return None
    try:
        with open(os.path.join(os.path.dirname(beside), "meet-calls.json"), encoding="utf-8") as handle:
            data = json.loads(handle.read(MAX_LEAD_FILE_BYTES + 1)[:MAX_LEAD_FILE_BYTES + 1])
    except (OSError, ValueError, RecursionError):
        return None
    return data.get("calls") if isinstance(data, dict) and isinstance(data.get("calls"), list) else None


def system_inputs(cfg, beside: str) -> list | None:
    """At the agent system's home (business.yml `system_work.home`): the peer
    companies' reports about the system (`system-reports.json`, which
    scripts/lead_tick.py fetch leaves beside the lead's file), or None. Held
    to their shape by the planner (agentlib/systemwork.py)."""
    if not cfg.system_work.home or not beside:
        return None
    try:
        with open(os.path.join(os.path.dirname(beside), "system-reports.json"), encoding="utf-8") as handle:
            data = json.loads(handle.read(MAX_LEAD_FILE_BYTES + 1)[:MAX_LEAD_FILE_BYTES + 1])
    except (OSError, ValueError, RecursionError):
        return None
    return data.get("reports") if isinstance(data, dict) and isinstance(data.get("reports"), list) else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the plan as JSON and change nothing")
    parser.add_argument("--out", help="write the plan to this file")
    parser.add_argument("--config", help="path to business.yml")
    parser.add_argument("--accounts", type=int, help="number of Claude accounts (default: AGENT_ACCOUNT_COUNT, else 0)")
    parser.add_argument("--check", action="store_true", help="only load business.yml and the schedules, then exit")
    parser.add_argument("--preflight", action="store_true", help="tick.yml: check the kill switch, the repository and the lane, then exit")
    parser.add_argument("--lead", metavar="FILE", default="", help="tick.yml: the lead's pending requests, as scripts/lead_tick.py fetched them from the account broker")
    parser.add_argument("--ledgers", metavar="FILE", default="", help="tick.yml: the ledgers' lines in the session store, as scripts/ledgers_fetch.py fetched them")
    for source in trackers.SOURCES:
        parser.add_argument(f"--{source.kind}", metavar="FILE", default="",
                            help=f"tick.yml: the ready {source.name} items, as scripts/tickets_tick.py fetched them from the account broker")
    args = parser.parse_args(argv)

    try:
        cfg = config.load(args.config)
        root = os.path.dirname(os.path.abspath(args.config)) if args.config else config.repo_root()
        schedule_list = schedules.load_all(os.path.join(root, "schedules"))
    except (config.ConfigError, schedules.ScheduleError, OSError) as error:
        print(f"::error::{error}")
        return 1
    # Trial repositories (docs/how-it-works.md, "Trial repositories"): listed
    # as such in projects.yml, and named by no schedule. Fails --check and
    # the tick's plan alike (not its preflight, which checks the switch and
    # the lane before any token exists; the plan step after it checks this).
    if not args.preflight and (cfg.trial_repos or os.path.exists(os.path.join(root, "projects.yml"))):
        try:
            refusals = projects.trial_refusals(projects.load(os.path.join(root, "projects.yml")), cfg.trial_repos)
        except projects.ProjectsError as error:
            refusals = [str(error)] if cfg.trial_repos else []
        refusals += schedules.trial_refusals(schedule_list, cfg.trial_repos)
        if refusals:
            for refusal in refusals:
                print(f"::error::{refusal}")
            return 1
    # Who wears each session (display data, docs/ghosts.md). A file that is
    # out of shape fails --check; a tick goes on without ghosts.
    try:
        ghosts = ghosts_mod.load(root)
    except config.ConfigError as error:
        if args.check:
            print(f"::error::{error}")
            return 1
        print(f"::warning::no ghosts this tick: {prompts.one_line(str(error), 300)}")
        ghosts = None
    if args.check:
        print(f"business.yml, ghosts.yml and {len(schedule_list)} schedule(s) are valid; timezone {cfg.timezone}.")
        return 0
    if args.preflight:
        # In tick.yml, before any token exists.
        runtime.require_enabled()
        runtime.require_control_repo(cfg)
        runtime.require_actor(cfg)
        lane = runtime.env("AGENT_LANE")
        if lane != cfg.lane:
            runtime.fail(
                f"repository variable AGENT_LANE is `{lane or '(unset)'}` but business.yml says the lane is `{cfg.lane}`. "
                "Set AGENT_LANE to that value: it is the runner the tick itself uses."
            )
        try:
            # The amd64 lane (agentlib/lanes.py): unset, or `<lane>-amd64`.
            lanes_mod.check_amd64(cfg, runtime.env(lanes_mod.ENV))
            # The tick's own runner: unset, or `<lane>-tick` (lab-infra helm/business `laneTick`).
            lanes_mod.check_tick(cfg, runtime.env(lanes_mod.TICK_ENV))
        except lanes_mod.LaneError as error:
            runtime.fail(str(error))
        if cfg.accounts_source == "broker" and not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/?", runtime.env("AGENT_BROKER_URL")):
            runtime.fail(
                "business.yml says accounts.source is `broker`, but the repository variable AGENT_BROKER_URL is missing or is not "
                "an address like http://host:port. Every job that runs a model would stop at its token step. Set it (docs/setup.md)."
            )
        amd64, tick = runtime.env(lanes_mod.ENV), runtime.env(lanes_mod.TICK_ENV)
        print(f"Preflight passed: {cfg.business}, lane {cfg.lane}" + (f" (amd64 lane {amd64})" if amd64 else "")
              + f", the tick on {lanes_mod.check_tick(cfg, tick)}" + f", Claude tokens from {cfg.accounts_source}.")
        return 0

    accounts = args.accounts
    if accounts is None:
        # How many Claude accounts: the ones the broker holds a token for, counted from 1 with no gap
        # (docs/accounts.md, "How many accounts there are"); the variable only when the broker did not say.
        held = held_accounts(cfg, args.lead)
        raw = runtime.env("AGENT_ACCOUNT_COUNT", "0")
        accounts = held if held is not None else (int(raw) if raw.isdigit() else 0)

    # Each line as it is printed: a Plan the job's timeout killed left no line
    # at all of where its time went (2026-12-12, 13 minutes of nothing).
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(line_buffering=True)
    token, lent, alone = os.environ.get("GH_TOKEN", ""), "", False
    if not token and brokerclient.on_forge():
        # The forge has no key of a GitHub App: the broker mints the reads of what still lives at GitHub.
        try:
            token = lent = tick_github.read_token(cfg, os.path.join(root, "projects.yml"))
        except tick_github.NoRead as error:
            print(f"::error::no plan: {error}")
            return 1
        alone = not token
        if alone:
            print("Every repository that is worked on lives on the lab forge: this Plan has no token for GitHub and asks it nothing.")
    elif not token:
        print("::error::GH_TOKEN is not set")
        return 1
    # GitHub's rate limit (docs/how-it-works.md, "GitHub's rate limit"): the
    # tick waits a few seconds for it at most. Past that the plan is left
    # unmade and the tick ends cleanly (NO_ALLOWANCE); the next one plans.
    # On the forge the runner's own API address is the forge's: a token for GitHub never goes there.
    # This Plan's client reads GitHub alone, lent token or not: GitHub's own address (agentlib/github.py `api`).
    gh = (github_mod.NoGitHub("no repository that is worked on lives at GitHub, and this run has no token for it") if alone
          else GitHub(token, api=github_api()))
    gh.limit_wait = PLAN_LIMIT_WAIT
    # Plan's own deadline (2026-12-12: Plans killed by the job's 15 minutes
    # left no plan, no cost line and no answers for the next tick): past
    # PLAN_HARD_SECONDS every GitHub request is refused unsent and Plan ends
    # with no plan, as when the allowance runs out, keeping what it read for
    # the next tick; and a minute later, whatever it is doing (a read of the
    # store, a model, a loop), the alarm ends it the same way.
    gh.deadline = time.time() + PLAN_HARD_SECONDS
    alarm = _set_alarm(PLAN_HARD_SECONDS + PLAN_ALARM_MARGIN)
    # Each repository asked for where it lives (agentlib/homes.py): `gh` itself while none has moved.
    asks = homes.by_home(gh, cfg, lambda broker: brokerclient.identity_token(broker), alone=alone, one_round=True)
    if alone and not isinstance(asks, homes.ByHome):
        print("::error::no plan: projects.yml names no repository on the lab forge, and none at GitHub that is worked on")
        return 1
    # The answers the tick before kept for this one (agentlib/kept.py): the
    # ledgers and this repository's finished runs, asked again with their
    # ETags; a 304 is not counted against the rate limit. Fetched beside the
    # plan by the step before (scripts/plan_kept.py), and kept for the next
    # tick beside it at the end. Without them every read is a full read.
    # Plan's own memory, traced from here (business.yml `plan.memory_trace`, agentlib/memtrace.py): after the inputs, and
    # after each phase, the files and lines it grew most at. Off by default.
    tracer = memtrace.Tracer(root) if getattr(cfg, "plan_memory_trace", False) else None
    if args.out:
        gh.kept = load_kept(cfg, os.path.join(os.path.dirname(os.path.abspath(args.out)), KEPT_IN))
        # The ETags are the last tick's token's, so a kept page of an issue's
        # comments is used without asking when one read of its repository's
        # comments since says it is as it was (agentlib/kept.py `without_asking`).
        gh.kept.changes = comment_changes(asks, cfg)
        # The incremental Plan's issues (agentlib/incremental.py): what the
        # tick before read of each, as digests, kept in every mode, so that a
        # switch to `shadow` or `on` starts warm.
        gh.kept.objects = incremental.Objects.load(gh.kept.carried_objects)
        # The answers themselves go to the lab in shadow and on, and in on the
        # tick before's come from there (scripts/plan_answers.py).
        gh.kept.objects.keep_answers = incremental_mode(cfg) in ("shadow", "on")
        if incremental.answers_needed(cfg):
            load_answers(gh.kept.objects, os.path.join(os.path.dirname(os.path.abspath(args.out)), ANSWERS_IN))
        # The engine branches' pull request events, which judge the pull
        # request reads' shadow (agentlib/prshadow.py), in shadow and on.
        if incremental_mode(cfg) in ("shadow", "on"):
            load_bus(gh.kept.objects, os.path.join(os.path.dirname(os.path.abspath(args.out)), prshadow.BUS_FILE))
    # What this step costs (agentlib/plancost.py), and what is left of the
    # token's rate-limit allowance: printed at its end, and when it fails,
    # and left beside the plan for the step that writes it down
    # (scripts/plan_cost.py). It decides nothing.
    if tracer is not None:
        tracer.done("the inputs (the kept answers, the lab's answers, the bus)")
    clock, started = plancost.Clock(gh, resident=memtrace.resident, tracer=tracer), runtime.now()
    # Where Plan's own compute goes (agentlib/sampler.py): a thread that looks at this one's stack, no reads.
    try:
        sampler = sampler_mod.Sampler().start()
    except Exception:  # noqa: BLE001 - a measurement never stops the Plan
        sampler = None
    outcome, error = "crashed", None
    try:
        try:
            code = plan_and_write(args, cfg, gh, clock, accounts, schedule_list, ghosts, asks)
        except PlanAlarm:
            code = no_plan(args, out_of_time_words("the alarm"), OUT_OF_TIME)
        outcome = ("ok" if code == 0 else "no_allowance" if code == NO_ALLOWANCE else "yielded" if code == YIELDED
                   else "out_of_time" if code == OUT_OF_TIME else "failed")
        return 0 if code in (NO_ALLOWANCE, YIELDED, OUT_OF_TIME) else code
    except BaseException as raised:
        error = raised
        raise
    finally:
        if alarm:
            signal.alarm(0)
        if lent and not tick_github.give_back(lent):
            print("::warning::the token for the reads at GitHub could not be given back; it ends within the hour")
        # Nothing more asked ahead; what it asked, used and left unused, for the cost line.
        ahead = getattr(gh, "ahead", None)
        asked_ahead = ahead.close() if ahead is not None else None
        gh.ahead = None
        try:
            if sampler is not None:
                sampler.stop()
            cost = clock.snapshot(outcome, error or clock.failure, runtime.run_id(), started)
            # The process's memory at each phase's end, and now, after the plan and the kept answers were written.
            cost = plancost.with_memory(cost, clock, memtrace.resident())
            if tracer is not None:
                tracer.done("the end (writing the plan and what is kept)")
                tracer.stop()
            cost = plancost.with_ahead(cost, asked_ahead)
            cost = plancost.with_hot(cost, sampler.result() if sampler is not None else None)
            # What is left of the token's allowance: from the headers of
            # GitHub's last answers, after the count, so it is never counted.
            cost = plancost.with_allowance(cost, gh)
            # Why this tick ran no full Plan (agentlib/pace.py), if it did not.
            cost = plancost.with_yield(cost, getattr(clock, "yielded", "") or ("no_allowance" if outcome == "no_allowance" else ""))
            # What woke it, if a run, a review or the doorbell did (the next ticks' moved_since).
            cost = plancost.with_woke(cost, getattr(clock, "woke", ""))
            # It missed a ledger only the session store holds: the next round doesn't wait for this one's gap (agentlib/pace.py).
            cost = plancost.with_short(cost, bool(ledgerread.away_line()))
            # The lead's basis reads, the egress App's calls (docs/lead.md, "Answering a ghost").
            cost = plancost.with_basis(cost, lead_basis(args.lead))
            # What this tick saw and did, for the watchdog (agentlib/watchdog.py).
            cost = plancost.with_watch(cost, getattr(clock, "watch", None))
            # The run checks' runs: answered from the store's kept runs, or asked of GitHub (ticket 732 follow-up).
            cost = plancost.with_runs_kept(cost, github_mod.KEPT_COUNTS)
            print(not_kept_line())
            # Where each ledger was read from, and the calls that saved (agentlib/ledgerread.py).
            cost = plancost.with_ledgers(cost, getattr(clock, "ledger_reads", None))
            # The incremental Plan's shadow (agentlib/incremental.py; business.yml `plan.incremental`).
            cost = plancost.with_incremental(cost, getattr(getattr(gh, "kept", None), "objects", None), incremental_mode(cfg))
            # The shadow of starting from the Plane item (planeitem `compare_copy`), for the doctor's `plane_direct`.
            cost = plancost.with_plane_direct(cost, getattr(clock, "plane_direct", None))
            # The places of the lab's room for models, or that it didn't say (the doctor's `forge_room`).
            cost = plancost.with_forge_room(cost, getattr(clock, "forge_room", None))
            for line in plancost.summary_lines(cost):
                print(line)
            if args.out:
                write_cost(os.path.join(os.path.dirname(os.path.abspath(args.out)), COST_FILE), cost)
        except Exception as problem:  # noqa: BLE001 - a measurement never fails the plan
            print(f"::warning::what Plan cost could not be said ({type(problem).__name__})")
        # Only a full Plan keeps its answers (KEPT_AFTER). A tick that yielded
        # to the pace, or stopped for the allowance, read almost nothing, and
        # a file of that would be the one the next tick takes: it keeps none,
        # and the next tick looks back past it (scripts/plan_kept.py).
        if args.out and gh.kept is not None:
            gh.kept.stops.finish(outcome == "ok")
            kept_path = os.path.join(os.path.dirname(os.path.abspath(args.out)), KEPT_OUT)
            missed = bool(ledgerread.away_line())
            if outcome in KEPT_AFTER and not missed:
                # This round's plain reads, in its order: what the next full Plan asks ahead.
                gh.kept.questions = list(getattr(gh, "asked_gets", []) or [])
                write_kept(gh.kept, kept_path)
                nothing = gh.kept.objects.nothing_given(incremental_mode(cfg))
                if nothing:
                    print(nothing)
                    runtime.summary(f"\n{nothing}\n")
                if getattr(gh.kept.objects, "keep_answers", False):
                    write_answers(gh.kept.objects, os.path.join(os.path.dirname(os.path.abspath(args.out)), ANSWERS_OUT))
            else:
                with contextlib.suppress(OSError):
                    os.remove(kept_path)
                why = "a ledger was missed, so it read little" if missed and outcome in KEPT_AFTER else f"{outcome}: no full Plan ran"
                print(f"No answers kept ({why}); the next tick takes the last full Plan's.")


# The file the next step (scripts/plan_cost.py) writes into the `Plan cost`
# ledger, beside the plan.
COST_FILE = "plan-cost.json"
def incremental_mode(cfg=None) -> str:
    """business.yml's `plan.incremental`, or AGENTS_PLAN_INCREMENTAL over it
    (agentlib/incremental.py): off, shadow or on."""
    return incremental.mode(cfg)


# The incremental Plan's answers beside the plan (scripts/plan_answers.py):
# what the step before fetched from the lab, and this tick's, for the step
# after to keep there. Never an artifact; the tick's last step removes both.
ANSWERS_IN, ANSWERS_OUT = "plan-answers-in.json", "plan-answers.json"


def load_answers(objects, path: str) -> None:
    """In `on`: the tick before's answers the fetch step left, into
    `objects`; none (every read asks GitHub) when there is no such file."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError):
        print("The incremental Plan has no answers from the lab this tick: every per-issue read asks GitHub.")
        return
    why = objects.load_answers(document)
    print(why or f"The incremental Plan has {len(objects.answers_old)} answer(s) from the lab.")


def lab_pull_inputs(path: str) -> dict | None:
    """The lab PRs as the bus last saw them (agentlib/labpulls.py), from the
    fetch step's file beside the plan; None when they were not read, or not
    to the end (then no idle ghost is taken off an item)."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError):
        return None
    if not labpulls.whole(document):
        return None
    found = labpulls.load(document)
    if found:
        print(f"{len(found)} change(s) in the lab, from the bus's lab PR events.")
    return found


def shell_places_input(path: str, now: datetime) -> dict | None:
    """What the lab says of the shell sets' places (docs/how-it-works.md,
    "Which shell set"), from the fetch step's file beside the plan:
    {label: (offered, taken)}. None when it was not read, is out of shape or
    is older than SHELL_PLACES_MINUTES: the planner then counts from
    business.yml's numbers."""
    try:
        with open(path, encoding="utf-8") as handle:
            part = json.load(handle).get("shell_places")
        taken_at = markers.parse_time(part["taken_at"])
        places = {label: (n["max"], n["used"]) for label, n in part["sets"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if taken_at is None or any(type(n) is not int or n < 0 for pair in places.values() for n in pair):
        return None
    age = (now - taken_at).total_seconds()
    if not -60 <= age <= planner.SHELL_PLACES_MINUTES * 60:
        print(f"The shell sets' places are {int(age // 60)} minutes old: counted from business.yml.")
        return None
    print("The shell sets' places in the lab, taken of offered: " + (", ".join(f"{label} {used}/{most}" for label, (most, used) in places.items()) or "none") + ".")
    return places


def shell_places_at(path: str) -> datetime | None:
    """When the lab counted the places `shell_places_input` reads, or None."""
    try:
        with open(path, encoding="utf-8") as handle:
            return markers.parse_time(json.load(handle)["shell_places"]["taken_at"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def load_bus(objects, path: str) -> None:
    """The bus's pull request and check events the fetch step left, into
    the shadows of `objects` (agentlib/prshadow.py, checkshadow.py); none
    (no such read is judged) when there is no such file."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError):
        print("The pull requests' and checks' shadows have no events from the bus this tick: none of their reads is judged.")
        return
    pulls, checks = objects.pulls, objects.checks
    why = pulls.load_bus(document)
    print(f"The pull requests' shadow does not use the bus this tick: {why}." if why
          else f"The pull requests' shadow has {pulls.bus['events']} event(s) from the bus.")
    why = checks.load_bus(document)
    print(f"The checks' shadow does not use the bus this tick: {why}." if why else f"The checks' shadow has {checks.bus['events']} check event(s).")


def write_answers(objects, path: str) -> None:
    """This tick's answers, for the step that keeps them in the lab."""
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(objects.dump_answers(), out, separators=(",", ":"), default=str)
        print(f"{len(objects.answers_new)} answer(s) left for the lab.")
    except (OSError, TypeError, ValueError) as error:
        print(f"::warning::the incremental Plan's answers were not left for the lab ({type(error).__name__})")


# The answers the tick before kept (scripts/plan_kept.py fetch leaves them),
# and the ones this Plan keeps for the next tick (tick.yml uploads them as
# the artifact `plan-kept`), beside the plan.
KEPT_IN, KEPT_OUT = "plan-kept-in.json", "plan-kept.json"
# The outcomes after which this Plan's answers are kept: a full Plan ran,
# whether or not it then failed, or ran out of its own time (what it read is
# what the next tick need not read again, so a long Plan's next one gets
# further). Never after a yield (`too_soon`, `behind_pace`) or `no_allowance`.
# Nor after one that missed a ledger only the session store holds (`short` on its cost line, the same `away_line`): it stops
# at the ledgers. On 2026-12-27 at 15:55 and 16:35 PT two such Plans of 200 calls left their file in place of the last
# full one's, and the full Plan after each began with nothing: 300 more GraphQL calls, and the second ran out of its time.
KEPT_AFTER = ("ok", "failed", "out_of_time")


def load_kept(cfg, path: str):
    """The tick before's kept answers, or none (every read a full read) when
    there is no file or it is out of place in any way. Never fails the plan."""
    fresh = kept_mod.Kept(cfg.org, cfg.control_repo, cfg.label("state"), ACTIONS_BOT)
    try:
        with open(path, "rb") as handle:
            raw = handle.read(kept_mod.MAX_BYTES + 1)
    except OSError:
        return fresh
    try:
        document = json.loads(raw.decode("utf-8")) if len(raw) <= kept_mod.MAX_BYTES else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        document = None
    found, why = kept_mod.Kept.load(document, cfg.org, cfg.control_repo, cfg.label("state"), ACTIONS_BOT)
    if why:
        print(f"::warning::the answers the last tick kept are not used ({why}): every read is a full read this tick")
        return fresh
    print(f"The last tick kept {len(found._old)} answers: finished runs and unchanged ledger pages are used without asking, the rest asked again with their ETags.")
    return found


# The most comments one answer to what changed in a repository gives (`repo_comments`, 3 pages), and the most
# read in all since its kept pages of comments; past it, they are read in full. It was 300 until 2026-12-23, set
# at 200 comments an hour. At 500 an hour the 35 minutes a Plan asks for (kept.CHANGES_MARGIN) held 320 to 380:
# no page was used, each Plan made about 90 calls more, and ran past the time the tail of its phases has.
CHANGES_ANSWER = 300
CHANGES_MOST = 1500


def comment_changes(gh, cfg):
    """For the kept answers (agentlib/kept.py `Kept.changes`): a repository's
    issue comments written or edited since `since`, every one, or None when
    there were CHANGES_MOST or more. Asked once a repository a tick; an answer
    that is full is read on from its last comment's time, less a second."""
    def changes(repo: str, since: str):
        # What is kept of the control repository's is its records, which stay where the engine runs.
        side, found = homes.engine_side(gh) if repo.lower() == cfg.control_repo.lower() else gh, {}
        while True:
            answer = side.repo_comments(cfg.org, repo, since)
            before = len(found)
            found.update((comment["id"], comment) for comment in answer)      # one edited since is given again: its newest
            if len(found) >= CHANGES_MOST:
                return None
            if len(answer) < CHANGES_ANSWER:
                return list(found.values())
            if len(found) == before:
                return None                     # a full answer with nothing new: it would be the same again
            last = datetime.strptime(max(comment["updated_at"] for comment in answer), "%Y-%m-%dT%H:%M:%SZ") - timedelta(seconds=1)
            since = last.strftime("%Y-%m-%dT%H:%M:%SZ")
    return changes


# How many times a kept file too big sheds finished runs before it gives up.
SHED_TRIES = 4


def _utf8_size(text: str) -> int:
    """The bytes `text` takes in UTF-8: its length when it is ASCII, as
    json.dumps writes by default, without a copy of it."""
    return len(text) if text.isascii() else len(text.encode("utf-8"))


def write_kept(kept, path: str) -> None:
    """This Plan's answers for the next tick. A file that cannot be written is
    a warning: the next tick then reads everything in full."""
    try:
        # The store's completed runs this Plan held (from the store, or carried
        # from the tick before): carried on, for a tick whose store read fails.
        control = kept.control
        kept.store_runs = {run_id: record for (repo, run_id), record in github_mod.KEPT_RUNS.items() if repo == control}
        # One copy at a time (2026-12-23: the document, its text and the text's bytes, each about the file's size, were
        # held at once, and again for each shedding, at the end of a Plan near the runner's memory): the document goes
        # once its text is made, the text before the next is made, and its size is counted without encoding it.
        def dumped() -> tuple:
            document = kept.dump(runtime.run_id())
            return json.dumps(document, separators=(",", ":")), len(document["entries"]), len((document.get("store_runs") or {}).get("records") or [])
        text, entries, carried = dumped()
        # Too big: shed finished runs, the longest-read first, and keep the
        # rest (2026-12-12: a file too big kept nothing, and the next tick
        # read every run again, and was too big in turn).
        for _ in range(SHED_TRIES):
            over = _utf8_size(text) - kept_mod.MAX_BYTES
            if over <= 0 or not kept.shed(over + over // 4):
                break
            text = None
            text, entries, carried = dumped()
        if _utf8_size(text) > kept_mod.MAX_BYTES:
            print("::warning::the answers this Plan read are too many to keep; the next tick reads everything in full")
            return
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"Kept {entries} answers for the next tick ({kept.not_modified} were not modified since the last; {kept.kept_used} finished runs, {kept.pages_used} pages of comments, "
              f"{kept.issues_used} issues and {kept.compares_used} comparisons were taken from it, not asked)"
              + (f"; {kept.runs_shed} finished run(s) shed to fit" if kept.runs_shed else "")
              + (f"; {kept.others_shed} other answer(s) shed to fit, the biggest first" if getattr(kept, "others_shed", 0) else "")
              + f"; {carried} of the store's runs carried.")
    except (OSError, ValueError, TypeError) as error:
        print(f"::warning::the answers this Plan read could not be kept ({type(error).__name__}); the next tick reads everything in full")


def write_cost(path: str, cost: dict) -> None:
    """The cost beside the plan. A file that cannot be written is a warning:
    a measurement never fails the plan."""
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(cost, handle)
    except OSError as error:
        print(f"::warning::what Plan cost could not be left for the ledger ({type(error).__name__})")


# The most the Plan waits for GitHub's rate limit, in seconds, and what
# plan_and_write returns when the allowance ran out (the tick then ends
# cleanly: main returns 0).
PLAN_LIMIT_WAIT = 10
NO_ALLOWANCE = 75
# ...and when the pace said this tick runs no full Plan (agentlib/pace.py).
YIELDED = 76


# Plan's own deadline, in seconds from its start (`gh.deadline`), and the
# alarm's margin after it. The tick's job has 30 minutes (tick.yml; 25 until
# 29 December 2026, 15 until 12 December): about 2 go before Plan, at most 19 to Plan, and what is
# left is for Act, the Status issue, the session store's steps (kept right
# after the feed) and the lead's and the trackers' steps.
# 750 since 2026-12-19, a stopgap: on the lab runner node's contended CPU a full Plan took
# about 600 s, most of it compute, and every tick from 10:10 to 13:40 PT ran
# out of time and acted on nothing. With the alarm, at most 13.5 minutes;
# about 1.5 before Plan and 2 after it (Act, the feed, the store, the lead's
# and the trackers' steps) leave 8 of the job's 25 (ticket 4146 brings it back).
# 800 since 2026-12-27, set by a builder, not by the owner: the rounds of that afternoon took 503 to 705 s, a call 0.34 s
# instead of 0.20, and the one at 16:51 PT ran past 750 s with every decision made and lost them all. Not more, because the
# job has to hold it: on that day at most 321 s went before Plan (the ledgers' fetch, 266 of them) and 328 after it
# (JOB_BEFORE_SECONDS, JOB_AFTER_SECONDS), and Plan ends some 25 s after its deadline; 850 with the alarm is
# also past the step's own 15 minutes. Undo: 750 here.
# 1100 since 2026-12-29, with the job's 30 minutes and the step's 20: since the morning the steps after the starts came to
# their turn after 675 to 776 s, so 17 of them were left out of every round. They are asked for less and side by side in
# changes of their own; once rounds are back under 600 s, 800 and 750 fit again.
PLAN_HARD_SECONDS = 1100
# What the steps after the starts are fitted into (agentlib/turns.py). By a replay of ten rounds the step that turns the
# backlog into tickets runs in 1 of them with 750 (until 2026-12-29), 4 with 900 and 6 with 1050; the longest Plan takes some 980 s.
PLAN_STEPS_SECONDS = 1050
JOB_BEFORE_SECONDS, JOB_AFTER_SECONDS = 321, 328
# 60 until 2026-12-30: with it the longest day's steps, a Plan that its alarm ends and the steps after it came to 9 s more than the
# job has. A Plan needs some 25 s after its deadline.
PLAN_ALARM_MARGIN = 50
OUT_OF_TIME = 77


class PlanAlarm(Exception):
    """The alarm went off (`_set_alarm`): Plan ran PLAN_ALARM_MARGIN past its deadline."""


def _alarm(signum, frame):
    raise PlanAlarm()


def _set_alarm(seconds: int) -> bool:
    """SIGALRM in `seconds`, raising PlanAlarm, where the platform has it and
    this is the main thread; whether it was set."""
    try:
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(int(seconds))
        return True
    except (AttributeError, ValueError, OSError):
        return False


def out_of_time_words(how: str) -> str:
    return (f"Out of time: Plan ran past its {PLAN_HARD_SECONDS} s ({how}), so nothing was planned or done this tick, and the job's "
            "timeout never killed it. What it read is kept: the next tick does not read it again and gets further.")


def stands(gh, clock) -> bool:
    """Did Plan's own deadline come only after its last decision (`Clock.decided`)? Then the plan is whole: what the deadline
    cut only shows what was decided, and the next round makes it again. A deadline before that, or GitHub's allowance spent at
    any time, still means no plan: a phase that could not read went on without."""
    return isinstance(getattr(gh, "exhausted", None), OutOfTime) and getattr(clock, "decisions_whole", False) is True


def leave_unshown(plan: dict) -> None:
    """Say what a late plan (`stands`) leaves out, on the plan itself and in the log. `unshown` on the plan is also what
    keeps scripts/status.py from building a feed of it: the screens keep the last round's, which is whole."""
    left = plan["unshown"] = [*(plan.get("unshown") or []), "the status feed"]
    words = (f"Plan ran past its {PLAN_HARD_SECONDS} s after every decision was made, so the plan stands and is acted on. Left out, "
             f"for the next round to show: {', '.join(left)}.")
    plan["warnings"].append(words)
    print(f"::warning::{words}")


def no_allowance(args, refused) -> int:
    """GitHub's allowance ran out while planning: no plan is written, so
    nothing acts on a half-read organisation. Act does not run (`actions`
    0), the steps after it find no plan and say so, and the next tick plans
    again. Safe at any point of Plan: it writes nothing. Plan's own deadline
    (OutOfTime) ends it the same way, said as such, and its answers are kept."""
    if isinstance(refused, OutOfTime):
        return no_plan(args, out_of_time_words(f"its GitHub reads stopped at {github_mod.endpoint(refused.path)}"), OUT_OF_TIME)
    reset = datetime.fromtimestamp(refused.reset, timezone.utc).strftime("%H:%M UTC") if getattr(refused, "reset", None) else "its reset"
    # The founders' channel hears it, once a reset window (agentlib/alertevents.py): the session step sends it.
    if not args.dry_run:
        alertevents.write_allowance(args.out, alertevents.allowance_record(None, getattr(refused, "reset", None), "planning"))
    words = (f"No GitHub allowance left for this tick ({refused.status} on {refused.method} {github_mod.endpoint(refused.path)}): "
             f"nothing was planned or done; the next tick plans again (GitHub's allowance returns at {reset}).")
    return no_plan(args, words, NO_ALLOWANCE)


def no_plan(args, words: str, code: int) -> int:
    """End the step with no plan: nothing acts (`actions` 0), the steps after
    find no plan and say so, and the step does not fail."""
    if args.out:
        with contextlib.suppress(OSError):
            os.remove(args.out)
    print(f"::notice::{words}")
    if not args.dry_run:
        runtime.summary(f"## Tick\n\n{words}\n")
        runtime.set_output("write_repos", "")
        runtime.set_output("actions", "0")
    return code


def plan_cost_comments(cfg, gh, clock, now, ledgers: dict | None) -> list:
    """The Plan cost ledger's comments since the pace's window, store-first
    (agentlib/ledgerread.py `comments`), GitHub's whole read the
    fallback. What it did goes on the clock, for the cost line."""
    found, info = ledgerread.comments(gh, cfg, plancost.PLAN_COST_TITLE, now, ledgers, months=2, since=pace_mod.since(now))
    reads = getattr(clock, "ledger_reads", None)
    if not isinstance(reads, dict):
        reads = {}
        try:
            clock.ledger_reads = reads
        except AttributeError:
            pass
    reads["plan_cost"] = info
    return found


def check_pace(cfg, gh, clock, ledgers: dict | None = None):
    """agentlib/pace.py for this tick: what woke it (tick.yml's `by`, taken
    only from a dispatch made with a workflow's own token, as the status
    feed takes it), and the Plan cost lines of the last hours. A read that
    fails other than for the allowance: a full Plan, as before."""
    event, by = runtime.env("GITHUB_EVENT_NAME"), runtime.env("TICK_BY")
    woke = by if feed.driver_of(event, by, runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR")) in ("event", "heartbeat") else ""
    clock.woke = woke
    now = runtime.now()
    with clock.phase("pace"):
        try:
            comments = plan_cost_comments(cfg, gh, clock, now, ledgers)
            lines, refused = plancost.entries(comments, ACTIONS_BOT), refusedstarts.entries(comments, ACTIONS_BOT)
            # The full Plans of the last hour, for what a run costs now (scripts/act.py `going`).
            clock.rounds = [{"at": markers.iso(e["at"]), "seconds": e["seconds"], "calls": max(0, e["rest"] - e["not_modified"])}
                            for e in lines if e.get("at") and e["outcome"] == "ok" and not e.get("yielded") and now - e["at"] <= timedelta(hours=1, minutes=15)]
        except RateLimited:
            raise
        except GitHubError as error:
            print(f"::warning::the Plan cost lines could not be read ({error.status}): a full Plan, as before")
            return pace_mod.Pace(True, "", "the Plan cost lines could not be read")
    # Which of the steps after the starts the last whole Plans left out, and what each takes (agentlib/turns.py).
    clock.turns = turns_mod.of_lines(lines, PLAN_STEPS_SECONDS)
    # The earlier full ticks' watch numbers, newest first, for the watchdog (agentlib/watchdog.py).
    clock.watch_history = [e["watch"] for e in sorted(lines, key=lambda e: e["at"], reverse=True) if e.get("watch")]
    moved = moved_since(cfg, gh, lines, woke)
    need, live = left_and_needed(cfg, gh, clock.rounds, now)
    return pace_mod.decide(lines, woke, now, cfg.limit("tick_minutes"), cfg.limit("plan_reserve"), moved=moved, refused=refused, need=need, live=live)


def left_and_needed(cfg, gh, rounds: list, now: datetime) -> tuple:
    """(what the work runs going still need of GitHub's allowance until it returns, what is left of it now) for the pace:
    {remaining, reset}, by the headers of one read of the newest 100 work runs. The need is what Act keeps for them, by the same
    numbers (agentlib/infrahold.py; scripts/act.py `allowance_kept`). (0, None) when GitHub does not say."""
    try:
        found = gh.workflow_runs(cfg.org, cfg.control_repo, "work.yml")
    except RateLimited:
        raise
    except (GitHubError, ValueError):
        return 0, None
    core = (getattr(gh, "rate", None) or {}).get("core") or {}
    left, reset, limit = (core.get(name) for name in ("remaining", "reset", "limit"))
    if not all(isinstance(value, int) for value in (left, reset, limit)) or reset <= now.timestamp():
        return 0, None
    ages, moved, since = [], 0, reset - 3600
    for run in found:
        try:
            began, changed = (markers.parse_time(run.get(name)).timestamp() for name in ("created_at", "updated_at"))
        except (AttributeError, TypeError, ValueError):
            continue
        moved += began >= since - infrahold.PREPARES
        if run.get("status") == "completed":
            moved += changed >= since
        else:
            ages.append(max(0.0, now.timestamp() - began))
    spent = infrahold.rounds_spent([{**entry, "at": markers.parse_time(entry["at"]).timestamp()} for entry in rounds], since)
    half = infrahold.half_calls(max(0, limit - left), spent, moved)
    return (infrahold.kept_calls(reset - now.timestamp(), ages, half)["runs"],
            {"remaining": left, "reset": datetime.fromtimestamp(reset, timezone.utc)})


# How far before the last full Plan a run that ended after it can have begun: the longest work run from created to
# completed was 192 minutes in the 989 of 19-22 Dec (its jobs allow 75, 85 and 95 minutes one after another, and a
# queue before each), so six hours. More runs than one page in that time: not known (only the old gap).
MOVED_LOOK_BACK = timedelta(hours=6)


def moved_since(cfg, gh, lines: list, woke: str) -> bool | None:
    """For the pace's gap (agentlib/pace.py MOVED_MINUTES, QUIET_MINUTES): did anything move since the last full Plan
    began? The doorbell (a new event) is a yes, and so is a tick since that Plan that a run, a review or the
    doorbell woke and that ran none (its line's `woke`: what woke it is still waiting). Otherwise one read of the control
    repository's runs completed since MOVED_LOOK_BACK before that Plan: a work or review run that ended after it is
    a yes; all of them read and none such, a no. None (only the old gap) when there is no full Plan yet, the read
    fails, or it does not hold every such run. GitHub's allowance refusing it goes to the caller, as every read's."""
    dated = [e for e in lines if e.get("at")]
    full = [e for e in dated if e.get("outcome") == "ok" and not e.get("yielded")]
    if not full:
        return None
    if woke == "bell":
        return True
    last = max(e["at"] for e in full)
    # A tick since that Plan that a run, a review or the doorbell woke (its line's `woke`) and that ran none:
    # what woke it is still waiting. A heartbeat's own yield is not a movement.
    if any(e["at"] > last and e.get("woke") and e.get("yielded") for e in dated):
        return True
    begun = (last - MOVED_LOOK_BACK).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        found = gh.get(f"repos/{cfg.org}/{cfg.control_repo}/actions/runs?status=completed&per_page=100&created=%3E%3D{begun}")
    except RateLimited:
        raise
    except (GitHubError, ValueError):
        return None
    runs = (found or {}).get("workflow_runs") or []
    if not isinstance((found or {}).get("total_count"), int) or found["total_count"] > len(runs):
        return None
    for run in runs:
        path = str(run.get("path") or "")
        if not (path.endswith("/work.yml") or path.endswith("/review.yml")):
            continue
        try:
            ended = markers.parse_time(run.get("updated_at"))
        except (TypeError, ValueError):
            continue
        if ended > last:
            return True
    return False


def shipped_due(cfg, now: datetime) -> bool:
    """Is this the tick that reads what the projects shipped? The first tick
    of each hour (its first `limits.tick_minutes`), and every tick of a
    backfill (SESSIONS_BACKFILL)."""
    return runtime.env("SESSIONS_BACKFILL") == "true" or now.minute < cfg.limit("tick_minutes")


def shipped_turn(cfg, clock, now: datetime, skipped: list) -> bool:
    """Does this tick read what the projects shipped? In its tick of the hour (`shipped_due`), and in any tick once
    SHIPPED_LATE passed without it. When steps were left out for time, only with room for it before the hard stop:
    from 01:00 to 11:00 PT on 23 December 2026 it was never read, because each round left something out."""
    turns = getattr(clock, "turns", None)
    known = isinstance(turns, turns_mod.Turns)
    if not shipped_due(cfg, now) and not (known and turns.since("shipped", now) > SHIPPED_LATE):
        return False
    return not skipped or (known and clock.elapsed() + turns.usual("shipped") <= PLAN_STEPS_SECONDS - turns_mod.SPARE_SECONDS)


SHIPPED_LATE = timedelta(minutes=70)


def use_carried_runs(cfg, kept) -> int:
    """No runs from the session store this tick (2026-12-12: the broker
    answered 503, and each Plan asked ~1,700 runs of GitHub, 2,200 calls, past
    its job's 15 minutes): the store's completed runs the tick before held,
    carried in its kept file (agentlib/kept.py `carried_runs`), answer the run
    checks instead. A completed run's record never changes. How many."""
    carried = getattr(kept, "carried_runs", None) or {}
    if not carried:
        return 0
    control = cfg.control_repo.lower()
    github_mod.KEPT_RUNS.update({(control, run_id): record for run_id, record in carried.items()})
    print(f"::warning::no runs from the session store this tick: {len(carried)} completed run(s) it gave an earlier tick "
          "are used instead, so the run checks do not ask GitHub about them.")
    return len(carried)


def not_kept_line() -> str:
    """The ended runs ledger lines name that GitHub was asked for because the session store hasn't them: number, file, when it began and ended."""
    runs = [f"{run} {os.path.basename(str(found.get('path') or '').split('@')[0])} {found.get('created_at')} {found.get('updated_at')}" for run, found in sorted(github_mod.NOT_KEPT.items())]
    return f"{len(runs)} ended run(s) that ledger lines name are not in the session store" + (": " + "; ".join(runs) if runs else ".")


def plan_and_write(args, cfg, gh, clock, accounts: int, schedule_list, ghosts, asks=None) -> int:
    """Plan, with every phase on `clock`, and write the plan out."""
    # The completed runs the session store keeps (ticket 732 follow-up), from
    # this tick's own fetch: the run checks answer from them, never GitHub.
    kept = ledgerread.use_runs(args.ledgers, runtime.run_id())
    if kept:
        print(f"{kept} completed run(s) from the session store: the run checks do not ask GitHub about them.")
    else:
        use_carried_runs(cfg, gh.kept)
    # The pace (agentlib/pace.py): whether this tick runs a full Plan at all.
    # The lab's shift controller paces itself (docs/shift-controller.md): its
    # token is not the tick's, so the tick's Plan cost lines say nothing of it.
    if runtime.env("AGENT_PACE") == "controller":
        pace = pace_mod.Pace(True, "", "the shift controller paces itself on its own token's allowance")
    else:
        try:
            pace = check_pace(cfg, asks or gh, clock, ledgers_inputs(args.ledgers))
        except RateLimited as error:
            if not isinstance(error, OutOfTime):
                clock.yielded = "no_allowance"
            return no_allowance(args, error)
    print(f"The pace: {pace.words}.")
    if not pace.go:
        clock.yielded = pace.why
        words = {"too_soon": "Yielded: another full Plan ran recently", "behind_pace": "Yielded: the allowance is behind the pace",
                 "no_allowance": "No allowance: what is left is kept for runs' publishes"}[pace.why]
        under_reserve = pace.left is not None
        if under_reserve and not args.dry_run:
            alertevents.write_allowance(args.out, alertevents.allowance_record(pace.left, pace.reset, "reserve"))
        return no_plan(args, f"{words} ({pace.words}). Nothing was planned or done this tick.",
                       NO_ALLOWANCE if under_reserve else YIELDED)
    # A full Plan: the last full Plan's plain reads asked a little ahead, a few at a time
    # (agentlib/readahead.py `AskAhead`; the same answers make the same plan).
    questions = getattr(getattr(gh, "kept", None), "questions", None) or []
    if readahead.ASK_AHEAD and questions and getattr(gh, "ahead", None) is None:
        readahead.AskAhead(gh, questions).start()
    try:
        lanes = lanes_mod.load(cfg)
    except lanes_mod.LaneError as error:
        print(f"::error::{error}")
        return 1
    if lanes.unread:
        print(f"::warning::projects.yml does not load ({prompts.one_line(lanes.unread, 200)}): every repository is treated as `arch: amd64` this tick.")
    # The display reads after the planner take what the planner already read
    # from its answer instead of asking GitHub again (agentlib/readonce.py).
    # Nothing is replayed while the planner decides.
    # The planner's per-issue label events and branch pull requests come from
    # one GraphQL query per repository (agentlib/batchreads.py): the same values.
    inner = batchreads.Batched(gh, cfg.org, {"ready": cfg.label("ready"), "working": cfg.label("working")})
    # Each per-issue read shown to the incremental Plan's memory (agentlib/
    # incremental.py): every read still goes to GitHub, in every mode.
    objects = getattr(getattr(gh, "kept", None), "objects", None)
    if objects is not None:
        how = incremental_mode(cfg)
        inner = incremental.for_config(inner, objects, cfg, how)
    # A repository whose home is the lab forge is asked for there, and nowhere else (agentlib/homes.py); nothing in front of anything while none has moved.
    if isinstance(asks, homes.ByHome):
        inner = batchreads.OnForge(asks.over(inner), cfg.org, {"ready": cfg.label("ready"), "working": cfg.label("working")})
    reads = readonce.Remembered(inner)
    # GitHub itself down (agentlib/ghstatus.py): nothing starts and nothing is marked
    # stale or stuck this tick; the starts resume on the first tick after it is back.
    # Only where the tick's workflow asks for it (AGENTS_STATUS_PAGE=on): never from a test or a hand run.
    outage = ghstatus.read() if os.environ.get("AGENTS_STATUS_PAGE") == "on" else ""
    if outage:
        print(f"::warning::{outage}: nothing is started and nothing is marked stale or stuck this tick.")
    if isinstance(inner, batchreads.OnForge):       # the builders' pull requests the planner asks for, so that they are read together
        inner.looked_at = lambda item: builderprs.looked_at(cfg.builders, item)
    listed: dict = {}

    def facts(made) -> dict:
        reads.replay = True
        # The repositories the planner listed, for `shipped` below.
        listed.update({r["name"]: r for r in (*made.included, *made.trial) if isinstance(r, dict) and isinstance(r.get("name"), str)})
        if isinstance(getattr(gh, "exhausted", None), OutOfTime):
            return feed.nothing_collected("Plan's own deadline had passed")     # each of its reads would be refused, and said
        return feed.collect(made)
    brought: list = []
    try:
        # `feed.collect` adds what the status feed needs and only this token
        # can see (titles, reasons, merged pull requests); it decides nothing.
        beside = os.path.join(os.path.dirname(os.path.abspath(args.out)), prshadow.BUS_FILE)
        shell_places = shell_places_input(beside, datetime.now(timezone.utc)) if cfg.shell_sets else None
        # The places of the lab's room for models, for the starts on its forge (`forge_place`); the shift doctor's `forge_room` reads it.
        clock.forge_room = forgestarts.Place(cfg).room(shell_places)
        if clock.forge_room == "unsaid":
            print(f"The lab didn't say how many places its room for models has: {forgestarts.ROOM_UNSAID} is assumed for the starts on its forge.")
        plan = planner.build_plan(cfg, reads, datetime.now(timezone.utc), accounts, schedule_list, facts=facts, lead=lead_inputs(cfg, args.lead),
                                   tickets={source.kind: tracker_inputs(cfg, source.kind, getattr(args, source.kind)) for source in trackers.SOURCES},
                                   ghosts=ghosts, ghost_policy=ghost_inputs(), choices=choice_inputs(args.plane or args.linear),
                                   vector_asks=ask_inputs(args.plane or args.linear),
                                   questions=question_inputs(args.plane or args.linear), lanes=lanes,
                                   desk=desk_inputs(args.lead), events=events_inputs(args.plane or args.linear), lead_seen=lead_seen_inputs(cfg, args.lead),
                                   clock=clock, outage=outage, watch_history=getattr(clock, "watch_history", None), ledgers_store=ledgers_inputs(args.ledgers, asks or gh, cfg),
                                   ledgers_more=ledgers_more(args.ledgers, cfg, brought), forge=forge_inputs(cfg, args.lead),
                                   event_tickets=event_ticket_inputs(args.lead), holds=account_holds(cfg, args.lead), meet_calls=meet_inputs(args.lead),
                                   plan_usage=plan_usage(cfg, args.lead), shared_starts=shared_starts(cfg, args.lead), others_ready=others_ready(cfg, args.lead),
                                   founder_open=founder_open(args.lead), system_reports=system_inputs(cfg, args.lead),
                                   lead_expired=lead_expired(args.lead), lead_backlog=lead_backlog(args.lead), filed=filed_inputs(cfg, args.lead, asks),
                                   lab_pulls=lab_pull_inputs(beside),
                                   shell_places=shell_places,
                                   shell_places_at=shell_places_at(beside))
    except GitHubError as error:
        if isinstance(error, RateLimited) or getattr(gh, "exhausted", None) is not None:
            return no_allowance(args, getattr(gh, "exhausted", None) or error)
        print(f"::error::planning failed: {error}")
        clock.failure = error
        return 1
    # What each project shipped (agentlib/shipments.py): the releases and deploys
    # projects.yml names, for the session store. Read after the planner, with
    # its read-only token; it decides nothing. Once an hour (`shipped_due`):
    # the session store keeps each release once, by its key, and every read
    # looks back LIVE_DAYS, so the other ticks of the hour would only read
    # the same releases again.
    days = shipments.BACKFILL_DAYS if runtime.env("SESSIONS_BACKFILL") == "true" else shipments.LIVE_DAYS
    plan["shipped"] = []
    plan["warnings"] += tickwords.unread(args.plane or args.linear)
    skipped = plan.get("skipped_phases") or []
    if skipped:
        # Plan ran out of time (agentlib/planner.py `in_time`): what it left for the next tick.
        print(f"::warning::Plan ran past {planner.PLAN_SOFT_SECONDS} s, or would have: left for the next tick: {', '.join(skipped)}.")
    # Not once GitHub refuses: the hour's one read would find nothing, and count as made.
    if getattr(gh, "exhausted", None) is None and shipped_turn(cfg, clock, datetime.now(timezone.utc), skipped):
        try:
            registry = projects.load()
        except projects.ProjectsError as error:
            plan["warnings"].append(f"projects.yml does not load, so nothing shipped is sent: {error}")
            registry = None
        try:
            with clock.phase("shipped"):
                plan["shipped"] = shipments.collect(reads, cfg.org, registry, datetime.now(timezone.utc), plan["warnings"], days, repos=listed)
        except Exception as error:  # noqa: BLE001 - a display read never stops the tick
            plan["warnings"].append(f"what the projects shipped was not read this tick: {type(error).__name__}")
            plan["shipped"] = []
    plan["api_calls"] = gh.calls
    plan["cuts"] = whole.cuts()         # the lists this Plan cut, for the shift doctor's `lists_cut` (by the status feed)
    plan["settings"] = config.settings_digest(os.path.dirname(os.path.abspath(args.config)) if args.config else None)
    # The same settings as they parse, part by part, less what no kept start depends on (config.START_FREE): what
    # scripts/next_starts.py compares, so a comment or a ledger's place no longer holds the starts back.
    try:
        plan["settings_parts"] = config.start_settings(os.path.dirname(os.path.abspath(args.config)) if args.config else None)
    except config.SettingsUnread:
        pass                                    # then the whole files' digest decides, as before
    # What this Plan took of the App's hour, for Act's rule on what is left (scripts/act.py `going`): GraphQL has an allowance of its own.
    so_far = clock.snapshot()
    plan["cost"] = {"seconds": so_far["seconds"], "calls": max(0, so_far["rest"] - getattr(gh, "not_modified", 0))}
    if isinstance(plan.get("active_runs"), dict):
        plan["active_runs"]["rounds"] = getattr(clock, "rounds", [])
    if isinstance(asks, homes.ByHome):
        print(asks.cost() + ".")
    if stands(gh, clock):
        leave_unshown(plan)
    elif getattr(gh, "exhausted", None) is not None:
        # GitHub's allowance or Plan's time ran out somewhere before the last
        # decision: what it read after that is missing, so none of it is acted on.
        return no_allowance(args, gh.exhausted)
    if plan.get("history_runs"):
        # Every tick, in its log: whose ledger lines count for nothing and hold nothing back.
        runs = plan["history_runs"]
        print(f"History: {len(runs)} run(s) of GitHub's that ledger lines name are not in the session store and began more than "
              f"{int(homes.RECENT.total_seconds() // 3600)} hours ago, so their lines count for nothing and don't keep this tick from acting: "
              f"{', '.join(map(str, runs[-HISTORY_NAMED:]))}{f' and {len(runs) - HISTORY_NAMED} older' if len(runs) > HISTORY_NAMED else ''}.")
    if plan.get("no_act") and not args.dry_run:
        # A tick on the forge that can't prove a recent run of GitHub's (agentlib/homes.py `unproven_runs`): what it planned is
        # shown, and none of it is left for the steps after, which would tell the lead and the trackers of it as done.
        runtime.summary(render_summary(plan))
        return no_plan(args, f"Nothing of this plan is done: {prompts.one_line(str(plan['no_act']), 300)}.", 0)

    leave_more(args.ledgers, brought)
    text = json.dumps(plan, indent=2, sort_keys=False)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    if args.dry_run or not args.out:
        print(text)
    # What the lead's grooming and its "Done when" lines did, or the one
    # reason they did not run: in the log every run, not only in the summary.
    for line in plan.get("groom_report") or []:
        print(line)
    # The founders' questions, one line every tick, zeros included (docs/lead.md, "Questions for the founders").
    if plan.get("founder_questions_line"):
        print(plan["founder_questions_line"])
    # Why the ready tickets did not start, one line every tick (`ready_held`).
    if (plan.get("ready_held") or {}).get("line"):
        print(f"Ready tickets: {dispatchstatus.ready(plan)['line']}")
    if not args.dry_run:
        runtime.summary(render_summary(plan))
        # The repositories the tick needs a write token for, comma separated.
        runtime.set_output("write_repos", ",".join(plan["write_repos"]))
        runtime.set_output("actions", str(len(plan["actions"])))
        # The tick's last step ends it red with this line, after everything else it does (docs/sessions.md, "When the store is away").
        runtime.set_output("store_away", ledgerread.away_line())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as unexpected:  # noqa: BLE001 - one line the tick keeper can read, then the traceback as before
        from agentlib.scrub import error_annotation
        print(error_annotation("Plan", unexpected), flush=True)
        raise
