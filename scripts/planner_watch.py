#!/usr/bin/env python3
"""The planner watch (docs/shift-doctor.md, "When the planner stops";
ticket 428, control#2301): the shift doctor's `planner_stopped` check, run on
a schedule of its own, so it also runs when the planner does not.

    python3 scripts/planner_watch.py

The shift doctor is started by the planner (the tick plans it), so a
planner that has stopped stops its doctor too: on 2026-12-01 the sandbox
company's planner had not run for hours and its wake-up job had failed three
times in a row, and nothing said so. This step decides with the doctor's own
check, against the company's own limit (business.yml
`limits.planner_stopped_cycles` missed cycles of `limits.tick_minutes`).

What it reads, and what that costs. With the account broker, tick.yml's and
heartbeat.yml's completed runs of the last day come from the session store's
kept runs (`POST /v1/sessions/runs/read`, docs/sessions.md "Runs kept
once"), and their ages count from the store's newest kept run, so the copy's
lag is never a stop: no GitHub allowance while the planner runs. Without the
broker (github-secrets), from GitHub's run lists. GitHub is asked further
only when it matters:

  - the store's runs say stopped: the workflows' states (one call), since a
    person may have switched tick.yml off (paused, never a stop);
  - stopped or paused: its one ticket (one call), and on filing or new facts
    each stopped part's last error line (its failed job and annotations);
  - running: its ticket only when the planner was not running at the last
    watch run (as the same runs say), that run failed, or every
    RECHECK_HOURS, to close a ticket left open;
  - the broker says that GitHub's tick isn't the one that acts now (the
    forge's is, or the switch has just turned): nothing is read or decided;
  - the store not there or not current (or a broker older than this job):
    GitHub's run lists, that run only, and the summary says why.

Then, in this repository only:

  - stopped: one ticket, the stop's, filed once (labelled `filed` and for
    the coordinator's lane); new facts (the other part stopped too) are a
    comment on it, never a second ticket;
  - running again, or paused (tick.yml switched off by a person): that
    ticket is closed with a comment saying which;
  - always: the run's summary says when the planner last finished a cycle
    and when its wake-up job last succeeded.

A GitHub issue, not the tracker: the tracker's items are written by the
tick, which is what stopped. Also when this repository's tickets live on the
lab's forge while the engine still runs here (`at_github`): the ticket is then
one of the engine's records, beside the ledgers and digests, and is written
and closed without the forge or the lab's broker.

Reads: CONTROL_TOKEN (this workflow's own token: `actions: read`, `checks:
read`, `issues: write` here and nowhere else), AGENT_BROKER_URL with an
identity token for the broker's one read, and AGENTS_ENABLED. No model, no
App token, nothing of any other repository. Standard library.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import doctor as doctor_steps  # noqa: E402
from agentlib import brokerclient, config, doctor, doctorclose, prompts, runtime, triage  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError  # noqa: E402

# The stop's ticket is this workflow's own issue with this mark; its facts'
# fingerprint rides along, so new facts are a comment and the same facts
# nothing.
MARK = doctor.PLANNER_WATCH_MARK
# The one note it leaves on the shift doctor's ticket for the same stop.
NOTED = "<!-- planner-watch-noted -->"
_MARK = re.compile(r"<!-- planner-watch fp=([0-9a-f]{16}) -->")
TITLE_LIMIT = 200
WATCH_PATH = ".github/workflows/planner-watch.yml"
# While the planner runs, its ticket is looked at this often anyway, to close
# one a lost run left open.
RECHECK_HOURS = 6
# The store's newest kept run older than this: its copy is not current
# (the session store's run copies every half hour), and nothing is decided.
STORE_STALE_MINUTES = 90
# The store's read: runs a page, pages at most, the answer's most bytes.
STORE_PAGE_RUNS = 1000
STORE_MAX_PAGES = 10
STORE_ANSWER_BYTES = 4 * 1024 * 1024


class TickElsewhere(Exception):
    """GitHub's tick isn't the one that acts now (docs/security.md, "Whose tick counts"): its silence is no stop."""


class StoreUnread(Exception):
    """The store's kept runs could not be read: why, in words."""


