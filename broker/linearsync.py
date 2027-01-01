"""Linear read into Plane for one business (docs/linear.md, "Synced through
Plane"; ticket 3193, the 'less GitHub' plan's P11).

A business whose people work in Linear while its ghosts take work from the
lab's Plane (its internal workspace, docs/hub.md) has each open Linear issue
of the configured teams mirrored to one Plane work item, keyed by Plane's
`external_source` `linear` and `external_id` (the issue's id), the same key
the tracker hub's mirror uses, so the two never make two items.

The rule is whole, not incremental: every pass reads every open issue of the
teams and every linked Plane item, and makes each item's carried labels what
its issue says now. Nothing is remembered between passes, so a lost pass, a
restart or a failed write is mended by the next pass, and nothing depends on
clocks or on what changed when.

  * A pass only reads Linear: it sends no mutation there (the business's lead
    said so; the engine's own report-back, docs/linear.md, is unchanged).
  * The carried labels (the ready label, the stop labels, the configured
    `labels` and every `repo:` label) on a Plane item are exactly the
    issue's. Every other label on the item (the ghosts', the hub's) stays.
  * Readiness: the ready label is on the item only when the issue has it,
    none of the stop labels, and every label of the issue was read. A stop
    label always wins, and so does any doubt: an issue whose labels didn't
    come whole, or an item whose issue is no longer open in the teams
    (closed, moved, deleted), is never ready.
  * Fail closed: Plane is read first (the project, its labels, every linked
    item, whole), then Linear (its credential, the team by key, every open
    issue with all its labels). A pass that can't read all of that whole
    takes the ready label off every linked item that has it, and changes
    nothing else, on its own time budget, each item tried on its own. Only a
    whole, checked pass grants readiness; it takes readiness away first, and
    gives none if any of that was refused.
  * Plane unreadable (project, label catalog, or no ready label): no label
    can be named, so nothing is taken away; items keep what they had and
    every pass logs why. A fault to fix, not the one-pass window.
  * A new item takes its issue's state group once; then its state is the
    ghosts'. Its title and text follow the hub's privacy rule at its most
    closed (`fields_of`, broker.py `mirror_fields`: a neutral title, a link
    only, nobody trusted), unless the company allows them (`text`, below).
  * Text, as the company allows (`text`): `none` (the default), `handed_over`
    (only an issue that would be ready now) or `all`. An allowed item's title
    and description are the issue's, whole; an edit made in Plane is written
    over. What was copied stays when it is not allowed any more.
  * Who may start work (`may_start`, Linear user ids; nobody by default): the
    ready label counts as a member's hand-over in Plane only when Linear's own
    history says who put it on last (or, when nothing in all of it adds or
    removes the label, the issue was made with it by its creator), that
    person is on the list and a member of the workspace now, and the item
    carries the issue's text (`set_by`, `handed`). A label a bot, an
    integration or anyone else put on, or one the history does not explain,
    hands nothing over: the item stays the bot's.
  * Plane labels are only found, never made: one the project lacks is
    counted (`plane_no_label`). The project must have the ready label, or
    the pass does nothing at all (nothing can be ready without it).

A stop label put on in Linear takes the ready label off the Plane item within
one pass (`wait_after`: 30 s for a small backlog, about 9 minutes for 930 open
issues; and the pass itself), and so does the next pass
after the hub and the sync both write one item at once: up to then a ghost
may still see it ready. Readiness in Plane is the ghosts' cue, not a lock on
work already started.

It uses the business's one Linear credential as the broker already holds and
renews it (LinearDesk.credential): it never mints a token of its own (CR-10).
The log line has counts and reason codes, never a title, a label's text or a
credential.

Configuration (BROKER_LINEAR_SYNC_CONFIG, default /config/linear-sync.json):

    {"businesses": {"<business>": {"teams": ["NOL"], "project": "GHOST",
                                   "ready": "agent-ready",
                                   "stop": ["needs-founder", "blocked", "on-hold: R&D freeze"],
                                   "labels": [], "text": "none", "may_start": []}}}

A business named there must have both Linear and Plane in the broker.
Standard library only. broker.py imports it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time

from linear import HISTORY_LAG_SECONDS, ROLE_MEMBER, _role, _time, ready_setter, ready_settled   # beside this file

POLL_SECONDS = 30.0                # between passes, at least
# Linear's own limits for an OAuth app (linear.app/developers/rate-limiting,
# read 2026-12-22): 2,000,000 points an hour, and no query over 10,000. The
# tick asks with the same sign-in, so the sync keeps to a quarter of the hour
# (`wait_after`). 100 issues of 100 labels each was 23,470 points: refused.
POINTS_HOUR = 500_000
PAGE_POINTS = 7_400                # one page of _OPEN at most (tests count both)
HISTORY_POINTS = 450               # one page of _SET_BY at most
PASS_SECONDS = 60.0                # all of one pass's calls together
MAX_TEAMS = 10
MAX_LABELS = 20
MAX_ISSUES = 3000                  # open issues read in one pass, all teams: past it the pass does nothing
MAX_ITEMS = 20000                  # a Plane project's items the sync reads at most (40 pages of 500): more is doubt
_PLANE_CURSOR_RE = re.compile(r"[0-9]{1,6}:[0-9]{1,6}:[01]")
ISSUE_LABELS = 20                  # labels read per issue: an issue with more isn't read whole
TEXTS = ("none", "handed_over", "all")
MAX_PEOPLE = 50
MAX_TEXT_CHARS = 40000             # as linear.py MAX_DESCRIPTION_CHARS; the tick refuses, in words, one too long for a ghost
TEXTS_A_PASS = 50                  # items whose text is read or written in one pass: a pass has PASS_SECONDS
# Pages of 100 entries read of one ready issue's history, at most: all of it, or
# until older ones can't matter (linear.py `ready_settled`). One that still
# doesn't say after these hands nothing over (`history_too_long` in the log line).
HISTORY_PAGES = 5
HISTORY_KEPT_SECONDS = 3600.0      # an unchanged issue's answer is asked again after this (someone may have left)
SOURCE = "linear"
_TEAM_RE = re.compile(r"[A-Z0-9]{1,12}")
_PROJECT_RE = re.compile(r"[A-Z0-9]{1,12}")
_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 :._/+&-]{0,49}")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

_OPEN = """query GhostSyncOpen($team: ID!, $after: String) {
  issues(first: 100, after: $after,
         filter: {team: {id: {eq: $team}}, state: {type: {nin: ["completed", "canceled"]}}}) {
    nodes { id identifier title description updatedAt priority url team { id } state { type }
            labels(first: 20) { nodes { id name parent { name } } pageInfo { hasNextPage } } }
    pageInfo { hasNextPage endCursor }
  }
}"""
_SET_BY = """query GhostSyncSetBy($id: String!, $after: String) {
  issue(id: $id) { createdAt creator { id name displayName admin guest active app } history(first: 100, after: $after) {
    nodes { createdAt addedLabelIds removedLabelIds actor { id name displayName admin guest active app } }
    pageInfo { hasNextPage endCursor }
  } }
}"""
_TEAMS = """query GhostSyncTeams($keys: [String!]) {
  teams(first: 50, filter: {key: {in: $keys}}) { nodes { id key } }
}"""
_REF_RE = re.compile(r"[A-Z][A-Z0-9]{0,11}-[0-9]{1,7}")
_LINEAR_GROUPS = {"triage": "backlog", "backlog": "backlog", "unstarted": "unstarted", "started": "started"}   # the open ones
_HUB_LABELS = ("mirror", "link-only")       # broker.py MIRROR_LABEL, LINK_ONLY_LABEL: never the sync's


class SyncConfigError(ValueError):
    pass


def label_key(name: str) -> str:
    """A label's name as the sync compares them: casefolded, and a label in a
    group (`on-hold` › `R&D freeze`) the same whether written `on-hold:R&D
    freeze` or `on-hold: R&D freeze`."""
    return re.sub(r"\s*:\s*", ":", name.strip()).casefold()


def parse_sync_config(text: str, linear_sites, plane_sites) -> dict:
    """The sync configuration, strict: {business: {teams, project, ready,
    stop, labels, text, may_start}}. A business must have Linear and Plane both."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as error:
        raise SyncConfigError("the Linear sync configuration is not JSON") from error
    if not isinstance(data, dict) or set(data) != {"businesses"} or not isinstance(data["businesses"], dict):
        raise SyncConfigError("the Linear sync configuration must be {\"businesses\": {name: sync}}")
    out = {}
    for name, entry in data["businesses"].items():
        if name not in linear_sites or name not in plane_sites:
            raise SyncConfigError(f"Linear sync `{name}` needs both Linear and Plane in the broker")
        if not isinstance(entry, dict) or set(entry) - {"teams", "project", "ready", "stop", "labels", "text", "may_start"} or not {"teams", "project", "ready"} <= set(entry):
            raise SyncConfigError(f"Linear sync `{name}` must be teams, project, ready and optionally stop, labels, text, may_start")
        teams, project, ready, stop, labels = entry["teams"], entry["project"], entry["ready"], entry.get("stop", []), entry.get("labels", [])
        if not isinstance(teams, list) or not 1 <= len(teams) <= MAX_TEAMS or not all(isinstance(t, str) and _TEAM_RE.fullmatch(t) for t in teams):
            raise SyncConfigError(f"Linear sync `{name}.teams` must be 1 to {MAX_TEAMS} team keys")
        if not isinstance(project, str) or not _PROJECT_RE.fullmatch(project):
            raise SyncConfigError(f"Linear sync `{name}.project` must be a Plane project's identifier")
        if not isinstance(ready, str) or not _LABEL_RE.fullmatch(ready):
            raise SyncConfigError(f"Linear sync `{name}.ready` must be the ready label's name")
        for what, names in (("stop", stop), ("labels", labels)):
            if not isinstance(names, list) or len(names) > MAX_LABELS or not all(isinstance(x, str) and _LABEL_RE.fullmatch(x) for x in names):
                raise SyncConfigError(f"Linear sync `{name}.{what}` must be at most {MAX_LABELS} label names")
        if label_key(ready) in {label_key(x) for x in stop}:
            raise SyncConfigError(f"Linear sync `{name}.stop` must not name the ready label")
        if {label_key(x) for x in [ready, *stop, *labels]} & set(_HUB_LABELS):
            raise SyncConfigError(f"Linear sync `{name}`: mirror and link-only are the hub's own labels")
        text, people = entry.get("text", "none"), entry.get("may_start", [])
        if text not in TEXTS:
            raise SyncConfigError(f"Linear sync `{name}.text` must be one of {', '.join(TEXTS)}")
        if not isinstance(people, list) or len(people) > MAX_PEOPLE or not all(isinstance(x, str) and _UUID_RE.fullmatch(x) for x in people):
            raise SyncConfigError(f"Linear sync `{name}.may_start` must be at most {MAX_PEOPLE} Linear user ids")
        out[name] = {"text": text, "may_start": frozenset(people), "teams": tuple(dict.fromkeys(teams)), "project": project, "ready": label_key(ready),
                     "stop": tuple(dict.fromkeys(label_key(x) for x in stop)),
                     "labels": tuple(dict.fromkeys(label_key(x) for x in [ready, *stop, *labels]))}
    return out


