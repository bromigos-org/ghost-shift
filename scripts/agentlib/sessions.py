"""The fleet's part of the session store (docs/sessions.md): the ledgers and
the status feed the tick already reads, turned into the store's events.

Pure functions, no I/O: `session_tick.py` reads, this maps, the broker
relays. Every event carries an idempotency key the store keeps, so the same
ledger line or the same feed state sent every tick, or by a backfill run
twice, is one event (`duplicate`).

What becomes what:

    Plane / Linear line     ticket.filed, ref.added (the issue, the ref) anchor plane:<item> (Linear: the issue)
    Plane / Linear line     ticket.filed, ref.added (the issue)     anchor plane:<item> (Linear: the issue)
    Runs ledger start       attempt.started (ghrun:<the run that wrote it>)
    Runs ledger cancel      attempt.cancelled
    Runs ledger handover    attempt.started (ghrun:<the work run handing over>)
    Runs ledger review start  attempt.started, mode review (the issue from the
                            plan's pull or a verdict on the same commit)
    Reviews ledger verdict  review.verdict (with the reviewer's coverage)
    decisions line          decision.recorded
    contract line           contract.recorded
    feed entry              state.changed (lane, phrase, who moves next)
    feed merged entry       pr.merged
    plan's open pull        pr.opened
    a session's first start ghost.assigned (the session's ghost, kept for life)
    a review start          ghost.assigned with `seat` (gate; second, once a
                            second reviewer gave a verdict on that commit)

A session's anchor is the first the tick knows of: the lead's request id,
then the Plane item, then the issue by its repository's NUMBER. So an
owner's request keeps one session from intake to merge.

Nothing here decides anything, and the planner, policy.py and start_check.py
import nothing of it (tests/test_sessions_boundary.py).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from . import sessionids
from . import verdict as verdictmod

MAX_BATCH = 200
MAX_BATCH_BYTES = 480 * 1024
# What the lane says about who moves next (docs/sessions.md, "The snapshot").
# The `lead` lane (the feed's: a stop that is not the owner's to decide) has
# no next actor of the store's set: VECTOR or the coordinator, never "owner".
NEXT_ACTOR = {"needs_you": "owner", "proposed": "owner", "working": "ghost", "waiting": "planner", "done": "nobody", "not_yet": "nobody"}
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_RUN_URL = re.compile(r"/actions/runs/([1-9][0-9]{0,19})")


def line(text, limit: int) -> str | None:
    """One line of text other people wrote, cleaned and cut; None if empty."""
    if text is None:
        return None
    out = " ".join(_CONTROL.sub("", str(text)).split())[:limit]
    return out or None


def block(text, limit: int) -> str | None:
    if text is None:
        return None
    out = _CONTROL.sub("", str(text).replace("\r\n", "\n")).strip()[:limit]
    return out or None


def iso(moment) -> str:
    if isinstance(moment, str):
        return moment
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Context:
    """What every event of the fleet needs: the tenant (the broker's name
    for the business), the organisation and control repository, the
    repositories' numeric ids, and which session each issue belongs to."""

    def __init__(self, tenant: str, org: str, control: str, server: str, repo_ids: dict, lead: dict | None = None, plane: dict | None = None,
                 titles: dict | None = None, pulls: dict | None = None):
        self.tenant, self.org, self.control, self.server = tenant, org, control, server.rstrip("/")
        self.tenant_id = sessionids.tenant_id(tenant)
        self.repo_ids = {name: int(rid) for name, rid in repo_ids.items() if isinstance(rid, int) and rid > 0}
        self.lead = dict(lead or {})        # (repo, issue) -> request id
        self.plane = dict(plane or {})      # (repo, issue) -> plane item uuid
        self.titles = dict(titles or {})    # (repo, issue) -> title
        self.pulls = dict(pulls or {})      # (repo, issue) -> pull request number
        # (repo, issue) -> the founders' call and line its work came from
        # (agentlib/thread.py), from the tracker ledger lines that count.
        self.calls: dict = {}
        self.skipped = 0
        # business.yml `sessions.transcript`: the ghost's runs stream a live
        # transcript to the store (docs/sessions.md, "Transcripts").
        self.transcript = False
        # business.yml `sessions.steer`: a person may steer a running ghost.
        self.steer = False
        # business.yml `sessions.orders`: stop, pause, resume from any screen.
        self.orders = False
        # business.yml `sessions.wheel`: an owner may take the ghost's terminal.
        self.wheel = False

    def anchor(self, repo: str, issue) -> str | None:
        """The session's anchor for an issue, or None when its repository's
        number is not known (an excluded or deleted repository)."""
        key = (repo, int(issue or 0))
        if key in self.lead:
            return f"lead:{self.lead[key]}"
        if key in self.plane:
            return f"plane:{self.plane[key]}"
        rid = self.repo_ids.get(repo)
        if not rid or not key[1]:
            return None
        return f"github:{rid}#{key[1]}"

    def issue_url(self, repo: str, issue) -> str | None:
        return f"{self.server}/{self.org}/{repo}/issues/{int(issue)}" if issue and _NAME.fullmatch(repo or "") else None

    def pull_url(self, repo: str, pr) -> str | None:
        return f"{self.server}/{self.org}/{repo}/pull/{int(pr)}" if pr and _NAME.fullmatch(repo or "") else None

    def run_url(self, run) -> str | None:
        return f"{self.server}/{self.org}/{self.control}/actions/runs/{int(run)}" if run else None

    def capabilities(self, repo: str, issue, legacy: bool) -> dict:
        """What a fleet session can do, as the store shows it
        (docs/sessions.md, "Capabilities")."""
        pr = self.pulls.get((repo, int(issue or 0)))
        issue_url, pull_url = self.issue_url(repo, issue), self.pull_url(repo, pr)
        return {
            "events": {"state": "available", "say": "From the fleet's ledgers." if legacy else "From the fleet's ledgers, live.", "open": None},
            "transcript": ({"state": "available", "say": "Live from the ghost's runs, as they work.", "open": None} if self.transcript and not legacy
                           else {"state": "not_enabled", "say": "This company has live transcripts turned off.", "open": None} if not legacy
                           else {"state": "unavailable", "say": "No transcript was kept for runs before live transcripts.", "open": None}),
            "diff": {"state": "elsewhere", "say": "In the pull request." if pull_url else "In the pull request, once there is one.",
                     "open": pull_url or issue_url},
            "receipt": {"state": "elsewhere", "say": "In the pull request and the run record on the issue." if not legacy
                        else "In the pull request where the run left one (none before 2026-11-28).", "open": pull_url or issue_url},
            "terminal": ({"state": "available", "say": "Take the wheel: an owner opens the ghost's own terminal in its sandbox while it holds, "
                                                         "and hands it back when done.", "open": None} if self.wheel and not legacy
                         else {"state": "unavailable", "say": "Fleet runs have no live terminal.", "open": None} if legacy
                         else {"state": "not_enabled", "say": "Taking the wheel isn't turned on for this company.", "open": None}),
            "screen": {"state": "unavailable", "say": "Screen isn't recorded for fleet runs.", "open": None},
            "control": ({"state": "available", "say": "Stop ends the ghost's run now and keeps its work for review; pause holds it before its next step; "
                                                        "resume lets it go on.", "open": None} if self.orders
                        else {"state": "elsewhere", "say": "Orders aren't on for this company. On GitHub, taking agent-ready off the issue stops "
                                                           "new runs; a run in progress finishes.", "open": issue_url}),
            "message": {"state": "available", "say": "Send a note: the ghost reads it before its next step, or its next run reads it when it starts.",
                        "open": None},
            "steer": ({"state": "available", "say": "Steer: the ghost must acknowledge it and say what it changes, or that it conflicts with the ticket.",
                       "open": None} if self.steer
                      else {"state": "not_enabled", "say": "Steering isn't turned on for this company; send a note instead.", "open": None}),
        }

    def session(self, repo: str, issue, kind: str = "fleet_task", origin: str | None = None, legacy: bool = False) -> dict | None:
        anchor = self.anchor(repo, issue)
        if anchor is None:
            self.skipped += 1
            return None
        rid = self.repo_ids.get(repo)
        out = {"anchor": anchor, "id": sessionids.session_id(self.tenant_id, anchor), "kind": kind,
               "capabilities": self.capabilities(repo, issue, legacy)}
        title = line(self.titles.get((repo, int(issue or 0))), 120)
        if title:
            out["title"] = title
        if origin:
            out["origin"] = origin
        call = self.calls.get((repo, int(issue or 0)))
        if call and kind == "fleet_task":
            # Work a founders' call asked for (docs/sessions.md, "Where work
            # came from"): its origin is the call, its reference the line.
            out["origin"], out["origin_ref"] = "call", call
        if rid and issue:
            out["display"] = f"{self.org}/{repo}#{int(issue)}"
            out["url"] = self.issue_url(repo, issue)
        return out

    def common(self, repo: str, issue=None, pr=None, run=None) -> dict:
        out = {"repo": line(repo, 100)}
        if repo in self.repo_ids:
            out["repo_id"] = self.repo_ids[repo]
        if issue:
            out["issue"] = int(issue)
        if pr:
            out["pr"] = int(pr)
        if run:
            out["run_id"] = int(run)
        return out


