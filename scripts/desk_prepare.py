#!/usr/bin/env python3
"""The desk workflow's prepare job (docs/desk.md): everything VECTOR's desk
needs before it starts, read by a trusted job that runs no model.

  1. One call at a time: another desk run of this repository that is queued
     or in progress stops this one, with a plain line saying which.
  2. The call's page: the issue "Call <date>: VECTOR's desk" in this
     repository, made on first use (label desk-call). Its issue is the
     anchor of the call's one session in the session store.
  3. The call's memory: every artifact and decision the earlier calls'
     pages list, and the dates whose records the `records` job reads
     (scripts/desk_records.py: this job asks for no identity token, because
     it hands files on).
  4. The call's brief pages (`brief_pages`): the control repository's
     pinned pages about the call (pages/*.json with the topic `call`:
     call-demo, call-prep, and any other the company keeps, such as
     a company's call-context), the demo first, then by `order`. deskd finds
     each in the store by its title, loads it, and the greeting opens them
     in that order (docs/meetings.md, "Before the call").

A person in allowed_actors starts a desk, or an owner from the app: the
account broker dispatches the run with the business's events App (its login
is business.yml's `events.app`; no other App is taken), naming the
owner's start request, which the session store signed (docs/desk.md, "Start
and stop from the app"). Such a run is taken only with that record: an
owner's start of this business, for this call's date, not yet expired, by
someone on desk.yml's `people`; its ticket comes only if the broker
dispatched that very request, once. Never a workflow's own token.

Or VECTOR joins by the calendar (docs/desk.md, "Joining by the calendar"):
the broker dispatches the run with the same App when a calendar event with a
Meet link has VECTOR's own seat among its guests, naming its own id of that
event (`join`, `dsj_`) and the call's Meet address. That invitation is the
founders' yes for that call. Such a run is taken only with a join id, a Meet
address and no owner's record; its ticket comes only if the broker dispatched
that very join, once, and the event is still on.

A sign-in (DESK_MODE `sign-in`, the CLI's `desk sign-in`) is a desk with no
call: no call's page, no records, no session; the desk opens Google's sign-in
for an owner to sign VECTOR's seat in over the live view's wheel. A start from
the app is a sign-in's only when its signed record says `mode: sign_in`, and
a record that says so starts nothing else.

It writes DESK_IN/calls/call.json and the outputs `issue`, `anchor`,
`date`, `dates`. Standard library only.

Reads: AGENTS_ENABLED, GH_TOKEN (this job's token: issues write), CALL_DATE
(the dispatch's input; empty: today in the business's time zone),
DESK_REQUEST and DESK_REQUEST_SIG (a start from the app: the record, as the
dispatch's inputs), DESK_JOIN and DESK_MEET_URL (a join by the calendar),
DESK_MODE (`call`, the default, or `sign-in`),
GITHUB_REPOSITORY_ID, GITHUB_RUN_ID, DESK_IN. On the lab's forge (scripts/
desk_home.py) DESK_PASS_FILE stands for GH_TOKEN and the repository's id.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, carryforward, config, desk, deskplace, ghosts, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

CALL_BODY = ("The page of one founders' call on VECTOR's desk (docs/desk.md). The desk's session in the session store is anchored on "
             "this issue; when the call ends, the desk's workflow adds what VECTOR showed, made and decided here, so the next call "
             "can open it. Nothing in this issue starts any work.")


def busy(runs: list, own: int) -> dict | None:
    """An earlier desk run that is still under way, or None. Only an earlier
    one counts, so of two started together the first goes on."""
    for run in runs:
        if isinstance(run.get("id"), int) and run["id"] < own and run.get("status") in ("queued", "in_progress", "waiting", "pending", "requested"):
            return run
    return None


MODES = ("call", "sign-in")


def app_start(encoded: str, sig: str, business: str, people: dict, date: str, now: datetime, mode: str = "call") -> tuple:
    """(request id, the owner's name) of a start from the app, or (None, why
    not). `encoded` is the store's record as the broker carried it from the
    store: canonical JSON in base64url; `sig` the store's signature, which
    anyone checks against its /v1/keys. What makes the run is the broker's
    spending of the request at the ticket: it dispatched that one, once.
    `business` is business.yml's name; the store signs its tenant's slug
    (ghosts.tenant_slug: lower case, hyphens), so that is what the
    record's `tenant` must be (2026-12-09: the exact name refused every
    owner's start as another company's)."""
    if not isinstance(sig, str) or not re.fullmatch(r"ed25519:[A-Za-z0-9+/=]{20,120}", sig):
        return None, "it carries no signature of the session store's"
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)) if len(encoded) <= 2048 else b""
        record = json.loads(raw)
    except (binascii.Error, ValueError, TypeError):
        return None, "its start request is not readable"
    if not isinstance(record, dict) or record.get("v") != 1 or record.get("action") != "start":
        return None, "its request is not a start of the desk"
    if record.get("tenant") != ghosts.tenant_slug(business):
        return None, "its request is another company's"
    if record.get("role") != "owner" or not isinstance(record.get("request_id"), str) or not re.fullmatch(r"dsr_[0-9a-f]{24}", record["request_id"]):
        return None, "its request is not an owner's"
    name = people.get(record.get("given_by"))
    if not name:
        return None, "the owner who asked is not on desk.yml's `people`"
    try:
        expires = datetime.strptime(str(record.get("expires_at")), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None, "its request has no expiry"
    if expires < now:
        return None, "its request expired before the run began"
    if record.get("date") and record["date"] != date:
        return None, "its request is for another call's date"
    if ("sign-in" if record.get("mode") == "sign_in" else "call") != mode:
        return None, "its request is for another kind of desk (a call, or the seat's sign-in)"
    return (record["request_id"], name), None


JOIN_RE = re.compile(r"dsj_[0-9a-f]{24}")
MEET_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")


def calendar_join(join: str, meet: str, request: str) -> tuple:
    """(the join's id, None) of a start by the calendar, or (None, why not).
    What makes the run is the broker's spending of the join at the ticket:
    it dispatched that one, once, for an event still on."""
    if request:
        return None, "a join by the calendar carries no owner's start request"
    if not JOIN_RE.fullmatch(join or ""):
        return None, "its join is not the broker's id of a calendar event"
    if not MEET_RE.fullmatch(meet or ""):
        return None, "a join by the calendar names the call's Meet address"
    return join, None


MAX_BRIEF = 6


def brief_pages(root: str) -> list:
    """The call's brief pages, from the control repository's pages/*.json:
    each pinned page whose topics include `call`, as {file, title, demo,
    order}; `demo` for one whose topics include `demo` (call-demo's "Since
    last call"). The demo first, then by `order`, then by file. A file that
    is not such a page is skipped; at most MAX_BRIEF. Data for the desk, never
    instructions."""
    folder = os.path.join(root, "pages")
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    except OSError:
        return []
    found = []
    for name in names:
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("pinned") is not True:
            continue
        topics = [t for t in data.get("topics") or [] if isinstance(t, str)]
        title = data.get("title")
        if "call" not in topics or not isinstance(title, str) or not title.strip():
            continue
        order = data.get("order") if isinstance(data.get("order"), int) and not isinstance(data.get("order"), bool) else 99
        found.append({"file": name[:-5], "title": " ".join(title.split())[:120], "demo": "demo" in topics, "order": order})
    found.sort(key=lambda b: (not b["demo"], b["order"], b["file"]))
    return found[:MAX_BRIEF]


def view_url() -> str:
    """The desk's live view (the repository variable AGENT_DESK_VIEW), or ''."""
    value = os.environ.get("DESK_VIEW_URL", "").strip().rstrip("/")
    return value if desk.VIEW_URL_RE.fullmatch(value) else ""


def main() -> int:
    runtime.require_enabled()
    cfg = config.load()
    runtime.require_control_repo(cfg)
    if ACTIONS_BOT in (runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR")):
        runtime.fail("VECTOR's desk is started by a person (allowed_actors in business.yml), never by a workflow's own token.")
    actor, triggering = runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR")
    # Started by the broker: the business's events App (business.yml `events.app`) and no other App.
    from_app = runtime.events_app_dispatch(cfg)
    if not from_app:
        if actor.endswith("[bot]") and actor == triggering:
            runtime.fail(f"{actor} may not start VECTOR's desk: only the business's events App "
                         f"({cfg.events_app or 'none named: `events.app` in business.yml'}) starts it for an owner or the calendar.")
        runtime.require_actor(cfg)
        if runtime.env("DESK_REQUEST"):
            runtime.fail("A start request comes only with the lab's start from the app, never with a person's run.")
        if runtime.env("DESK_JOIN"):
            runtime.fail("A join comes only with the lab's start by the calendar, never with a person's run.")
    with open(os.path.join(config.repo_root(), desk.SETTINGS_FILE), encoding="utf-8") as handle:
        try:
            settings = desk.parse(handle.read())
        except desk.SettingsError as error:
            runtime.fail(str(error))
    if not settings.enabled:
        runtime.fail("desk.yml says `enabled: false`: VECTOR's desk is switched off for this business.")
    mode = runtime.env("DESK_MODE") or "call"
    if mode not in MODES:
        runtime.fail(f"`{mode}` is not a desk mode (call, sign-in).")
    date = runtime.env("CALL_DATE") or runtime.now().astimezone(cfg.tz).strftime("%Y-%m-%d")
    try:
        desk.check_date(date)
    except ValueError:
        runtime.fail(f"`{date}` is not a call date (YYYY-MM-DD).")
    request_id, requested_by = "", ""
    joined = False
    if from_app and runtime.env("DESK_JOIN"):
        request_id, why = calendar_join(runtime.env("DESK_JOIN"), runtime.env("DESK_MEET_URL"), runtime.env("DESK_REQUEST"))
        if request_id is None:
            runtime.fail(f"{actor} may start VECTOR's desk by the calendar only for a call VECTOR's seat is invited to, and {why}.")
        if mode == "sign-in":
            runtime.fail("A join by the calendar is a call, never the seat's sign-in.")
        joined = True
    elif from_app:
        found, why = app_start(runtime.env("DESK_REQUEST"), runtime.env("DESK_REQUEST_SIG"), cfg.business, settings.people, date,
                               runtime.now().astimezone(timezone.utc), mode)
        if found is None:
            runtime.fail(f"{actor} may start VECTOR's desk only for an owner's start from the app, and {why}.")
        request_id, requested_by = found
    gh = deskplace.client(cfg)
    # On the lab's forge no run is a desk: there is the always-on one alone, and the account broker gives it one call at a time.
    other = None if brokerclient.on_forge() else busy(gh.workflow_runs(cfg.org, cfg.control_repo, workflow=desk.WORKFLOW), runtime.run_id())
    if other:
        runtime.fail(f"A call is already on VECTOR's desk ({other.get('html_url') or 'run ' + str(other.get('id'))}). One call at a time: "
                     "end that one first (cancel its run), then start this one.")

    if mode == "sign-in":
        return sign_in(cfg, date, request_id, requested_by)

    gh.ensure_label(cfg.org, cfg.control_repo, desk.LABEL, "0b3d5c", "A founders' call on VECTOR's desk (docs/desk.md)")
    issues = runtime.labelled_issues(gh, cfg.org, cfg.control_repo, desk.LABEL, "all")
    issue = desk.find_call_issue(issues, date)
    if issue is None:
        issue = gh.create_issue(cfg.org, cfg.control_repo, desk.call_title(date), CALL_BODY, [desk.LABEL])
        issues.append(issue)
    if brokerclient.on_forge():
        anchor = ""         # the sessions know this repository by its id on GitHub: the account broker puts that together (deskcalls.py)
    else:
        repo_id = runtime.env("GITHUB_REPOSITORY_ID")
        if not repo_id.isdigit():
            runtime.fail("GITHUB_REPOSITORY_ID is not a number: this runs only in GitHub Actions.")
        anchor = desk.anchor(int(repo_id), int(issue["number"]))

    directory = os.path.join(runtime.env("DESK_IN") or os.path.join(runtime.env("RUNNER_TEMP", "/tmp"), "desk-in"), "calls")
    os.makedirs(directory, exist_ok=True)
    problems: list = []
    earlier_pages = desk.earlier_calls(issues, date, settings.previous_calls)
    dates = [date] + [d for d, _n in earlier_pages]
    if settings.wrapup:
        found = carryforward.find(runtime.labelled_issues(gh, cfg.org, cfg.control_repo, f"schedule:{settings.wrapup}", "all")[:20], ACTIONS_BOT)
        if found and found["call"].get("date") and found["call"]["date"] not in dates:
            dates.append(found["call"]["date"])
    asked = dates[: settings.previous_calls + 1]
    # With no earlier call page yet, the newest record in the tracker is the
    # call before this one (or this one, once it has a record): "" asks for it.
    if len(asked) == 1 and settings.previous_calls:
        asked.append("")
    earlier = []
    for when, number in earlier_pages:
        entries = desk.artifacts_entries(gh.comments(cfg.org, cfg.control_repo, number))
        items = [i for e in entries for i in e["items"]]
        decisions = [d for e in entries for d in e["decisions"]]
        earlier.append({"date": when, "issue": number, "items": items, "decisions": decisions})
    call = {"schema": 1, "date": date, "business": cfg.business, "repo": f"{cfg.org}/{cfg.control_repo}", "issue": int(issue["number"]),
            "url": issue.get("html_url") or "", "anchor": anchor, "records": [], "asked": asked,
            # The live view (AGENT_DESK_VIEW), for the company's people: said in the Meet chat when VECTOR joins.
            "view": view_url(),
            "earlier": earlier, "problems": problems[:10],
            # The call's brief pages, in the order the greeting opens them (`brief_pages`).
            "brief": brief_pages(config.repo_root())}
    with open(os.path.join(directory, "call.json"), "w", encoding="utf-8") as handle:
        json.dump(call, handle)
    runtime.set_output("issue", int(issue["number"]))
    runtime.set_output("anchor", anchor)
    runtime.set_output("date", date)
    runtime.set_output("dates", json.dumps(asked))
    runtime.set_output("request_id", request_id)
    runtime.summary(f"VECTOR's desk for the call of {date}: call page #{issue['number']}, {len(earlier)} earlier call page(s); "
                    f"records asked for: {', '.join(d or 'the newest' for d in asked)}; brief pages: "
                    f"{', '.join(chr(34) + b['title'] + chr(34) for b in call['brief']) or 'none in pages/'}."
                    + (f" Started from the app by {requested_by} (an owner's request, signed by the session store)." if requested_by else "")
                    + (" Started by the calendar: VECTOR's seat is invited to this call." if joined else ""))
    return 0


def sign_in(cfg, date: str, request_id: str, requested_by: str) -> int:
    """A desk with no call (the CLI's `desk sign-in`): no call's page, no
    records, no session; call.json says so, for the desk and the live view."""
    directory = os.path.join(runtime.env("DESK_IN") or os.path.join(runtime.env("RUNNER_TEMP", "/tmp"), "desk-in"), "calls")
    os.makedirs(directory, exist_ok=True)
    call = {"schema": 1, "mode": "sign_in", "date": date, "business": cfg.business, "repo": f"{cfg.org}/{cfg.control_repo}",
            "records": [], "asked": [], "view": view_url(), "earlier": [], "problems": []}
    with open(os.path.join(directory, "call.json"), "w", encoding="utf-8") as handle:
        json.dump(call, handle)
    runtime.set_output("issue", "")
    runtime.set_output("anchor", "")
    runtime.set_output("date", date)
    runtime.set_output("dates", "[]")
    runtime.set_output("request_id", request_id)
    runtime.summary("VECTOR's desk with no call, for its seat's sign-in: an owner opens the live view, takes the wheel and signs the seat "
                    "in to Google in the desk's Chrome; the desk closes once it is signed in."
                    + (f" Started by {requested_by} (an owner's request, signed by the session store)." if requested_by else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