def carried(key: str, labels: tuple) -> bool:
    """Whether a label (by label_key) is the sync's: a configured one, or any
    `repo:` label (Linear's `repo` › `app` is `repo:app`)."""
    return key in labels or key.startswith("repo:")


def wanted_labels(issue: dict | None, sync: dict) -> set:
    """The carried labels (label_key) a Plane item should hold for its issue
    now: the issue's carried labels, the ready label only when the issue has
    it, no stop label, and its labels came whole. No open issue (None):
    nothing carried, so never ready."""
    if issue is None:
        return set()
    held = {key for key in issue["labels"] if carried(key, sync["labels"])}
    held.discard(sync["ready"])
    if issue["whole"] and sync["ready"] in issue["labels"] and not set(sync["stop"]) & issue["labels"]:
        held.add(sync["ready"])
    return held


def tells(issue: dict | None, sync: dict) -> bool:
    """Whether the company allows this issue's title and text in Plane now."""
    return issue is not None and (sync["text"] == "all" or sync["text"] == "handed_over" and sync["ready"] in wanted_labels(issue, sync))


def set_by(entries: list, ready_ids: set, people, creator=None, created=None) -> dict | None:
    """Who handed the issue over, by its whole history (linear.py
    `ready_setter`: who put the ready label on last, or the issue's creator
    when it was made with it): {id, name, role, bot, at}, when that is one of
    `people` and a member of the workspace now, else None."""
    actor, at = ready_setter(entries, ready_ids, creator, created)
    who = _role(actor)
    if who is None or actor["id"] not in people or who[1] < ROLE_MEMBER:
        return None
    return {"id": actor["id"], "name": who[0], "role": who[1], "bot": False, "at": at}