def _event(kind: str, session: dict, at, actor: tuple, adapter: str, key: str, payload: dict, cls: str = "index", attempt: dict | None = None,
           url: str | None = None) -> dict:
    event = {"type": kind, "session": session, "occurred_at": iso(at), "actor": {"kind": actor[0], "id": actor[1]},
             "source": {"adapter": adapter, "key": key}, "class": cls, "payload": {k: v for k, v in payload.items() if v is not None}}
    if url:
        event["source"]["url"] = url
    if attempt:
        event["attempt"] = attempt
    return event


def ledger_key(comment: dict) -> str | None:
    """`<ledger issue number>/<comment id>`: immutable and unique."""
    match = re.search(r"/issues/([1-9][0-9]{0,9})$", str(comment.get("issue_url") or ""))
    cid = comment.get("id")
    if not match or not isinstance(cid, int) or cid <= 0:
        return None
    return f"{match.group(1)}/{cid}"


PLANNER, TICK = ("planner", "tick"), ("system", "tick")


# --------------------------------------------------------------- the ledgers

def lead_events(ctx: Context, entries: list) -> list:
    """Lead ledger lines (leadtickets.lines, trusted), each with its
    comment: the ticket filed for the owner's request, and the issue joined
    to the request's session."""
    out = []
    for entry, comment in entries:
        key = ledger_key(comment)
        if key is None or not entry.get("issue"):
            continue
        repo, issue = entry["repo"], entry["issue"]
        session = ctx.session(repo, issue, origin="lead")
        if session is None:
            continue
        payload = {**ctx.common(repo, issue, run=entry.get("run")), "source": "lead", "request_id": entry["request"], "intake_id": entry.get("intake"),
                   "outcome": entry.get("outcome"), "rule": line(entry.get("rule"), 60), "url": ctx.issue_url(repo, issue), "ledger": "Lead"}
        out.append(_event("ticket.filed", session, entry["at"], PLANNER, "gh-ledger", key, payload, url=comment.get("html_url")))
        rid = ctx.repo_ids.get(repo)
        if rid:
            out.append(_event("ref.added", session, entry["at"], PLANNER, "gh-ledger", f"{key}/ref",
                              {"provider": "github", "native_kind": "issue", "native_id": f"{rid}#{issue}", "display": f"{ctx.org}/{repo}#{issue}",
                               "url": ctx.issue_url(repo, issue), "confidence": "exact"}))
    return out


def ghost_ticket_events(ctx: Context, entries: list) -> list:
    """Ghost tickets ledger lines (ghosttickets.lines, trusted), each with
    its comment: `ticket.filed` on the session the ticket was filed FROM
    (so the session shows "FANDROID filed 2 follow-ups"), metadata only:
    who filed it, where it went, the outcome and the rule, its kind and
    depth, the key, its title. A line that filed nothing (`never`) is no
    event."""
    out = []
    for entry, comment in entries:
        key = ledger_key(comment)
        if key is None or entry["outcome"] == "never":
            continue
        origin_repo, origin_issue = entry["origin"]
        session = ctx.session(origin_repo, origin_issue)
        if session is None:
            continue
        block = entry["block"]
        where = block["where"] or "github"
        ref = f"{entry['repo']}#{entry['issue']}" if entry["issue"] else where
        payload = {**ctx.common(origin_repo, origin_issue, run=entry["run"]), "source": "ghost", "request_id": entry["key"], "outcome": entry["outcome"],
                   "rule": line(entry["rule"], 60), "title": line(block["title"], 120), "ref": line(ref, 40), "ghost": block["ghost"], "role": block["role"],
                   "seat": block["source"], "kind": block["kind"], "depth": entry["depth"], "where": where, "ledger": "Ghost tickets"}
        if entry["issue"]:
            payload["url"] = ctx.issue_url(entry["repo"], entry["issue"])
        out.append(_event("ticket.filed", session, entry["at"], ("ghost", "agent"), "gh-ledger", key,
                          {k: v for k, v in payload.items() if v not in ("", None)}, url=comment.get("html_url")))
    return out


