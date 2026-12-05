#!/usr/bin/env python3
"""Decide what the agents do next. Reads GitHub; changes nothing.

    GH_TOKEN=... python3 scripts/plan.py --dry-run          # print the plan as JSON
    python3 scripts/plan.py --out plan.json                 # in tick.yml

The token comes from the environment (GH_TOKEN) and needs read access to the
organisation's repositories. `act.py` carries out the plan this writes.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import markers  # noqa: E402
from agentlib import batchreads, config, feed, ledgerread, ghosts as ghosts_mod, lanes as lanes_mod, plancost, planner, policy as policies, projects, prompts, readonce, runtime, schedules, shipments, trackers  # noqa: E402
from agentlib import kept as kept_mod  # noqa: E402
from agentlib import ghstatus  # noqa: E402
from agentlib import dispatchstatus  # noqa: E402
from agentlib import pace as pace_mod  # noqa: E402
from agentlib import github as github_mod  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, RateLimited  # noqa: E402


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
    if kind == "clear_working":
        return "clear stale label"
    if kind == "schedule":
        return f"run schedule (account {action['account']})" + (" on events" if action.get("event_entry") else "")
    if kind == "schedule_event_line":
        return "write down a job's triggers (first seen)"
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
                 "narrow": "narrow it into smaller tickets and close it", "person": "stop it for a person"}.get(action.get("outcome"), "write it down")
        return ("finish the size check's decision: " if action.get("recorded") else "the size check: ") + f"{words} ({action.get('rule')})"
    if kind == "split_close":
        return "close a split ticket: every part is done"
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
# The tracker index for the events jobs start on (scripts/tickets_tick.py `fetch_events`).
MAX_EVENTS_FILE_BYTES = 4 * 1024 * 1024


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


# The most a tracker's fetch step leaves (scripts/tickets_tick.py takes no
# more from the broker).
MAX_PLANE_FILE_BYTES = 4 * 1024 * 1024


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
            raw = handle.read(MAX_PLANE_FILE_BYTES + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_PLANE_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        print(f"::warning::{source.name}'s items could not be read from the file the tick fetched; none is taken this tick")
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


def ledgers_inputs(path: str, gh=None, cfg=None) -> dict | None:
    """The ledgers' lines in the session store, as the step before left them
    (scripts/ledgers_fetch.py): {ledger: its part}, or None (no file: Plan
    reads GitHub). Each part held to its shape by agentlib/ledgerread.py;
    every line to the planner's checks. With `gh`, each line the store
    refuses is read alone from GitHub by its id into its part
    (ledgerread.resolve_refused; the related change): the planner reads the part as
    it is, and a line not read so is the whole ledger from GitHub."""
    found = ledgerread.load_file(path)
    if found and gh is not None and cfg is not None:
        for part in found.values():
            ledgerread.resolve_refused(part, lambda comment_id: ledgerread.one_comment(gh, cfg, comment_id))
    return found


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
        except lanes_mod.LaneError as error:
            runtime.fail(str(error))
        if cfg.accounts_source == "broker" and not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/?", runtime.env("AGENT_BROKER_URL")):
            runtime.fail(
                "business.yml says accounts.source is `broker`, but the repository variable AGENT_BROKER_URL is missing or is not "
                "an address like http://host:port. Every job that runs a model would stop at its token step. Set it (docs/setup.md)."
            )
        amd64 = runtime.env(lanes_mod.ENV)
        print(f"Preflight passed: {cfg.business}, lane {cfg.lane}" + (f" (amd64 lane {amd64})" if amd64 else "") + f", Claude tokens from {cfg.accounts_source}.")
        return 0

    accounts = args.accounts
    if accounts is None:
        # How many Claude accounts: the ones the broker holds a token for, counted from 1 with no gap
        # (docs/accounts.md, "How many accounts there are"); the variable only when the broker did not say.
        held = held_accounts(cfg, args.lead)
        raw = runtime.env("AGENT_ACCOUNT_COUNT", "0")
        accounts = held if held is not None else (int(raw) if raw.isdigit() else 0)

    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("::error::GH_TOKEN is not set")
        return 1
    # GitHub's rate limit (docs/how-it-works.md, "GitHub's rate limit"): the
    # tick waits a few seconds for it at most. Past that the plan is left
    # unmade and the tick ends cleanly (NO_ALLOWANCE); the next one plans.
    gh = GitHub(token, api=runtime.env("GITHUB_API_URL", "https://api.github.com"))
    gh.limit_wait = PLAN_LIMIT_WAIT
    # The answers the tick before kept for this one (agentlib/kept.py): the
    # ledgers and this repository's finished runs, asked again with their
    # ETags; a 304 is not counted against the rate limit. Fetched beside the
    # plan by the step before (scripts/plan_kept.py), and kept for the next
    # tick beside it at the end. Without them every read is a full read.
    if args.out:
        gh.kept = load_kept(cfg, os.path.join(os.path.dirname(os.path.abspath(args.out)), KEPT_IN))
        # The ETags are the last tick's token's, so a kept page of an issue's
        # comments is used without asking when one read of its repository's
        # comments since says it is as it was (agentlib/kept.py `without_asking`).
        gh.kept.changes = comment_changes(gh, cfg)
    # What this step costs (agentlib/plancost.py), and what is left of the
    # token's rate-limit allowance: printed at its end, and when it fails,
    # and left beside the plan for the step that writes it down
    # (scripts/plan_cost.py). It decides nothing.
    clock, started = plancost.Clock(gh), runtime.now()
    outcome, error = "crashed", None
    try:
        code = plan_and_write(args, cfg, gh, clock, accounts, schedule_list, ghosts)
        outcome = "ok" if code == 0 else "no_allowance" if code == NO_ALLOWANCE else "yielded" if code == YIELDED else "failed"
        return 0 if code in (NO_ALLOWANCE, YIELDED) else code
    except BaseException as raised:
        error = raised
        raise
    finally:
        try:
            cost = clock.snapshot(outcome, error or clock.failure, runtime.run_id(), started)
            # What is left of the token's allowance: from the headers of
            # GitHub's last answers, after the count, so it is never counted.
            cost = plancost.with_allowance(cost, gh)
            # Why this tick ran no full Plan (agentlib/pace.py), if it did not.
            cost = plancost.with_yield(cost, getattr(clock, "yielded", "") or ("no_allowance" if outcome == "no_allowance" else ""))
            # The lead's basis reads, the egress App's calls (docs/lead.md, "Answering a ghost").
            cost = plancost.with_basis(cost, lead_basis(args.lead))
            # What this tick saw and did, for the watchdog (agentlib/watchdog.py).
            cost = plancost.with_watch(cost, getattr(clock, "watch", None))
            # The run checks' runs: answered from the store's kept runs, or asked of GitHub (the related change follow-up).
            cost = plancost.with_runs_kept(cost, github_mod.KEPT_COUNTS)
            # Where each ledger was read from, and the calls that saved (agentlib/ledgerread.py; the related change).
            cost = plancost.with_ledgers(cost, getattr(clock, "ledger_reads", None))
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
            if outcome in KEPT_AFTER:
                write_kept(gh.kept, kept_path)
            else:
                with contextlib.suppress(OSError):
                    os.remove(kept_path)
                print(f"No answers kept ({outcome}: no full Plan ran); the next tick takes the last full Plan's.")


# The file the next step (scripts/plan_cost.py) writes into the `Plan cost`
# ledger, beside the plan.
COST_FILE = "plan-cost.json"
# The answers the tick before kept (scripts/plan_kept.py fetch leaves them),
# and the ones this Plan keeps for the next tick (tick.yml uploads them as
# the artifact `plan-kept`), beside the plan.
KEPT_IN, KEPT_OUT = "plan-kept-in.json", "plan-kept.json"
# The outcomes after which this Plan's answers are kept: a full Plan ran,
# whether or not it then failed. Never after a yield (`too_soon`,
# `behind_pace`) or `no_allowance`.
KEPT_AFTER = ("ok", "failed")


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


# The most comments the one read of what changed in a repository since its
# kept pages of comments takes (3 pages); past it, they are read in full.
# 2026-12-03: about 200 an hour in this repository, all issues, against
# ticks five to twenty-five minutes apart.
CHANGES_MOST = 300


def comment_changes(gh, cfg):
    """For the kept answers (agentlib/kept.py `Kept.changes`): a repository's
    issue comments written or edited since `since`, every one, or None when
    there were more than CHANGES_MOST. One read a repository a tick."""
    def changes(repo: str, since: str):
        found = gh.repo_comments(cfg.org, repo, since)
        return found if len(found) < CHANGES_MOST else None
    return changes


def write_kept(kept, path: str) -> None:
    """This Plan's answers for the next tick. A file that cannot be written is
    a warning: the next tick then reads everything in full."""
    try:
        document = kept.dump(runtime.run_id())
        text = json.dumps(document, separators=(",", ":"))
        if len(text.encode("utf-8")) > kept_mod.MAX_BYTES:
            print("::warning::the answers this Plan read are too many to keep; the next tick reads everything in full")
            return
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"Kept {len(document['entries'])} answers for the next tick ({kept.not_modified} were not modified since the last; {kept.kept_used} finished runs, {kept.pages_used} pages of comments, "
              f"{kept.issues_used} issues and {kept.compares_used} comparisons were taken from it, not asked).")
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


def no_allowance(args, refused) -> int:
    """GitHub's allowance ran out while planning: no plan is written, so
    nothing acts on a half-read organisation. Act does not run (`actions`
    0), the steps after it find no plan and say so, and the next tick plans
    again. Safe at any point of Plan: it writes nothing."""
    reset = datetime.fromtimestamp(refused.reset, timezone.utc).strftime("%H:%M UTC") if getattr(refused, "reset", None) else "its reset"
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
    (agentlib/ledgerread.py `comments`; the related change), GitHub's whole read the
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
    now = runtime.now()
    with clock.phase("pace"):
        try:
            lines = plancost.entries(plan_cost_comments(cfg, gh, clock, now, ledgers), ACTIONS_BOT)
        except RateLimited:
            raise
        except GitHubError as error:
            print(f"::warning::the Plan cost lines could not be read ({error.status}): a full Plan, as before")
            return pace_mod.Pace(True, "", "the Plan cost lines could not be read")
    # The earlier full ticks' watch numbers, newest first, for the watchdog (agentlib/watchdog.py).
    clock.watch_history = [e["watch"] for e in sorted(lines, key=lambda e: e["at"], reverse=True) if e.get("watch")]
    return pace_mod.decide(lines, woke, now, cfg.limit("tick_minutes"), cfg.limit("plan_reserve"))


def shipped_due(cfg, now: datetime) -> bool:
    """Is this the tick that reads what the projects shipped? The first tick
    of each hour (its first `limits.tick_minutes`), and every tick of a
    backfill (SESSIONS_BACKFILL)."""
    return runtime.env("SESSIONS_BACKFILL") == "true" or now.minute < cfg.limit("tick_minutes")


def plan_and_write(args, cfg, gh, clock, accounts: int, schedule_list, ghosts) -> int:
    """Plan, with every phase on `clock`, and write the plan out."""
    # The completed runs the session store keeps (the related change follow-up), from
    # this tick's own fetch: the run checks answer from them, never GitHub.
    kept = ledgerread.use_runs(args.ledgers, runtime.run_id())
    if kept:
        print(f"{kept} completed run(s) from the session store: the run checks do not ask GitHub about them.")
    # The pace (agentlib/pace.py): whether this tick runs a full Plan at all.
    try:
        pace = check_pace(cfg, gh, clock, ledgers_inputs(args.ledgers))
    except RateLimited as error:
        clock.yielded = "no_allowance"
        return no_allowance(args, error)
    print(f"The pace: {pace.words}.")
    if not pace.go:
        clock.yielded = pace.why
        words = {"too_soon": "Yielded: another full Plan ran moments ago", "behind_pace": "Yielded: the allowance is behind the pace",
                 "no_allowance": "No allowance: what is left is kept for runs' publishes"}[pace.why]
        return no_plan(args, f"{words} ({pace.words}). Nothing was planned or done this tick.",
                       NO_ALLOWANCE if pace.why == "no_allowance" else YIELDED)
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
    reads = readonce.Remembered(batchreads.Batched(gh, cfg.org, {"ready": cfg.label("ready"), "working": cfg.label("working")}))
    # GitHub itself down (agentlib/ghstatus.py): nothing starts and nothing is marked
    # stale or stuck this tick; the starts resume on the first tick after it is back.
    # Only where the tick's workflow asks for it (AGENTS_STATUS_PAGE=on): never from a test or a hand run.
    outage = ghstatus.read() if os.environ.get("AGENTS_STATUS_PAGE") == "on" else ""
    if outage:
        print(f"::warning::{outage}: nothing is started and nothing is marked stale or stuck this tick.")
    listed: dict = {}

    def facts(made) -> dict:
        reads.replay = True
        # The repositories the planner listed, for `shipped` below.
        listed.update({r["name"]: r for r in (*made.included, *made.trial) if isinstance(r, dict) and isinstance(r.get("name"), str)})
        return feed.collect(made)
    try:
        # `feed.collect` adds what the status feed needs and only this token
        # can see (titles, reasons, merged pull requests); it decides nothing.
        plan = planner.build_plan(cfg, reads, datetime.now(timezone.utc), accounts, schedule_list, facts=facts, lead=lead_inputs(cfg, args.lead),
                                   tickets={source.kind: tracker_inputs(cfg, source.kind, getattr(args, source.kind)) for source in trackers.SOURCES},
                                   ghosts=ghosts, ghost_policy=ghost_inputs(), choices=choice_inputs(args.plane or args.linear),
                                   questions=question_inputs(args.plane or args.linear), lanes=lanes,
                                   desk=desk_inputs(args.lead), events=events_inputs(args.plane or args.linear), lead_seen=lead_seen_inputs(cfg, args.lead),
                                   clock=clock, outage=outage, watch_history=getattr(clock, "watch_history", None), ledgers_store=ledgers_inputs(args.ledgers, gh, cfg),
                                   event_tickets=event_ticket_inputs(args.lead), holds=account_holds(cfg, args.lead))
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
    if shipped_due(cfg, datetime.now(timezone.utc)):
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
    if getattr(gh, "exhausted", None) is not None:
        # GitHub's allowance ran out somewhere in this Plan: what it read
        # after that is missing, so none of it is acted on.
        return no_allowance(args, gh.exhausted)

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
    # Why the ready tickets did not start, one line every tick (`ready_held`).
    if (plan.get("ready_held") or {}).get("line"):
        print(f"Ready tickets: {dispatchstatus.ready(plan)['line']}")
    if not args.dry_run:
        runtime.summary(render_summary(plan))
        # The repositories the tick needs a write token for, comma separated.
        runtime.set_output("write_repos", ",".join(plan["write_repos"]))
        runtime.set_output("actions", str(len(plan["actions"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