def read_issue(node, ready: str = "") -> dict | None:
    """An issue node as the sync reads it, or None when it isn't a good one
    (an id, an open state it knows). Its labels by label_key; `whole`: every
    label was read, each with its name and, for one in a group, the group's
    name (`parent` null for one that isn't). `ready_ids`: its labels named
    `ready` (label_key), by id."""
    if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not _UUID_RE.fullmatch(node["id"]):
        return None
    state = node.get("state")
    group = _LINEAR_GROUPS.get(state.get("type")) if isinstance(state, dict) else None
    if group is None:
        return None
    connection = node.get("labels")
    whole = isinstance(connection, dict) and isinstance(connection.get("nodes"), list)
    whole = whole and isinstance(connection.get("pageInfo"), dict) and connection["pageInfo"].get("hasNextPage") is False
    labels, ready_ids = set(), set()
    for label in (connection.get("nodes") if whole else None) or []:
        name = label.get("name") if isinstance(label, dict) else None
        parent = label.get("parent", ...) if isinstance(label, dict) else ...
        group_name = parent.get("name") if isinstance(parent, dict) else None
        if (not isinstance(name, str) or not name.strip() or parent is ...
                or (parent is not None and (not isinstance(group_name, str) or not group_name.strip()))):
            whole = False
            continue
        key = label_key(f"{group_name}:{name}" if parent is not None else name)
        labels.add(key)
        if key == ready and isinstance(label.get("id"), str):
            ready_ids.add(label["id"])
    return {"id": node["id"], "node": node, "labels": labels, "ready_ids": ready_ids, "whole": whole, "group": group}