def tracker_events(ctx: Context, kind: str, entries: list, item_url=None) -> list:
    """Plane or Linear ledger lines (trackers.Source.lines, trusted). Each
    session gets the GitHub issue as a ref, and the tracker's own reference
    (`ACME-12`, `ENG-1911`) as a `plane` or `linear` ref; `item_url(ref)`
    gives a Linear ticket's address."""
    out = []
    for entry, comment in entries:
        key = ledger_key(comment)
        if key is None:
            continue
        repo, issue = entry["repo"], entry["issue"]
        session = ctx.session(repo, issue, origin="plane" if kind == "plane" else None)
        if session is None:
            continue
        payload = {**ctx.common(repo, issue, run=entry.get("run")), "source": kind, "item": entry.get("item"), "project": entry.get("project"),
                   "ref": line(entry.get("ref"), 40), "url": ctx.issue_url(repo, issue), "ledger": kind.title()}
        out.append(_event("ticket.filed", session, entry["at"], PLANNER, "gh-ledger", key, payload, url=comment.get("html_url")))
        rid = ctx.repo_ids.get(repo)
        if rid:
            out.append(_event("ref.added", session, entry["at"], PLANNER, "gh-ledger", f"{key}/ref",
                              {"provider": "github", "native_kind": "issue", "native_id": f"{rid}#{issue}", "display": f"{ctx.org}/{repo}#{issue}",
                               "url": ctx.issue_url(repo, issue), "confidence": "exact"}))
        if kind == "plane" and entry.get("ref"):
            out.append(_event("ref.added", session, entry["at"], PLANNER, "gh-ledger", f"{key}/item",
                              {"provider": "plane", "native_kind": "ref", "native_id": entry["ref"], "display": entry["ref"], "confidence": "exact"}))
        elif kind == "linear" and entry.get("ref"):
            # A Linear ticket's session found by its reference on every screen
            # (docs/sessions.md, "The tracker"); a store from before `linear`
            # refuses it (`ref_provider_not_known`) and it comes once pinned.
            ref = line(entry["ref"], 40)
            url = item_url(ref) if item_url and ref else None
            out.append(_event("ref.added", session, entry["at"], PLANNER, "gh-ledger", f"{key}/item",
                              {"provider": "linear", "native_kind": "ref", "native_id": ref, "display": ref, "confidence": "exact",
                               **({"url": url} if url else {})}))
    return out


HARNESS = {"claude": "Claude Code", "gpt": "Codex", "lab": "OpenCode (the lab)"}


def writer_of(ctx: Context, entry: dict) -> dict:
    """A start's writer for the store: its family, the model by name (the
    company's settings: `ctx.models`), the harness, the plan's code and the
    reason's code from the Runs line (`plan=`, `why=`)."""
    family = entry.get("family") if entry.get("family") in HARNESS else "claude"
    out = {"family": family, "model": (getattr(ctx, "models", {}) or {}).get(family) or {"claude": "Claude", "gpt": "GPT", "lab": "the lab's model"}[family],
           "harness": HARNESS[family], "plan": entry.get("plan") or None, "why": entry.get("why") or None}
    return {k: v for k, v in out.items() if v}


def run_events(ctx: Context, entries: list, legacy: bool = False) -> list:
    """Runs ledger lines (markers.run_entries, trusted), with their
    comments: a start or a hand-over is an attempt; a cancel takes the
    newest start of its issue back."""
    out, numbers = [], {}
    for entry, comment in entries:
        key = ledger_key(comment)
        if key is None:
            continue
        repo, issue, kind = entry["repo"], entry["issue"], entry["kind"]
        session = ctx.session(repo, issue, legacy=legacy)
        if session is None or not entry.get("run"):
            continue
        native = f"ghrun:{int(entry['run'])}"
        base = {**ctx.common(repo, issue, run=entry["run"]), "epoch": entry.get("epoch"), "url": ctx.run_url(entry["run"]), "ledger": "Runs"}
        if kind in ("start", "handover"):
            numbers[session["anchor"]] = numbers.get(session["anchor"], 0) + 1
            mode = entry.get("mode") or ("new" if kind == "start" else None)
            attempt = {"native": native, "account": str(entry["account"]) if entry.get("account") else None}
            if mode in ("new", "fix", "restart"):
                attempt["mode"] = mode
            payload = {**base, "number": numbers[session["anchor"]], "mode": mode, "account": str(entry["account"]) if entry.get("account") else None,
                       "task": entry.get("task") or None, "kind": kind, "workflow": "work",
                       # Which model family writes it (docs/how-it-works.md, "Which model writes"); only GPT is said.
                       **({"family": "gpt"} if entry.get("family") == "gpt" else {}),
                       # Who writes it, in names (docs/sessions.md, "Which model"): the store shows the plan and the
                       # reason codes in words. A store from before it takes the record without it (session_tick NEWER_KEYS).
                       "writer": writer_of(ctx, entry)}
            out.append(_event("attempt.started", session, entry["at"], PLANNER, "gh-ledger", key, payload,
                              attempt={k: v for k, v in attempt.items() if v is not None}, url=comment.get("html_url")))
        elif kind == "cancel":
            payload = {**base, "reason": "the dispatch failed, so the start was taken back", "workflow": "work"}
            out.append(_event("attempt.cancelled", session, entry["at"], PLANNER, "gh-ledger", key, payload, attempt={"native": native},
                              url=comment.get("html_url")))
    return out


def review_start_events(ctx: Context, entries: list, issue_of: dict, legacy: bool = False) -> list:
    """Runs ledger review starts and cancels (markers.review_starts,
    trusted), with their comments. The line names a pull request and a
    commit, not the issue: `issue_of` is {(repo, pr or sha): issue}, from the
    plan's pull requests and from the Reviews ledger's verdicts on the same
    commit. A start whose issue is not known yet is left for a later tick
    (the same key then)."""
    out = []
    for entry, comment in entries:
        key = ledger_key(comment)
        repo = entry["repo"]
        issue = issue_of.get((repo, entry["pr"])) or issue_of.get((repo, entry["sha"]))
        session = ctx.session(repo, issue, legacy=legacy) if key and issue else None
        if session is None:
            continue
        native = f"ghrun:{int(entry['run'])}"
        base = {**ctx.common(repo, issue, entry["pr"], entry["run"]), "sha": entry["sha"], "url": ctx.run_url(entry["run"]), "ledger": "Runs",
                "workflow": "review"}
        if entry["kind"] == "start":
            out.append(_event("attempt.started", session, entry["at"], PLANNER, "gh-ledger", key, {**base, "mode": "review", "kind": "review"},
                              attempt={"native": native, "mode": "review"}, url=comment.get("html_url")))
        else:
            out.append(_event("attempt.cancelled", session, entry["at"], PLANNER, "gh-ledger", key,
                              {**base, "reason": "the review's dispatch failed, so its start was taken back"}, attempt={"native": native},
                              url=comment.get("html_url")))
    return out


# ------------------------------------------------------------------ ghosts

