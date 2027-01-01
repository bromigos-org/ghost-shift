"""Tickets a person files from ghost, the coding agent, on their own machine
(ghost's protocol `ghost-shift.tickets/1`; docs/tickets.md, "From ghost on
a desktop"; docs/security.md, "The ghost tickets port").

ghost's Lead (or `ghost ticket` in a terminal) writes a ticket in the
ticket standard's shape and sends it here, with a key that belongs to one
person: the lab's secret store keeps one per Plane member, at
`secret/fleet/ghost-tickets/<business>/<member>` (field `token`), and
puts it beside the broker as the file `<dir>/<business>/<member>`. The
member is the Plane member's display name. The token names the business and
the person, and nothing else: no tracker token, no GitHub credential and no
identity token ever reaches the person's machine.

  * `GET /v1/ghost/hello`: {"schema": 1, "protocol", "companies": [the
    business], "member", "ready": whether this person may mark a ticket
    ready}. ghost's `ghost tickets setup` checks a key with it.
  * `POST /v1/ghost/tickets`: one ticket, filed in the business's Plane by
    the broker's create path (keyed, `agent-filed`, the business's daily
    cap, the text escaped by the broker), at most MAX_PER_MEMBER_PER_DAY a
    person. {"result": created | present | refused, "ref", "url", "why"}.

**Ready.** `ready: true` puts the business's ready label on, only for a
token whose member is a Plane member of the workspace (not a guest, not a
bot, one person of that name). The broker writes down, before it adds the
label, that it adds it for that member (`ReadyRecord`), and when it reads
the item's activity later it says that member made the item ready, not its
own account (broker.py `PlaneDesk._item`). So the tick's rule, that only a
member's ready label starts work, holds unchanged: the person could have
added the label in Plane themselves. A token whose name is not such a
member files the ticket without the label and says why.

Every request is one log line: the business, the member, the project, the
result; never a title, a text or a token.

Standard library only.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field

__all__ = ["PROTOCOL", "GhostTicketsPort", "ReadyRecord", "TokenBook", "parse_config", "parse_ticket", "item_key", "GhostTicketsConfigError",
           "MAX_PER_MEMBER_PER_DAY", "LIMITS"]

PROTOCOL = "ghost-shift.tickets/1"
MAX_BODY_BYTES = 64 * 1024
MAX_TITLE_CHARS = 200            # the create path's (broker.py MAX_CREATE_TITLE_CHARS)
MAX_TEXT_CHARS = 7600            # the create path's 8000, less the line the broker adds
MAX_PER_MEMBER_PER_DAY = 20
DAY_SECONDS = 24 * 3600
READY_KEEP_SECONDS = 60 * 86400
MAX_READY_RECORDS = 5000
# A desktop on the LAN, a person at a time: small.
LIMITS = {"request_seconds": 10.0, "idle_seconds": 5.0, "max_connections": 16, "max_per_source": 4}

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,256}")
_BEARER_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]{32,256})")
_MEMBER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_BUSINESS_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_PROJECT_RE = re.compile(r"[A-Z0-9]{1,12}")
_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 :._-]{0,49}")
_GHOST_KEY_RE = re.compile(r"ghost-(session/[A-Za-z0-9._-]{1,100}|cli)/[0-9a-f]{12}")
_REPO_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

FORBIDDEN = (403, {"error": "forbidden"})
NOT_FOUND = (404, {"error": "not found"})
NOT_ALLOWED = (405, {"error": "method not allowed"})
BAD_REQUEST = (400, {"error": "bad request"})
TOO_LARGE = (413, {"error": "body too large"})
UNAVAILABLE = (502, {"error": "the tracker did not answer as expected"})


class GhostTicketsConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Site:
    ready_label: str
    projects: tuple                  # project identifiers a ticket may go to; empty: any of the workspace's


def parse_config(text: str, businesses, plane_businesses) -> dict:
    """BROKER_GHOST_TICKETS_CONFIG: JSON, strict.

        {"businesses": {"<business>": {"ready_label": "ghost-ready", "projects": ["BROMI"]}}}

    Only businesses of the main configuration that have a Plane. A business
    not named takes no ghost tickets (its tokens are not read)."""
    try:
        data = _strict_json(text.encode("utf-8"), 5)
    except ValueError as error:
        raise GhostTicketsConfigError("the ghost tickets configuration is not one JSON object") from error
    if set(data) != {"businesses"} or not isinstance(data["businesses"], dict):
        raise GhostTicketsConfigError("the ghost tickets configuration is {\"businesses\": {...}} and nothing else")
    sites = {}
    for name, entry in data["businesses"].items():
        if name not in businesses:
            raise GhostTicketsConfigError(f"the ghost tickets configuration names {name!r}, which is not a configured business")
        if name not in plane_businesses:
            raise GhostTicketsConfigError(f"ghost tickets for {name!r} need its Plane (BROKER_PLANE_CONFIG)")
        if not isinstance(entry, dict) or not set(entry) <= {"ready_label", "projects"} or "ready_label" not in entry:
            raise GhostTicketsConfigError(f"ghost tickets `{name}` is {{\"ready_label\", \"projects\"}}")
        label, projects = entry["ready_label"], entry.get("projects", [])
        if not isinstance(label, str) or not _LABEL_RE.fullmatch(label) or not label.casefold().rstrip().endswith("ready"):
            raise GhostTicketsConfigError(f"ghost tickets `{name}.ready_label` is the business's ready label (business.yml tickets.plane.ready_label)")
        if (not isinstance(projects, list) or len(projects) > 50 or len(set(map(str, projects))) != len(projects)
                or not all(isinstance(p, str) and _PROJECT_RE.fullmatch(p) for p in projects)):
            raise GhostTicketsConfigError(f"ghost tickets `{name}.projects` is a list of project identifiers")
        sites[name] = Site(ready_label=label, projects=tuple(projects))
    return sites


class TokenBook:
    """The people's tokens: `<directory>/<business>/<member>`, each the token
    alone or the secret store's JSON {"token": "..."}. Read on every request
    (a rotated or a revoked token counts on the next one), every one
    compared in constant time."""

    def __init__(self, directory: str, businesses):
        self.directory, self.businesses = directory, tuple(businesses)

    def _read(self, path: str) -> bytes | None:
        try:
            with open(path, "rb") as handle:
                raw = handle.read(1024)
        except OSError:
            return None
        try:
            value = raw.decode("ascii").strip()
        except UnicodeDecodeError:
            return None
        if value.startswith("{"):
            try:
                value = json.loads(value).get("token", "")
            except (ValueError, AttributeError):
                return None
            value = value.strip() if isinstance(value, str) else ""
        return value.encode("ascii") if _TOKEN_RE.fullmatch(value) else None

    def members(self, business: str) -> list:
        try:
            names = sorted(os.listdir(os.path.join(self.directory, business)))
        except OSError:
            return []
        return [name for name in names if _MEMBER_RE.fullmatch(name) and not name.startswith("..")]

    def whose(self, authorization: str | None) -> tuple:
        """(business, member) for a token one person has, or (None, why not)."""
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            return None, "no_bearer_token"
        offered = match.group(1).encode("ascii")
        found = []
        for business in self.businesses:
            for member in self.members(business):
                held = self._read(os.path.join(self.directory, business, member))
                if held is not None and hmac.compare_digest(held, offered):
                    found.append((business, member))
        if len(found) > 1:
            return None, "token_held_twice"
        return (found[0], "") if found else (None, "unknown_token")


class ReadyRecord:
    """Which items the broker put the ready label on, and for whom: (business,
    work item id) -> (the member's Plane id, when). Kept in the broker's
    state file (state.py), so a restart does not turn a person's ready into
    the broker's own."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._held: dict = {}

    def put(self, business: str, work_id: str, member_id: str) -> None:
        now = self._clock()
        with self._lock:
            self._held = {k: v for k, v in self._held.items() if now - v[1] < READY_KEEP_SECONDS}
            if len(self._held) >= MAX_READY_RECORDS:
                oldest = min(self._held, key=lambda k: self._held[k][1])
                self._held.pop(oldest)
            self._held[(business, work_id)] = (member_id, now)

    def get(self, business: str, work_id: str) -> str | None:
        with self._lock:
            held = self._held.get((business, work_id))
        if held is None or self._clock() - held[1] >= READY_KEEP_SECONDS:
            return None
        return held[0]

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {"items": [[b, w, m, at] for (b, w), (m, at) in sorted(self._held.items()) if now - at < READY_KEEP_SECONDS]}

    def restore(self, data: dict, now: float) -> int:
        count = 0
        with self._lock:
            for entry in data.get("items", [])[:MAX_READY_RECORDS]:
                business, work_id, member_id, at = entry
                if (isinstance(business, str) and _BUSINESS_RE.fullmatch(business) and isinstance(work_id, str) and _UUID_RE.fullmatch(work_id)
                        and isinstance(member_id, str) and _UUID_RE.fullmatch(member_id) and isinstance(at, (int, float)) and 0 <= now - at < READY_KEEP_SECONDS):
                    self._held[(business, work_id)] = (member_id, float(at))
                    count += 1
        return count


def _strict_json(raw: bytes, depth: int) -> dict:
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("a key twice")
            out[key] = value
        return out

    def constant(name):
        raise ValueError(f"not JSON: {name}")

    deepest, level, quoted, escaped = 0, 0, False, False
    for byte in raw:
        if quoted:
            escaped, quoted = (False, quoted) if escaped else (byte == 0x5C, byte != 0x22)
            continue
        if byte == 0x22:
            quoted = True
        elif byte in (0x7B, 0x5B):
            level += 1
            deepest = max(deepest, level)
        elif byte in (0x7D, 0x5D):
            level -= 1
    if deepest > depth:
        raise ValueError("nested too deep")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def parse_ticket(body: bytes) -> dict | None:
    """A ticket as ghost sends it, or None: exactly {schema: 1, company,
    project, key, title, text, ready, origin: {repo}} (`origin` may be {}),
    each of its kind and size."""
    if len(body) > MAX_BODY_BYTES:
        return None
    try:
        data = _strict_json(body, 3)
    except (ValueError, UnicodeDecodeError):
        return None
    if set(data) != {"schema", "company", "project", "key", "title", "text", "ready", "origin"} or data["schema"] != 1 or isinstance(data["schema"], bool):
        return None
    company, project, key, title, text, ready, origin = (data[k] for k in ("company", "project", "key", "title", "text", "ready", "origin"))
    if not isinstance(company, str) or not _BUSINESS_RE.fullmatch(company) or not isinstance(project, str) or not _PROJECT_RE.fullmatch(project):
        return None
    if not isinstance(key, str) or not _GHOST_KEY_RE.fullmatch(key) or not isinstance(ready, bool):
        return None
    if (not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE_CHARS or "\n" in title or "\r" in title or _CONTROL_RE.search(title)
            or not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS or _CONTROL_RE.search(text)):
        return None
    if not isinstance(origin, dict) or not set(origin) <= {"repo"}:
        return None
    repo = origin.get("repo", "")
    if repo is None:
        repo = ""
    if not isinstance(repo, str) or (repo and not _REPO_RE.fullmatch(repo)):
        return None
    return {"company": company, "project": project, "key": key, "title": title.strip(), "text": text, "ready": ready, "repo": repo}


def item_key(ghost_key: str) -> str:
    """The tracker item's key (Plane's external id) for ghost's key: the
    shape the create path keys items by (`ghost/session/<id>/<hash>`,
    `ghost/cli/<hash>`)."""
    return "ghost/" + ghost_key[len("ghost-"):]


@dataclass
class GhostTicketsPort:
    """What the ghost tickets listener serves: the two routes of
    `ghost-shift.tickets/1`, and nothing else.

    `file(business, item)` makes one item by the broker's create path and
    answers its result ({result, why, id, ref, url, labels}); `member(business,
    name)` is the Plane member of that display name (a person, not a guest)
    or None; `ready(business, project, work_id, label)` puts the label on
    (`ok` or why not). All three are the broker's (broker.py)."""
    sites: dict
    book: TokenBook
    file: object
    member: object
    ready: object
    record: ReadyRecord
    clock: object = time.time
    log: object = None
    _filed: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def body_limit(self, method: str, target: str) -> int:
        return MAX_BODY_BYTES if (method, target) == ("POST", "/v1/ghost/tickets") else 0

    def _line(self, remote: str, route: str, result: str, reason: str, **fields) -> None:
        if self.log is not None:
            self.log(time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())), event="ghost_tickets", route=route, remote=remote,
                     result=result, reason=reason, **fields)

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        routes = {"/v1/ghost/hello": "GET", "/v1/ghost/tickets": "POST"}
        if target not in routes:
            return NOT_FOUND
        if method != routes[target]:
            return NOT_ALLOWED
        route = target.rsplit("/", 1)[1]
        found, why = self.book.whose(headers.get("authorization"))
        if found is None or found[0] not in self.sites:
            self._line(remote, route, "refused", why or "business_takes_no_ghost_tickets")
            return FORBIDDEN
        business, member = found
        if route == "hello":
            member_id = self.member(business, member)
            self._line(remote, route, "served", "ok", business=business, member=member, member_known=bool(member_id))
            return 200, {"schema": 1, "protocol": PROTOCOL, "companies": [business], "member": member, "ready": bool(member_id)}
        if len(body) > MAX_BODY_BYTES:
            self._line(remote, route, "refused", "too_large", business=business, member=member, bytes=len(body))
            return TOO_LARGE
        ticket = parse_ticket(body)
        if ticket is None:
            self._line(remote, route, "refused", "bad_request", business=business, member=member, bytes=len(body))
            return BAD_REQUEST
        return self._file(remote, business, member, ticket)

    def _refused(self, remote, business, member, ticket, reason: str, why: str) -> tuple:
        self._line(remote, "tickets", "refused", reason, business=business, member=member, project=ticket["project"], ready=ticket["ready"])
        return 200, {"result": "refused", "ref": None, "url": None, "why": why}

    def _take(self, business: str, member: str) -> bool:
        now = self.clock()
        with self._lock:
            held = [t for t in self._filed.get((business, member), []) if 0 <= now - t < DAY_SECONDS]
            if len(held) >= MAX_PER_MEMBER_PER_DAY:
                self._filed[(business, member)] = held
                return False
            self._filed[(business, member)] = held + [now]
            return True

    def _give_back(self, business: str, member: str) -> None:
        with self._lock:
            held = self._filed.get((business, member), [])
            self._filed[(business, member)] = held[:-1]

    def _file(self, remote: str, business: str, member: str, ticket: dict) -> tuple:
        site = self.sites[business]
        if ticket["company"] != business:
            return self._refused(remote, business, member, ticket, "other_company",
                                 f"this key files tickets for {business} only, not {ticket['company']}")
        if site.projects and ticket["project"] not in site.projects:
            return self._refused(remote, business, member, ticket, "project_not_open",
                                 f"{ticket['project']} takes no tickets from ghost; it can go to {', '.join(site.projects)}")
        if not self._take(business, member):
            return self._refused(remote, business, member, ticket, "member_daily_cap",
                                 f"{MAX_PER_MEMBER_PER_DAY} tickets a day from one person; this one can wait until tomorrow")
        filed_by = f"Filed with ghost by {member}" + (f", from {ticket['repo']}" if ticket["repo"] else "") + "."
        item = {"key": item_key(ticket["key"]), "project": ticket["project"], "title": ticket["title"],
                "text": f"{ticket['text'].rstrip()}\n\n{filed_by}", "labels": ["agent-filed"], "assignee": "", "link": None}
        try:
            result = self.file(business, item)
        except Exception as error:  # the tracker's trouble, not the person's request
            self._give_back(business, member)
            self._line(remote, "tickets", "failed", type(error).__name__[:40], business=business, member=member, project=ticket["project"])
            return UNAVAILABLE
        outcome = result.get("result")
        if outcome != "created":
            self._give_back(business, member)
        if outcome == "failed":
            self._line(remote, "tickets", "failed", str(result.get("why") or "")[:60], business=business, member=member, project=ticket["project"])
            if result.get("why") == "unknown_project":
                return 200, {"result": "refused", "ref": None, "url": None, "why": f"{business}'s tracker has no project {ticket['project']}"}
            return UNAVAILABLE
        answer = {"result": outcome if outcome in ("created", "present", "refused") else "refused", "ref": result.get("ref"), "url": result.get("url"),
                  "why": None}
        if outcome == "refused":
            answer["why"] = f"{business}'s tickets for today are used up; try tomorrow" if result.get("why") == "daily_cap" else str(result.get("why") or "refused")
        ready = "not_asked"
        if ticket["ready"] and outcome == "created":
            ready = self._ready(business, member, ticket["project"], result.get("id"), site.ready_label)
            if ready != "ok":
                answer["why"] = {
                    "not_a_member": f"Filed without {site.ready_label}: {member} is not a member of {business}'s Plane, so this key cannot mark tickets ready. "
                                    f"Add the label in Plane, or ask for a key of your own member.",
                    "no_label": f"Filed without {site.ready_label}: the project has no such label. Add it in Plane.",
                }.get(ready, f"Filed without {site.ready_label}: Plane did not take the label ({ready}). Add it in Plane.")
        elif ticket["ready"] and outcome == "present":
            ready = "already_filed"
        self._line(remote, "tickets", outcome or "unknown", "ok", business=business, member=member, project=ticket["project"], ready=ready)
        return 200, answer

    def _ready(self, business: str, member: str, project: str, work_id, label: str) -> str:
        member_id = self.member(business, member)
        if not member_id:
            return "not_a_member"
        if not isinstance(work_id, str) or not _UUID_RE.fullmatch(work_id):
            return "no_item_id"
        # Written down before the label goes on, so no read of the item ever
        # sees the label without knowing whose it is.
        self.record.put(business, work_id, member_id)
        return self.ready(business, project, work_id, label)