# What the tick says on a linked Plane item that its Linear issue hears too (broker.py `_tell_linear`), by the
# first part of the update's key, and the group of state the issue goes to ("" none), as when Linear is the source.
HEARD = {"picked": "group:started", "pr": "", "needs": "", "merged": "", "live": "group:completed", "refused": "",
         # Its GitHub copy closed without a merge, by who closed it and how (agentlib/trackerclose.py).
         "closed": "", "regroom": "group:backlog", "dropped": "group:cancelled", "closeddone": "group:completed"}


class _Failed(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class LinearPlaneSync:
    """`linear` broker LinearDesk, `plane` broker PlaneDesk; `fields_of`
    broker.py `mirror_fields`, `html` broker.py `plane_description_html`;
    `plain` broker.py `plain_text`; `ring(business, why)` wakes the tick
    (webhook.py Wakes.ring) when an item became ready. PlaneDesk asks it who
    handed an item over (`handed`) and whose text is the sync's (`told`)."""

    def __init__(self, config: dict, linear, plane, fields_of, html, ring=None, log=None, monotonic=time.monotonic, plain=None, clock=time.time):
        self.config, self.linear, self.plane = config, linear, plane
        self.fields_of, self.html, self.ring, self.plain = fields_of, html, ring, plain or (lambda html, _limit: (html, False))
        self.log, self.monotonic, self.clock = log or (lambda **_fields: None), monotonic, clock
        # In memory only: a restart, and the time until the first whole pass
        # after it, hands nothing over.
        self._points: dict = {}      # business -> what its last pass cost Linear
        self._handed: dict = {}      # business -> (good until, {work item id: who})
        self._told: dict = {}        # business -> ids of the issues whose text the items carry
        self._written: dict = {}     # (business, work item id) -> the text last seen there (a digest)
        self._set_by: dict = {}      # (business, issue id) -> (updatedAt, ready ids, asked at, who)

    def handed(self, business: str, work_id: str) -> dict | None:
        """Who handed this item over in Linear, as the last whole pass found
        it, or None. Forgotten when no pass has said so for a while."""
        until, held = self._handed.get(business, (0.0, {}))
        return dict(held[work_id]) if work_id in held and self.monotonic() < until else None

    def told(self, business: str, issue_id: str) -> bool:
        return issue_id in self._told.get(business, ())

    def wait_after(self, business: str) -> float:
        """Seconds from one pass to the next: what the last one cost, at the
        sync's share of Linear's hour."""
        return max(POLL_SECONDS, self._points.get(business, 0) * 3600.0 / POINTS_HOUR)

    def start(self, stop: threading.Event) -> threading.Thread:
        def run():
            due = dict.fromkeys(self.config, -math.inf)
            while not stop.is_set():
                for business in self.config:
                    if self.monotonic() < due[business]:
                        continue
                    try:
                        self.run_once(business)
                    except Exception as error:   # never the thread's end: the next pass reads everything again
                        self.log(event="linear_sync", business=business, result="failed", why={type(error).__name__: 1})
                    due[business] = self.monotonic() + self.wait_after(business)
                stop.wait(POLL_SECONDS)
        thread = threading.Thread(target=run, name="linear_sync", daemon=True)
        thread.start()
        return thread

    def run_once(self, business: str) -> dict:
        """One pass for one business: its counts, as logged."""
        counts = {"issues": 0, "items": 0, "made": 0, "changed": 0, "ready": 0, "revoked": 0, "told": 0, "handed": 0, "failed": 0, "why": {}}
        self._points[business] = 0
        try:
            self._pass(business, counts)
            result = "ok" if not counts["failed"] else "partial"
        except Exception as error:   # a desk's error too: the next pass reads everything again
            self._why(counts, error.reason if isinstance(error, _Failed) else type(error).__name__[:40])
            result = "failed"
        self.log(event="linear_sync", business=business, result=result, **counts)
        return counts

    def _why(self, counts: dict, reason: str) -> None:
        counts["why"][reason] = counts["why"].get(reason, 0) + 1

    def _pass(self, business: str, counts: dict) -> None:
        """Plane first (what can be taken away), then Linear (what may be
        given). Doubt anywhere in Linear's answer, in Plane's item list, or
        in taking readiness away: readiness only comes off, nothing is given."""
        sync = self.config[business]
        deadline = self.monotonic() + PASS_SECONDS
        lsite, psite = self.linear.sites[business], self.plane.sites[business]
        ptoken = self.plane.token(business)
        if ptoken is None:
            raise _Failed("plane_no_token")
        # The project and its label catalog, read fresh. Without them no label
        # can be named, so nothing can be taken away either: said apart
        # (`plane_unreadable`), since an item's readiness then stays as it is.
        try:
            projects = self.plane._results(psite, ptoken, "projects/?per_page=100", deadline)
            found = [p.get("id") for p in projects if isinstance(p, dict) and p.get("identifier") == sync["project"]]
            if len(found) != 1 or not isinstance(found[0], str) or not _UUID_RE.fullmatch(found[0]):
                raise _Failed("plane_unknown_project")
            project_id = found[0]
            forget = getattr(self.plane, "forget_labels", None)
            if forget is not None:
                forget(business, project_id)
            catalog = self.plane._labels(business, psite, ptoken, project_id, deadline)
        except _Failed:
            raise
        except Exception:
            raise _Failed("plane_unreadable") from None
        by_key = {}
        for label_id, name in catalog.items():
            by_key.setdefault(label_key(name), label_id)
        if sync["ready"] not in by_key:
            raise _Failed("plane_no_ready_label")
        names = {label_id: label_key(name) for label_id, name in catalog.items()}
        ready_id = by_key[sync["ready"]]
        # Every linked Plane item (each, if two link one issue), with its labels.
        listed, listed_whole = self._read_items(psite, ptoken, project_id, deadline)
        items = {}
        for work in listed:
            if work.get("external_source") != SOURCE or not isinstance(work.get("external_id"), str):
                continue
            if not isinstance(work.get("labels"), list):
                listed_whole = False   # its labels unknown: never written over
                continue
            items.setdefault(work["external_id"], []).append(work)
        counts["items"] = sum(len(found) for found in items.values())
        # Every open issue of the teams, read whole (the credential too).
        try:
            if not listed_whole:
                raise _Failed("plane_list_cut")
            issues = self._read_issues(business, sync, lsite, deadline)
        except Exception as error:
            self._why(counts, error.reason if isinstance(error, _Failed) else type(error).__name__[:40])
            self._handed.pop(business, None)
            self._revoke_all(counts, items, ready_id, project_id, psite, ptoken)
            raise _Failed("fail_closed") from None
        counts["issues"] = len(issues)
        # Writes get their own time: a slow read never leaves a revocation unsent.
        deadline = self.monotonic() + PASS_SECONDS
        mends = [(issues.get(ident), work) for ident, found in items.items() for work in found]
        takes = [(i, w) for i, w in mends if ready_id not in self._target(sync, i, w, names, by_key, counts=None)]
        gives = [(i, w) for i, w in mends if ready_id in self._target(sync, i, w, names, by_key, counts=None)]
        until, handed = self._handed.get(business, (0.0, {}))
        self._handed[business] = (until, {k: v for k, v in handed.items() if k in {w["id"] for _i, w in gives}})
        self._told[business] = {ident for ident, issue in issues.items() if tells(issue, sync)}
        self._texts = TEXTS_A_PASS
        ready = []       # (issue, its item's id): ready in Plane with the issue's text on it
        for issue, work in takes:
            self._try(counts, self._mend, business, sync, counts, issue, work, names, by_key, project_id, psite, ptoken, deadline)
        if counts["failed"]:
            # A revocation not done: nothing is given this pass.
            self._why(counts, "gives_held")
            return
        for issue, work in gives:
            told = tells(issue, sync)
            if self._try(counts, self._mend, business, sync, counts, issue, work, names, by_key, project_id, psite, ptoken, deadline, told) and told:
                ready.append((issue, work["id"]))
        states = None
        for ident, issue in issues.items():
            if ident in items:
                continue
            if states is None:
                states = self._try(counts, self.plane._states, business, psite, ptoken, project_id, deadline) or {}
            made = self._try(counts, self._make, business, sync, counts, issue, by_key, states, project_id, psite, ptoken, deadline)
            if made and tells(issue, sync) and sync["ready"] in wanted_labels(issue, sync):
                ready.append((issue, made))
        for issue, work in takes:
            if tells(issue, sync):
                self._try(counts, self._mend, business, sync, counts, issue, work, names, by_key, project_id, psite, ptoken, deadline, True)
        self._hand_over(business, sync, counts, ready, lsite)

    def _hand_over(self, business, sync, counts, ready: list, lsite) -> None:
        """Who handed over each ready item that carries its issue's text."""
        deadline = self.monotonic() + PASS_SECONDS
        kept, handed = {}, {}
        for issue, work_id in ready if sync["may_start"] else ():
            answer = self._try(counts, self._ask_set_by, business, sync, issue, lsite, deadline)
            if answer is None:
                continue
            if answer[3] is not None:
                handed[work_id] = answer[3]
            else:
                self._why(counts, answer[4])
            if answer[2] is not None:
                kept[(business, issue["id"])] = answer
        self._set_by = {**{k: v for k, v in self._set_by.items() if k[0] != business}, **kept}
        before = self._handed.get(business, (0.0, {}))[1]
        self._handed[business] = (self.monotonic() + 2 * self.wait_after(business) + 4 * PASS_SECONDS, handed)
        counts["handed"] = len(handed)
        if set(handed) - set(before) and self.ring is not None:
            self.ring(business, "plane")

    def _ask_set_by(self, business, sync, issue, lsite, deadline) -> tuple:
        """(updatedAt, ready ids, when it was asked or None: ask again, who,
        why nobody)."""
        stamp, ids = issue["node"].get("updatedAt"), frozenset(issue["ready_ids"])
        held, now = self._set_by.get((business, issue["id"])), self.monotonic()
        if held is not None and held[:2] == (stamp, ids) and now - held[2] < HISTORY_KEPT_SECONDS:
            return held
        changed = _time(stamp)
        if changed is None or self.clock() - changed <= HISTORY_LAG_SECONDS:
            return stamp, ids, None, None, "not_handed_over"     # its history may not say yet: next pass
        ltoken = self.linear.credential(business, lsite, deadline)
        entries, after, cursors = [], None, set()
        for _ in range(HISTORY_PAGES):
            self._points[business] += HISTORY_POINTS
            data = self.linear._data(lsite, ltoken, _SET_BY, {"id": issue["id"], "after": after}, deadline)
            issued = (data.get("issue") if isinstance(data, dict) else None) or {}
            page = issued.get("history")
            info = page.get("pageInfo") if isinstance(page, dict) else None
            if not isinstance(info, dict) or not isinstance(page.get("nodes"), list) or not all(isinstance(n, dict) for n in page["nodes"]):
                raise _Failed("linear_answer")
            entries += page["nodes"]
            if info.get("hasNextPage") is False or ready_settled(entries, ids):
                return stamp, ids, now, set_by(entries, set(ids), sync["may_start"], issued.get("creator"), issued.get("createdAt")), "not_handed_over"
            after = info.get("endCursor")
            if not isinstance(after, str) or not after or after in cursors:
                raise _Failed("linear_answer")
            cursors.add(after)
        return stamp, ids, now, None, "history_too_long"

    def _text(self, sync, issue) -> dict:
        """The item's name and description, as the company allows them."""
        node = issue["node"]
        ref = node.get("identifier")
        ref = ref if isinstance(ref, str) and _REF_RE.fullmatch(ref) else None
        told = tells(issue, sync)
        meta = {"ref": ref, "title": node.get("title") if told and isinstance(node.get("title"), str) else None,
                "description": None, "priority": node.get("priority"), "url": node.get("url") if isinstance(node.get("url"), str) else None,
                "creator": SOURCE if told else None, "archived": None, "group": issue["group"]}
        fields = self.fields_of(SOURCE, meta, SOURCE if told else None,
                                {"body": "full", "titles": "tracker", "trusted": ()} if told else {"body": "link_only", "titles": "neutral", "trusted": ()})
        if told:
            # Whole, not cut at the hub's length: a task that ends in the middle would be done as if it were all.
            description = node.get("description") if isinstance(node.get("description"), str) else ""
            fields = {**fields, "text": fields["text"].strip() + "\n\n" + description[:MAX_TEXT_CHARS]}
        return fields

    def _try(self, counts, call, *args):
        """One write (or read) of many: its failure counted, never the others'."""
        try:
            return call(*args)
        except Exception as error:
            counts["failed"] += 1
            self._why(counts, error.reason if isinstance(error, _Failed) else type(error).__name__[:40])
            return None

    def _read_items(self, psite, ptoken, project_id, deadline) -> tuple[list, bool]:
        """The project's work items (id, labels, link), read here rather than
        from PlaneDesk's held list, and whether they came whole: every page,
        cursors that move, each item once and in shape, fewer than MAX_ITEMS,
        and as many as Plane's own total_count, the same on every page. Not
        whole: the good ones read, so readiness can still be taken off them."""
        out, seen, cursor, cursors, total = [], set(), "", set(), None
        whole = True
        for _ in range(MAX_ITEMS // 500):
            path = f"projects/{project_id}/work-items/?per_page=500&order_by=created_at&fields=id,labels,external_source,external_id"
            try:
                data = self.plane._get(psite, ptoken, path + (f"&cursor={cursor}" if cursor else ""), deadline)
            except Exception:
                return out, False
            if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                return out, False
            for work in data["results"]:
                if not (isinstance(work, dict) and isinstance(work.get("id"), str) and _UUID_RE.fullmatch(work["id"])) or work["id"] in seen:
                    whole = False
                    continue
                seen.add(work["id"])
                out.append(work)
            more, page_total = data.get("next_page_results"), data.get("total_count")
            if isinstance(page_total, bool) or not isinstance(page_total, int) or not isinstance(more, bool):
                return out, False
            if total is not None and page_total != total:
                whole = False
            total = page_total
            if not more:
                return out, whole and len(out) == total and len(out) < MAX_ITEMS
            cursor = data.get("next_cursor")
            if not isinstance(cursor, str) or not _PLANE_CURSOR_RE.fullmatch(cursor) or cursor in cursors:
                return out, False
            cursors.add(cursor)
        return out, False

    def _read_issues(self, business, sync, lsite, deadline) -> dict:
        """Every open issue of the teams, each read whole, or _Failed: an
        issue it can't read or whose labels didn't all come, one twice, a team
        it can't find, a cursor that doesn't move, too many. The teams are
        looked up every pass (not the desk's held answer)."""
        ltoken = self.linear.credential(business, lsite, deadline)
        data = self.linear._data(lsite, ltoken, _TEAMS, {"keys": list(sync["teams"])}, deadline)
        nodes = ((data.get("teams") if isinstance(data, dict) else None) or {}).get("nodes")
        if not isinstance(nodes, list):
            raise _Failed("linear_answer")
        teams = {}
        for node in nodes:
            if isinstance(node, dict) and isinstance(node.get("key"), str) and isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"]):
                if node["key"] in teams:
                    raise _Failed("linear_answer")
                teams[node["key"]] = node["id"]
        issues = {}
        for key in sync["teams"]:
            team = teams.get(key)
            if team is None:
                raise _Failed("unknown_team")
            after, cursors = None, set()
            while True:
                self._points[business] += PAGE_POINTS
                data = self.linear._data(lsite, ltoken, _OPEN, {"team": team, "after": after}, deadline)
                page = data.get("issues") if isinstance(data, dict) else None
                if not isinstance(page, dict) or not isinstance(page.get("nodes"), list):
                    raise _Failed("linear_answer")
                for node in page["nodes"]:
                    issue = read_issue(node, sync["ready"])
                    if issue is None or (node.get("team") or {}).get("id") != team or issue["id"] in issues:
                        raise _Failed("linear_answer")
                    if not issue["whole"]:
                        raise _Failed("linear_labels_cut")
                    issues[issue["id"]] = issue
                if len(issues) > MAX_ISSUES:
                    raise _Failed("too_many_issues")
                info = page.get("pageInfo")
                if not isinstance(info, dict) or not isinstance(info.get("hasNextPage"), bool):
                    raise _Failed("linear_answer")
                if not info["hasNextPage"]:
                    break
                after = info.get("endCursor")
                if not isinstance(after, str) or not after or after in cursors:
                    raise _Failed("linear_answer")
                cursors.add(after)
        return issues

    def _revoke_all(self, counts, items, ready_id, project_id, psite, ptoken) -> None:
        """Fail closed: the ready label off every linked item that has it, and
        nothing else changed. Taking readiness away is always safe. Its own
        time, so a slow read never leaves it unsent; each item on its own."""
        deadline = self.monotonic() + PASS_SECONDS
        for found in items.values():
            for work in found:
                held = [str(label) for label in work["labels"]]
                if ready_id not in held:
                    continue

                def revoke(work=work, held=held):
                    status, _data = self.plane._call(psite, ptoken, "PATCH", f"projects/{project_id}/work-items/{work['id']}/", deadline,
                                                     {"labels": sorted(set(held) - {ready_id})})
                    if status != 200:
                        raise _Failed(f"plane_patch_{status}"[:40])
                    counts["revoked"] += 1
                self._try(counts, revoke)

    def _target(self, sync, issue, work, names, by_key, counts) -> set:
        held = {str(label) for label in work["labels"]}
        kept = {label for label in held if not carried(names.get(label, ""), sync["labels"])}
        wanted = set()
        for key in wanted_labels(issue, sync):
            if key in by_key:
                wanted.add(by_key[key])
            elif counts is not None:
                self._why(counts, "plane_no_label")
        return kept | wanted

    def _ids(self, counts: dict, keys, by_key: dict) -> set:
        found = set()
        for key in keys:
            if key in by_key:
                found.add(by_key[key])
            else:
                self._why(counts, "plane_no_label")
        return found

    def _mend(self, business, sync, counts, issue, work, names, by_key, project_id, psite, ptoken, deadline, told=False) -> bool:
        """An existing item: its carried labels made the issue's, every other
        label kept, and with `told` its name and text too, in the same write:
        an item is never ready before its text is there. An item whose issue
        isn't open in the teams keeps no carried label, so it is never ready.
        True when the item says what it should."""
        held = {str(label) for label in work["labels"]}
        want = self._target(sync, issue, work, names, by_key, counts)
        body, key, digest = {}, (business, work["id"]), ""
        if told:
            want.discard(by_key.get("link-only"))
            fields = self._text(sync, issue)
            digest = hashlib.sha256(json.dumps([fields["name"], fields["text"]]).encode("utf-8", "surrogatepass")).hexdigest()
            if self._written.get(key) != digest:
                if self._texts <= 0:
                    self._why(counts, "text_later")
                    return False
                self._texts -= 1
                now = self.plane._get(psite, ptoken, f"projects/{project_id}/work-items/{work['id']}/?fields=id,name,description_html", deadline)
                html = self.html(fields["text"]) or "<p></p>"
                there = now.get("description_html") if isinstance(now, dict) and isinstance(now.get("description_html"), str) else ""
                if not isinstance(now, dict) or now.get("name") != fields["name"]:
                    body["name"] = fields["name"]
                if self.plain(there, MAX_TEXT_CHARS)[0] != self.plain(html, MAX_TEXT_CHARS)[0]:   # Plane cleans the HTML it keeps
                    body["description_html"] = html
        if want != held:
            body["labels"] = sorted(want)
        if body:
            status, _data = self.plane._call(psite, ptoken, "PATCH", f"projects/{project_id}/work-items/{work['id']}/", deadline, body)
            if status != 200:
                raise _Failed(f"plane_patch_{status}"[:40])
            work["labels"] = sorted(want)
        if told:
            self._written[key] = digest
            counts["told"] += 1 if {"name", "description_html"} & set(body) else 0
        if "labels" in body:
            counts["changed"] += 1
            if by_key[sync["ready"]] in want - held:
                counts["ready"] += 1
                if self.ring is not None:
                    self.ring(business, "plane")
        return True

    def _make(self, business, sync, counts, issue, by_key, states, project_id, psite, ptoken, deadline) -> str | None:
        """An open issue with no item yet: one made, with its carried labels
        and its state group, its text as the company allows. A conflict (the
        hub made it meanwhile) is left to the next pass. The item's id."""
        fields = self._text(sync, issue)
        want = wanted_labels(issue, sync)
        hub = ["mirror", "link-only"] if fields["link_only"] else ["mirror"]
        labels = self._ids(counts, [*hub, *sorted(want)], by_key)
        body = {"name": fields["name"], "description_html": self.html(fields["text"]) or "<p></p>", "priority": fields["priority"],
                "labels": sorted(labels), "external_source": SOURCE, "external_id": issue["id"]}
        found = sorted((held.get("sequence", 0), state_id) for state_id, held in states.items() if held.get("group") == issue["group"])
        if found:
            body["state"] = found[0][1]
        status, data = self.plane._call(psite, ptoken, "POST", f"projects/{project_id}/work-items/", deadline, body)
        if status == 409:
            self._why(counts, "made_meanwhile")
            return None
        if status not in (200, 201):
            raise _Failed(f"plane_make_{status}")
        counts["made"] += 1
        counts["told"] += 0 if fields["link_only"] else 1
        if by_key[sync["ready"]] in labels:
            counts["ready"] += 1
            if self.ring is not None:
                self.ring(business, "plane")
        made = data.get("id") if isinstance(data, dict) else None
        return made if isinstance(made, str) and _UUID_RE.fullmatch(made) else None