def _ghost_payload(ctx: Context, registry, ghost: dict, repo: str, issue, run, seat: str | None = None) -> dict:
    payload = {**ctx.common(repo, issue, run=run), "id": ghost["id"], "roster": registry.settings.roster, "assigned_by": ghost["assigned_by"],
               "identity_version": registry.identity_version, "ledger": "Runs", "url": ctx.run_url(run) if run else None}
    if seat:
        payload["seat"] = seat
    return payload


def _known(registry, ghost: dict | None) -> dict | None:
    """A ghost a ledger line names, if it is one of the index's (never the lead)."""
    if not ghost or not registry.known(ghost.get("id")) or ghost["id"] == registry.lead:
        return None
    return {"id": ghost["id"], "assigned_by": ghost.get("assigned_by") or "rotation"}


def ghost_events(ctx: Context, registry, runs: list, review_starts: list, issue_of: dict, kinds: dict, second_seats: set) -> list:
    """The ghosts of the sessions (docs/ghosts.md), from the Runs ledger.

    * A session's FIRST start (or hand-over) line: `ghost.assigned`, keyed
      `<ledger issue>/<comment>/ghost`. The store keeps the first for life.
      A line older than the field gets the hash-only assignment (the
      resolver's order without the in-flight skip), the same the planner
      writes into the session's later lines, so an old session gets one
      stable face.
    * Each review start: `ghost.assigned` with `seat: gate`, and with `seat:
      second` once a second reviewer gave a verdict on that commit (`/gate`,
      `/second`). Never the session's ghost.

    `runs` and `review_starts` are (entry, comment) pairs, oldest first;
    `kinds` is {(repo, issue): the lead's task kind}; `second_seats` is
    {(repo, sha)} with a second reviewer's verdict."""
    if registry is None:
        return []
    out, first = [], {}
    for entry, comment in runs:
        if entry["kind"] not in ("start", "handover"):
            continue
        anchor = ctx.anchor(entry["repo"], entry["issue"])
        if anchor is not None and anchor not in first:
            first[anchor] = (entry, comment)
    authors = {}
    handoffs = []
    for entry, comment in runs:
        # A ladder hand-off to another model family (docs/ghosts.md, "A hand-off"): a start line whose ghost came by
        # `handoff` puts that ghost on the session, the one before it kept on its own posts.
        if entry["kind"] in ("start", "handover") and (entry.get("ghost") or {}).get("assigned_by") == "handoff":
            handoffs.append((entry, comment))
    for anchor, (entry, comment) in first.items():
        key = ledger_key(comment)
        session = ctx.session(entry["repo"], entry["issue"])
        if key is None or session is None or not entry.get("run"):
            continue
        ghost = _known(registry, entry.get("ghost")) or registry.fleet_task(ctx.tenant, anchor, kinds.get((entry["repo"], entry["issue"])))
        if not ghost:
            continue
        authors[anchor] = ghost["id"]
        out.append(_event("ghost.assigned", session, entry["at"], PLANNER, "gh-ledger", f"{key}/ghost",
                          _ghost_payload(ctx, registry, ghost, entry["repo"], entry["issue"], entry["run"]),
                          attempt={"native": f"ghrun:{int(entry['run'])}"}, url=comment.get("html_url")))
    worn = dict(authors)
    for entry, comment in handoffs:
        key = ledger_key(comment)
        session = ctx.session(entry["repo"], entry["issue"])
        ghost = _known(registry, entry.get("ghost"))
        if key is None or session is None or not entry.get("run") or not ghost or worn.get(session["anchor"]) == ghost["id"]:
            continue
        payload = {**_ghost_payload(ctx, registry, {"id": ghost["id"], "assigned_by": "handoff"}, entry["repo"], entry["issue"], entry["run"]),
                   "from": worn.get(session["anchor"])}
        worn[session["anchor"]] = ghost["id"]
        out.append(_event("ghost.assigned", session, entry["at"], PLANNER, "gh-ledger", f"{key}/ghost", payload,
                          attempt={"native": f"ghrun:{int(entry['run'])}"}, url=comment.get("html_url")))
    for entry, comment in review_starts:
        if entry["kind"] != "start":
            continue
        key = ledger_key(comment)
        repo = entry["repo"]
        issue = issue_of.get((repo, entry["pr"])) or issue_of.get((repo, entry["sha"]))
        session = ctx.session(repo, issue) if key and issue else None
        if session is None:
            continue
        seats = {"gate": _known(registry, entry.get("ghost")), "second": _known(registry, entry.get("second"))}
        if not seats["gate"]:
            # A line from before the field: the resolver's own seats.
            computed = registry.review(ctx.tenant, session["anchor"], authors.get(session["anchor"]))
            seats = {seat: (g and {"id": g["id"], "assigned_by": g["assigned_by"]}) for seat, g in computed.items()}
        for seat in ("gate", "second"):
            if not seats.get(seat) or (seat == "second" and (repo, entry["sha"]) not in second_seats):
                continue
            out.append(_event("ghost.assigned", session, entry["at"], PLANNER, "gh-ledger", f"{key}/{seat}",
                              _ghost_payload(ctx, registry, seats[seat], repo, issue, entry["run"], seat),
                              attempt={"native": f"ghrun:{int(entry['run'])}", "mode": "review"}, url=comment.get("html_url")))
    return out


def seat_ghosts(review_starts: list) -> dict:
    """{(repo, sha): {seat: ghost id}} from the latest review start line of
    each commit that names its seats, for the verdicts' `ghost`."""
    out = {}
    for entry, _comment in review_starts:
        if entry["kind"] == "start" and entry.get("ghost"):
            out[(entry["repo"], entry["sha"])] = {"gate": entry["ghost"]["id"], "second": (entry.get("second") or {}).get("id")}
    return out


