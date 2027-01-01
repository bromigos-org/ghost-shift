"""Changes to existing tracker items from a call (docs/desk.md, "Changing
items in the call"; docs/meetings.md, "Before, during and after").

VECTOR's desk keeps the tracker true around a founders' call: before it, a
note on each item it will raise; during it, on clear or confirmed words, a
new owner, a new due date, a new state (done, cancelled, started, or a
state by name) or a decision recorded on an existing item; after it, a
closing note on every item the call touched, linking the call. The desk
hands each change to the broker on its session grant
(`POST /v1/session/change`), and the broker makes it in the company's
Plane or Linear at once with the credentials it already holds.

Every change is recorded with the words it came from (who said them, the
words, the record's line, who confirmed them) in a comment on the item
that code writes, never the model, and in this module's ledger with the
item's values before the change, so `undo` puts them back. An undo never
overwrites a person's own later change: when the item no longer holds what
the change set, that field is left and the answer says so.

What code holds the desk to, here (the desk holds the rest: deskd.py
`change`, the founders' rule "confident or confirmed", agents #392):

- `before`: a note only (`basis: agenda`), never a state, owner or date;
- `during`: `basis` `clear` (said outright by one of the company's people,
  matched by name) or `confirmed` (with `confirmed_by`), and the words;
- `after`: as during, or `basis: record` (words found in the call's
  record), or a closing note only (`basis: call`).

Limits: MAX_PER_RUN changes a desk run, MAX_PER_HOUR a business, each kept
KEEP_SECONDS for its undo. The ledger is ids, names of states and people,
dates and the words already written on the item; never a credential.

Standard library only.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
import time

__all__ = ["CallChanges", "PlaneItems", "LinearItems", "parse_change", "comment_text", "PHASES", "BASES", "MAX_PER_RUN", "KEEP_SECONDS"]

PHASES = ("before", "during", "after")
# What a change rests on, by phase (the founders' rule: confident or confirmed).
BASES = {"before": ("agenda",), "during": ("clear", "confirmed"), "after": ("clear", "confirmed", "record", "call")}
# Bases that may change a field; the others are a note only.
CHANGING = ("clear", "confirmed", "record")
MAX_PER_RUN = 20
MAX_PER_HOUR = 60
KEEP_SECONDS = 14 * 86400
MAX_LEDGER = 2000
MAX_BODY_BYTES = 8 * 1024
DEADLINE_SECONDS = 30.0
# A state as said: these words name a group; any other is a state's own name.
STATE_GROUPS = {"done": "completed", "completed": "completed", "closed": "completed", "cancelled": "cancelled", "canceled": "cancelled",
                "started": "started", "in progress": "started", "todo": "unstarted", "backlog": "backlog"}
_KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}")
_REF_RE = re.compile(r"[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_DATE_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
_LINE_RE = re.compile(r"L[0-9]{1,5}")
_ID_RE = re.compile(r"chg_[0-9a-f]{16}")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_LINK_RE = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~%/#?&=+-]{0,300})?")


def _text(value, low: int, high: int) -> str | None:
    if not isinstance(value, str):
        return None
    clean = " ".join(value.split())
    if not low <= len(clean) <= high or any(ord(c) < 32 for c in clean):
        return None
    return clean


def parse_change(body: bytes) -> tuple[str, dict] | None:
    """(key, request) from the desk's body, or None:

        {"key": "c1", "change": {"ref": "ABC-12", "phase": "during", "date": "2026-12-10",
                                 "basis": "clear" | "confirmed" | "record" | "agenda" | "call",
                                 "said_by": "Nick", "quote": "...", "line": "L0042", "confirmed_by": "Ana",
                                 "state": "done", "owner": "Ana Lopez", "due": "2026-12-20" | "none",
                                 "tracker": "plane" | "linear", "link": "https://..."}}
        {"key": "u1", "undo": "chg_0123456789abcdef"}

    Every field of `change` but `ref`, `phase`, `date` and `basis` may be
    left out. The basis must fit the phase (BASES); a basis that changes a
    field needs `said_by` and `quote`; `confirmed` needs `confirmed_by`;
    a note-only basis changes no field."""
    if len(body) > MAX_BODY_BYTES:
        return None
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("key"), str) or not _KEY_RE.fullmatch(data["key"]):
        return None
    if set(data) == {"key", "undo"}:
        return (data["key"], {"undo": data["undo"]}) if isinstance(data["undo"], str) and _ID_RE.fullmatch(data["undo"]) else None
    change = data.get("change")
    if set(data) != {"key", "change"} or not isinstance(change, dict):
        return None
    allowed = {"ref", "phase", "date", "basis", "said_by", "quote", "line", "confirmed_by", "state", "owner", "due", "tracker", "link"}
    if set(change) - allowed or not {"ref", "phase", "date", "basis"} <= set(change):
        return None
    if not isinstance(change["ref"], str) or not _REF_RE.fullmatch(change["ref"]) or change["phase"] not in PHASES:
        return None
    if not isinstance(change["date"], str) or not _DATE_RE.fullmatch(change["date"]) or change["basis"] not in BASES[change["phase"]]:
        return None
    out = {"ref": change["ref"], "phase": change["phase"], "date": change["date"], "basis": change["basis"]}
    for name, low, high in (("said_by", 1, 80), ("quote", 3, 400), ("confirmed_by", 1, 80)):
        if name in change:
            value = _text(change[name], low, high)
            if value is None:
                return None
            out[name] = value
    if "line" in change:
        if not isinstance(change["line"], str) or not _LINE_RE.fullmatch(change["line"]):
            return None
        out["line"] = change["line"]
    if "state" in change:
        value = _text(change["state"], 1, 60)
        if value is None:
            return None
        out["state"] = value
    if "owner" in change:
        value = _text(change["owner"], 1, 80)
        if value is None:
            return None
        out["owner"] = value
    if "due" in change:
        if change["due"] != "none" and not (isinstance(change["due"], str) and _DATE_RE.fullmatch(change["due"])):
            return None
        out["due"] = change["due"]
    if "tracker" in change:
        if change["tracker"] not in ("plane", "linear"):
            return None
        out["tracker"] = change["tracker"]
    if "link" in change:
        if not isinstance(change["link"], str) or not _LINK_RE.fullmatch(change["link"]):
            return None
        out["link"] = change["link"]
    fields = {"state", "owner", "due"} & set(out)
    if out["basis"] in CHANGING:
        if "said_by" not in out or "quote" not in out:
            return None
        if out["basis"] == "confirmed" and "confirmed_by" not in out:
            return None
    elif fields:
        return None
    return data["key"], out


def _change_words(after: dict) -> list:
    parts = []
    if "state" in after:
        parts.append(f"state: {after['state']['name']}")
    if "owner" in after:
        parts.append(f"owner: {after['owner']['name'] or 'nobody'}")
    if "due" in after:
        parts.append(f"due: {after['due'] or 'none'}")
    return parts


def comment_text(change: dict, after: dict, change_id: str) -> str:
    """The comment on the item, by code alone: what changed, the words it
    came from, and how to undo it. The words are quoted as data."""
    when = {"before": "Before", "during": "In", "after": "After"}[change["phase"]]
    if change["basis"] == "agenda":
        head = f"On the agenda for the founders' call of {change['date']}."
    elif change["basis"] == "call":
        head = f"Raised in the founders' call of {change['date']}."
    else:
        parts = _change_words(after)
        head = (f"{when} the founders' call of {change['date']}: " + ("; ".join(parts) if parts else "a decision recorded") + ".")
    lines = [head]
    if change.get("quote"):
        line = f" (line {change['line'][1:].lstrip('0') or '0'} of its record)" if change.get("line") else ""
        lines.append(f"{change.get('said_by', 'Someone')} said: \"{change['quote']}\"{line}.")
    if change.get("confirmed_by"):
        lines.append(f"Confirmed in the call by {change['confirmed_by']}.")
    if change.get("link"):
        lines.append(f"The call: {change['link']}")
    lines.append(f"Change {change_id}. VECTOR's desk can undo it.")
    return "\n".join(lines)


class PlaneItems:
    """An existing Plane work item, through the broker's PlaneDesk: read
    its state, people assigned and due date, change them, comment."""

    kind = "plane"

    def __init__(self, desk):
        self.desk = desk

    def has(self, business: str) -> bool:
        return business in getattr(self.desk, "sites", {})

    def _site(self, business):
        site, token = self.desk.sites[business], self.desk.token(business)
        if token is None:
            raise LookupError("no_token")
        return site, token, self.desk._monotonic() + DEADLINE_SECONDS

    def knows(self, business: str, ref: str) -> bool:
        site, token, deadline = self._site(business)
        return ref.rsplit("-", 1)[0] in self.desk._projects(business, site, token, deadline)

    def read(self, business: str, ref: str) -> dict | None:
        site, token, deadline = self._site(business)
        project = self.desk._projects(business, site, token, deadline).get(ref.rsplit("-", 1)[0])
        if not project:
            return None
        item = self.desk._item_by_ref(site, token, project, ref, deadline)
        if not item:
            return None
        status, detail = self.desk._call(site, token, "GET", f"projects/{project}/work-items/{item}/", deadline)
        if status != 200 or not isinstance(detail, dict):
            raise LookupError(f"read_{status}")
        states = self.desk._states(business, site, token, project, deadline)
        members = self.desk._members(business, site, token, deadline)
        state = detail.get("state") if isinstance(detail.get("state"), str) else ""
        owners = sorted(a for a in detail.get("assignees") or [] if isinstance(a, str) and _UUID_RE.fullmatch(a))
        due = detail.get("target_date") if isinstance(detail.get("target_date"), str) and _DATE_RE.fullmatch(detail["target_date"][:10]) else ""
        return {"id": item, "container": project, "state": {"id": state, "name": (states.get(state) or {}).get("name", "")},
                "owners": owners, "owner_names": [(members.get(o) or {}).get("name", "") for o in owners], "due": due[:10]}

    def state(self, business: str, held: dict, wanted: str) -> dict | None:
        site, token, deadline = self._site(business)
        group = STATE_GROUPS.get(wanted.casefold())
        found = self.desk._state_id(business, site, token, held["container"], f"group:{group}" if group else wanted, deadline)
        if not found:
            return None
        return {"id": found, "name": self.desk._states(business, site, token, held["container"], deadline)[found]["name"]}

    def person(self, business: str, name: str) -> dict | None:
        """One of the company's people (a member, not a guest or a ghost's
        account), by display name: the one, or None."""
        site, token, deadline = self._site(business)
        members = self.desk._members(business, site, token, deadline)
        found = [m for m, held in members.items() if not held.get("bot") and held["role"] >= 15 and held["name"].casefold() == name.casefold()]
        return {"id": found[0], "name": members[found[0]]["name"]} if len(found) == 1 else None

    def write(self, business: str, held: dict, fields: dict) -> bool:
        site, token, deadline = self._site(business)
        body = {}
        if "state" in fields:
            body["state"] = fields["state"]
        if "owners" in fields:
            body["assignees"] = list(fields["owners"])
        if "due" in fields:
            body["target_date"] = fields["due"] or None
        status, _data = self.desk._call(site, token, "PATCH", f"projects/{held['container']}/work-items/{held['id']}/", deadline, body)
        return status in (200, 201)

    def comment(self, business: str, held: dict, key: str, text: str) -> str | None:
        site, token, deadline = self._site(business)
        markup = "".join(f"<p>{html.escape(line, quote=False)}</p>" for line in text.split("\n"))
        status, data = self.desk._call(site, token, "POST", f"projects/{held['container']}/work-items/{held['id']}/comments/", deadline,
                                       {"comment_html": markup, "external_source": "ghosts", "external_id": f"{held['id']}/{key}"})
        if status == 409:
            return "present"
        return data["id"] if status in (200, 201) and isinstance(data, dict) and isinstance(data.get("id"), str) else None

    def uncomment(self, business: str, held: dict, comment: str) -> bool:
        site, token, deadline = self._site(business)
        status, _data = self.desk._call(site, token, "DELETE", f"projects/{held['container']}/work-items/{held['id']}/comments/{comment}/", deadline)
        return status in (200, 204, 404)


_ISSUE = """query GhostCallIssue($id: String!) {
  issue(id: $id) { id identifier dueDate team { id key } state { id name } assignee { id name displayName } }
}"""
_UPDATE = """mutation GhostCallChange($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success } }"""
_COMMENT = """mutation GhostCallComment($input: CommentCreateInput!) { commentCreate(input: $input) { success comment { id } } }"""
_UNCOMMENT = """mutation GhostCallUncomment($id: String!) { commentDelete(id: $id) { success } }"""


class LinearItems:
    """An existing Linear issue, through the broker's LinearDesk."""

    kind = "linear"

    def __init__(self, desk):
        self.desk = desk

    def has(self, business: str) -> bool:
        return business in getattr(self.desk, "sites", {})

    def _site(self, business):
        site = self.desk.sites[business]
        deadline = self.desk._monotonic() + DEADLINE_SECONDS
        return site, self.desk.credential(business, site, deadline), deadline

    def knows(self, business: str, ref: str) -> bool:
        return self.read(business, ref) is not None

    def read(self, business: str, ref: str) -> dict | None:
        site, token, deadline = self._site(business)
        data, errors = self.desk._ask(site, token, _ISSUE, {"id": ref}, deadline)
        issue = data.get("issue") if isinstance(data.get("issue"), dict) else None
        if errors or issue is None or issue.get("identifier") != ref:
            return None
        assignee = issue.get("assignee") if isinstance(issue.get("assignee"), dict) else None
        due = issue.get("dueDate") if isinstance(issue.get("dueDate"), str) and _DATE_RE.fullmatch(issue["dueDate"][:10]) else ""
        return {"id": issue["id"], "container": (issue.get("team") or {}).get("id", ""),
                "state": {"id": (issue.get("state") or {}).get("id", ""), "name": (issue.get("state") or {}).get("name", "")},
                "owners": [assignee["id"]] if assignee and isinstance(assignee.get("id"), str) else [],
                "owner_names": [str(assignee.get("displayName") or assignee.get("name") or "")] if assignee else [], "due": due[:10]}

    def state(self, business: str, held: dict, wanted: str) -> dict | None:
        site, token, deadline = self._site(business)
        group = STATE_GROUPS.get(wanted.casefold())
        found = self.desk._state_id(business, site, token, held["container"], f"group:{group}" if group else wanted, deadline)
        if not found:
            return None
        return {"id": found, "name": self.desk._states(business, site, token, held["container"], deadline)[found]["name"]}

    def person(self, business: str, name: str) -> dict | None:
        site, token, deadline = self._site(business)
        found = self.desk._assignee(business, site, token, name, deadline)
        return {"id": found, "name": self.desk._users(business, site, token, deadline)[found]["name"]} if found else None

    def write(self, business: str, held: dict, fields: dict) -> bool:
        site, token, deadline = self._site(business)
        update = {}
        if "state" in fields:
            update["stateId"] = fields["state"]
        if "owners" in fields:
            update["assigneeId"] = fields["owners"][0] if fields["owners"] else None
        if "due" in fields:
            update["dueDate"] = fields["due"] or None
        data, errors = self.desk._ask(site, token, _UPDATE, {"id": held["id"], "input": update}, deadline)
        return not errors and (data.get("issueUpdate") or {}).get("success") is True

    def comment(self, business: str, held: dict, key: str, text: str) -> str | None:
        from linear import _already, comment_id, comment_markdown
        site, token, deadline = self._site(business)
        ident = comment_id(held["id"], key)
        data, errors = self.desk._ask(site, token, _COMMENT, {"input": {"id": ident, "issueId": held["id"], "body": comment_markdown(text, [])}},
                                      deadline)
        if errors and _already(errors):
            return "present"
        return ident if not errors and (data.get("commentCreate") or {}).get("success") is True else None

    def uncomment(self, business: str, held: dict, comment: str) -> bool:
        site, token, deadline = self._site(business)
        data, errors = self.desk._ask(site, token, _UNCOMMENT, {"id": comment}, deadline)
        return not errors and (data.get("commentDelete") or {}).get("success") is True