def stamp(now) -> str:
    """A time in words, in UTC: the runner may have no time zone data (the
    job checks no runner), and nothing here needs the business's."""
    return now.strftime("%Y-%m-%d %H:%M UTC")


def mark(fingerprint: str) -> str:
    return f"{MARK}{fingerprint} -->"


def body_of(finding: doctor.Finding, now) -> str:
    return (prompts.neutralise(finding.ticket_body)
            + f"\n\n---\nFiled by the planner watch (`.github/workflows/planner-watch.yml`, docs/shift-doctor.md \"When the planner stops\") "
            f"on {stamp(now)}. It closes this ticket by itself when the planner runs again.\n\n"
            + mark(finding.fingerprint))


def at_github(cfg) -> bool:
    """Do this repository's tickets live on the lab's forge while the engine, and so this watch, runs at GitHub? Of its issues
    here only the engine's records can be read and written then (agentlib/moved.py), so the watch's ticket carries their label."""
    return GitHub._homes().split(cfg.org, cfg.control_repo)


def open_tickets(gh, cfg) -> list[dict]:
    """The watch's open tickets in the control repository: this workflow's
    own issues with its mark."""
    found = runtime.labelled_issues(gh, cfg.org, cfg.control_repo, cfg.label("state" if at_github(cfg) else "filed"), "open")
    return [i for i in found if isinstance(i, dict) and "pull_request" not in i and (i.get("user") or {}).get("login") == ACTIONS_BOT
            and MARK in str(i.get("body") or "") and i.get("state", "open") == "open"]


def doctor_held(gh, cfg) -> str:
    """The shift doctor's ticket for this stop, when it filed first: its
    state (the `Shift doctor` issue's `shift-doctor-state`) holds a current
    `heartbeat_failing` finding with a ticket (`org/repo#n`, or
    `tracker:<identity>` in a company with a tracker). '' for none. Read
    only when the watch is about to file."""
    issue = doctor_steps.find_issue(gh, cfg.org, cfg.control_repo, cfg.label("state"))
    state = doctor.read_state((issue or {}).get("body") or "")
    for key, entry in sorted((state.get("findings") or {}).items()):
        if isinstance(entry, dict) and (entry.get("check") or str(key).split(":", 1)[0]) == "heartbeat_failing" and entry.get("ticket"):
            return str(entry["ticket"])[:200]
    return ""


def note_on(gh, cfg, ref: str, stop: doctor.Finding, now) -> str:
    """The watch's facts on the doctor's ticket, once (its NOTED mark in a
    comment); a tracker item is left to the doctor. What was done, in words."""
    where = doctorclose.ticket_ref(cfg.org, ref)
    if where is None or where[0] != cfg.control_repo:
        return f"The shift doctor holds this stop's ticket ({prompts.one_line(ref, 120)}): no second one is filed."
    if any(NOTED in str((c or {}).get("body") or "") for c in gh.comments(cfg.org, where[0], where[1])):
        return f"The shift doctor holds this stop's ticket (#{where[1]}), with the watch's facts on it already: no second one is filed."
    gh.comment(cfg.org, where[0], where[1], prompts.neutralise(
        f"The planner watch sees the same stop ({stamp(now)}): {stop.summary}\n\n" + "\n".join(f"- {line}" for line in list(stop.evidence)[:8])
        + "\n\nThis ticket is the stop's one ticket: the watch files no second one, and the shift doctor closes this one when the heartbeat and the "
        "ticks succeed again.") + "\n\n" + NOTED)
    return f"The shift doctor holds this stop's ticket (#{where[1]}): the watch's facts are a comment on it, and no second one is filed."