def review_events(ctx: Context, entries: list, legacy: bool = False, seats: dict | None = None) -> list:
    """Reviews ledger verdicts (markers.ReviewEntry, trusted) with their
    comments and the marker's fields: who gave it, the round, the verdict,
    and what the reviewer said it covered."""
    out, rounds = [], {}
    for entry, comment, fields in entries:
        key = ledger_key(comment)
        if key is None:
            continue
        session = ctx.session(entry.repo, entry.issue, legacy=legacy)
        if session is None:
            continue
        rounds[session["anchor"]] = rounds.get(session["anchor"], 0) + 1
        coverage = {}
        for name in ("reviewed", "omitted", "changed"):
            if str(fields.get(name, "")).isdigit():
                coverage[name] = int(fields[name])
        if fields.get("complete") in ("yes", "no"):
            coverage["complete"] = fields["complete"]
        if "reviewed" in coverage:
            coverage["checked"] = coverage["reviewed"]
        if "changed" in coverage:
            coverage["total"] = coverage["changed"]
        seat = entry.engine or "gate"
        payload = {**ctx.common(entry.repo, entry.issue, run=entry.run or None), "reviewer": seat, "round": rounds[session["anchor"]],
                   "ghost": ((seats or {}).get((entry.repo, entry.sha)) or {}).get(seat) if seat in ("gate", "second") else None,
                   "verdict": entry.verdict, "risk": entry.risk, "sha": entry.sha, "base": entry.base or None, "error": entry.error or None,
                   "coverage": coverage or None, "reasons": block("\n".join(f"- {r}" for r in entry.reasons), 2000), "ledger": "Reviews",
                   # The reasons as readable points with a severity each (agentlib/verdict.py `points`);
                   # the raw reasons stay for the worker and the detail view.
                   # A point carries `how_often` and `how_bad` only when the reviewer scored it
                   # (a store from before them refuses the keys; docs/sessions.md).
                   "points": [{k: (line(v, 1000 if k == "detail" else 240) if isinstance(v, str) else v) for k, v in point.items()}
                              for point in verdictmod.points(entry.reasons, entry.verdict)] or None,
                   "url": ctx.run_url(entry.run) if entry.run else None,
                   # The reviewer's model by name (the Reviews line's `model=`; docs/sessions.md, "Which model").
                   "model": line(getattr(entry, "model", "") or None, 60)}
        out.append(_event("review.verdict", session, entry.at or comment.get("created_at"), ("ghost", entry.engine or "gate"), "gh-ledger", key, payload,
                          url=comment.get("html_url")))
    return out


def decision_events(ctx: Context, entries: list) -> list:
    out = []
    for entry, comment in entries:
        key = ledger_key(comment)
        session = ctx.session(entry["repo"], entry["issue"]) if key else None
        if session is None or not entry["decisions"]:
            continue
        first = entry["decisions"][0]
        text = "\n".join(f"- {d['what']} (why: {d['why']}; undo: {d['undo']})" for d in entry["decisions"])
        payload = {**ctx.common(entry["repo"], entry["issue"], entry["pr"], entry["run"]), "what": line(first["what"], 400), "why": line(first["why"], 400),
                   "undo": line(first["undo"], 400), "text": block(text, 4000), "count": len(entry["decisions"]), "ledger": "Reviews"}
        out.append(_event("decision.recorded", session, entry["at"], ("ghost", "agent"), "gh-ledger", key, payload, cls="work", url=comment.get("html_url")))
    return out


def media_events(ctx: Context, entries: list) -> list:
    """`artifact.recorded`, one per file a run stored (slice 2b), from the
    media lines of the Reviews ledger: `<ledger>/<comment>/media/<n>`."""
    out = []
    for entry, comment in entries:
        key = ledger_key(comment)
        session = ctx.session(entry["repo"], entry["issue"]) if key else None
        if session is None:
            continue
        attempt = {"native": f"ghrun:{entry['run']}"}
        for number, item in enumerate(entry["items"], 1):
            payload = {**ctx.common(entry["repo"], entry["issue"], run=entry["run"]), "bucket": entry["bucket"], "key": item["key"], "name": item["name"],
                       "kind": line(item["kind"], 20), "bytes": item["bytes"], "sha256": item["sha256"], "ledger": "Reviews"}
            # A render's before/after place and caption (the ticket page's "What it looks like").
            if item.get("state"):
                payload["state"] = item["state"]
            if item.get("caption"):
                payload["caption"] = line(item["caption"], 120)
            out.append(_event("artifact.recorded", session, entry["at"], ("ghost", "agent"), "gh-ledger", f"{key}/media/{number}", payload, cls="work",
                              attempt=attempt, url=comment.get("html_url")))
    return out


def contract_events(ctx: Context, entries: list) -> list:
    out = []
    for entry, comment in entries:
        key = ledger_key(comment)
        session = ctx.session(entry["repo"], entry["issue"]) if key else None
        if session is None:
            continue
        text = block(entry.get("text"), 4000)
        done = next((l for l in (text or "").splitlines() if l.strip()), None)
        payload = {**ctx.common(entry["repo"], entry["issue"], run=entry["run"]), "kind": entry["kind"], "task": entry["task"],
                   "done_means": line(done, 1000), "text": text, "ledger": "Reviews"}
        out.append(_event("contract.recorded", session, entry["at"], ("ghost", "agent"), "gh-ledger", key, payload, cls="work", url=comment.get("html_url")))
    return out


# ------------------------------------------------------------- the feed, the plan

WAITING_ON = ("free_slot", "reviewer", "account_reset", "owner", "ghost", "schedule", "other")
TRIAGE_LANES = ("owner", "coordinator", "lead", "queued")   # the store's `triage_lane` (agentlib/triage.py LANES)


def next_actor(entry: dict, lane: str) -> str | None:
    if lane == "working" and str(entry.get("phrase") or "").startswith(("Reviewing", "Second review")):
        return "reviewer"
    if lane == "waiting":
        kind, phrase = entry.get("kind"), str(entry.get("phrase") or "")
        if "no Claude account is free" in phrase:
            return "quota"
        if kind == "review":
            return "reviewer"
    return NEXT_ACTOR.get(lane)