class CallChanges:
    """The desk's changes to existing items, and their undo, per business."""

    def __init__(self, trackers=(), path: str = "", clock=time.time):
        self.trackers = list(trackers)
        self.path, self.clock = path, clock
        self._lock = threading.Lock()
        self.ledger: dict = {}          # change id -> record
        self.done: dict = {}            # (business, run, key) -> (digest, answer)
        self._load()

    # ---- the ledger, beside the broker's state
    def _load(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        for change_id, record in (data.get("changes") or {}).items() if isinstance(data, dict) else ():
            if _ID_RE.fullmatch(str(change_id)) and isinstance(record, dict) and {"business", "tracker", "ref", "item", "before", "after", "at"} <= set(record):
                self.ledger[change_id] = record

    def _save(self) -> None:
        if not self.path:
            return
        now = self.clock()
        kept = dict(sorted(((k, r) for k, r in self.ledger.items() if now - r["at"] < KEEP_SECONDS), key=lambda kv: kv[1]["at"])[-MAX_LEDGER:])
        self.ledger = kept
        temp = self.path + ".tmp"
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump({"schema": 1, "changes": kept}, out, separators=(",", ":"))
        os.replace(temp, self.path)

    def _tracker(self, business: str, ref: str, wanted: str = ""):
        for tracker in self.trackers:
            if not tracker.has(business) or (wanted and tracker.kind != wanted):
                continue
            if wanted or tracker.knows(business, ref):
                return tracker
        return None

    def of_run(self, business: str, run: str) -> list:
        with self._lock:
            return [{"change": k, "ref": r["ref"], "phase": r["phase"], "did": _change_words(r["after"]) or ["note"], "undone": r.get("undone", False)}
                    for k, r in sorted(self.ledger.items(), key=lambda kv: kv[1]["at"]) if r["business"] == business and r.get("run") == run]

    # ---- the route
    def handle(self, business: str, run: str, body: bytes) -> tuple[int, dict, str]:
        """(status, answer, the audit's reason) of one desk request."""
        parsed = parse_change(body)
        if parsed is None:
            return 400, {"error": "bad_request", "reason": "a change: {key, change: {ref, phase, date, basis, ...}} or {key, undo}; a basis that "
                                                           "changes a field needs said_by and quote (confirmed: confirmed_by); before the call "
                                                           "only a note"}, "bad_request"
        key, request = parsed
        digest = hashlib.sha256(body).hexdigest()
        now = self.clock()
        with self._lock:
            held = self.done.get((business, run, key))
            if held is not None:
                return (200, held[1], "repeat") if held[0] == digest else (409, {"error": "conflict", "reason": "this key was used for another change"},
                                                                          "conflict")
            mine = [r for r in self.ledger.values() if r["business"] == business]
            if not request.get("undo"):
                if sum(1 for r in mine if r.get("run") == run) >= MAX_PER_RUN:
                    return 429, {"error": "limit", "reason": f"at most {MAX_PER_RUN} changes a call"}, "run_limit"
                if sum(1 for r in mine if now - r["at"] < 3600) >= MAX_PER_HOUR:
                    return 429, {"error": "limit", "reason": f"at most {MAX_PER_HOUR} changes an hour"}, "hour_limit"
        try:
            status, answer, reason = self._undo(business, run, key, request["undo"]) if request.get("undo") else self._change(business, run, key, request)
        except Exception as error:  # noqa: BLE001 - the tracker's own failure, by its reason; never the credential
            return 502, {"error": "tracker_failed", "reason": str(getattr(error, "reason", "") or type(error).__name__)[:60]}, "tracker_failed"
        if status == 200:
            with self._lock:
                self.done[(business, run, key)] = (digest, answer)
        return status, answer, reason

    def _change(self, business: str, run: str, key: str, change: dict) -> tuple[int, dict, str]:
        tracker = self._tracker(business, change["ref"], change.get("tracker", ""))
        if tracker is None:
            return 404, {"error": "not_found", "reason": f"no tracker of this company has {change['ref']}"}, "no_tracker"
        held = tracker.read(business, change["ref"])
        if held is None:
            return 404, {"error": "not_found", "reason": f"{change['ref']} is not an item of this company's {tracker.kind}"}, "no_item"
        fields, after, before = {}, {}, {}
        if "state" in change:
            state = tracker.state(business, held, change["state"])
            if state is None:
                return 422, {"error": "refused", "reason": f"no state `{change['state']}` on {change['ref']}"}, "unknown_state"
            if state["id"] != held["state"]["id"]:
                fields["state"], after["state"], before["state"] = state["id"], state, held["state"]
        if "owner" in change:
            person = tracker.person(business, change["owner"])
            if person is None:
                return 422, {"error": "refused", "reason": "the owner must be one of the company's people, by the name the tracker has"}, "unknown_person"
            if held["owners"] != [person["id"]]:
                fields["owners"], after["owner"] = [person["id"]], person
                before["owner"] = {"ids": held["owners"], "name": ", ".join(n for n in held["owner_names"] if n)}
        if "due" in change:
            due = "" if change["due"] == "none" else change["due"]
            if due != held["due"]:
                fields["due"], after["due"], before["due"] = due, due, held["due"]
        change_id = "chg_" + hashlib.sha256(f"{business}/{run}/{key}/{change['ref']}".encode()).hexdigest()[:16]
        if fields and not tracker.write(business, held, fields):
            return 502, {"error": "tracker_failed", "reason": "the tracker did not take the change"}, "write_refused"
        comment = tracker.comment(business, held, f"call/{change_id}", comment_text(change, after, change_id))
        record = {"business": business, "run": run, "tracker": tracker.kind, "ref": change["ref"], "item": held["id"], "container": held["container"],
                  "phase": change["phase"], "basis": change["basis"], "before": before, "after": after, "comment": comment or "", "at": self.clock(),
                  "said_by": change.get("said_by", ""), "quote": change.get("quote", ""), "line": change.get("line", ""), "undone": False}
        with self._lock:
            self.ledger[change_id] = record
            self._save()
        did = _change_words(after) or ["note"]
        return 200, {"status": "changed" if fields else "noted", "change": change_id, "tracker": tracker.kind, "ref": change["ref"], "did": did,
                     "commented": bool(comment)}, "ok"

    def _undo(self, business: str, run: str, key: str, change_id: str) -> tuple[int, dict, str]:
        with self._lock:
            record = self.ledger.get(change_id)
        if record is None or record["business"] != business:
            return 404, {"error": "not_found", "reason": "no change of this company under that id (kept 14 days)"}, "no_change"
        if record.get("undone"):
            return 200, {"status": "undone_before", "change": change_id}, "repeat"
        tracker = next((t for t in self.trackers if t.kind == record["tracker"] and t.has(business)), None)
        held = tracker.read(business, record["ref"]) if tracker else None
        if held is None:
            return 404, {"error": "not_found", "reason": f"{record['ref']} is no longer there"}, "no_item"
        fields, kept = {}, []
        after, before = record["after"], record["before"]
        if "state" in after:
            if held["state"]["id"] == after["state"]["id"]:
                fields["state"] = before["state"]["id"]
            else:
                kept.append("state")
        if "owner" in after:
            if held["owners"] == [after["owner"]["id"]]:
                fields["owners"] = before["owner"]["ids"]
            else:
                kept.append("owner")
        if "due" in after:
            if held["due"] == after["due"]:
                fields["due"] = before["due"]
            else:
                kept.append("due")
        if fields and not tracker.write(business, held, fields):
            return 502, {"error": "tracker_failed", "reason": "the tracker did not take the undo"}, "write_refused"
        if not after and record.get("comment") and record["comment"] != "present":
            # A note only: the note is taken back.
            tracker.uncomment(business, held, record["comment"])
        elif fields or kept:
            words = [w for w in ("state", "owner", "due") if w in after and w not in kept]
            text = (f"Undone: change {change_id} ({', '.join(words) or 'nothing'} put back as it was)."
                    + (f" Left as a person set it since: {', '.join(kept)}." if kept else ""))
            tracker.comment(business, held, f"undo/{change_id}", text)
        with self._lock:
            record["undone"] = True
            record["undone_by_run"] = run
            self._save()
        return 200, {"status": "undone", "change": change_id, "ref": record["ref"], "restored": sorted(fields), "kept": kept}, "ok"