def act(gh, cfg, findings: list, now, with_errors=None) -> list[str]:
    """File, comment on or close the stop's one ticket; what was done, in
    words. `with_errors`, when given, returns the stop's finding again with
    each stopped part's last error line: asked only when the ticket is
    written, since it costs GitHub reads."""
    done = []
    stop = next((f for f in findings if f.key == "planner_stopped:stopped"), None)
    status = next((f for f in findings if f.key == "planner_stopped:status"), None)
    tickets = sorted(open_tickets(gh, cfg), key=lambda i: int(i.get("number") or 0))
    if stop is not None:
        held = _MARK.search(str(tickets[0].get("body") or "")) if tickets else None
        if tickets and held and held.group(1) == stop.fingerprint:
            done.append(f"Still stopped, the same facts: #{tickets[0]['number']} stays as it is.")
            return done
        if not tickets:
            # One stop, one ticket: the shift doctor's `heartbeat_failing` may have filed it first.
            held_by_doctor = doctor_held(gh, cfg)
            if held_by_doctor and not at_github(cfg):
                stop = (with_errors() if with_errors else None) or stop
                done.append(note_on(gh, cfg, held_by_doctor, stop, now))
                return done
        stop = (with_errors() if with_errors else None) or stop
        if not tickets:
            labels = [cfg.label("filed"), triage.label(triage.COORDINATOR)] + ([cfg.label("state")] if at_github(cfg) else [])
            issue = gh.create_issue(cfg.org, cfg.control_repo, prompts.one_line(stop.ticket_title, TITLE_LIMIT), body_of(stop, now), labels)
            done.append(f"Filed {issue.get('html_url') or '#' + str(issue.get('number'))}.")
            if held_by_doctor:
                # The doctor's is on the forge, which this watch can't ask and which may be what is down: this one is filed all the same.
                gh.comment(cfg.org, cfg.control_repo, int(issue["number"]), prompts.neutralise(
                    f"The shift doctor has a ticket of its own for this stop, {prompts.one_line(held_by_doctor, 120)}, where this watch can't look. "
                    "Each closes by itself when the planner runs again."))
                done.append(f"The shift doctor's own ticket for it, {prompts.one_line(held_by_doctor, 120)}, can't be read from here.")
            return done
        ticket = tickets[0]
        gh.comment(cfg.org, cfg.control_repo, int(ticket["number"]), prompts.neutralise(
            f"Still stopped, with new facts ({stamp(now)}): {stop.summary}\n\n"
            + "\n".join(f"- {line}" for line in list(stop.evidence)[:8])))
        gh.update_issue(cfg.org, cfg.control_repo, int(ticket["number"]), body_of(stop, now))
        done.append(f"Still stopped, with new facts: a comment on #{ticket['number']}.")
        return done
    if status is None:
        return done
    paused = status.facts.get("state") == "paused"
    for ticket in tickets:
        words = ("The company is paused on purpose, not broken, so this ticket closes: " if paused else
                 "The planner runs again, so this ticket closes: ")
        gh.comment(cfg.org, cfg.control_repo, int(ticket["number"]), prompts.neutralise(
            words + status.summary + "\n\nClosed by the planner watch (docs/shift-doctor.md, \"When the planner stops\")."))
        gh.close_issue(cfg.org, cfg.control_repo, int(ticket["number"]), "completed")
        done.append(f"Closed #{ticket['number']}: " + ("the company is paused." if paused else "the planner runs again."))
    return done


# ------------------------------------------------------------ the store's runs