def feed_events(ctx: Context, feed: dict, quota_until: str | None = None) -> list:
    """The feed's work items: each one's lane and phrase, as state.changed
    (the store writes one only when the snapshot changes); merged ones as
    pr.merged."""
    from . import feed as feedmod   # the plain words' choices (here, not at the top: feed reads the planner)
    from . import held as heldmod
    out, seen = [], set()
    at = feed.get("generated_at")
    if not isinstance(at, str):
        return out
    for name in ("needs_person", "proposed", "working", "waiting", "recent"):
        for entry in feed.get(name) or []:
            if not isinstance(entry, dict) or not entry.get("lane") or not entry.get("issue") or not isinstance(entry.get("repo"), str):
                continue
            repo, issue, lane = entry["repo"], entry["issue"], entry["lane"]
            if lane in ("needs_you", "lead", "proposed") and entry.get("not_yet") is True:
                # The card keeper parked it (docs/lead.md, "Keeping the cards
                # true"): its own lane, never under Needs you.
                lane = "not_yet"
            session = ctx.session(repo, issue, origin=entry.get("origin") if entry.get("origin") in ("owner", "lead", "plane", "schedule") else None)
            if session is None:
                continue
            if name == "recent" and entry.get("outcome") == "merged" and entry.get("pr") and repo in ctx.repo_ids:
                pr = int(entry["pr"])
                out.append(_event("pr.merged", session, entry.get("at") or at, TICK, "gh-pr", f"pr/{ctx.repo_ids[repo]}/{pr}/merged",
                                  {**ctx.common(repo, issue, pr), "display": f"{ctx.org}/{repo}#{pr}", "title": line(entry.get("title"), 200),
                                   "url": ctx.pull_url(repo, pr)}))
            # One state per session: the first list it stands in, in the
            # order a screen reads them.
            if session["anchor"] in seen:
                continue
            seen.add(session["anchor"])
            phrase = line(entry.get("phrase"), 200)
            actor = next_actor(entry, lane)
            plain = line(entry.get("plain"), 160)
            ask = feedmod.expand_ask(entry.get("ask"))
            waiting_on = entry.get("waiting_on") if entry.get("waiting_on") in WAITING_ON else None
            # Whose it is to decide (docs/lead.md, "Triage"): only on what
            # needs a person; false keeps it out of the owner's "Needs you".
            owner_level = entry.get("owner_level") if lane in ("needs_you", "lead", "proposed", "not_yet") and isinstance(entry.get("owner_level"), bool) else None
            if lane == "lead":
                owner_level = False         # the lead's lane is never the owner's
            payload = {**ctx.common(repo, issue, entry.get("pr")), "lane": lane, "phrase": phrase, "next_actor": actor,
                       "until": quota_until if actor == "quota" else None, "origin": line(entry.get("origin"), 20),
                       "plain": plain, "ask": ask, "waiting_on": waiting_on, "owner_level": owner_level,
                       "triage_lane": entry.get("triage_lane") if lane in ("needs_you", "lead", "proposed") and entry.get("triage_lane") in TRIAGE_LANES else None,
                       "plane_url": entry.get("plane_url") if str(entry.get("plane_url") or "").startswith("https://") else None,
                       "url": entry.get("url") if str(entry.get("url") or "").startswith("https://") else None,
                       # Why it waits, in the Ready tickets line's classes (agentlib/held.py; docs/sessions.md, "Why it waits").
                       "held": heldmod.for_entry(name, entry)}
            held = payload["held"]
            # Where it stands between worked on and fully done (the feed's `flow`, the related change): only when the feed says.
            step = entry.get("flow_step") if entry.get("flow_step") in feedmod.FLOW_STEPS else None
            if step:
                payload["flow_step"] = step
            digest = hashlib.sha256("|".join([lane, phrase or "", str(actor or ""), "", plain or ""] + (["coordinator"] if owner_level is False else [])
                                             + ([f"held:{held['class']}:{held['who']}"] if held else []) + ([f"flow:{step}"] if step else []))
                                    .encode("utf-8")).hexdigest()
            out.append(_event("state.changed", session, at, TICK, "feed", f"state/{session['id']}/{digest}", payload))
    return out


CLOSED_REASONS = ("completed", "not_planned", "duplicate")
KEEPER_CARD = re.compile(r"([A-Za-z0-9._-]{1,100})#([0-9]{1,9})|[A-Z0-9]{1,12}-[0-9]{1,9}")


MAX_CARRIED = 300                   # sessions one `keeper.carried` names (the store's MAX_CARRIED)


def carried_event(ctx: Context, feed: dict | None) -> list:
    """Which sessions this tick's feed carried, in any list (docs/sessions.md,
    "Gone from the feed"): one `keeper.carried` in `keeper:cards`. The store
    takes a Needs-you or proposed card that two such events in a row did not
    carry as gone. `complete` is false when the feed left any proposal out
    (`omitted`) or holds more than MAX_CARRIED, so nothing is concluded
    from a partial list."""
    at = (feed or {}).get("generated_at")
    if not isinstance(at, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", at):
        return []
    ids = []
    for name in ("needs_person", "proposed", "working", "waiting", "recent"):
        for entry in (feed or {}).get(name) or []:
            if not isinstance(entry, dict) or not entry.get("issue") or not isinstance(entry.get("repo"), str):
                continue
            session = ctx.session(entry["repo"], entry["issue"])
            if session is not None and session["id"] not in ids:
                ids.append(session["id"])
    omitted = (feed or {}).get("omitted") or {}
    complete = not (isinstance(omitted, dict) and omitted.get("proposed")) and len(ids) <= MAX_CARRIED
    anchor = "keeper:cards"
    session = {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(ctx.tenant), anchor), "kind": "keeper", "title": "The card keeper"}
    payload = {"at": at, "complete": complete, "sessions": [{"id": i} for i in sorted(ids)[:MAX_CARRIED]]}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    stamp = at.replace("-", "").replace(":", "")[:15] + "Z"
    return [_event("keeper.carried", session, at, TICK, "keeper", f"keeper/carried/{stamp}/{digest}", payload)]


def keeper_events(ctx: Context, lines: list) -> list:
    """The Keeper ledger's recent lines (the plan's `keeper_lines`; docs/lead.md,
    "Keeping the cards true"): each one `keeper.verdict` in its card's own
    session (a GitHub issue's: on its history, who or what, when and why),
    or, for a tracker card, in the company's standing session
    `keeper:cards`. Keyed by the card, the run and the line, so a repeat is
    the same event."""
    out = []
    for found in lines or []:
        card = found.get("card") if isinstance(found, dict) else None
        match = KEEPER_CARD.fullmatch(card) if isinstance(card, str) else None
        if match is None or not isinstance(found.get("at"), str) or not isinstance(found.get("run"), int):
            continue
        if match.group(1):
            session = ctx.session(match.group(1), int(match.group(2)))
            common = ctx.common(match.group(1), int(match.group(2)))
        else:
            anchor = "keeper:cards"
            session = {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(ctx.tenant), anchor), "kind": "keeper", "title": "The card keeper"}
            common = {}
        if session is None:
            continue
        payload = {**common, "card": card, "source": "plane" if not match.group(1) else "github", "verdict": found.get("verdict"),
                   "by": found.get("by"), "evidence": found.get("evidence") or None, "lane": found.get("lane") or None, "line": line(found.get("line"), 300),
                   "title": line(found.get("title"), 120), "run": found["run"],
                   "decision": found.get("decision") if found.get("decision") in ("accept", "decline") else None, "who": line(found.get("who"), 40)}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        actor = ("lead", "lead") if found.get("by") == "lead" else ("ghost", "settles") if found.get("by") == "settles" else TICK
        out.append(_event("keeper.verdict", session, found["at"], actor, "keeper", f"keeper/{card}/{found['run']}/{digest}", payload))
    return out


UNSTICK_WHAT = {"rule": "VECTOR ruled on the reviewer's findings and started it again", "narrow": "VECTOR narrowed it and started it again",
                "writer": "VECTOR handed it to the other writer", "drop": "VECTOR dropped it"}