def store_broker(cfg) -> str:
    """The account broker's address when this job reads the store: the broker
    form (`accounts.source: broker`: the job has its identity token) and
    AGENT_BROKER_URL set. '' otherwise: GitHub's run lists are read instead."""
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if cfg.accounts_source != "broker" or not broker:
        return ""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise StoreUnread("repository variable AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    return broker


def _store_page(broker: str, control: str, since: str, after: int) -> dict:
    try:
        identity = brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise StoreUnread(str(error)) from None
    ask = {"schema": 1, "repo": control, "since": since, "after": after, "limit": STORE_PAGE_RUNS}
    request = urllib.request.Request(f"{broker}/v1/sessions/runs/read", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-planner-watch"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=STORE_ANSWER_BYTES, timeout=60)
    except OSError as error:
        raise StoreUnread(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status == 403 and isinstance(answer, dict) and answer.get("side") == "github":
        if answer.get("switch") == "forge":
            raise TickElsewhere("the switch in the lab says `forge`")
        if answer.get("reason") == "the_other_sides_tick_may_still_act":      # broker/ticks.py HANDOVER
            raise TickElsewhere("the switch in the lab has just turned back to GitHub's")
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1 or not isinstance(answer.get("runs"), list):
        raise StoreUnread({403: "the account broker refused this job's identity (a broker older than the planner watch?)"}.get(
            status, f"the store's runs could not be read (the account broker answered {status})"))
    return answer


def store_runs(broker: str, cfg, now: datetime, read=_store_page) -> dict:
    """The kept runs of the last day: {tick, heartbeat, watch: [run], newest,
    from}, each run as `Collector.tick_runs` gives it."""
    since = now - timedelta(hours=doctor.TICK_GAP_HOURS)
    found, after, newest = [], 0, None
    for _ in range(STORE_MAX_PAGES):
        answer = read(broker, cfg.control_repo, doctor.iso(since), after)
        found += [r for r in answer["runs"] if isinstance(r, dict) and isinstance(r.get("id"), int)]
        newest = answer.get("newest") or newest
        after = answer.get("next")
        if not answer.get("more") or not isinstance(after, int):
            break
    else:
        raise StoreUnread(f"the store holds more of the day's runs than {STORE_MAX_PAGES} pages take")
    link = f"https://github.com/{cfg.org}/{cfg.control_repo}/actions/runs/"
    out = {"from": doctor.iso(since), "newest": newest, "tick": [], "heartbeat": [], "watch": []}
    paths = {f".github/workflows/{doctor.PLANNER_PARTS[name][0]}": name for name in doctor.PLANNER_PARTS}
    paths[WATCH_PATH] = "watch"
    for record in found:
        name = paths.get(str(record.get("path") or "").split("@", 1)[0])
        if name:
            out[name].append({"id": record["id"], "created_at": record.get("created_at"), "updated_at": record.get("updated_at"), "event": record.get("event"),
                              "status": record.get("status"), "conclusion": record.get("conclusion"), "url": link + str(record["id"])})
    return out


def as_of(runs: dict, moment: datetime) -> dict:
    """The day's runs as they stood at `moment`: those finished by then."""
    def by_then(found):
        return [r for r in found if (doctor.parse_time(r.get("updated_at")) or doctor.parse_time(r.get("created_at")) or moment) <= moment]
    return {"from": doctor.iso(moment - timedelta(hours=doctor.TICK_GAP_HOURS)), "tick": by_then(runs["tick"]), "heartbeat": by_then(runs["heartbeat"])}


def look_at_ticket(state: str, runs: dict, cfg, now: datetime) -> tuple[bool, str]:
    """Whether this run reads its ticket, and why: always while stopped or
    paused; while running, only when the last watch run saw otherwise (by
    the same runs), failed, is not known, or every RECHECK_HOURS."""
    if state != "running":
        return True, f"the planner is {state}"
    if runs.get("watch") is None:
        return True, "the runs were read from GitHub"
    earlier = sorted((r for r in runs["watch"] if doctor.parse_time(r.get("created_at"))), key=lambda r: r["created_at"])
    if not earlier:
        return True, "no earlier watch run is kept"
    last = earlier[-1]
    if last.get("conclusion") != "success":
        return True, f"the last watch run ended `{last.get('conclusion')}`"
    at = doctor.parse_time(last["created_at"])
    then = doctor.planner_status({"control_repo": cfg.control_repo, "taken_at": doctor.iso(at), "tick_runs": as_of(runs, at),
                                  "planner": {"cycle_minutes": cfg.limits["tick_minutes"], "limit_cycles": cfg.limits["planner_stopped_cycles"],
                                              "enabled": "", "workflows": {}, "failed": {}}})
    if then and then["state"] != "running":
        return True, f"the planner was {then['state']} at the last watch run"
    # The first run of each six hours, whenever it comes: a run GitHub started late, or not at all, does not lose the look.
    if at < now.replace(hour=now.hour - now.hour % RECHECK_HOURS, minute=0, second=0, microsecond=0):
        return True, f"its {RECHECK_HOURS}-hourly look"
    return False, "the planner ran at the last watch run too"


def watch(gh, cfg, now, enabled: str, read=_store_page) -> int:
    collector = doctor_steps.Collector(gh, cfg.org, [], now, control_repo=cfg.control_repo, tick_minutes=cfg.limits["tick_minutes"],
                                       planner_cycles=cfg.limits["planner_stopped_cycles"], enabled=enabled)
    problems, source, taken = [], "GitHub's run lists", now
    try:
        broker = store_broker(cfg)
        if broker:
            runs = store_runs(broker, cfg, now, read)
            newest = doctor.parse_time(runs.get("newest"))
            if newest is None or doctor.minutes(newest, now) > STORE_STALE_MINUTES:
                raise StoreUnread("the store's copy of the runs is " + (f"{doctor.minutes(newest, now):.0f} min old" if newest else "empty")
                                  + " (the session store's run copies them every half hour)")
            source, taken = f"the session store's kept runs (its newest from {doctor.iso(newest)})", min(newest, now)
        else:
            runs = collector.tick_runs()
    except TickElsewhere as error:
        said = f"GitHub's tick isn't the one that acts now: {error}. The account broker watches the forge's (docs/events.md, \"The forge's clock\"). Nothing was decided."
        runtime.summary(f"### Planner watch\n\n{said}\n")
        print(said)
        return 0
    except StoreUnread as error:
        # The store not there, not current, or a broker that does not know this
        # job yet: GitHub's run lists this once, and the summary says why.
        problems.append(f"the session store's kept runs: {error}; read GitHub's run lists instead")
        print(f"::warning::{prompts.one_line(problems[-1], 400)}")
        runs, source, taken = collector.tick_runs(), "GitHub's run lists", now
    data = {"org": cfg.org, "control_repo": cfg.control_repo, "taken_at": doctor.iso(taken), "tick_runs": runs or {},
            "planner": {"cycle_minutes": cfg.limits["tick_minutes"], "limit_cycles": cfg.limits["planner_stopped_cycles"], "enabled": enabled,
                        "workflows": {}, "failed": {}}}
    status = doctor.planner_status(data)
    if status is not None and status["state"] == "stopped":
        # A person may have switched a workflow off: read its state (one call).
        data["planner"] = {**data["planner"], "workflows": collector.planner({})["workflows"]}
        status = doctor.planner_status(data)
    problems += collector.problems
    findings = doctor.check_planner_stopped(data)
    if status is None or status["state"] == "unread" or not findings:
        said = f"The planner's runs could not be read from {source}" + (": " + "; ".join(problems[:4]) if problems else "") + ". Nothing was decided."
        runtime.summary(f"### Planner watch\n\n{prompts.one_line(said, 900)}\n")
        print(f"::error::{prompts.one_line(said, 600)}")
        return 1

    def with_errors():
        # Each stopped part's last error line: its newest failed run's job and annotations (GitHub, only now).
        data["planner"] = {**data["planner"], "failed": {name: collector.last_failure(data["tick_runs"].get(name) or [], name) for name in doctor.PLANNER_PARTS}}
        return next((f for f in doctor.check_planner_stopped(data) if f.key == "planner_stopped:stopped"), None)

    look, why = look_at_ticket(status["state"], runs if source != "GitHub's run lists" else {}, cfg, now)
    failed, done = False, []
    if look:
        try:
            done = act(gh, cfg, findings, now, with_errors)
        except GitHubError as error:
            # The report stands; the run goes red so the ticket's absence is seen.
            failed = True
            done = [f"The ticket could not be written: {error.status} {prompts.one_line(str(error.message), 160)}."]
            print(f"::error::{done[0]}")
    else:
        done = [f"Its ticket was not looked at: {why}."]
    finding = findings[0]
    lines = [f"### Planner watch: {finding.title}", "", finding.summary, ""]
    lines += [f"- {line}" for line in finding.evidence if line != finding.summary][:8]
    lines += ["", f"Read from {source}."]
    lines += ([""] + [f"- {line}" for line in done]) if done else []
    lines += ([""] + [f"Not read: {p}" for p in problems[:6]]) if problems else []
    runtime.summary("\n".join(lines) + "\n")
    print(prompts.one_line(f"{finding.title}. {finding.summary}", 900))
    for line in done:
        print(line)
    return 1 if failed else 0


def main() -> int:
    try:
        # Without the time zone check: nothing here needs it (`stamp`).
        cfg = config.load(need_timezone=False)
    except (config.ConfigError, OSError) as error:
        runtime.fail(f"business.yml: {error}")
    # The job runs only with the kill switch on; said again here, as every step does.
    runtime.require_enabled()
    runtime.require_control_repo(cfg)
    return watch(runtime.github_from_env("CONTROL_TOKEN"), cfg, runtime.now(), runtime.env("AGENTS_ENABLED"))


if __name__ == "__main__":
    sys.exit(main())