def unstick_events(ctx: Context, lines: list) -> list:
    """The Unstick ledger's recent lines (the plan's `unstick_lines`;
    docs/lead.md, "Moving stopped work on"): each the lead's move as one
    `decision.recorded` in its ticket's own session, so the card's history
    says what VECTOR did and why. Keyed by the ticket, the run and the line,
    so a repeat is the same event."""
    out = []
    for found in lines or []:
        card = found.get("card") if isinstance(found, dict) else None
        match = re.fullmatch(r"([A-Za-z0-9._-]{1,100})#([0-9]{1,9})", card) if isinstance(card, str) else None
        if (match is None or found.get("move") not in UNSTICK_WHAT or not isinstance(found.get("at"), str) or not isinstance(found.get("run"), int)
                or isinstance(found.get("run"), bool)):
            continue
        repo, issue = match.group(1), int(match.group(2))
        session = ctx.session(repo, issue)
        if session is None:
            continue
        what = UNSTICK_WHAT[found["move"]] + (", with its one reset of the review count" if found.get("reset") is True else "")
        undo = ("Reopen the ticket and put it back in the queue." if found["move"] == "drop"
                else "Mark it stuck again, or drop it from its card.")
        payload = {**ctx.common(repo, issue), "what": line(what, 400), "why": line(found.get("why"), 400), "undo": undo,
                   "text": block(found.get("why"), 4000), "count": 1, "ledger": "Unstick"}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        out.append(_event("decision.recorded", session, found["at"], ("lead", "lead"), "keeper", f"keeper/{card}/{found['run']}/{digest}", payload,
                          cls="work"))
    return out


WAITS_KINDS = ("pr", "issue", "pin", "date", "ticket", "owner-step", "coordinator")
# A store from before `keeper.waiting` refuses it so: the tick sends none of
# them again this run, without a warning (like callevents.OLDER_STORE_REASONS).
WAITING_OLDER_STORE = ("type_not_known", "payload_key_not_allowed", "source_not_for_this_writer")


def keeper_waiting_event(ctx: Context, waiting: list, by_itself: dict, at, date: str) -> list:
    """What the coordinator's lane waits on this tick (the plan's
    `waiting_on` and `lane_by_itself`; docs/lead.md, "What a ticket waits
    on"): one `keeper.waiting` in `keeper:cards`, each ticket read this tick
    with the first thing it waits on (a builder's step first, so those are
    counted apart), and what the tick handed back or closed by itself. The
    store unions a day's events into the owner's line, each ticket's newest
    reading. Keyed by the day, what it says and when the tick read it: the
    same tick sent again is the same event, and a later tick that reads the
    same thing is an event of its own. (Until 2 December 2026 the key left the
    time out while the store's digest of an event holds it, so every later
    tick's same reading was refused as `same_key_other_content`, one warning
    every run, and the reading stayed at its first time: a ticket handed back
    in between and waiting again looked handed back.)"""
    items = []
    for w in waiting or []:
        kinds = [k for k in w.get("waits") or [] if k in WAITS_KINDS]
        if not isinstance(w.get("ref"), str) or not kinds:
            continue
        kind = "coordinator" if "coordinator" in kinds else kinds[0]
        lines = w.get("lines") or []
        first = next((ln for ln in lines if str(ln).startswith(kind)), lines[0] if lines else kind)
        items.append({"ref": w["ref"], "kind": kind, "line": line(first, 200), "since": w.get("created_at")})
    readied = [{"ref": r} for r in (by_itself or {}).get("readied") or [] if isinstance(r, str)][:40]
    closed = [{"ref": r} for r in (by_itself or {}).get("closed") or [] if isinstance(r, str)][:40]
    if not items and not readied and not closed:
        return []
    anchor = "keeper:cards"
    session = {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(ctx.tenant), anchor), "kind": "keeper", "title": "The card keeper"}
    payload = {"date": date, "items": items[:60], "readied": readied, "closed": closed}
    digest = hashlib.sha256(json.dumps({"payload": payload, "at": iso(at)}, sort_keys=True).encode("utf-8")).hexdigest()
    return [_event("keeper.waiting", session, at, TICK, "keeper", f"keeper/waiting/{date}/{digest}", payload)]


def notice_events(ctx: Context, notices: list) -> list:
    """The day's allowances the system reached (the plan's `notices`):
    each one `keeper.notice` in `keeper:cards`, keyed by its kind
    and day, which the store tells the founders' channel as an alert."""
    out = []
    for found in notices or []:
        if not isinstance(found, dict) or found.get("kind") not in ("system_proposals", "unstick_moves", "watch_starts", "watch_grooming", "watch_stuck"):
            continue
        date, at = str(found.get("date") or ""), found.get("at")
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date) or not isinstance(at, str):
            continue
        anchor = "keeper:cards"
        session = {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(ctx.tenant), anchor), "kind": "keeper", "title": "The card keeper"}
        out.append(_event("keeper.notice", session, at, TICK, "keeper", f"keeper/notice/{found['kind']}/{date}",
                          {"kind": found["kind"], "date": date, "line": line(found.get("line"), 160)}))
    return out


def lead_decision_events(ctx: Context, decisions: list) -> list:
    """The lead's accepts and declines of routine proposals (the plan's
    `triage_decisions`): each a `keeper.verdict` (handed to the lead, by the
    lead) with its `decision`, in `keeper:cards`, for the owner's daily
    digest line "VECTOR accepted 4, declined 1: ..."."""
    lines = []
    for found in decisions or []:
        if not isinstance(found, dict) or found.get("decision") not in ("accept", "decline"):
            continue
        lines.append({"card": found.get("card"), "verdict": "agent", "by": "lead", "evidence": "", "lane": "lead", "run": found.get("run"),
                      "at": found.get("at"), "line": ("Accepted: " if found["decision"] == "accept" else "Declined: ") + str(found.get("reason") or ""),
                      "title": found.get("title"), "decision": found["decision"], "who": found.get("who")})
    return keeper_events(ctx, lines)


def closed_events(ctx: Context, closed: list, feed: dict | None, kept: dict | None = None) -> list:
    """Issues the system worked on that were closed some other way than a
    ghost's merge (the plan's `status.closed`, agentlib/feed.py): each
    one's session gets a `done` state whose plain line says how it was
    settled and by what (done by another pull request, a commit or a
    person; a duplicate; not planned), so its card leaves Needs you and
    Proposed on every surface (docs/sessions.md, "Closed without the
    ghost"). Not one the feed still lists (open again, or merged by a
    ghost). The same state every tick is one event (`unchanged`). One the
    card keeper settled (`kept`: the plan's `keeper`, docs/lead.md,
    "Keeping the cards true") says what settled it and who found it."""
    listed = {(e.get("repo"), e.get("issue")) for name in ("needs_person", "proposed", "working", "waiting", "recent")
              for e in (feed or {}).get(name) or [] if isinstance(e, dict)}
    out = []
    for c in closed or []:
        if not isinstance(c, dict) or not isinstance(c.get("repo"), str) or not _NAME.fullmatch(c["repo"]) or not isinstance(c.get("issue"), int) \
                or isinstance(c.get("issue"), bool) or not isinstance(c.get("at"), str) or (c["repo"], c["issue"]) in listed:
            continue
        session = ctx.session(c["repo"], c["issue"])
        if session is None:
            continue
        closer, by = c.get("closer") or {}, line(c.get("by"), 40)
        if closer.get("kind") == "pull" and isinstance(closer.get("repo"), str) and _NAME.fullmatch(closer["repo"]) and isinstance(closer.get("number"), int):
            what = f" by {closer['repo']}#{closer['number']}"
        elif closer.get("kind") == "commit":
            what = " by a commit"
        else:
            what = f" by {by}" if by else ""
        reason = c.get("reason") if c.get("reason") in CLOSED_REASONS else "completed"
        settled = (kept or {}).get(f"{c['repo']}#{c['issue']}")
        if reason == "completed" and isinstance(settled, dict) and settled.get("verdict") == "done" and isinstance(settled.get("evidence"), str) \
                and re.fullmatch(r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}|[A-Z0-9]{1,12}-[0-9]{1,9}", settled["evidence"]):
            what = (f" by {settled['evidence']}" + (", found by the card keeper" if settled.get("by") == "lead" else
                                                   ", as the ghost's merged change said" if settled.get("by") == "settles" else ""))
        phrase, plain = {
            "completed": ("Closed: done", f"Closed on GitHub as done{what}. Nothing waits on anyone."),
            "duplicate": ("Closed: a duplicate", f"Closed on GitHub as a duplicate{what}: dropped. Nothing waits on anyone."),
            "not_planned": ("Closed: not planned", f"Closed on GitHub as not planned{what}: dropped. Nothing waits on anyone."),
        }[reason]
        plain = line(plain, 160)
        payload = {**ctx.common(c["repo"], c["issue"]), "lane": "done", "phrase": phrase, "next_actor": "nobody", "until": None, "origin": None,
                   "plain": plain, "ask": None, "waiting_on": None, "owner_level": None, "plane_url": None, "url": ctx.issue_url(c["repo"], c["issue"])}
        digest = hashlib.sha256("|".join(["done", phrase, "nobody", "", plain or ""]).encode("utf-8")).hexdigest()
        out.append(_event("state.changed", session, c["at"], TICK, "feed", f"state/{session['id']}/{digest}", payload))
    return out


def released_events(ctx: Context, released: list, feed: dict | None) -> list:
    """Work the system started that was taken off the ghosts without being
    closed (the plan's `status.released`, agentlib/feed.py): every work label
    removed from its issue, or its repository left scope. Its session gets a
    `done` state saying how, so it stops showing as running or waiting
    anywhere (docs/sessions.md, "Taken off the ghosts"). Not one the feed
    still lists. The same state every tick is one event (`unchanged`)."""
    listed = {(e.get("repo"), e.get("issue")) for name in ("needs_person", "proposed", "working", "waiting", "recent")
              for e in (feed or {}).get(name) or [] if isinstance(e, dict)}
    out = []
    for r in released or []:
        if not isinstance(r, dict) or not isinstance(r.get("repo"), str) or not _NAME.fullmatch(r["repo"]) or not isinstance(r.get("issue"), int) \
                or isinstance(r.get("issue"), bool) or not isinstance(r.get("at"), str) or (r["repo"], r["issue"]) in listed:
            continue
        if isinstance(r.get("repo_id"), int) and r["repo"] not in ctx.repo_ids:
            ctx.repo_ids[r["repo"]] = r["repo_id"]           # a repository that left scope: its sessions keep their anchor
        session = ctx.session(r["repo"], r["issue"])
        if session is None:
            continue
        if r.get("how") == "repo-excluded":
            why = line(r.get("why"), 80)
            phrase, plain = "Off the ghosts", f"Its repository is no longer one ghosts work in{f' ({why})' if why else ''}. Nothing waits on anyone."
        else:
            phrase, plain = "Off the ghosts", "Its work labels were taken off on GitHub, so no ghost works on it. Nothing waits on anyone."
        plain = line(plain, 160)
        payload = {**ctx.common(r["repo"], r["issue"]), "lane": "done", "phrase": phrase, "next_actor": "nobody", "until": None, "origin": None,
                   "plain": plain, "ask": None, "waiting_on": None, "owner_level": None, "plane_url": None, "url": ctx.issue_url(r["repo"], r["issue"])}
        digest = hashlib.sha256("|".join(["done", phrase, "nobody", "", plain or ""]).encode("utf-8")).hexdigest()
        out.append(_event("state.changed", session, r["at"], TICK, "feed", f"state/{session['id']}/{digest}", payload))
    return out


def pull_events(ctx: Context, items: list) -> list:
    """The plan's open pull requests of the agents (plan["status"]["items"]):
    pr.opened, once."""
    out = []
    for item in items:
        if not isinstance(item, dict) or not item.get("pull") or not item.get("bot") or not item.get("issue"):
            continue
        repo, pr, issue = item.get("repo"), item.get("number"), item.get("issue")
        if repo not in ctx.repo_ids or not isinstance(pr, int):
            continue
        session = ctx.session(repo, issue)
        if session is None:
            continue
        at = item.get("created_at") or item.get("updated_at")
        if not isinstance(at, str) or not at:
            continue
        out.append(_event("pr.opened", session, at, ("ghost", "agent"), "gh-pr", f"pr/{ctx.repo_ids[repo]}/{pr}/opened",
                          {**ctx.common(repo, issue, pr), "display": f"{ctx.org}/{repo}#{pr}", "title": line(item.get("title"), 200),
                           "url": ctx.pull_url(repo, pr)}))
    return out


# ----------------------------------------------------------------- batches

def order(events: list) -> list:
    """Oldest first, so a session opens with its earliest fact; ties by key,
    so two runs over the same input send the same batches."""
    return sorted(events, key=lambda e: (e["occurred_at"], e["source"]["adapter"], e["source"]["key"]))


def batches(events: list, size: int = MAX_BATCH, max_bytes: int = MAX_BATCH_BYTES) -> list:
    out, current, used = [], [], 0
    for event in events:
        cost = len(json.dumps(event, separators=(",", ":"), ensure_ascii=True)) + 1
        if current and (len(current) >= size or used + cost > max_bytes):
            out.append(current)
            current, used = [], 0
        current.append(event)
        used += cost
    if current:
        out.append(current)
    return out


def since(entries: list, moment: datetime | None, at=lambda e: e[0].get("at") if isinstance(e[0], dict) else e[0].at) -> list:
    """The entries written at or after `moment` (all of them without one)."""
    if moment is None:
        return entries
    return [e for e in entries if at(e) is not None and at(e) >= moment]
